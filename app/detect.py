"""Find boxed tender notices in e-paper pages -> crops + notices.json
usage: python detect.py [PAGES_DIR] [OUT_DIR]
needs: pip install opencv-python pytesseract groq ; Tesseract with tel + eng
Set GROQ_API_KEY to also get structured fields; without it only crops are made.
"""
import os, sys, re, json, base64, shutil, time
from collections import Counter
from pathlib import Path

PAGES_DIR = r"D:\decaworks\eenadu_ap_pages"      # used when no arguments are given
OUT_DIR = r"D:\decaworks\phase2\found"
TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
MODEL = "qwen/qwen3.8-27b"

STRONG = re.compile(r"apeprocurement|DIPR|expression of interest|\bEOI\b|ప్రొక్యూర|టెండర|టెండరు|కొటేష|tender|quotation|e-?auction", re.I)
DROP = re.compile(r"స్వాధీన|SARFAESI|possession notice|బైబ్యాక్|buyback", re.I)  # bank notices, share buybacks

PROMPT = """Read this newspaper notice (often Telugu) and return only JSON, values in English, null if not printed. Never guess numbers or dates.
Keys: type (tender/eoi/quotation/not_a_notice), summary (max 25 words), department, office_address, reference_no,
notice_date, start_date, last_date, opening_date (dates YYYY-MM-DD), value_inr (number, total printed estimate),
emd_inr, fee_inr, location, works (list of objects: number, description, location, value_inr; one per work listed),
eligibility, how_to_apply, portal, contact,
likely_materials (list, your inference of supplies the work needs),
store_fit (high/medium/low: could a shop selling the store items below supply this work's contractor?),
store_fit_reason (one sentence)."""

def store_prompt(items):
    return PROMPT + "\nStore items: " + items if items else PROMPT


def extract(client, path, prompt=PROMPT):
    data = base64.b64encode(path.read_bytes()).decode()
    for attempt in range(4):
        try:
            r = client.chat.completions.create(
                model=MODEL, temperature=0, max_completion_tokens=4096,
                response_format={"type": "json_object"},
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}]}])
            return json.loads(r.choices[0].message.content)
        except Exception as e:  # rate limit, network, bad JSON
            error = str(e)
            time.sleep(10 * (attempt + 1))
    return {"error": error}

def boxes(gray):
    """Bordered rectangles: keep only long horizontal/vertical rules, then take contours."""
    import cv2

    ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    h = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (120, 1)))
    v = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60)))
    cv2.bitwise_or(h, v, dst=ink)
    del h, v
    cv2.dilate(ink, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), dst=ink)
    cs = cv2.findContours(ink, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]
    H, W = gray.shape
    found = []
    for x, y, w, ht in sorted((cv2.boundingRect(c) for c in cs), key=lambda r: r[2] * r[3]):
        if w < 250 or ht < 100 or w * ht > 0.3 * W * H:
            continue
        # skip near-duplicates (inner/outer edge of one border)
        if any(abs(x-a) < 15 and abs(y-b) < 15 and abs(w-c) < 30 and abs(ht-d) < 30 for a, b, c, d in found):
            continue
        found.append((x, y, w, ht))
    return found

def main(src, out):
    import cv2
    import pytesseract

    if not shutil.which("tesseract") and os.path.exists(TESSERACT):
        pytesseract.pytesseract.tesseract_cmd = TESSERACT
    cv2.setNumThreads(1)
    src = Path(src)
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    pages = sorted(src.rglob("*FULL.png"))
    if not pages:
        sys.exit(f"No *FULL.png pages found in {src}")
    client = None
    if os.getenv("GROQ_API_KEY"):
        from groq import Groq
        client = Groq()
    results = []
    prompt = store_prompt(os.getenv("TENDER_STORE_ITEMS"))
    page_name_counts = Counter(page.name for page in pages)
    for page in pages:
        page_path = page.relative_to(src)
        crop_dir = out / page_path.parent if page_name_counts[page.name] > 1 else out
        img = cv2.imread(str(page))
        if img is None:
            raise ValueError(f"Unable to read newspaper page {page_path}.")
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        kept = []
        for x, y, w, h in boxes(gray):  # smallest first
            # a bigger box around an already kept notice is a container, not a notice
            if any(x <= a and y <= b and x+w >= a+c and y+h >= b+d for a, b, c, d in kept):
                continue
            big = cv2.resize(gray[y:y+h, x:x+w], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            text = pytesseract.image_to_string(big, lang="tel+eng", config="--psm 3")
            del big
            if not STRONG.search(text) or DROP.search(text):
                continue
            kept.append((x, y, w, h))
            name = f"{page.stem}_{x}_{y}.png"
            crop = crop_dir / name
            crop_dir.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(crop), cv2.resize(img[y:y+h, x:x+w], None, fx=3, fy=3, interpolation=cv2.INTER_LANCZOS4))
            fields = extract(client, crop, prompt) if client else None
            if fields and fields.get("type") == "not_a_notice":
                crop.unlink()
                continue
            results.append({"page": page.name, "page_path": page_path.as_posix(),
                            "bbox": [x, y, w, h], "image": crop.relative_to(out).as_posix(),
                            "fields": fields, "ocr_text": text})
        print(page.name, len(kept), flush=True)
        del img, gray
    pending = out / "notices.json.tmp"
    pending.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(out / "notices.json")

if __name__ == "__main__":
    args = sys.argv[1:]
    main(args[0] if args else PAGES_DIR, args[1] if len(args) > 1 else OUT_DIR)
