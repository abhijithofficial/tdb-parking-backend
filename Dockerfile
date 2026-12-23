FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PARKING_DATABASE_PATH=/data/parking.db

WORKDIR /srv/parking

RUN groupadd --gid 10001 parking \
    && useradd --uid 10001 --gid parking --no-create-home --no-log-init parking \
    && install -d -o parking -g parking -m 0750 /data

# The service uses ZoneInfo for local parking times.
RUN if [ ! -f /usr/share/zoneinfo/Asia/Kolkata ]; then \
        apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends tzdata \
        && rm -rf /var/lib/apt/lists/*; \
    fi

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -c "from zoneinfo import ZoneInfo; ZoneInfo('Asia/Kolkata')"

COPY app/ ./app/
USER parking
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=4s --start-period=5s --retries=10 \
    CMD ["python", "-c", "import json; from urllib.request import urlopen; response = urlopen('http://127.0.0.1:8000/health', timeout=3); body = json.load(response); raise SystemExit(0 if response.status == 200 and body.get('status') == 'ok' else 1)"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
