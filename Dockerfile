FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1
WORKDIR /srv/tendector

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libatomic1 libgl1 libglib2.0-0 tesseract-ocr tesseract-ocr-eng tesseract-ocr-tel \
    && rm -rf /var/lib/apt/lists/*

COPY app/requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

COPY app/app.py app/detect.py app/sources.json ./app/
COPY app/scrapers/ ./app/scrapers/
COPY app/static/ ./app/static/

CMD ["sh", "-c", "exec python -m uvicorn app:app --app-dir app --host 0.0.0.0 --port ${PORT:-10000} --workers 1"]
