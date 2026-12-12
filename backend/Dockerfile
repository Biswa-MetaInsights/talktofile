FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as non-root.
RUN mkdir -p /app/var && useradd -m -u 10001 appuser && chown -R appuser /app
USER appuser

EXPOSE 9099

# IMPORTANT: exactly ONE worker. Sessions, FAISS indexes and guest accounts live
# in process memory, so multiple workers would not share state. Scale vertically.
#
# --proxy-headers / --forwarded-allow-ips: the backend only ever sits behind
# Caddy (compose `expose`s 9099 to the internal network, never publishes it), and
# Caddy overwrites X-Forwarded-For with the real visitor IP. Trusting it makes
# request.client.host the visitor rather than Caddy's container IP — without it
# every rate limit and per-network daily cap would be one bucket shared by ALL
# users. Never publish port 9099 directly while this is set.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "9099", "--workers", "1", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
