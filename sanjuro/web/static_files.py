"""The core's static files (`sanjuro/static/`), kept by the browser until they change.

Each address `url_for('static', …)` makes has a hash of the file's contents (`?v=`). A file asked for by its current
hash may be kept for a year without asking again; a changed file has another address, so nobody is left with an old
one. Without a hash, or with one that isn't current (a page from before an update), the browser checks each time, as
Flask has it.

A file's hash is worked out once and again when its time or size changes, so an edit under `bin/dev` shows at once.
"""

import hashlib
from pathlib import Path

from flask import current_app, request

YEAR = 365 * 24 * 60 * 60
_hashes = {}  # path: ((mtime, size), hash)


def version(filename):
    """The hash of a static file's contents, or None when there's no such file."""
    return hash_of(Path(current_app.static_folder) / filename)


def hash_of(path):
    """The hash of a file's contents, or None when there's no such file."""
    try:
        stat = path.stat()
        seen = (stat.st_mtime_ns, stat.st_size)
        known = _hashes.get(path)
        if known is None or known[0] != seen:
            known = _hashes[path] = (seen, hashlib.sha256(path.read_bytes()).hexdigest()[:12])
    except (OSError, ValueError):
        return None
    return known[1]


def _add_version(endpoint, values):
    if endpoint == "static" and values.get("filename") and "v" not in values:
        found = version(values["filename"])
        if found is not None:
            values["v"] = found


def _keep(response):
    given = request.args.get("v") if request.endpoint == "static" else None
    # Served, so the name is one of ours: Flask has already refused any path that leaves the folder.
    if given and response.status_code in (200, 206, 304) and given == version(request.view_args["filename"]):
        keep(response)
    return response


def keep(response):
    """Let the browser keep it for a year without asking: its address changes when it does."""
    response.cache_control.no_cache = None
    response.cache_control.public = True
    response.cache_control.max_age = YEAR
    response.cache_control.immutable = True


def init_app(app):
    app.url_defaults(_add_version)
    app.after_request(_keep)
