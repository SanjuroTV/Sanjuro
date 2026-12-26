"""The plugin directory: the published list of plugins and their newest versions, and this server's copy of it
(docs/plans/2026-12-25-16-17-53-external-plugins.md).

The list is one file, built and published by the `plugin-directory` repository. The server keeps it as it came, in
`DATA_DIR/plugin-directory/index.json`, with `asked.json` beside it: when it was asked for and how that went. Pages and
commands read the copy, held in memory, so they never wait and work without internet. Asking (`refresh`) is one
request, answered without the file when nothing changed, and says nothing about this server.

The server asks by itself once a day while a plugin that didn't come with Sanjuro is installed (`SERVICE`), unless that's
turned off (`set_automatic`).
"""

import json
import operator
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit

from flask import current_app

from .. import background, outside
from ..db import get_db, write_transaction
from ..models import utcnow
from ..settings import get_setting, set_setting
from . import packages, registry, state
from .manifest import api_of

FORMAT = 1
MAX_BYTES = 5 * 1024 * 1024
TIMEOUT_S = 15
# How old the copy may get before the server asks again, and how long it waits after an answer it couldn't use.
MAX_AGE = timedelta(days=1)
RETRY = timedelta(hours=1)
# The setting that lets the server ask by itself: on until an admin turns it off.
AUTOMATIC = "plugin_directory_automatic"
# Whose plugins are Sanjuro's own.
PUBLISHER = "SanjuroTV"
RANGE = re.compile(r"(<=|>=|<|>|)(\d{1,9}(?:\.\d{1,9}){0,2})")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
SHA256 = re.compile(r"[0-9a-f]{64}")


class Unreadable(Exception):
    """Why a list can't be used, as a sentence."""


@dataclass(frozen=True)
class Release:
    """A version that can be downloaded: the newest for its plugin API's major version."""

    url: str
    sha256: str
    size: int
    released: datetime  # naive UTC
    notes: str  # plain text, by the author
    # Its plugin.json. Checked in full (`packages.check_description`) only when this server can use it.
    said: dict
    # Why this server can't use it, or "".
    why: str

    @property
    def version(self):
        return self.said["version"]


@dataclass(frozen=True)
class Listed:
    name: str
    label: str
    description: str
    license: str
    homepage: str
    repo: str
    # Newest first, none of them blocked.
    releases: tuple
    # ((versions, why or text), …): the versions no server may run, and what's said beside others (`covers`).
    blocked: tuple = ()
    notices: tuple = ()

    @property
    def publisher(self):
        return self.repo.partition("/")[0]

    @property
    def ours(self):
        return self.publisher.lower() == PUBLISHER.lower()

    @property
    def why(self):
        """Why this server can't use any of its versions, in a few words."""
        from ..plugin_api import API_VERSION

        needs = max((api_of(r.said["api"]) or (0, 0) for r in self.releases), default=(0, 0))
        return "Needs a newer Sanjuro" if needs > api_of(API_VERSION) else "Made for an older Sanjuro"

    def blocked_why(self, version):
        """Why this version may not be run, as a sentence, or ""."""
        return next((why for versions, why in self.blocked if covers(versions, version)), "")

    def notices_of(self, version):
        """What's said of this version."""
        return [text for versions, text in self.notices if covers(versions, version)]

    @property
    def usable(self):
        """The newest version this server can use, or None."""
        return next((r for r in self.releases if not r.why), None)


@dataclass(frozen=True)
class Directory:
    plugins: dict  # {name: Listed}, by label
    suggested: tuple  # ((name, ticked to begin with), …) for a new server, in order
    left_out: tuple  # what couldn't be read of it, for its log


@dataclass(frozen=True)
class Copy:
    directory: Directory
    # When it was last known to be the newest (naive UTC).
    checked: datetime


# --- Reading one ------------------------------------------------------------------------------------------------


def read(body):
    """The list in a file's bytes. An entry that can't be read is left out, not the whole list. Raises `Unreadable`."""
    if len(body) > MAX_BYTES:
        raise Unreadable("The list of plugins is too large.")
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        raise Unreadable("The list of plugins can’t be read.") from None
    if not isinstance(found, dict) or not isinstance(found.get("plugins"), list):
        raise Unreadable("The list of plugins can’t be read.")
    if found.get("format") != FORMAT:
        raise Unreadable("The list of plugins is for another version of Sanjuro.")
    plugins, left_out = {}, []
    for number, entry in enumerate(found["plugins"], 1):
        try:
            listed = _listed(entry, left_out)
            if listed.name in plugins:
                raise ValueError("listed twice")
            plugins[listed.name] = listed
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            left_out.append(f"plugin {number}: {type(error).__name__}: {error}")
    suggested = found.get("suggested", [])
    chosen = {
        s["name"]: s.get("ticked") is True
        for s in (suggested if isinstance(suggested, list) else [])
        if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"] in plugins
    }
    by_label = sorted(plugins.values(), key=lambda p: (p.label.casefold(), p.name))
    return Directory({p.name: p for p in by_label}, tuple(chosen.items()), tuple(left_out))


def _text(value, limit, lines=False):
    printable = value.replace("\n", "").replace("\t", "") if lines else value
    if len(value) > limit or not printable.isprintable():
        raise ValueError(f"not a text it can have: {value[:40]!r}")
    return value


def _https(url):
    parts = urlsplit(_text(url, 1000))
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(f"not an https address: {url[:80]!r}")
    return url


def _listed(entry, left_out):
    name, repo = entry["name"], entry["source"]["repo"]
    if packages.NAME.fullmatch(name) is None or entry["source"]["type"] != "github" or REPO.fullmatch(repo) is None:
        raise ValueError("its name or source can't be used")
    releases = []
    for release in entry["versions"]:
        try:
            releases.append(_release(name, release))
        except (KeyError, TypeError, ValueError, AttributeError, packages.BadPackage) as error:
            left_out.append(f"a version of {name}: {type(error).__name__}: {error}")
    homepage, about = entry.get("homepage", ""), {}
    for field, text in (("blocked", "why"), ("notices", "text")):
        about[field] = []
        for item in entry.get(field, []):
            try:
                about[field].append((_ranges(item["versions"]), _text(item[text], 500)))
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                left_out.append(f"{field} of {name}: {type(error).__name__}: {error}")
    releases = [r for r in releases if not any(covers(versions, r.version) for versions, _why in about["blocked"])]
    return Listed(
        name=name, label=_text(entry["label"], 60), description=_text(entry["description"], 300),
        license=_text(entry["license"], 60), homepage=homepage and _https(homepage), repo=repo,
        releases=tuple(sorted(releases, key=lambda r: number_of(r.version), reverse=True)),
        blocked=tuple(about["blocked"]), notices=tuple(about["notices"]),
    )  # fmt: skip


def _release(name, release):
    said = release["plugin"]
    if said["name"] != name or packages.VERSION.fullmatch(said["version"]) is None:
        raise ValueError("its plugin.json is another's")
    why = registry.api_fault(said["api"])
    if not why:
        packages.check_description(said)
    size = release["size"]
    if type(size) is not int or not 0 < size <= packages.MAX_BYTES or SHA256.fullmatch(release["sha256"]) is None:
        raise ValueError("its size or SHA-256 can't be used")
    released = datetime.strptime(release["released"], "%Y-%m-%dT%H:%M:%SZ")
    return Release(_https(release["url"]), release["sha256"], size, released, _text(release["notes"], 5000, lines=True), said, why)


def search(plugins, words):
    """Those that have every word somewhere in their name, description or publisher, in the order given. `plugins`: anything
    with those as attributes."""
    wanted = words.casefold().split()
    return [p for p in plugins if all(w in f"{p.label} {p.name} {p.description} {p.publisher}".casefold() for w in wanted)]


def number_of(version):
    """A version to compare by: 1.2 is 1.2.0."""
    parts = [int(p) for p in version.split(".")]
    return (*parts, *[0] * (3 - len(parts)))


def _ranges(versions):
    """`["1.2.0", ">=1.0.0,<1.1.0"]` as `covers` takes it: any of them, each with every one of its parts."""
    if not isinstance(versions, list) or not versions:
        raise ValueError("it names no versions")
    found = []
    for item in versions:
        parts = [RANGE.fullmatch(part) for part in item.split(",")]
        if None in parts:
            raise ValueError(f"not versions: {item[:40]!r}")
        found.append(tuple((part[1], number_of(part[2])) for part in parts))
    return tuple(found)


_HOLDS = {"": operator.eq, "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def covers(versions, version):
    """Whether a version is one of `_ranges`."""
    number = number_of(version)
    return any(all(_HOLDS[sign](number, other) for sign, other in parts) for parts in versions)


# --- This server's copy -----------------------------------------------------------------------------------------


def _files(app=None):
    folder = Path((app or current_app).config["DATA_DIR"]) / "plugin-directory"
    return folder / "index.json", folder / "asked.json"


def _asked(app=None):
    """`{"url", "etag", "checked", "tried", "problem"}` of the last time it was asked for, or {}: also when that was at another
    address, whose list isn't this one's."""
    try:
        found = json.loads(_files(app)[1].read_text(encoding="utf-8"))
        found["tried"] = datetime.fromisoformat(found["tried"])
        found["checked"] = found["checked"] and datetime.fromisoformat(found["checked"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return found if found.get("url") == (app or current_app).config["PLUGIN_DIRECTORY"] else {}


def copy(app=None):
    """This server's copy (`Copy`), or None before there's one. Read again only when the file changed, by any process."""
    app = app or current_app
    asked, path = _asked(app), _files(app)[0]
    if not asked.get("checked"):
        return None
    try:
        now = path.stat()
        mark = (now.st_ino, now.st_mtime_ns, now.st_size)
        held = app.extensions.get("sanjuro.plugin_directory")
        if held is None or held[0] != mark:
            held = app.extensions["sanjuro.plugin_directory"] = (mark, read(path.read_bytes()))
    except (OSError, Unreadable) as error:
        app.logger.warning("The copy of the plugin directory can't be used: %s", error)
        return None
    return Copy(held[1], asked["checked"])


def blocked(rows, app=None):
    """`{name: why}` of the installed plugins (`{name: state.Row}`) whose version the directory blocked. Only those installed
    from a file: the others' versions aren't the directory's."""
    ours = [name for name in rows if registry.installed_here(name)]
    found = copy(app) if ours else None
    listed = found.directory.plugins if found is not None else {}
    whys = {name: listed[name].blocked_why(rows[name].version) for name in ours if name in listed}
    return {name: why for name, why in whys.items() if why}


def problem():
    """Why the last time it was asked for came to nothing, as a sentence, or ""."""
    return _asked().get("problem", "")


def refresh():
    """Ask for the list now, and keep it. Returns why that didn't work, as a sentence, or "": the copy there was stays."""
    url, before = current_app.config["PLUGIN_DIRECTORY"], _asked()
    asked = {"url": url, "etag": before.get("etag"), "checked": before.get("checked"), "tried": utcnow(), "problem": ""}
    try:
        etag, body = _fetch(url, asked["etag"] if copy() is not None else None)
        if body is not None:
            for what in read(body).left_out:
                current_app.logger.warning("Left out of the plugin directory: %s", what)
            _write(_files()[0], body)
            asked["etag"] = etag
        asked["checked"] = asked["tried"]
    except Unreadable as error:
        asked["problem"] = str(error)
    kept = {k: v.isoformat() if isinstance(v, datetime) else v for k, v in asked.items()}
    _write(_files()[1], json.dumps(kept).encode())
    _tell_of_blocked()
    return asked["problem"]


def _tell_of_blocked():
    """A version blocked, or no longer: every process turns the plugin off, or on again."""
    known = state.refresh()
    if blocked(known.rows) != known.blocked:
        with write_transaction() as db:
            state.bump(db)
        state.refresh()


_asking = threading.Lock()


def asking():
    """Whether this process is asking now (`ask_if_old`)."""
    return _asking.locked()


def ask_if_old(db):
    """What opening **Browse** does: ask for the list in the background when the copy is old enough, unless the server may
    not ask by itself. The page never waits for it."""
    if not automatic(db) or wait_s() > 0 or not _asking.acquire(blocking=False):
        return

    def ask():
        try:
            refresh()
        finally:
            _asking.release()

    if current_app.config.get("JOB_RUNNER") == "inline":
        ask()
    else:
        background.start_thread(current_app._get_current_object(), "plugin-directory", ask)


def _fetch(url, etag):
    """`(its ETag, its bytes)`, the bytes None when it's still the one with this `etag`."""
    parts = urlsplit(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")):
        raise Unreadable("SANJURO_PLUGIN_DIRECTORY has to be an https address.")
    try:
        status, headers, body = outside.get(url, TIMEOUT_S, {"If-None-Match": etag} if etag else None)
    except (OSError, HTTPException, ValueError) as error:
        current_app.logger.warning("The plugin directory couldn't be reached: %s", error)
        raise Unreadable("The list of plugins couldn’t be reached.") from None
    if status == 304 and etag:
        return etag, None
    if status != 200:
        raise Unreadable(f"The list of plugins couldn’t be had: its server answered {status}.")
    return headers.get("etag"), body


def _write(path, body):
    """Whole or not at all, whoever else is writing or reading it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, written = tempfile.mkstemp(prefix=".new-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(body)
        os.chmod(written, 0o644)  # `mkstemp` made it for its owner alone
        os.replace(written, path)
    except BaseException:
        Path(written).unlink(missing_ok=True)
        raise


# --- By itself --------------------------------------------------------------------------------------------------


def automatic(db):
    """Whether the server may ask by itself."""
    return get_setting(db, AUTOMATIC, "true") == "true"


def set_automatic(db, on):
    set_setting(db, AUTOMATIC, "true" if on else "false")


def wait_s():
    """Seconds until the copy is worth asking for again: 0 when it is now."""
    asked = _asked()
    due = [asked["checked"] + MAX_AGE] if asked.get("checked") else []
    if asked.get("problem"):
        due.append(asked["tried"] + RETRY)
    return max(0, (max(due) - utcnow()).total_seconds()) if due else 0


def step(app):
    state.refresh()
    if state.from_outside() and automatic(get_db()):
        if wait_s() == 0:
            refresh()
        return min(max(wait_s(), 60), RETRY.total_seconds())
    return RETRY.total_seconds()


SERVICE = background.Service("plugin-directory", step, start_delay_s=120, error_wait_s=3600, label="Look for new plugin versions")
