#!/bin/sh
# Container entrypoint: secret key, media check, migrations, then the server and background work.
# Arguments, if any, run instead of the server: `docker compose run --rm sanjuro flask users reset-password NAME`
set -eu

data_dir=${SANJURO_DATA_DIR:-/data}

# The key comes from SANJURO_SECRET_KEY if set; otherwise it's kept in the data volume.
if [ -z "${SANJURO_SECRET_KEY:-}" ]; then
  key_file="$data_dir/secret_key"
  if [ ! -s "$key_file" ]; then
    (umask 077 && python -c 'import secrets; print(secrets.token_urlsafe(48))' > "$key_file")
    echo "Created a new secret key in $key_file." >&2
  fi
  SANJURO_SECRET_KEY=$(cat "$key_file")
  export SANJURO_SECRET_KEY
fi

media_dir=${SANJURO_MEDIA_DIR:-/app/media}
if [ ! -d "$media_dir" ]; then
  echo "$media_dir isn't a folder. Mount your videos there (see compose.yaml)." >&2
  exit 1
fi

flask db upgrade

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

# One worker: the rate limiter counts in memory, and restores run on a thread in it.
# Threads serve concurrent requests and video streams.
set -- gunicorn "sanjuro:create_app()" \
  --bind 0.0.0.0:8080 \
  --workers 1 \
  --worker-class gthread \
  --threads "${SANJURO_THREADS:-8}" \
  --timeout 120 \
  --access-logfile - \
  --access-logformat '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" range="%({range}i)s" sent="%({content-range}o)s"'

# Background work runs in a process of its own beside it, so it can't slow playback. SANJURO_BACKGROUND=web puts it
# back in the server's.
if [ "${SANJURO_BACKGROUND:-process}" = web ]; then
  exec "$@"
fi
export SANJURO_BACKGROUND=process
exec python /usr/local/lib/sanjuro-supervise.py "$@" -- flask background run
