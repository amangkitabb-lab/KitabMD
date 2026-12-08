FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=10000 \
    REQUIRE_AUTH=1

# These system packages are required for Arabic OCR.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-ara gosu \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY converter.py main.py jobs.py turbo.py local_folder.py /app/
COPY docker-entrypoint.sh /app/docker-entrypoint.sh
COPY static /app/static

RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app && chmod +x /app/docker-entrypoint.sh
EXPOSE 10000

ENTRYPOINT ["/app/docker-entrypoint.sh"]
