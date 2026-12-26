"""Which plugins are installed, and whether each is on, as this process knows it.

All of `plugins` (a row per installed plugin) is read, so one whose code is gone is known too, and kept per app.
Every change sets
`plugins_version` (`bump`), which `refresh` reads (one primary-key read) at the start of each service turn, so a change
made in another process (`flask plugins …`) is seen. Requests don't read it: after the commit, `bump` marks this
process's copy stale and tells the web server (`channel`, `plugins`), and a request reads again only when it's stale
(`refresh_if_stale`). See docs/plans/2026-12-20-19-14-07-outage.md.
"""

import json
import secrets
from dataclasses import dataclass, field

from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .. import channel
from ..db import after_commit
from ..models import Plugin as PluginRow, Setting
from . import access, packages, registry

VERSION = "plugins_version"
# Not installed; on; off; and installed but a newer version needs more access, approved again before it runs
# (a plugin that didn't come with Sanjuro).
AVAILABLE, ENABLED, DISABLED, REAPPROVE = "available", "enabled", "disabled", "reapprove"
# Installed, but it can't run: its code isn't here; it was made for another plugin API; or it, or its migrations,
# failed; or the directory blocked its version. It's off and its data stays.
MISSING, INCOMPATIBLE, FAILED, BLOCKED = "missing", "incompatible", "failed", "blocked"
# This process hasn't loaded the version that's installed yet (`installer`): off here until it's replaced.
RELOADING = "reloading"
BROKEN = {MISSING, INCOMPATIBLE, FAILED, BLOCKED, RELOADING}


@dataclass(frozen=True)
class Row:
    """What's recorded of an installed plugin (`plugins`)."""

    state: str
    access_hash: str | None
    version: str
    label: str
    # None when it was never recorded.
    tables: tuple | None
    problem: str | None


@dataclass
class Known:
    version: str | None = None
    # {name: Row}
    rows: dict = field(default_factory=dict)
    # {name: why} of those whose version the directory blocked (`directory.blocked`).
    blocked: dict = field(default_factory=dict)
    policies: dict = field(default_factory=dict)
    # Those loaded after the app was made (`installer.borrow`), so their pages aren't there.
    late: set = field(default_factory=set)
    # Changes heard of, and how many of them the last read had seen: stale while they differ. Counted, so a change
    # heard of while a read is under way leaves it stale.
    heard: int = 1
    seen: int = 0


def _known(app=None):
    app = app or current_app
    return app.extensions.setdefault("sanjuro.plugins", Known())


@access.core_api
def refresh(db=None, app=None):
    """Read what's installed again if another process changed it."""
    from ..db import engine
    from . import directory

    known = _known(app)
    heard = known.heard
    session = db or Session(engine())
    try:
        try:
            version = session.scalar(select(Setting.value).where(Setting.key == VERSION)) or ""
            if version == known.version:
                known.seen = heard
                return known
            rows = session.execute(
                select(
                    PluginRow.name, PluginRow.state, PluginRow.access_hash, PluginRow.version, PluginRow.label,
                    PluginRow.tables, PluginRow.problem,
                ).order_by(PluginRow.name)
            ).all()  # fmt: skip
        except OperationalError:
            # A database not migrated yet: nothing's installed.
            session.rollback()
            version, rows = None, []
    finally:
        if db is None:
            session.close()
    known.version = version
    known.rows = {
        name: Row(state, access_hash, row_version, label or name, None if tables is None else tuple(json.loads(tables)), problem)
        for name, state, access_hash, row_version, label, tables, problem in rows
    }
    known.blocked = directory.blocked(known.rows, app)
    known.policies = {}
    known.seen = heard
    return known


def refresh_if_stale(db=None, app=None):
    """`refresh`, only when a change has been heard of since the last read (and on the first): what a request does."""
    known = _known(app)
    if known.seen != known.heard:
        refresh(db, app)
    return known


def stale(app=None):
    """Read what's installed again at the next request."""
    _known(app).heard += 1


def never_set_up(name, app=None):
    """This process has the plugin's code, but the app was made without it: off here until it's replaced."""
    _known(app).late.add(name)


@channel.handles("plugins", at=channel.SERVER)
def _told():
    stale()


def status(name, app=None):
    """available, enabled, disabled, reapprove, missing, incompatible, failed, blocked or reloading."""
    row = recorded(name, app)
    if row is None:
        return AVAILABLE
    fault = registry.faults().get(name)
    if fault is not None:
        return INCOMPATIBLE if fault.api else FAILED
    plugin = registry.available().get(name)
    if plugin is None:
        return RELOADING if packages.current((app or current_app).config["PLUGIN_CODE"], name) else MISSING
    if row.problem:
        return FAILED
    if registry.installed_here(name) and row.version != plugin.version:
        return RELOADING
    if name in _known(app).late:
        return RELOADING
    if name in _known(app).blocked:
        return BLOCKED
    if row.access_hash != plugin.access_hash() and not registry.bundled(name):
        return REAPPROVE
    return ENABLED if row.state == ENABLED else DISABLED


def why(name, app=None):
    """Why an installed plugin can't run, as a sentence; "" when it can."""
    found = status(name, app)
    if found not in BROKEN:
        return ""
    if found == MISSING:
        return "Its code isn’t on this server."
    if found == RELOADING:
        return "The server is still loading it. If this stays, restart Sanjuro."
    if found == BLOCKED:
        return f"Version {recorded(name, app).version} was blocked. {_known(app).blocked[name]}"
    fault = registry.faults().get(name)
    return fault.why if fault is not None else recorded(name, app).problem


def recorded(name, app=None):
    """What's recorded of an installed plugin (`Row`), or None."""
    return _known(app).rows.get(name)


def label(name, app=None):
    """An installed plugin's name as people know it, with or without its code."""
    plugin = registry.available().get(name)
    row = recorded(name, app)
    return plugin.label if plugin is not None else row.label if row is not None else name


def without_code(app=None):
    """The installed plugins this server has no usable code of, in name order."""
    return [name for name in _known(app).rows if name not in registry.available()]


def from_outside(app=None):
    """The installed plugins that didn't come with Sanjuro, in name order, with or without their code."""
    return [name for name in _known(app).rows if not registry.bundled(name)]


def installed(name, app=None):
    return status(name, app) != AVAILABLE


def enabled(name, app=None):
    return status(name, app) == ENABLED


def enabled_plugins(app=None):
    return [p for name, p in registry.available().items() if enabled(name, app)]


def policy(name, app=None):
    """The database policy of a plugin (`access.Policy`), made once per refresh."""
    known = _known(app)
    if name not in known.policies:
        known.policies[name] = access.Policy.for_plugin(registry.available()[name])
    return known.policies[name]


def bump(db):
    """Tell every process that what's installed changed (inside the caller's write): services see the new version,
    and after the commit this process and the web server read it again."""
    from ..settings import set_setting

    set_setting(db, VERSION, secrets.token_hex(8))
    after_commit(_changed)


def _changed():
    stale()
    channel.tell_server("plugins")
