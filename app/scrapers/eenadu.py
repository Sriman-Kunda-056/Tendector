import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from PIL import Image

MANIFEST_URL = "https://epaper.eenadu.net/Home/GetAllpages"
IMAGE_HOST = "d66zsp32hue2v.cloudfront.net"
EDITION_ID = "2"  # Andhra Pradesh in the public Eenadu viewer
OUTPUT_DIR = Path("eenadu_ap_pages")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirect)


def transfer(url, output, description, limit):
    for attempt in range(1, 4):
        output.seek(0)
        output.truncate()
        written = 0
        deadline = time.monotonic() + 35
        try:
            with OPENER.open(url, timeout=12) as response:
                length = response.length
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("transfer exceeded 35 seconds")
                    chunk = response.read1(65536)
                    if not chunk:
                        if not written or (length is not None and written != length):
                            raise OSError("incomplete response")
                        return
                    written += len(chunk)
                    if written > limit:
                        raise ValueError("response exceeded the download size limit")
                    output.write(chunk)
        except HTTPError as exc:
            exc.close()
            reason = f"HTTP {exc.code}"
            if exc.code not in (408, 429) and not 500 <= exc.code <= 599:
                raise OSError(f"{description}: {reason}.") from exc
        except (OSError, HTTPException) as exc:
            reason = str(exc)
        if attempt < 3:
            print(f"{description}: {reason}. Retrying ({attempt + 1}/3).", flush=True)
            time.sleep(attempt)
    raise OSError(f"{description}: {reason} after 3 attempts.")


def get_pages(paper_date):
    edition_date = paper_date.strftime("%d/%m/%Y")
    query = urlencode({"editionid": EDITION_ID, "editiondate": edition_date, "IsMag": 0})
    with BytesIO() as buffer:
        transfer(f"{MANIFEST_URL}?{query}", buffer, "Eenadu page list", limit=2 * 1024 * 1024)
        buffer.seek(0)
        records = json.load(buffer)
    if not isinstance(records, list) or not records:
        raise ValueError(f"Eenadu returned no Andhra Pradesh pages for {paper_date}.")

    pages = {}
    expected_path = paper_date.strftime("/Eenadu/%Y/%m/%d/")
    for record in records:
        if (not isinstance(record, dict) or record.get("EditionDate") != edition_date
                or str(record.get("EditionID")) != EDITION_ID):
            raise ValueError(f"Eenadu returned a page outside the requested edition for {paper_date}.")
        number = int(record.get("PageNo") or 0)
        url = record.get("XHighResolution") or ""
        source = urlsplit(url)
        if (source.scheme != "https" or source.netloc != IMAGE_HOST
                or not source.path.startswith(expected_path) or not source.path.endswith("_hr.jpg")):
            raise ValueError(f"Eenadu page {number} has an unexpected image URL.")
        if number in pages:
            raise ValueError(f"Eenadu returned duplicate page {number}.")
        overlay = source._replace(path=source.path[:-4] + ".png").geturl()
        pages[number] = (url, overlay)
    if sorted(pages) != list(range(1, len(pages) + 1)):
        raise ValueError("Eenadu's page list is missing one or more page numbers.")
    return sorted(pages.items())


def save_page(base_path, overlay_path, output_dir, number):
    label = "initial" if number == 1 else f"num_{number:02d}"
    full_path = output_dir / f"page_{number:02d}_{label}_FULL.png"
    with Image.open(base_path) as base, Image.open(overlay_path) as overlay:
        if base.format != "JPEG" or overlay.format != "PNG" or base.size != overlay.size:
            raise ValueError("the JPG and PNG layers are invalid or have different dimensions")
        with base.convert("RGB") as image, overlay.convert("RGBA") as rgba:
            with rgba.getchannel("A") as alpha:
                image.paste(rgba, mask=alpha)
            pending = full_path.with_suffix(".tmp")
            try:
                image.save(pending, format="PNG")
                pending.replace(full_path)
            finally:
                pending.unlink(missing_ok=True)


def scrape(paper_date, output_dir):
    print(f"Fetching the Eenadu Andhra Pradesh page list for {paper_date}.", flush=True)
    pages = get_pages(paper_date)
    print(f"Eenadu lists {len(pages)} pages for {paper_date}.", flush=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="eenadu-") as layer_dir:
        base = Path(layer_dir) / "base.jpg"
        overlay = Path(layer_dir) / "overlay.png"
        for number, (jpg_url, png_url) in pages:
            print(f"Downloading page {number:02d} of {len(pages):02d}.", flush=True)
            for url, path in ((jpg_url, base), (png_url, overlay)):
                with path.open("w+b") as output:
                    transfer(url, output, f"Eenadu page {number} {path.suffix[1:].upper()} layer", limit=24 * 1024 * 1024)
            try:
                save_page(base, overlay, output_dir, number)
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                raise ValueError(f"Could not save Eenadu page {number}: {exc}") from exc
            print(f"Saved {number} of {len(pages)} pages.", flush=True)
    return len(pages)


def main():
    parser = argparse.ArgumentParser(description="Download the published Eenadu Andhra Pradesh edition.")
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    parser.add_argument("date", nargs="?", type=date.fromisoformat, default=today, help="edition date (YYYY-MM-DD)")
    parser.add_argument("out", nargs="?", type=Path, default=OUTPUT_DIR, help="output directory")
    args = parser.parse_args()
    try:
        scrape(args.date, args.out)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Eenadu scraper failed: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
