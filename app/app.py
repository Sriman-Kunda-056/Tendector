"""Run: python app.py  ->  http://127.0.0.1:8000"""
import json, logging, os, re, shutil, subprocess, sys, threading, time, zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote
import uvicorn
from fastapi import FastAPI, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
BASE = Path(__file__).parent
RUNS = BASE / "data" / "runs"; SETTINGS = BASE / "data" / "settings.json"
RUNS.mkdir(parents=True, exist_ok=True)
lock = threading.Lock()  # one paper is read at a time
fetch_lock = threading.Lock()
active_fetches = {}
logger = logging.getLogger("uvicorn.error")
IST = timezone(timedelta(hours=5, minutes=30))
ACTIVE_STATUSES = {"waiting", "downloading", "reading"}


@asynccontextmanager
async def lifespan(app):
    for path in RUNS.glob("*/run.json"):
        info = read(path, {})
        if info.get("status") in ACTIVE_STATUSES:
            info.update(status="failed", pages=count_pages(path.parent),
                        error="The server stopped before this check finished. Start a new check to retry.")
            write(path, info)
            logger.warning("Marked interrupted check %s as failed", path.parent.name)
    if __name__ == "__main__":
        threading.Thread(target=scheduler, daemon=True).start()
    yield


app = FastAPI(lifespan=lifespan)
KEY = BASE / "groq_key.txt"
if KEY.exists():
    os.environ["GROQ_API_KEY"] = KEY.read_text(encoding="utf-8-sig").strip()
def read_missing():
    """Extract details for saved notices that have none, without repeating OCR."""
    with lock:
        from groq import Groq
        from detect import extract, store_prompt
        prompt = store_prompt(", ".join(settings()["items"]))
        with Groq() as client:
            for path in RUNS.glob("*/found/notices.json"):
                notices = read(path, [])
                for n in notices:
                    if not (n.get("fields") or {}).get("summary"):
                        n["fields"] = extract(client, path.parent / n["image"], prompt)
                        write(path, notices)

def read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        logger.warning("Ignoring unreadable JSON in %s", path)
        return default

def write(path, value):
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp_path = Path(file.name)
    try:
        with file:
            json.dump(value, file, ensure_ascii=False)
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)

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

def run_stage(command, timeout, **env):
    result = subprocess.run(
        command, cwd=BASE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", **env}, timeout=timeout,
    )
    if result.returncode:
        details = result.stderr.strip().splitlines()
        if details:
            logger.error("%s", result.stderr.strip())
        reason = details[-1] if details else f"Process exited with code {result.returncode}."
        raise RuntimeError(reason)


def count_pages(run):
    return sum(path.is_file() for path in (run / "pages").rglob("*FULL.png"))


def process(run, info, fetch_key):
    with lock:
        def save(**updates):
            info.update(updates)
            write(run / "run.json", info)

        try:
            logger.info("Check %s started for %s %s", run.name, info["source"], info["paper_date"])
            if (run / "upload.zip").exists():
                with zipfile.ZipFile(run / "upload.zip") as z:
                    z.extractall(run / "pages")
            else:
                save(status="downloading")
                cmd = [c.format(date=info["paper_date"], out=str(run / "pages")) for c in sources()[info["source"]]["command"]]
                if cmd[0] == "python":
                    cmd[0] = sys.executable
                run_stage(cmd, timeout=1800)
            save(status="reading", pages=count_pages(run))
            logger.info("Check %s started OCR for %s pages", run.name, info["pages"])
            run_stage(
                [sys.executable, "-u", "detect.py", str(run / "pages"), str(run / "found")],
                timeout=3600, TENDER_STORE_ITEMS=", ".join(settings()["items"]), OMP_THREAD_LIMIT="1",
            )
            save(status="done", found=len(read(run / "found" / "notices.json", [])))
            logger.info("Check %s finished with %s notices", run.name, info["found"])
        except subprocess.TimeoutExpired as exc:
            logger.warning("Check %s timed out while %s", run.name, info["status"])
            save(status="failed", pages=count_pages(run),
                 error=f"Check timed out while {info['status']} after {exc.timeout // 60} minutes.")
        except Exception as exc:
            logger.error("Check %s failed while %s: %s", run.name, info["status"], exc)
            save(status="failed", pages=count_pages(run), error=str(exc))
        finally:
            if fetch_key is not None:
                with fetch_lock:
                    del active_fetches[fetch_key]

def start(run, info, fetch_key=None):
    threading.Thread(target=process, args=(run, info, fetch_key), daemon=True).start()

def fetch(source, paper_date):
    key = (source, paper_date)
    with fetch_lock:
        if key not in active_fetches:
            run, info = new_run(source, paper_date)
            active_fetches[key] = run.name
            start(run, info, key)
        return active_fetches[key]

def scheduler():
    while True:
        now = datetime.now(IST)
        s = settings(); today = now.date().isoformat()
        if s["auto"] and s["last_auto"] != today and now.strftime("%H:%M") >= s["time"]:
            write(SETTINGS, {**s, "last_auto": today})
            for key in sources():
                fetch(key, today)
        time.sleep(30)

@app.get("/data")
def data(response: Response):
    response.headers["Cache-Control"] = "no-store"
    runs, notices, seen = [], [], set()
    words = settings()["items"]
    for path in sorted(RUNS.glob("*/run.json"), reverse=True):
        run, info = path.parent.name, read(path, {})
        if not info:
            continue
        if info.get("status") == "downloading":
            info["pages"] = count_pages(path.parent)
        runs.append({**info, "id": run})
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

@app.post("/fetch/{source}", status_code=202)
def fetch_now(source: str):
    if source not in sources():
        raise HTTPException(404, "Unknown newspaper")
    return {"id": fetch(source, datetime.now(IST).date().isoformat())}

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
    uvicorn.run(app, host="127.0.0.1", port=8000)
