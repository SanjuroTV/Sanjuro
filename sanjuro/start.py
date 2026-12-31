"""How this version is started: what the launcher (https://github.com/SanjuroTV/launcher) asks of it, as `python -m sanjuro.start <what>`.

- `prepare`: migrate the database. When it's from a version this one doesn't know, it changes nothing and exits with 3.
- `web`: the web server.
- `background`: background work, in a process of its own beside it, so it can't slow playback.
- `ready`: start nothing more that mustn't be cut off, as Sanjuro is about to be stopped for an update. Exits with 4 when something is
  running that mustn't be (`sanjuro/updating.py`).

The web server listens on port 8080, or on `SANJURO_LAUNCHER_PORT`, the launcher's own setting: its page is there while Sanjuro is away.

The launcher may be older than this version, so these keep their names and meaning; what they do can change.
"""

import os
import sys

ACCESS_LOG = '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" range="%({range}i)s" sent="%({content-range}o)s"'


def commands():
    """`{what: the arguments Python is run with}`."""
    flask = ["-m", "flask", "--app", "sanjuro"]
    port = os.environ.get("SANJURO_LAUNCHER_PORT") or "8080"
    return {
        "prepare": [*flask, "db", "upgrade"],
        # One worker: the rate limiter counts in memory, and restores run on a thread in it.
        # Threads serve concurrent requests and video streams.
        "web": [
            "-m", "gunicorn", "sanjuro:create_app()", "--bind", f"0.0.0.0:{port}", "--workers", "1", "--worker-class", "gthread",
            "--threads", os.environ.get("SANJURO_THREADS") or "8", "--timeout", "120",
            "--access-logfile", "-", "--access-logformat", ACCESS_LOG,
        ],
        "background": [*flask, "background", "run"],
        "ready": [*flask, "update", "ready"],
    }  # fmt: skip


def main(args):
    if len(args) != 1 or args[0] not in commands():
        print(f"usage: python -m sanjuro.start {'|'.join(commands())}", file=sys.stderr)
        return 2
    # In this one's place, so signals and the exit code are its own.
    os.execv(sys.executable, [sys.executable, *commands()[args[0]]])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
