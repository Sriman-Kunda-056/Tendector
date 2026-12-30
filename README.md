# Tendector — Newspaper Tender Desk

Tendector scans the Andhra Pradesh edition of the Eenadu e-paper for tender notices. Fetch today's paper or upload a ZIP of page images, then search and shortlist notices and review each crop alongside its original newspaper page.

![Sources](https://img.shields.io/badge/newspaper_sources-1-2563eb)
![OCR languages](https://img.shields.io/badge/OCR_languages-2-7c3aed)
![Downloads](https://img.shields.io/badge/downloads-direct_HTTP-0ea5e9)
![Extraction](https://img.shields.io/badge/Groq_extraction-optional-2ea44f)

[Open the live Tendector app](https://tendector-app.vercel.app/)

## Evidence at a glance

| Capability | Current implementation |
| --- | --- |
| Newspaper input | Eenadu Andhra Pradesh fetch or ZIP upload containing `*FULL.png` pages |
| Downloads | Reads Eenadu's public page list and saves each full-resolution page as soon as its two image layers arrive. |
| OCR | Tesseract with Telugu and English. OpenCV locates candidate notice boxes. |
| Structured details | Optional Groq extraction for dates, estimates, eligibility and work descriptions |
| Verification | View the notice crop and switch to its full-resolution newspaper page |
| Checks | Track downloads, saved page counts, OCR status and failures |

## Preview

### Notices

Search and filter notices, then open a result to inspect the crop or view the original page.

![Tendector Notices with the newspaper crop and source-page controls](docs/screenshots/notices.png)

### Checks

Review the page and notice counts for recent checks and see which stage each check reached.

![Tendector Checks showing page counts, notice counts and run status](docs/screenshots/checks.png)

### Mobile

<img src="docs/screenshots/mobile.png" alt="Tendector Notices on a phone viewport" width="350">

## How it works

1. **Fetch or upload.** The fetch endpoint queues the current edition using India Standard Time. ZIP uploads can supply pages for a selected date.
2. **Download and save each page.** The scraper reads Eenadu's public page list, streams the original JPG and PNG layers to disk, and combines one pair at a time into full-resolution `*FULL.png` files. Temporary network failures are retried per request, and Checks shows the running saved-page count.
3. **Find notices.** OpenCV locates boxed regions and Tesseract reads Telugu and English text. With `GROQ_API_KEY` configured, Groq can extract structured details from the resulting crops.
4. **Review results.** Search by text, filter against your store's item list, and shortlist notices in your browser. The API stores original pages, crops and run metadata under `app/data/runs/`.

## Architecture

The Vercel deployment serves the static Tender Desk interface. Its same-origin rewrites forward API and file requests to the FastAPI service on Render. Render downloads the pages over HTTP and runs Tesseract inside the Docker container. The FastAPI app also serves the UI when you run it locally.

## Quick start

Install Python and Tesseract OCR. Make sure `tesseract --list-langs` includes both `eng` and `tel`. From the repository root, with your Python virtual environment activated:

```sh
python -m pip install -r app/requirements.txt
python app/app.py
```

Open [Tender Desk on localhost](http://127.0.0.1:8000). See [`.env.example`](.env.example) for the optional `GROQ_API_KEY`. Set it in your shell before starting the app, or in the Render dashboard. OCR and notice cropping also work without the key.

To run the scraper on its own, replace `YYYY-MM-DD` with the publication date currently offered by Eenadu:

```sh
python app/scrapers/eenadu.py YYYY-MM-DD ./eenadu_ap_pages
```

## Hosting

- **Vercel** serves `app/static` and forwards API and file routes using [`vercel.json`](vercel.json).
- **Render** builds the [Dockerfile](Dockerfile), starts one Uvicorn worker and listens on Render's `PORT`.
- **Storage** is local to the Render container. On the free tier, a restart or spin-down can erase saved pages, notices and check history. For persistence on Render, attach a persistent disk at `/srv/tendector/app/data` on a supported plan. [Render free-tier limits](https://render.com/docs/free) · [Render persistent disks](https://render.com/docs/disks)
