import os
import secrets
from pathlib import Path

SECRET_KEY_FILE = "secret_key"
# The published list of plugins (`plugin_host.directory`).
PLUGIN_DIRECTORY = "https://sanjurotv.github.io/plugin-directory/v1/index.json"
# The folder the library scans (or what it links to), unless `SANJURO_MEDIA_DIR` names another: `media` beside the code.
MEDIA_DIR = Path(__file__).resolve().parent.parent / "media"


def _flag(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def database_url(data_dir):
    return f"sqlite:///{Path(data_dir) / 'sanjuro.db'}"


def slow_storage():
    """`SANJURO_SLOW_STORAGE`: the data is on storage that takes long to save, such as a memory card. Off unless it's asked for."""
    return _flag("SANJURO_SLOW_STORAGE", False)


def media_dir():
    """The folder with the videos, as an absolute path. A link stays one: it's followed each time it's used
    (`library.scanning.content_root`), so it can come to point elsewhere while the server is up."""
    return Path(os.environ.get("SANJURO_MEDIA_DIR") or MEDIA_DIR).absolute()


def from_env():
    data_dir = Path(os.environ.get("SANJURO_DATA_DIR", "data")).resolve()
    secure = _flag("SANJURO_COOKIE_SECURE", False)
    return {
        "SECRET_KEY": os.environ.get("SANJURO_SECRET_KEY"),
        "DEV": _flag("SANJURO_DEV", False),
        # Background work on a schedule (the nightly featured picks): on in the container, off under bin/dev.
        "NIGHTLY": _flag("SANJURO_NIGHTLY", False),
        # Whether the services run in a process of their own (`flask background run`), as in the container, where
        # `SANJURO_BACKGROUND=web` puts them back in the web server's. Elsewhere there's only the one process.
        "BACKGROUND_APART": os.environ.get("SANJURO_BACKGROUND", "web").strip().lower() == "process",
        "DATA_DIR": data_dir,
        # Folders with a plugin each (its checkout), for working on it; before any installed one of the same name.
        "PLUGIN_PATH": [p for p in os.environ.get("SANJURO_PLUGIN_PATH", "").split(os.pathsep) if p],
        # Where the list of plugins that can be installed is read from.
        "PLUGIN_DIRECTORY": os.environ.get("SANJURO_PLUGIN_DIRECTORY") or PLUGIN_DIRECTORY,
        "CONTENT_DIR": media_dir(),
        # The socket of the program that mounts drives, on servers that have one (`helper`).
        "HELPER": os.environ.get("SANJURO_HELPER") or None,
        "SESSION_IDLE_DAYS": int(os.environ.get("SANJURO_SESSION_IDLE_DAYS", "30")),
        # How many reverse proxies sit in front of the app; their X-Forwarded-* headers are trusted.
        "PROXY_COUNT": int(os.environ.get("SANJURO_PROXY_COUNT", "0")),
        # Flask's signed-cookie session only carries flash messages and the CSRF token.
        "SESSION_COOKIE_NAME": "sanjuro_state",
        "AUTH_COOKIE_NAME": "sanjuro_session",
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": secure,
        "WTF_CSRF_TIME_LIMIT": None,
        "RATELIMIT_STORAGE_URI": "memory://",
        "RATELIMIT_HEADERS_ENABLED": True,
    }


def resolve_secret_key(config):
    """Return the secret key from config, or, for local dev runs only, from a file.

    In dev mode a missing file is created with a random key, readable only by
    the current user. Outside dev mode the key must come from the environment.
    """
    if config.get("SECRET_KEY"):
        return config["SECRET_KEY"]
    if not config.get("DEV"):
        raise RuntimeError(
            "Set SANJURO_SECRET_KEY to a long random string before starting Sanjuro. "
            "For local runs, use bin/dev, which keeps a key in the data folder."
        )

    path = Path(config["DATA_DIR"]) / SECRET_KEY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        key = path.read_text().strip()
        if not key:
            raise RuntimeError(f"{path} is empty; delete it to generate a new key.") from None
        return key
    key = secrets.token_urlsafe(48)
    with os.fdopen(fd, "w") as file:
        file.write(key + "\n")
    return key
