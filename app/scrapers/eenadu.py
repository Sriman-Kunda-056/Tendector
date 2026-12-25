import argparse
import re
import sys
import time
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

EPAPER_URL = "https://epaper.eenadu.net/"
OUTPUT_DIR = Path("eenadu_ap_pages")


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


TILE_COLUMNS = 2
TILE_ROWS = 3
TILE_OVERLAP = 0.12  # 12% overlap between neighbouring tiles


def loaded_layer_urls(page):
    return page.evaluate(
        """() => {
            const layers = ['imgmain1', 'imgmain2'].map(id => document.getElementById(id));
            if (!layers.every(img => img?.complete && img.naturalWidth && img.naturalHeight)) {
                return null;
            }
            const [base, overlay] = layers;
            const baseUrl = new URL(base.currentSrc);
            const overlayUrl = new URL(overlay.currentSrc);
            if (base.naturalWidth !== overlay.naturalWidth || base.naturalHeight !== overlay.naturalHeight ||
                baseUrl.origin !== overlayUrl.origin ||
                baseUrl.pathname.replace(/\\.jpe?g$/i, '') !== overlayUrl.pathname.replace(/\\.png$/i, '')) {
                return null;
            }
            return [baseUrl.href, overlayUrl.href];
        }"""
    )


def load_newspaper_image(page, context, previous_urls=None, timeout_ms=60000):
    """Wait for both image layers to refer to the same new newspaper page."""
    from PIL import Image
    from playwright.sync_api import Error as PlaywrightError

    deadline = time.monotonic() + timeout_ms / 1000
    last_error = "The viewer has no matching, loaded pair of JPG and PNG layers."
    while time.monotonic() < deadline:
        try:
            urls = loaded_layer_urls(page)
            if urls and urls != previous_urls:
                layers = []
                for url in urls:
                    remaining_ms = int((deadline - time.monotonic()) * 1000)
                    if remaining_ms <= 0:
                        raise TimeoutError("The layer downloads exceeded the page timeout.")
                    response = context.request.get(url, timeout=min(15000, remaining_ms))
                    try:
                        if not response.ok:
                            raise OSError(f"Image layer returned HTTP {response.status}.")
                        with Image.open(BytesIO(response.body())) as layer:
                            layers.append(layer.convert("RGBA"))
                    finally:
                        response.dispose()
                if loaded_layer_urls(page) != urls:
                    last_error = "The viewer changed pages during the layer download."
                elif layers[0].size != layers[1].size:
                    last_error = f"The downloaded layer dimensions differ: {layers[0].size} and {layers[1].size}."
                else:
                    return Image.alpha_composite(*layers).convert("RGB"), urls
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


def save_full_page_and_cutouts(image, output_dir, page_index, page_label):
    """Save the complete page and six overlapping native-resolution cutouts."""
    width, height = image.size

    tile_dir = output_dir / "zoomed_cutouts" / f"page_{page_index:02d}_{page_label}"
    tile_dir.mkdir(parents=True, exist_ok=True)

    base_w = width / TILE_COLUMNS
    base_h = height / TILE_ROWS
    overlap_w = int(base_w * TILE_OVERLAP)
    overlap_h = int(base_h * TILE_OVERLAP)

    tile_number = 0
    for row in range(TILE_ROWS):
        for col in range(TILE_COLUMNS):
            left = max(0, int(col * base_w) - (overlap_w if col > 0 else 0))
            top = max(0, int(row * base_h) - (overlap_h if row > 0 else 0))
            right = min(
                width,
                int((col + 1) * base_w) + (
                    overlap_w if col < TILE_COLUMNS - 1 else 0
                ),
            )
            bottom = min(
                height,
                int((row + 1) * base_h) + (
                    overlap_h if row < TILE_ROWS - 1 else 0
                ),
            )

            tile_number += 1

            tile = image.crop((left, top, right, bottom))
            tile_path = tile_dir / (
                f"tile_{tile_number:02d}_row_{row+1}_col_{col+1}.png"
            )
            tile.save(tile_path, format="PNG", optimize=True)
            print(
                f"Saved cutout {tile_number}/"
                f"{TILE_COLUMNS * TILE_ROWS}: {tile_path}"
            )

    full_path = output_dir / f"page_{page_index:02d}_{page_label}_FULL.png"
    image.save(full_path, format="PNG", optimize=True)
    print(f"Saved complete reference: {full_path} ({width}x{height})")


def scrape(context, paper_date, output_dir):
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

    previous_urls = None
    for number, index in page_indexes:
        print(f"Loading newspaper page {number:02d} of {len(page_indexes):02d} ...")
        try:
            if menu.evaluate("select => select.selectedIndex") != index:
                menu.select_option(index=index, timeout=15000)
            image, previous_urls = load_newspaper_image(page, context, previous_urls)
        except TimeoutError as exc:
            raise RuntimeError(f"Eenadu page {number} did not load. {exc}") from exc
        label = "initial" if number == 1 else f"num_{number:02d}"
        save_full_page_and_cutouts(image, output_dir, number, label)

    return len(page_indexes)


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
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=not args.headed)
            try:
                context = browser.new_context(viewport={"width": 1366, "height": 900})
                count = scrape(context, args.date, args.out)
            finally:
                browser.close()
    except Exception as exc:
        message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        if "Executable doesn't exist" in message:
            message = "Playwright Chromium is missing. Run python -m playwright install chromium."
        print(f"Eenadu scraper failed: {message}", file=sys.stderr)
        return 1

    print(f"Saved {count} confirmed newspaper page(s) in {args.out}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
