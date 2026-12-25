"""Run: python app.py  ->  http://127.0.0.1:8000"""
import json, os, re, shutil, subprocess, sys, threading, time, zipfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote
import uvicorn
from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import detect

BASE = Path(__file__).parent
RUNS = BASE / "data" / "runs"; SETTINGS = BASE / "data" / "settings.json"
RUNS.mkdir(parents=True, exist_ok=True)
lock = threading.Lock()  # one paper is read at a time
app = FastAPI()
KEY = BASE / "groq_key.txt"
if KEY.exists():
    os.environ["GROQ_API_KEY"] = KEY.read_text(encoding="utf-8-sig").strip()
PROMPT = detect.PROMPT

def use_store_items():
    detect.PROMPT = PROMPT + "\nStore items: " + ", ".join(settings()["items"])

def read_missing():
    """Extract details for saved notices that have none, without repeating OCR."""
    from groq import Groq
    with lock:
        use_store_items()
        client = Groq()
        for path in RUNS.glob("*/found/notices.json"):
            notices = read(path, [])
            for n in notices:
                if not (n.get("fields") or {}).get("summary"):
                    n["fields"] = detect.extract(client, path.parent / n["image"])
                    write(path, notices)

def read(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

def sources():
    return read(BASE / "sources.json", {})

def settings():
    return {"auto": False, "time": "07:00", "last_auto": "",
            "items": ["bearing", "belt", "pipe", "valve", "motor", "pump", "పైపు", "మోటార్", "పంపు"],
            **read(SETTINGS, {})}

def new_run(source, paper_date):
    run = RUNS / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    (run / "pages").mkdir(parents=True)
    info = {"source": source, "paper": sources()[source]["name"], "paper_date": paper_date,
            "acquired": datetime.now().isoformat(timespec="minutes"),
            "status": "waiting", "pages": 0, "found": 0, "error": ""}
    write(run / "run.json", info)
    return run, info

def process(run, info):
    with lock:
        try:
            def save(**kw):
                info.update(kw); write(run / "run.json", info)
            if (run / "upload.zip").exists():
                with zipfile.ZipFile(run / "upload.zip") as z:
                    z.extractall(run / "pages")
            else:
                save(status="downloading")
                cmd = [c.format(date=info["paper_date"], out=str(run / "pages")) for c in sources()[info["source"]]["command"]]
                if cmd[0] == "python":
                    cmd[0] = sys.executable
                r = subprocess.run(
                    cmd, cwd=BASE, capture_output=True, encoding="utf-8", errors="replace",
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=1800,
                )
                if r.returncode:
                    details = (r.stderr.strip() or r.stdout.strip()).splitlines()
                    raise RuntimeError(details[-1] if details else "Scraper failed")
            save(status="reading", pages=len(list((run / "pages").rglob("*FULL.png"))))
            use_store_items()
            detect.main(run / "pages", run / "found")
            save(status="done", found=len(read(run / "found" / "notices.json", [])))
        except BaseException as e:  # detect.main uses sys.exit
            save(status="failed", error=str(e))

def start(run, info):
    threading.Thread(target=process, args=(run, info), daemon=True).start()

def fetch(source, paper_date):
    start(*new_run(source, paper_date))

def scheduler():
    while True:
        s = settings(); today = date.today().isoformat()
        if s["auto"] and s["last_auto"] != today and datetime.now().strftime("%H:%M") >= s["time"]:
            write(SETTINGS, {**s, "last_auto": today})
            for key in sources():
                fetch(key, today)
        time.sleep(30)

@app.get("/data")
def data():
    runs, notices, seen = [], [], set()
    words = settings()["items"]
    for path in sorted(RUNS.glob("*/run.json"), reverse=True):
        run, info = path.parent.name, read(path, {})
        runs.append(info)
        saved_notices = read(path.parent / "found" / "notices.json", [])
        if not saved_notices:
            continue
        pages_dir = path.parent / "pages"
        page_paths = set()
        legacy_pages = {}
        for page_file in pages_dir.rglob("*FULL.png"):
            if not page_file.is_file():
                continue
            relative_path = page_file.relative_to(pages_dir).as_posix()
            page_paths.add(relative_path)
            # Older notices only stored the basename. Use it when the match is unique.
            legacy_pages[page_file.name] = None if page_file.name in legacy_pages else relative_path
        for n in saved_notices:
            key = re.sub(r"\W+", "", n["ocr_text"]).lower()
            if key in seen:
                continue
            seen.add(key)
            f = n.get("fields") or {}
            text = f"{f.get('work_description') or ''} {n['ocr_text']}".lower()
            m = re.search(r"page_(\d+)", n["page"])
            page_path = n.get("page_path") or legacy_pages.get(n["page"])
            notices.append({**info, "page": int(m[1]) if m else None, "fields": f, "text": text,
                            "image": f"/files/{run}/found/{quote(n['image'])}",
                            "page_image": f"/files/{run}/pages/{quote(page_path)}" if page_path in page_paths else None,
                            "matched": [w for w in words if w.lower() in text]})
    return {"runs": runs, "notices": notices, "sources": sources(), "settings": settings(), "has_key": bool(os.getenv("GROQ_API_KEY"))}

@app.post("/upload")
def upload(file: UploadFile, source: str = Form(...), paper_date: date = Form(...)):
    if source not in sources() or not file.filename.lower().endswith(".zip"):
        raise HTTPException(400, "Choose a newspaper and a .zip file")
    run, info = new_run(source, paper_date.isoformat())
    with open(run / "upload.zip", "wb") as f:
        shutil.copyfileobj(file.file, f)
    start(run, info)

@app.post("/fetch/{source}")
def fetch_now(source: str):
    if source not in sources():
        raise HTTPException(404, "Unknown newspaper")
    fetch(source, date.today().isoformat())

@app.post("/extract")
def extract_missing():
    if not os.getenv("GROQ_API_KEY"):
        raise HTTPException(400, "Put your Groq key in groq_key.txt next to app.py, then restart")
    threading.Thread(target=read_missing, daemon=True).start()

@app.put("/settings")
def put_settings(new: dict):
    write(SETTINGS, {**settings(), **{k: new[k] for k in ("auto", "time", "items") if k in new}})

@app.get("/")
def home():
    return FileResponse(BASE / "static" / "index.html")

app.mount("/files", StaticFiles(directory=RUNS), name="files")

if __name__ == "__main__":
    threading.Thread(target=scheduler, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8000)
