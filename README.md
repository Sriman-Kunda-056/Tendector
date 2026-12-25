# Tendector

Tendector scans the Andhra Pradesh edition of the Eenadu e-paper for tender notices. You can fetch the current edition or upload a ZIP containing `*FULL.png` page images. The app uses Tesseract OCR to identify candidate notices and can use Groq to extract structured details.

## Run locally

Install Python, Tesseract OCR, and the Tesseract language data for English (`eng`) and Telugu (`tel`). Run `tesseract --list-langs` to confirm both languages are installed. From the repository root, inside your Python virtual environment, run:

```sh
python -m pip install -r app/requirements.txt
python -m playwright install chromium
python app/app.py
```

Open [Tender Desk](http://127.0.0.1:8000). Use `.env.example` as a reference for the optional `GROQ_API_KEY` setting. Set it in your shell before launching the app, or in your hosting dashboard. The app can still detect notices using OCR without a Groq key.

## Scraper output

The scraper combines the JPG base and transparent PNG overlay into one full-resolution `*FULL.png` per newspaper page. The OCR pipeline reads those pages and saves crops of detected notices. Open a notice and select **View full newspaper page** to check the crop against its source. Use **Zoom in** to read the page at its original resolution. The web app stores the original pages, notice crops, and run metadata under `app/data/runs/`.

To run the scraper separately, supply the currently published edition date and a destination directory:

```sh
python app/scrapers/eenadu.py YYYY-MM-DD ./eenadu_ap_pages
```

## Hosting

For a first deployment, use one paid Render Docker web service with a persistent disk. The app serves the UI and API together and needs Chromium, Tesseract with `eng` and `tel`, and a writable directory for run history. Install these dependencies in the image. Configure the server to bind to `0.0.0.0` on Render's `PORT`, and mount the disk at the container's absolute `app/data` path. Keep one app process while the scheduler and job state are managed in that process. Put the dashboard behind access control before making it public. [Render web services](https://render.com/docs/web-services), [persistent disks](https://render.com/docs/disks).

If you want Vercel for the UI, deploy the static frontend there and keep the API and scraping jobs on Render. The frontend currently uses same-origin API and file URLs, so configure a proxy or update those URLs with matching access controls. For a separate worker, move jobs to a durable queue, metadata to Postgres, and images to object storage. Vercel Blob can store images in that design. [Vercel Functions limits](https://vercel.com/docs/functions/limitations), [Vercel Blob](https://vercel.com/docs/vercel-blob/usage-and-pricing).
