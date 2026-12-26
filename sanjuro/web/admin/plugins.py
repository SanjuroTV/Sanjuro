"""Library → Plugins → Manage, its **Installed** tab: turn plugins on and off, approve and uninstall them
(`sanjuro.plugin_host`). **Browse** is `browse_plugins`. Superusers only. Reads `plugins` by primary key (the names whose code is here and those installed: a handful, not the library),
and the installers' names from `users` by primary key; each plugin's status line is its own read or two by key
(`Plugin.status`)."""

from datetime import datetime, timedelta

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select
from werkzeug.routing import BuildError

from ... import background, channel, runs, schedule
from ...queues import slots
from ...settings import set_setting
from ...db import get_db, write_transaction
from ...auth import profiles as profile_rules
from ...models import Plugin as PluginRow, PluginRun, utcnow
from ...plugin_host import context, directory, lifecycle, problems, registry, state
from ...plugin_host.manifest import EVENT_TEXT, queue_text
from ..common import admin_bp, superuser_required
from ..util import saved


def _url(endpoint):
    try:
        return url_for(endpoint) if endpoint else None
    except BuildError:
        return None


def _status(name, plugin):
    """The plugin's own line, and a warning, read in its scope; nothing when it fails (shown as a problem)."""
    if not state.enabled(name) or (plugin.status is None and not plugin.queues):
        return None, None
    ctx = context(name)
    try:
        if plugin.status is None:
            found = _queues_status(name)
        else:
            with ctx.scope():
                found = plugin.status(ctx, get_db())
    except Exception as error:  # noqa: BLE001  (a plugin's failure never breaks the page)
        current_app.logger.exception("%s failed on its status line", name)
        problems.report(name, "failed on its status line", error)
        return None, None
    text, warning = found if isinstance(found, tuple) else (found, None)
    return _with_failed(name, text), warning


def _with_failed(name, text):
    """The line with how many jobs of the plugin's queues failed every attempt, if any did."""
    from ...queues import pages, registry as queues, store

    failed = sum(store.failed_count(get_db(), bound.key) for bound in queues.of(name))
    return " · ".join(filter(None, (text, pages.failed_text(failed)))) if failed else text


def _queues_status(name):
    """The line of a plugin that has queues and no line of its own: each queue's (`queues.pages.status_line`)."""
    from ...queues import pages, registry as queues

    lines = [pages.status_line(get_db(), bound) for bound in queues.of(name)]
    warnings = [w for _line, w in lines if w]
    return " · ".join(line for line, _w in lines), ("; ".join(warnings) or None)


def _and(words, last="and"):
    words = list(dict.fromkeys(words))
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + f" {last} " + words[-1]


def _sentence(parts):
    text = "; ".join(p for p in parts if p)
    return text[:1].upper() + text[1:] + "." if text else ""


def summary(plugin):
    """What it uses, a line for each kind (`GROUPS`), for its details on Manage: `[(group, text)]`. The install
    dialog lists every item (`Plugin.access`)."""
    tables = lambda found: _and(t.replace("_", " ") for t in found)  # noqa: E731
    lines = {
        "data": [
            ("keeps its own tables" + (", and its part of every backup" if plugin.backup else "")) if plugin.tables else "",
            f"reads the library’s {tables(r.table for r in plugin.reads)}" if plugin.reads else "",
            f"goes through every row of {tables(s.table for s in plugin.scans)}, in the background" if plugin.scans else "",
        ],
        "background": [
            f"acts when {_and([EVENT_TEXT.get(e.name, e.name) for e in plugin.events] + (['a video’s details change'] if plugin.changes else []), 'or')}"
            if plugin.events or plugin.changes else "",
            _and([f"runs a queue: {queue_text(q)}" for q in plugin.queues]) if plugin.queues else "",
            f"in the nightly schedule, {plugin.nightly}" if plugin.nightly else "runs in the background" if plugin.services else "",
        ],
        "pages": [
            _and([f"adds {n.label} to Library’s Plugins" for n in plugin.nav]) if plugin.nav else "",
            (lambda n: f"adds {n} part{'' if n == 1 else 's'} to other pages" if n else "")(
                len(plugin.slots) + len(plugin.actions) + len(plugin.rows) + len(plugin.page_data)
            ),
            f"runs its own script{'' if len(plugin.scripts) == 1 else 's'} in its pages" if plugin.scripts else "",
        ],
        "programs": [
            f"runs {_and([*plugin.programs, *plugin.children])}" if plugin.programs or plugin.children else "",
            "reads the video files" if plugin.media else "",
        ],
        "outside": [f"calls {_and(host for host, _why in plugin.hosts)}" if plugin.hosts else ""],
    }
    return [(group, _sentence(parts)) for group, parts in lines.items() if _sentence(parts)]


def entry(name, installed=None, stuck=()):
    """What the page and the dialogs show of a plugin. `installed`: `(when, by whom)` it was installed, if known.
    `stuck`: what of its background work seems stuck (`background.stuck`)."""
    plugin = registry.available()[name]
    status_text, warning = _status(name, plugin)
    nav = plugin.nav[0] if plugin.nav else None
    return {
        "name": name,
        "label": plugin.label,
        "description": plugin.description,
        "version": plugin.version,
        "bundled": registry.bundled(name),
        "license": plugin.license,
        "state": state.status(name),
        "status": status_text,
        "warning": warning,
        "stuck": stuck,
        "home_url": _url(nav.endpoint) if nav else None,
        "has_settings": bool(plugin.settings_page),
        "settings_url": _url(plugin.settings_page) if state.enabled(name) else None,
        "uses": [(item.group, item.text) for item in plugin.access()],
        "summary": summary(plugin),
        "installed": installed,
        "backup_what": plugin.backup.what if plugin.backup else "",
        "why": state.why(name),
        "publisher": directory.PUBLISHER if registry.bundled(name) else "",
    }


def entry_without_code(name, installed=None):
    """The same for an installed plugin this server has no usable code of: what was recorded of it, and why."""
    return {
        "name": name, "label": state.label(name), "description": "", "version": state.recorded(name).version,
        "bundled": False, "license": None, "state": state.status(name), "status": None, "warning": None, "stuck": (),
        "home_url": None, "has_settings": False, "settings_url": None, "uses": [], "summary": [], "installed": installed,
        "backup_what": "", "why": state.why(name), "publisher": "",
    }  # fmt: skip


def _installed(db, names):
    """`{name: (installed_at, who)}`: `plugins` by primary key, then the installers' names by primary key."""
    rows = db.execute(
        select(PluginRow.name, PluginRow.installed_at, PluginRow.installed_by).where(PluginRow.name.in_(names))
    ).all()
    ids = {by for _name, _at, by in rows if by is not None}
    who = profile_rules.first_names(db, ids)
    you = g.user.id if g.get("user") else None
    return {
        name: (at, "you" if by is not None and by == you else who.get(by))
        for name, at, by in rows
    }


# How long the page looks again by itself for the server to have loaded a plugin: longer when it waits for a scan or a restore.
LOADING_FOR = timedelta(minutes=2)


def run_shown(asked=None):
    """The plugin being installed, or the run the page was opened for (`asked`), and how far it is: `{"id", "name", "label",
    "version", "at", "error"}`, `at` being download, install, load, slow (still loading), restart (by hand), done or failed.
    Two seeks: the one that's running, and by primary key."""
    db = get_db()
    run_id = runs.active_id(db, PluginRun) or asked
    run = db.get(PluginRun, run_id) if run_id is not None else None
    if run is None:
        return None
    if run.active:
        at = run.step
    elif run.state != "finished":
        at = "failed"
    elif state.status(run.name) != state.RELOADING:
        # Uninstalled since, or doing something else: its row says.
        at = "done" if state.status(run.name) == state.ENABLED else None
    elif run.step == "restart":
        at = "restart"
    else:
        at = "load" if utcnow() - run.finished_at < LOADING_FOR else "slow"
    if at is None:
        return None
    return {"id": run.id, "name": run.name, "label": run.label, "version": run.version, "at": at, "error": run.error}


@admin_bp.get("/admin/plugins")
@superuser_required
def plugins_page():
    names = [n for n in registry.available() if state.installed(n)]
    gone = state.without_code()
    known = _installed(get_db(), [*names, *gone])
    try:
        stuck, answered = background.stuck(), True
    except channel.Unavailable:
        stuck, answered = [], False
    every = [entry(name, known.get(name), [s for s in stuck if s.owner == name]) for name in names]
    every = sorted([*every, *(entry_without_code(name, known.get(name)) for name in gone)], key=lambda p: p["name"])
    wrong = problems.every(ask=answered)  # after the entries, whose status lines can fail too
    copy = directory.copy()
    listed = copy.directory.plugins if copy is not None else {}
    for p in every:
        p["problem"] = wrong.get(p["name"])
        # Its code is gone, and the directory has it.
        p["again"] = p["state"] == state.MISSING and p["name"] in listed and listed[p["name"]].usable is not None
    return render_template(
        "admin/plugins.html",
        installed=every,
        run=run_shown(request.args.get("run", type=int)),
        about=request.args.get("about"),
        stuck=[s for s in stuck if not s.owner],
        background_answers=answered,
        schedule=schedule.load(get_db()),
        heavy=slots.count(get_db()),
        heavy_choices=slots.CHOICES,
        tz=datetime.now().astimezone().tzname(),
    )


@admin_bp.post("/admin/plugins/schedule")
@superuser_required
def plugins_schedule():
    """When background work runs: the nightly window (server time), "while nobody's watching", and how many heavy
    tasks run at once (`queues.slots`). Saves itself
    (`data-autosave`): a window that can't be read is refused, and "while nobody's watching" saves anyway."""
    current = schedule.load(get_db())
    window = [schedule.parse_time(request.form.get(name, ""), None) for name in ("start", "end")]
    errors = {}
    if None in window or window[0] == window[1]:
        errors["end"] = "Give the window’s times as hours and minutes, like 01:00, starting and ending at different times."
        window = current.window
    heavy = request.form.get("heavy", type=int)
    if heavy is not None and heavy not in slots.CHOICES:
        errors["heavy"] = "Choose how many heavy tasks may run at once."
        heavy = None
    get_db().rollback()
    with write_transaction() as db:
        schedule.save(db, schedule.Schedule(window=tuple(window), idle=request.form.get("idle") == "1"))
        if heavy is not None:
            set_setting(db, slots.SETTING, str(heavy))
    return saved(url_for("admin.plugins_page"), errors, message="Saved background tasks.")


@admin_bp.post("/admin/plugins/<name>")
@superuser_required
def plugin_change(name):
    plugin = registry.available().get(name)
    if plugin is None:
        abort(404)
    action = request.form.get("action")
    try:
        if action == "install":
            lifecycle.install(name, user_id=g.user.id)
            flash(f"{plugin.label} is installed and on.")
        elif action == "enable":
            lifecycle.enable(name, user_id=g.user.id)
            flash(f"{plugin.label} is on.")
        elif action == "disable":
            lifecycle.disable(name, user_id=g.user.id)
            flash(f"{plugin.label} is off. What it found stays until it’s uninstalled.")
        else:
            abort(400)
    except lifecycle.PluginError as error:
        flash(str(error))
    return redirect(url_for("admin.plugins_page"))


@admin_bp.post("/admin/plugins/<name>/uninstall")
@superuser_required
def plugin_uninstall(name):
    if not state.installed(name):
        abort(404)
    if request.form.get("confirm") != "1":
        flash("Tick the box to confirm that its data goes.")
        return redirect(url_for("admin.plugins_page", uninstall=name))
    try:
        flash(f"{lifecycle.uninstall(name, user_id=g.user.id)} is uninstalled, with its data.")
    except lifecycle.PluginError as error:
        flash(str(error))
    return redirect(url_for("admin.plugins_page"))

