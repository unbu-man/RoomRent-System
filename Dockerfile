FROM python:3.12-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ROOMRENT_DB=/var/lib/roomrent/roomrent.sqlite3 \
    ROOMRENT_CHROMIUM=/usr/bin/chromium

RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        chromium fonts-khmeros fonts-noto-core libgl1 libglib2.0-0t64 tesseract-ocr tesseract-ocr-eng tesseract-ocr-khm tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home roomrent \
    && install -m 0700 -o roomrent -g roomrent -d /var/lib/roomrent

WORKDIR /app
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --timeout 60 --retries 6 -r requirements.txt
COPY roomrent ./roomrent

USER roomrent
EXPOSE 8000
CMD ["sh", "-c", "exec python -m uvicorn roomrent.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
