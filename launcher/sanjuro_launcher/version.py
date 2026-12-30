"""A version of Sanjuro: the folders with its code and its packages, and how it's asked to do things.

What a version has to answer is `python -m sanjuro.start <what>`, in the folder with its code, which is on
`PYTHONPATH` too (Python and gunicorn look in the folder they're started in first):

- `prepare`: make the data folder's database fit this version. An exit code other than 0 means it can't run here, and
  OTHER_DATA that the database is from a version this one doesn't know.
- `web`: be the web server, until stopped.
- `background`: be background work, until stopped.

How it does that is its own business, so a release can change it without a new launcher.
"""

import json
import os
import secrets
import sys
from pathlib import Path

PYTHON_HERE = f"{sys.version_info.major}.{sys.version_info.minor}"
OTHER_DATA = 3


def say(text):
    print(f"launcher: {text}", file=sys.stderr, flush=True)


class Version:
    def __init__(self, code, packages=None):
        """`packages` is the folder with its Python packages; None when they're installed where Python looks anyway (the image's)."""
        self.code, self.packages = Path(code), packages and Path(packages)

    def whole(self):
        return self.packages is None or self.packages.is_dir()

    def pythons(self):
        """The Python versions an installed one runs on, from the release.json it came with."""
        return json.loads((self.code.parent / "release.json").read_text())["python"]

    def command(self, what):
        return [sys.executable, "-m", "sanjuro.start", what]

    def environment(self):
        """What its processes get, and `flask` commands too: this one's environment, its code, and the secret key."""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, filter(None, [self.code, self.packages])))}
        env["SANJURO_SECRET_KEY"] = os.environ.get("SANJURO_SECRET_KEY") or secret_key(data_folder())
        return env


def data_folder():
    return Path(os.environ.get("SANJURO_DATA_DIR") or "/data")


def secret_key(data):
    """The key kept in the data folder, made the first time. Written whole under another name and then linked into place, so two
    that start at once end up with the same one, and none is ever read half-written."""
    path = data / "secret_key"
    try:
        if key := path.read_text().strip():
            return key
        path.unlink()  # empty, from a disk that was full
    except FileNotFoundError:
        pass
    made = data / f"secret_key.{os.getpid()}"
    made.unlink(missing_ok=True)
    with os.fdopen(os.open(made, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(secrets.token_urlsafe(48) + "\n")
        file.flush()
        os.fsync(file.fileno())
    try:
        os.link(made, path)
        say(f"created a new secret key in {path}")
    except FileExistsError:
        pass
    finally:
        made.unlink()
    return path.read_text().strip()
