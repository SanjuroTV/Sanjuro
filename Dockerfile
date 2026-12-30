FROM python:3.13-slim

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
# Exact versions with their hashes (`bin/dev lock`), and ready-made only: nothing is compiled here.
COPY requirements.txt ./
RUN pip install --no-cache-dir --only-binary :all: --require-hashes -r requirements.txt

# The version and what About lists come from pyproject.toml, and About shows the license.
COPY pyproject.toml alembic.ini LICENSE ./
COPY migrations ./migrations
COPY sanjuro ./sanjuro
# The launcher starts it all. Its `flask` takes the place of the package's, so commands run as Sanjuro does.
COPY launcher/sanjuro_launcher /usr/local/lib/sanjuro-launcher
COPY --chmod=755 launcher/flask /usr/local/bin/flask

# The app scans SANJURO_MEDIA_DIR (/app/media, bind-mounted from the host) and writes only to /data.
# A fresh named volume copies /data's ownership from the image.
RUN mkdir -p /app/media /data && chown sanjuro:sanjuro /data

ENV FLASK_APP=sanjuro \
    SANJURO_DATA_DIR=/data \
    SANJURO_MEDIA_DIR=/app/media \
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

ENTRYPOINT ["python", "-I", "/usr/local/lib/sanjuro-launcher"]
