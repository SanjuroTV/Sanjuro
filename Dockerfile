FROM python:3.12-slim

# ffmpeg also provides ffprobe, which scans need. tzdata, so TZ names a local time for the nightly work.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg tzdata \
    && rm -rf /var/lib/apt/lists/*

ARG UID=1000
ARG GID=1000
RUN groupadd --gid "$GID" sanjuro \
    && useradd --uid "$UID" --gid "$GID" --create-home --shell /usr/sbin/nologin sanjuro

WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml ./
RUN mkdir sanjuro && touch sanjuro/__init__.py \
    && pip install --no-cache-dir '.[server,captions]' \
    && pip uninstall -y sanjuro && rm -rf sanjuro build

# The version comes from pyproject.toml, copied above, and the About page shows the license.
COPY alembic.ini LICENSE ./
COPY migrations ./migrations
COPY sanjuro ./sanjuro
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/sanjuro-entrypoint
COPY docker/supervise.py /usr/local/lib/sanjuro-supervise.py

# The app scans /app/media (bind-mounted from the host) and writes only to /data.
# A fresh named volume copies /data's ownership from the image.
RUN mkdir -p /app/media /data && chown sanjuro:sanjuro /data

ENV FLASK_APP=sanjuro \
    SANJURO_DATA_DIR=/data \
    SANJURO_NIGHTLY=1 \
    SANJURO_BACKGROUND=process \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER sanjuro
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/login', timeout=4)"

ENTRYPOINT ["sanjuro-entrypoint"]
