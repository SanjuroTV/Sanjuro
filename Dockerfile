# A build of one's own, from this checkout: the published image (https://github.com/SanjuroTV/launcher), which has Python, FFmpeg and the
# launcher, with Sanjuro's code and packages added. The launcher always runs the code in /app when there is some.
FROM ghcr.io/sanjurotv/sanjuro:1

USER root
# For files that only another user may read: `--build-arg UID=…`. A new data volume copies /data's ownership from the image.
ARG UID=1000
ARG GID=1000
RUN if [ "$UID:$GID" != 1000:1000 ]; then \
        groupmod --non-unique --gid "$GID" sanjuro && usermod --non-unique --uid "$UID" sanjuro && chown sanjuro:sanjuro /data; \
    fi

# Dependencies first, so code changes don't reinstall them.
# Exact versions with their hashes (`bin/dev lock`), and ready-made only: nothing is compiled here.
# The image's `flask` goes through the launcher, so commands run as Sanjuro does. pip would put the package's in its place.
COPY requirements.txt ./
RUN cp -p /usr/local/bin/flask /tmp/flask \
    && pip install --no-cache-dir --only-binary :all: --require-hashes -r requirements.txt \
    && mv /tmp/flask /usr/local/bin/flask

# The version and what About lists come from pyproject.toml, and About shows the license.
COPY pyproject.toml alembic.ini LICENSE ./
COPY migrations ./migrations
COPY sanjuro ./sanjuro

USER sanjuro
