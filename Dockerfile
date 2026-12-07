FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CLIPSAVE_SERVER_MODE=1 \
    CLIPSAVE_JOB_STORAGE_DIR=/var/lib/clipsave/jobs \
    CLIPSAVE_DOWNLOAD_DIR=/app/downloads

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && test -x /usr/bin/ffmpeg \
    && test -x /usr/bin/ffprobe

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml ./
COPY clipsave ./clipsave

RUN groupadd --gid 10001 clipsave \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin clipsave \
    && mkdir -p /var/lib/clipsave/jobs /app/downloads \
    && chown -R clipsave:clipsave /app /var/lib/clipsave

USER clipsave
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); opener.open('http://127.0.0.1:8000/api/health', timeout=3)"]

CMD ["python", "-m", "clipsave.api.server"]
