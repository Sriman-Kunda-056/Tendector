import argparse
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

EPAPER_URL = "https://epaper.eenadu.net/"
OUTPUT_DIR = Path("eenadu_ap_pages")
BATCH_SIZE = 10
VIEWER_LAYER = re.compile(r"^https://[^/]+/Eenadu/\d{4}/\d{2}/\d{2}/[^?]+_hr\.(?:jpe?g|png)(?:\?.*)?$", re.I)
VIEWER_PLACEHOLDER = '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="48"/>'


def replace_browser_layer(route):
    # Keep the viewer's image load events while downloading the originals through context.request.
    route.fulfill(content_type="image/svg+xml", body=VIEWER_PLACEHOLDER)


def click_skip_on_page(page) -> bool:
    """Click 'Skip registration' if visible on the current page."""
    locators = [
        page.get_by_role("link", name=re.compile(r"skip\s*registration", re.I)).first,
        page.get_by_role("button", name=re.compile(r"skip\s*registration", re.I)).first,
        page.locator("a, button").filter(has_text=re.compile(r"skip\s*registration", re.I)).first,
        page.get_by_text(re.compile(r"skip\s*registration", re.I)).last,
    ]

    for loc in locators:
        try:
            if loc.count() > 0 and loc.is_visible():
                loc.scroll_into_view_if_needed()
                loc.click(timeout=5000)
                print(f"Clicked 'Skip registration' on {page.url}")
                page.wait_for_timeout(1500)
                return True
        except Exception:
            continue
    return False


def dismiss_all_registration_prompts(context, max_checks: int = 8) -> int:
    """Repeatedly check all tabs and click 'Skip registration' whenever it appears."""
    clicked_count = 0
    for _ in range(max_checks):
        clicked_this_round = False
        for pg in list(context.pages):
            try:
                if pg.is_closed():
                    continue
                if click_skip_on_page(pg):
                    clicked_count += 1
                    clicked_this_round = True
            except Exception:
                continue

        active_pg = next((pg for pg in reversed(context.pages) if not pg.is_closed()), None)
        if active_pg:
            active_pg.wait_for_timeout(1200 if clicked_this_round else 500)
        if not clicked_this_round and clicked_count > 0:
            break

    return clicked_count


LAYER_URLS = """() => {
            const layers = ['imgmain1', 'imgmain2'].map(id => document.getElementById(id));
            if (!layers.every(img => img?.complete && img.naturalWidth && img.naturalHeight)) {
                return null;
            }
            const [base, overlay] = layers;
            const baseUrl = new URL(base.currentSrc);
            const overlayUrl = new URL(overlay.currentSrc);
            if (baseUrl.origin !== overlayUrl.origin ||
                baseUrl.pathname.replace(/\\.jpe?g$/i, '') !== overlayUrl.pathname.replace(/\\.png$/i, '')) {
                return null;
            }
            return [baseUrl.href, overlayUrl.href];
        }"""


def download_page_layers(page, context, destinations, previous_urls=None, timeout_ms=60000):
    """Download a matched pair without decoding a second copy alongside Chromium."""
    from playwright.sync_api import Error as PlaywrightError

    deadline = time.monotonic() + timeout_ms / 1000
    last_error = "The viewer has no matching, loaded pair of JPG and PNG layers."
    while time.monotonic() < deadline:
        try:
            urls = page.evaluate(LAYER_URLS)
            if urls and urls != previous_urls:
                for url, destination in zip(urls, destinations):
                    remaining_ms = int((deadline - time.monotonic()) * 1000)
                    if remaining_ms <= 0:
                        raise TimeoutError("The layer downloads exceeded the page timeout.")
                    response = context.request.get(url, timeout=min(15000, remaining_ms))
                    try:
                        if not response.ok:
                            raise OSError(f"Image layer returned HTTP {response.status}.")
                        destination.write_bytes(response.body())
                    finally:
                        response.dispose()
                if page.evaluate(LAYER_URLS) != urls:
                    last_error = "The viewer changed pages during the layer download."
                else:
                    return urls
            elif urls:
                last_error = "The viewer is still displaying the previous page."
        except (OSError, PlaywrightError) as exc:
            if page.is_closed():
                raise
            last_error = str(exc).splitlines()[0]

        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms > 0:
            page.wait_for_timeout(min(500, remaining_ms))

    raise TimeoutError(last_error)


def save_full_page(base_path, overlay_path, output_dir, page_index, page_label):
    from PIL import Image

    output_dir.mkdir(parents=True, exist_ok=True)
    full_path = output_dir / f"page_{page_index:02d}_{page_label}_FULL.png"
    with Image.open(base_path) as base, Image.open(overlay_path) as overlay:
        if base.format != "JPEG" or overlay.format != "PNG" or base.size != overlay.size:
            raise ValueError(f"Eenadu page {page_index} has invalid or mismatched image layers.")
        with base.convert("RGB") as image, overlay.convert("RGBA") as rgba:
            with rgba.getchannel("A") as alpha:
                image.paste(rgba, mask=alpha)
            pending = full_path.with_suffix(".tmp")
            image.save(pending, format="PNG")
            pending.replace(full_path)
            print(f"Saved complete page: {full_path} ({image.width}x{image.height})", flush=True)


def open_viewer(context, paper_date):
    page = context.new_page()
    print(f"Opening {EPAPER_URL} for {paper_date} ...")
    response = page.goto(EPAPER_URL, wait_until="domcontentloaded", timeout=60000)
    if response and not response.ok:
        raise RuntimeError(f"Eenadu homepage returned HTTP {response.status}.")

    dismiss_all_registration_prompts(context, max_checks=4)
    edition = page.locator(".ep_ed_pg").filter(
        has=page.get_by_text(re.compile(r"^(Andhra\s+Pradesh|ఆంధ్ర\s*ప్రదేశ్)$", re.I))
    ).locator(".ep_ed_img")
    edition_date = edition.get_attribute("edate", timeout=15000)
    if not edition_date:
        raise RuntimeError("The Andhra Pradesh edition card has no publication date.")
    published_date = datetime.strptime(edition_date, "%d/%m/%Y").date()
    if published_date != paper_date:
        raise RuntimeError(
            f"Requested edition {paper_date}, but Eenadu currently offers {published_date}."
        )

    print(f"Opening the Andhra Pradesh viewer for {published_date} ...", flush=True)
    edition.click(timeout=15000)
    dismiss_all_registration_prompts(context, max_checks=8)
    page = context.pages[-1]
    menu = page.locator("#myPageList")
    menu.wait_for(state="visible", timeout=20000)
    options = menu.locator("option").evaluate_all(
        "options => options.map(option => option.textContent.trim())"
    )
    page_indexes = []
    for index, label in enumerate(options):
        match = re.match(r"^(\d+):", label)
        if match:
            page_indexes.append((int(match[1]), index))
    if not page_indexes or [number for number, _ in page_indexes] != list(range(1, len(page_indexes) + 1)):
        raise RuntimeError("Eenadu's page menu does not list a consecutive set of pages starting at 1.")
    return page, menu, page_indexes


def download_batch(context, paper_date, layer_dir, saved, expected_total):
    page, menu, page_indexes = open_viewer(context, paper_date)
    total = len(page_indexes)
    if expected_total is not None and total != expected_total:
        raise RuntimeError(f"Eenadu's page count changed from {expected_total} to {total} between batches.")
    batch = page_indexes[saved:saved + BATCH_SIZE]
    print(f"Downloading batch {batch[0][0]:02d}–{batch[-1][0]:02d} of {total:02d}.", flush=True)
    previous_urls = None
    downloaded = []
    for number, index in batch:
        print(f"Loading newspaper page {number:02d} of {total:02d} ...", flush=True)
        base = layer_dir / f"{number}.jpg"
        overlay = layer_dir / f"{number}.png"
        try:
            if menu.evaluate("select => select.selectedIndex") != index:
                if previous_urls is None:
                    # A fresh viewer starts at page one. Ignore its image pair after jumping ahead.
                    previous_urls = page.wait_for_function(LAYER_URLS, timeout=20000).json_value()
                menu.select_option(index=index, timeout=15000)
            previous_urls = download_page_layers(page, context, (base, overlay), previous_urls)
        except TimeoutError as exc:
            raise RuntimeError(f"Eenadu page {number} did not load. {exc}") from exc
        label = "initial" if number == 1 else f"num_{number:02d}"
        downloaded.append((base, overlay, number, label))

    return downloaded, total


def main():
    parser = argparse.ArgumentParser(description="Download the published Eenadu Andhra Pradesh edition.")
    parser.add_argument("date", nargs="?", type=date.fromisoformat, default=date.today(), help="edition date (YYYY-MM-DD)")
    parser.add_argument("out", nargs="?", type=Path, default=OUTPUT_DIR, help="output directory")
    parser.add_argument("--headed", action="store_true", help="show Chromium while debugging")
    args = parser.parse_args()

    try:
        import PIL
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        parser.exit(1, f"Eenadu dependencies are missing ({exc}). Install the app's requirements.txt.\n")

    try:
        saved, total = 0, None
        while total is None or saved < total:
            with TemporaryDirectory(prefix="eenadu-") as layer_dir:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=not args.headed)
                    try:
                        context = browser.new_context(viewport={"width": 1366, "height": 900})
                        if not args.headed:
                            context.route(VIEWER_LAYER, replace_browser_layer)
                        downloaded, total = download_batch(context, args.date, Path(layer_dir), saved, total)
                    finally:
                        browser.close()
                print(f"Chromium closed. Saving {len(downloaded)} downloaded pages.", flush=True)
                for base, overlay, number, label in downloaded:
                    save_full_page(base, overlay, args.out, number, label)
                    saved += 1
                print(f"Saved {saved} of {total} pages to disk.", flush=True)
    except Exception as exc:
        message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        if "Executable doesn't exist" in message:
            message = "Playwright Chromium is missing. Run python -m playwright install chromium."
        print(f"Eenadu scraper failed: {message}", file=sys.stderr)
        return 1

    print(f"Saved {saved} confirmed newspaper page(s) in {args.out}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
