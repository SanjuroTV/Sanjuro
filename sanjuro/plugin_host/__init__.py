"""The plugin host: what the core calls to let enabled plugins take part (docs/plans/2026-12-08-19-25-00-plugins.md).

- `manifest`: what a plugin is and what it uses; `registry`: the plugins whose code is here.
- `state`: which are installed and on; `lifecycle`: installing, turning on and off, uninstalling.
- `access`: the database scopes and SQLite's authorizer; `context`: `PluginContext`, a plugin's way in.
- `events`: `emit`; `problems`: what went wrong lately, for Plugins › Manage; below, the page data, slots,
  providers and services the core asks plugins for.

Plugins import `sanjuro.plugin_api`, never these modules. They're trusted Python kept within their bounds, not
sandboxed.
"""

import re
from pathlib import Path

from flask import Flask, current_app
from markupsafe import Markup

from . import problems, registry, state
from .context import context
from .events import emit
from .state import enabled_plugins


def queue_source():
    """Every available plugin's queues (`Plugin.queues`), bound to it: the core runs them (`sanjuro.queues`)."""
    from ..queues import registry as queues

    return [queues.bind(plugin.name, q) for plugin in registry.available().values() for q in plugin.queues]


def _add_queue_source():
    from ..queues import registry as queues

    if queue_source not in queues.sources:
        queues.sources.append(queue_source)


_add_queue_source()

__all__ = [
    "emit", "page_data", "provided", "offers", "segments", "previews", "media_header", "display_shapes", "not_wanted", "featured", "rows",
    "row_sections", "shelves", "slot", "services", "enabled",
    "enabled_plugins", "init_app",
]

# The places in core pages plugins may fill (`Slot.name`): panels on a video's and a series' edit pages, fields
# inside a video's edit form (saved through `Change.after`), the part of a video's File card after the file's
# details (`video_file`, also inside the form's reach), a panel on Library's Overview, and the row of buttons under
# a video's or a series' title (the watch and series pages), beside My List.
SLOTS = {"video_edit", "series_edit", "video_form", "video_file", "library_overview", "watch_bar", "series_bar"}


def enabled(name):
    return state.enabled(name)


def _guard(name, what, fn, default):
    """Run a plugin's part of a page in its scope; a failure is logged and shown on Plugins › Manage, and the page
    goes on without it."""
    try:
        with context(name).scope():
            return fn()
    except Exception as error:  # noqa: BLE001  (a plugin's failure never breaks a core page)
        current_app.logger.exception("%s failed on %s", name, what)
        problems.report(name, f"failed on {what}", error)
        return default


def page_data(page, db, **values):
    """What enabled plugins add to a page's data: one dict, merged."""
    added = {}
    for plugin in state.enabled_plugins():
        extend = plugin.page_data.get(page)
        if extend is not None:
            ctx = context(plugin.name)
            found = dict(_guard(plugin.name, f"the {page} page", lambda: extend(ctx, db, **values), None) or {})
            # What several plugins add to the same part (the watch page's `video` card) is merged.
            for key, value in list(found.items()):
                if isinstance(value, dict) and isinstance(added.get(key), dict):
                    added[key] = {**added[key], **found.pop(key)}
            added.update(found)
    return added


def provided(what, db, *args, **kwargs):
    """What enabled plugins provide (`segments`): each one's answer, in a list."""
    answers = []
    for plugin in state.enabled_plugins():
        provide = plugin.provides.get(what)
        if provide is not None:
            ctx = context(plugin.name)
            answer = _guard(plugin.name, what, lambda: provide(ctx, db, *args, **kwargs), None)
            if answer is not None:
                answers.append(answer)
    return answers


def offers(what):
    """Whether any enabled plugin provides `what`: a caller can skip reading what it would ask about."""
    return any(what in plugin.provides for plugin in state.enabled_plugins())


def media_header(db, video):
    """A replacement for part of a video's file, from an enabled plugin (Touch-ups' corrected header): `{"path",
    "start", "length", "size", "mtime", "tag"}`, or None. `/media` sends the file's bytes before `start`, the file at
    `path`, then the file's bytes after `start + length`, when the file is still `size` bytes and last changed at
    `mtime`. `path` must be a file in the answering plugin's own folder (`DATA_DIR/plugins/<name>/`): an answer
    naming any other file is ignored, so a plugin can't have `/media` send what isn't its own. The first plugin's
    answer in name order wins."""
    from .lifecycle import files

    for plugin in state.enabled_plugins():
        provide = plugin.provides.get("media_header")
        if provide is None:
            continue
        ctx = context(plugin.name)
        answer = _guard(plugin.name, "media_header", lambda: provide(ctx, db, video), None)
        if answer is not None and _header_ok(answer, files(plugin.name)):
            return answer
    return None


def _header_ok(answer, folder):
    try:
        if not (
            isinstance(answer, dict)
            and int(answer["start"]) >= 0
            and int(answer["length"]) > 0
            and int(answer["size"]) >= int(answer["start"]) + int(answer["length"])
            and isinstance(answer["mtime"], (int, float))
            and isinstance(answer["path"], (str, Path))
            and isinstance(answer["tag"], str)
        ):
            return False
        path = Path(answer["path"])
        # Resolved, so neither `..` nor a link leads out of the folder.
        return path.is_absolute() and Path(folder).resolve() in path.resolve().parents
    except (KeyError, TypeError, ValueError, OSError):
        return False


def display_shapes(db, videos):
    """The size each video's picture is shown at, where an enabled plugin corrects its file's own (Touch-ups'
    Picture shape): `{video_id: (width, height)}`. The first plugin's answer in name order wins."""
    found = {}
    for answer in provided("display_shape", db, list(videos)):
        for video_id, size in answer.items():
            try:
                width, height = int(size[0]), int(size[1])
            except (TypeError, ValueError, IndexError):
                continue
            if width > 0 and height > 0:
                found.setdefault(video_id, (width, height))
    return found


def segments(db, videos):
    """Where in each video its parts are, from enabled plugins: `{video_id: [{"kind", "start", "end"}]}`, in
    order. The player skips them; Up next opens at the credits."""
    merged = {}
    for answer in provided("segments", db, videos):
        for video_id, parts in answer.items():
            merged.setdefault(video_id, []).extend(parts)
    for parts in merged.values():
        parts.sort(key=lambda part: part["start"])
    return merged


def previews(db, videos):
    """Small frames of each video for the player's bar, from an enabled plugin (Seek previews): `{video_id:
    {"width", "height", "every", "columns", "rows", "count", "sheets"}}`. Frame `i` is `every * i` seconds in, at
    column `i % columns` and row `i // columns % rows` of sheet `i // (columns * rows)`; `sheets` are image
    addresses on this server. When more than one plugin answers for a video, the first in name order wins."""
    found = {}
    for answer in provided("previews", db, videos):
        for video_id, description in answer.items():
            if description is not None:
                found.setdefault(video_id, description)
    return found


def not_wanted(db, profile_id, kind, ids):
    """Which of these videos or series (`kind`) this person doesn't want offered, from enabled plugins (Ratings'
    Not for me): a set of ids."""
    found = set()
    for answer in provided("not_wanted", db, profile_id, kind, list(ids)):
        found |= set(answer)
    return found


def featured(db, profile_id, page):
    """What an enabled plugin offers this person for the page's featured carousel (`movies`: video ids, `series`:
    series ids), best first, or None when none offers any. Plugins are asked in name order and the first answer
    that isn't None wins, `[]` included: one that's on but has nothing for this person keeps the carousel to the
    day's pool. The core decides which of them can make a header (`featured.can_feature`)."""
    for plugin in state.enabled_plugins():
        offer = plugin.provides.get("featured")
        if offer is None:
            continue
        ctx = context(plugin.name)
        answer = _guard(plugin.name, "featured", lambda: _ids(offer(ctx, db, profile_id, page)), None)
        if answer is not None:
            return answer
    return None


def _ids(answer):
    """A plugin's offer as ids, or None; anything else is its failure (`_guard`)."""
    return None if answer is None else [int(i) for i in answer]


def rows(page, every=False):
    """`{key: (plugin, Row)}`: the rows enabled plugins add to a browse page (every available plugin's, with
    `every`: a restore keeps their places)."""
    plugins = registry.available().values() if every else state.enabled_plugins()
    return {row.key: (plugin, row) for plugin in plugins for row in plugin.rows if row.page == page}


def row_sections(page, key, db, profile_id):
    """A plugin row's sections for this person (`Row.build`), in its scope: `[{"title", "anchor", "items"}]`.
    Nothing when its plugin is off or fails."""
    found = rows(page).get(key)
    if found is None:
        return []
    plugin, row = found
    ctx = context(plugin.name)
    sections = _guard(plugin.name, f"the {page} page’s {row.label} row", lambda: row.build(ctx, db, profile_id), None)
    return [s for s in sections or [] if isinstance(s, dict) and s.get("items")]


def shelves(page, db, subject, profile_id):
    """What enabled plugins put on a title's page (`Shelf.items`), in their scope, in name order: `[{"plugin",
    "key", "title", "items"}]`, each with items. A plugin that fails is left out."""
    found = []
    for plugin in state.enabled_plugins():
        for shelf in plugin.shelves:
            if shelf.page != page:
                continue
            ctx = context(plugin.name)
            items = _guard(plugin.name, f"the {page} page’s {shelf.title} shelf", lambda: _items(shelf.items(ctx, db, subject, profile_id)), None)
            if items:
                found.append({"plugin": plugin.name, "key": shelf.key, "title": shelf.title, "items": items})
    return found


def _items(answer):
    """A shelf's items as `(kind, id)` pairs; anything else is its failure (`_guard`)."""
    items = []
    for kind, item_id in answer or ():
        if kind not in ("video", "series"):
            raise ValueError(f"A shelf can't show a {kind!r}")
        items.append((kind, int(item_id)))
    return items


def _refuse_clashing_rows(plugin, seen):
    """A plugin row's key can't be a core row's or another plugin's, and only some pages take rows; a shelf goes
    only on a title's page, once by its key. `seen`: the rows and shelves of the plugins before it."""
    from ..library import pages
    from .manifest import ROW_PAGES, SHELF_PAGES

    for row in plugin.rows:
        if row.page not in ROW_PAGES:
            raise RuntimeError(f"The {plugin.name} plugin can't add rows to {row.page}.")
        if row.key in pages.BUILTINS[row.page] or ":" in row.key:
            raise RuntimeError(f"The {plugin.name} plugin's row {row.key} is already one of {row.page}'s.")
        if (row.page, row.key) in seen:
            raise RuntimeError(f"{seen[(row.page, row.key)]} and {plugin.name} both add a {row.key} row.")
        seen[(row.page, row.key)] = plugin.name
    for shelf in plugin.shelves:
        if shelf.page not in SHELF_PAGES:
            raise RuntimeError(f"The {plugin.name} plugin can't add shelves to {shelf.page}.")
        if ("shelf", shelf.page, shelf.key) in seen:
            raise RuntimeError(f"{seen[('shelf', shelf.page, shelf.key)]} and {plugin.name} both add a {shelf.key} shelf.")
        seen[("shelf", shelf.page, shelf.key)] = plugin.name


def slot(name, **page):
    """A core template's place for plugins (`{{ plugin_slot("video_edit", video=video) }}`): each enabled plugin's
    part, rendered from its template."""
    from ..db import get_db

    if name not in SLOTS:
        raise ValueError(f"No slot named {name}")
    parts = []
    for plugin in state.enabled_plugins():
        for filled in plugin.slots:
            if filled.name != name:
                continue
            ctx = context(plugin.name)

            def render(filled=filled, ctx=ctx):
                values = filled.data(ctx, get_db(), **page)
                return None if values is None else ctx.render(filled.template, **{**page, **values})

            part = _guard(plugin.name, f"the {name.replace('_', ' ')} page", render, None)
            if part is not None:
                parts.append(part)
    return Markup("".join(parts))


class changing:
    """Around a change to videos' details, inside the core's write (`with plugin_host.changing(db, videos, form):`):
    each enabled plugin's `Change.before` runs first and its `after` once the change is made, in its scope and a
    SAVEPOINT, so a failure is rolled back and shown on Manage while the core's change stands."""

    def __init__(self, db, videos, form=None, skip=None):
        self.db, self.videos, self.form, self.skip = db, list(videos), form, skip
        self.taken = []

    def __enter__(self):
        for plugin in state.enabled_plugins():
            # A plugin making the change (through `plugin_api.library`) takes no part in it.
            if plugin.changes is None or not self.videos or plugin.name == self.skip:
                continue
            ctx = context(plugin.name)
            try:
                with self.db.begin_nested(), ctx.scope():
                    self.taken.append((plugin, plugin.changes.before(ctx, self.db, self.videos)))
            except Exception as error:  # noqa: BLE001  (logged and shown; the core's change goes on)
                current_app.logger.exception("%s failed before a change", plugin.name)
                problems.report(plugin.name, "failed before a change to videos", error)
        return self

    def __exit__(self, kind, _error, _trace):
        if kind is not None:
            return False
        for plugin, before in self.taken:
            ctx = context(plugin.name)
            try:
                with self.db.begin_nested(), ctx.scope():
                    plugin.changes.after(ctx, self.db, self.videos, before, self.form)
            except Exception as error:  # noqa: BLE001  (logged and shown; the core's change stands)
                current_app.logger.exception("%s failed after a change", plugin.name)
                problems.report(plugin.name, "failed after a change to videos", error)
        return False


def actions(place, **ids):
    """The links or buttons enabled plugins add to a place in a core page (`manifest.ACTION_PLACES`), for those who
    may use them: `[{"label", "url", "fills", "icon", "description"}]`."""
    from flask import g, url_for

    from ..auth.permissions import can
    from .manifest import ACTION_PLACES

    if place not in ACTION_PLACES:
        raise ValueError(f"No place named {place}")
    principal = g.get("principal")
    found = []
    for plugin in state.enabled_plugins():
        for action in plugin.actions:
            if action.place != place or not _allowed(principal, action.who, can):
                continue
            found.append({
                "label": action.label, "url": url_for(action.endpoint, **ids), "fills": action.fills,
                "icon": action.icon, "description": action.description,
            })  # fmt: skip
    return found


def _allowed(principal, who, can):
    if principal is None or not principal.is_authenticated:
        return False
    if who == "admin":
        return principal.is_superuser
    if who in ("edit", "scan"):
        return can(principal, f"library.{who}")
    return can(principal, "library.edit") or can(principal, "library.scan")


def services():
    """Every available plugin's services, each turn in its scope and only while it's on. They all start with the
    server, so turning one on later needs no restart. A service's `setup` runs before its first turn, and again
    before the first turn after the plugin is turned back on (what it missed while off: events among them)."""
    from ..background import Service

    found = []
    for plugin in registry.available().values():
        for service in plugin.services:
            found.append(Service(
                f"{plugin.name}:{service.name}", _guarded(plugin.name, service.step, service.error_wait_s, service.setup),
                start_delay_s=service.start_delay_s, error_wait_s=service.error_wait_s, label=service.name, owner=plugin.name,
            ))  # fmt: skip
    return found


OFF_WAIT_S = 30


def run_services(app, name):
    """One turn of each of a plugin's queues and services, now, as the server would take it (`flask plugins run`):
    `[(name, what it did, wait)]`. A service's failure is raised, and shown on Manage."""
    from ..queues import registry as queues, runner

    plugin = registry.available()[name]
    found = []
    for bound in queues.of(name):
        state_now, wait = runner.take_turn(app, bound.key)
        found.append((bound.spec.label, state_now, wait))
    for service in plugin.services:
        try:
            with context(name).scope():
                found.append((service.name, "done", service.step(app)))
        except Exception as error:
            problems.report(name, "failed in the background", error)
            raise
    return found


def _guarded(name, fn, error_wait_s, setup=None):
    # Whether the plugin was on at the last turn: `setup` runs when it wasn't (the first turn, or turned back on).
    was_on = [False]

    def run(app):
        state.refresh()
        if not state.enabled(name):
            was_on[0] = False
            return OFF_WAIT_S
        try:
            with context(name).scope():
                if setup is not None and not was_on[0]:
                    setup(app)
                was_on[0] = True
                return fn(app)
        except Exception as error:  # noqa: BLE001  (logged and shown; the service waits and tries again)
            current_app.logger.exception("%s's background work failed", name)
            problems.report(name, "failed in the background", error)
            return error_wait_s

    return run


def _refresh_for_request():
    from ..db import get_db

    state.refresh_if_stale(get_db())


# {blueprint name: plugin name}, for the routes of every available plugin.
_owners = {}
_nested = []


def nest_api(api_bp):
    """Put each available plugin's API routes under the core's API blueprint, once per process (before the
    blueprint is first registered), so they share its token sign-in and JSON errors."""
    if _nested:
        return
    from ..extensions import csrf

    def nest(plugin):
        if plugin.api_blueprint is None:
            return
        child = plugin.api_blueprint()
        full = f"{api_bp.name}.{child.name}"
        if full in _owners:
            raise RuntimeError(f"The {plugin.name} plugin's API is named {child.name}, as {_owners[full]}'s is.")
        # On an app of its own first: a fault in it would otherwise only show once the core's API is mounted with it.
        Flask("trial").register_blueprint(child)
        api_bp.register_blueprint(child)
        _owners[full] = plugin.name
        csrf.exempt(child)

    _each(nest)
    _nested.append(True)


def _each(set_up):
    """Set up a part of each available plugin. One that fails is left out (`registry.fail`), and the rest go on."""
    for plugin in list(registry.available().values()):
        try:
            set_up(plugin)
        except Exception as error:  # noqa: BLE001  (a broken plugin never stops the server)
            registry.fail(plugin.name, error)


def _off_guard():
    """A plugin's routes answer 404 while it's off or not installed."""
    from flask import abort, request

    for name in request.blueprints:
        owner = _owners.get(name)
        if owner is not None and not state.enabled(owner):
            abort(404)


def init_app(app):
    """Read what's installed again at a request when it has changed (`state.refresh_if_stale`), register every available plugin's routes (answering 404 while it's
    off), run its views in its scope, and give templates `plugin_slot` and `plugin_enabled`."""
    from jinja2 import ChoiceLoader, FileSystemLoader

    app.before_request(_refresh_for_request)
    app.before_request(_off_guard)

    seen = {}

    def mount(plugin):
        _check_queues(plugin)
        _refuse_clashing_rows(plugin, seen)
        _mount_blueprint(app, plugin)
        _mount_scripts(app, plugin)
        _mount_redirects(app, plugin)

    _each(mount)
    folders = [str(p.templates) for p in registry.available().values() if p.templates]
    if folders:
        app.jinja_loader = ChoiceLoader([app.jinja_loader, FileSystemLoader(folders)])
    for endpoint, view in list(app.view_functions.items()):
        owner = _owners.get(endpoint.rpartition(".")[0])
        if owner is not None:
            app.view_functions[endpoint] = _scoped(owner, view)
    _each(lambda plugin: _mount_queues(app, plugin))
    _refuse_overlapping_rules(app)
    app.add_template_global(slot, name="plugin_slot")
    app.add_template_global(enabled, name="plugin_enabled")
    app.add_template_global(actions, name="plugin_actions")
    app.add_template_global(script_url, name="plugin_script_url")
    app.add_template_global(stylesheets, name="plugin_stylesheets")
    app.add_template_global(_queue_panels, name="queue_panels")


def _queue_panels():
    from ..web import queues

    return Markup("".join(queues.panels()))


QUEUE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


def _check_queues(plugin):
    """A plugin's queues: names usable in its addresses, subjects it may use, walks over tables its manifest reads
    with a scan the maintainer approved, and its sidebar item taking in the queue's page."""
    from ..queues import LIBRARY_KINDS, TONES

    names = set()
    for q in plugin.queues:
        if QUEUE_NAME.fullmatch(q.name) is None or q.name in names:
            raise RuntimeError(f"The {plugin.name} plugin's queue name {q.name!r} can't be used.")
        names.add(q.name)
        for kind in q.subjects:
            if kind not in LIBRARY_KINDS and not kind.startswith(f"{plugin.name}:"):
                raise RuntimeError(f"The {plugin.name} plugin's queue {q.name} holds {kind!r}: a library kind or its own.")
        if q.when not in ("nightly", "anytime"):
            raise RuntimeError(f"The {plugin.name} plugin's queue {q.name} runs {q.when!r}: nightly or anytime.")
        for reason in q.reasons:
            if reason.tone not in TONES or (reason.fades_to and reason.fades_to not in {r.key for r in q.reasons}):
                raise RuntimeError(f"The {plugin.name} plugin's queue {q.name} has a reason it can't use: {reason.key}.")
        scans = {s.id: s.table for s in plugin.scans}
        reads = {r.table for r in plugin.reads} | set(plugin.tables)
        for walk in q.walks:
            if scans.get(walk.scan) != walk.table or walk.table not in reads:
                raise RuntimeError(f"The {plugin.name} plugin's walk {walk.name} needs an approved Scan of {walk.table}.")
            if walk.every not in ("night", "once", "asked"):
                raise RuntimeError(f"The {plugin.name} plugin's walk {walk.name} runs {walk.every!r}.")


def _mount_queues(app, plugin):
    """A plugin's queue pages, at `/plugins/<name>/queue…` as its own endpoints (`web.queues`), after its own
    routes, so they run in the core's scope; they answer 404 while it's off. A plugin with queues and no page of its
    own at `/plugins/<name>/` gets one there that opens its first queue."""
    from flask import abort, redirect, url_for

    from ..web import queues as pages

    if not plugin.queues:
        return
    whos = {q.who for q in plugin.queues}
    _owners.setdefault(plugin.name, plugin.name)
    pages.mount(app, plugin.name, whos.pop() if len(whos) == 1 else "scan")
    if not _taken(app, f"/plugins/{plugin.name}/"):

        def home(name=plugin.name):
            if not state.enabled(name):
                abort(404)
            return redirect(url_for(f"{name}.queue"))

        app.add_url_rule(f"/plugins/{plugin.name}/", endpoint=f"{plugin.name}.queue_home", view_func=home, strict_slashes=False)


def _mount_blueprint(app, plugin):
    """Mount its pages at `/plugins/<name>/`. A route it writes as `/admin/users` is served at
    `/plugins/<name>/admin/users`, so it cannot take a core page. The prefix passed here replaces any prefix
    the blueprint set itself."""
    if plugin.blueprint is None:
        return
    blueprint = plugin.blueprint()
    if blueprint.name in app.blueprints:
        raise RuntimeError(f"The {plugin.name} plugin's pages are named {blueprint.name}, which is taken.")
    _owners[blueprint.name] = plugin.name
    app.register_blueprint(blueprint, url_prefix=f"/plugins/{plugin.name}")


def _mount_scripts(app, plugin):
    """Serve the scripts and the stylesheet its manifest names (`Plugin.scripts`, `Plugin.stylesheet`) from its package's
    `static/`, at `/plugins/<name>/static/<path>`, while it's on. Anything else there answers 404. Asked for by its
    current hash, a file is kept by the browser, as the core's are (`web.static_files`)."""
    from flask import abort, request, send_from_directory

    from ..web import static_files

    if not plugin.scripts and not plugin.stylesheet:
        return
    folder = plugin.root / "static"
    for path in plugin.scripts:
        if not path.endswith(".js") or ".." in path.split("/") or path.startswith("/") or not (folder / path).is_file():
            raise RuntimeError(f"The {plugin.name} plugin's script {path} isn't a .js file in its static folder.")
    if path := plugin.stylesheet:
        if not path.endswith(".css") or ".." in path.split("/") or path.startswith("/") or not (folder / path).is_file():
            raise RuntimeError(f"The {plugin.name} plugin's stylesheet {path} isn't a .css file in its static folder.")

    def serve(filename, name=plugin.name, allowed=frozenset(filter(None, (*plugin.scripts, plugin.stylesheet)))):
        if filename not in allowed or not state.enabled(name):
            abort(404)
        kind = "text/css" if filename.endswith(".css") else "text/javascript"
        response = send_from_directory(folder, filename, mimetype=kind, max_age=0)
        if request.args.get("v") == static_files.hash_of(folder / filename):
            static_files.keep(response)
        return response

    app.add_url_rule(f"/plugins/{plugin.name}/static/<path:filename>", endpoint=f"plugin_static.{plugin.name}", view_func=serve)


def script_url(plugin_name, path):
    """The address of one of a plugin's scripts, with a hash of its contents, so it changes when they do. Only a script
    its manifest names."""
    plugin = registry.available().get(plugin_name)
    if plugin is None or path not in plugin.scripts:
        raise ValueError(f"{plugin_name} has no script {path}")
    return _static_url(plugin, path)


def _static_url(plugin, path):
    from flask import url_for

    from ..web import static_files

    return url_for(f"plugin_static.{plugin.name}", filename=path, v=static_files.hash_of(plugin.root / "static" / path))


def stylesheets():
    """The addresses of the enabled plugins' stylesheets, for every page's head (`layout.html`), after the core's."""
    return [_static_url(plugin, plugin.stylesheet) for plugin in state.enabled_plugins() if plugin.stylesheet]


def _mount_redirects(app, plugin):
    """Old addresses that redirect to its own pages, while it's on. Refused when the path is already a page."""
    from flask import abort, redirect, request, url_for

    for n, (path, endpoint) in enumerate(plugin.redirects):
        if not endpoint.startswith(plugin.name + "."):
            raise RuntimeError(f"The {plugin.name} plugin's old address {path} has to open one of its own pages.")
        if not path.startswith("/") or path.startswith("/plugins/"):
            raise RuntimeError(f"The {plugin.name} plugin's old address {path} isn't one it can keep.")
        if _taken(app, path):
            raise RuntimeError(f"The {plugin.name} plugin can't use {path}: that address is already a page.")

        def go(endpoint=endpoint, name=plugin.name):
            if not state.enabled(name):
                abort(404)
            target = url_for(endpoint)
            if request.query_string:
                target = f"{target}?{request.query_string.decode()}"
            return redirect(target)

        app.add_url_rule(path, endpoint=f"legacy.{plugin.name}.{n}", view_func=go)


def _taken(app, path):
    return any(rule.rule == path and "GET" in (rule.methods or ()) for rule in app.url_map.iter_rules())


def _owner(endpoint):
    """The plugin an endpoint is of, or None for the core's."""
    group, _dot, last = endpoint.rpartition(".")
    if group == "plugin_static":
        return last
    if group.startswith("legacy."):
        return group.removeprefix("legacy.")
    return _owners.get(group)


def _refuse_overlapping_rules(app):
    """Two endpoints on one address: the first one registered would answer and the other would vanish. A plugin that
    repeats an address is left out; the core repeating its own is a mistake here."""
    seen = {}
    for rule in app.url_map.iter_rules():
        for method in rule.methods or ():
            if method in ("HEAD", "OPTIONS"):
                continue
            key = (rule.rule, method)
            other = seen.get(key)
            if other is not None and other != rule.endpoint:
                error = RuntimeError(f"{method} {rule.rule} is both {other} and {rule.endpoint}.")
                owner = _owner(rule.endpoint) or _owner(other)
                if owner is None:
                    raise error
                registry.fail(owner, error)
                continue
            seen[key] = rule.endpoint


def _scoped(name, view):
    from functools import wraps

    @wraps(view)
    def run(*args, **kwargs):
        with context(name).scope():
            return view(*args, **kwargs)

    return run
