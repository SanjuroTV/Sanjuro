"""Library → Plugins → Manage, its **Browse** tab: the plugins that can be installed, from this server's copy of the
directory (`plugin_host.directory`), with those whose code is already here. Superusers only.

Reads no table for the list: it's held in memory, and searched and paged there (at most 5 MB, an entry per plugin). What's
installed is in memory too (`plugin_host.state`). The one that's being installed is a seek on `plugin_runs`' unique
`active` index, and the switch is one setting.
"""

from types import SimpleNamespace

from flask import current_app, flash, g, redirect, render_template, request, url_for

from ... import runs
from ...db import get_db, write_transaction
from ...models import PluginRun
from ...plugin_host import directory, fetching, lifecycle, packages, registry, state
from ..common import admin_bp, superuser_required
from ..util import saved

PER_PAGE = 24


def _here(name, plugin):
    """One whose code is already on this server: from a folder someone works on it in, or a file."""
    return SimpleNamespace(
        name=name, label=plugin.label, description=plugin.description, publisher="",
        ours=False, version=plugin.version, license=plugin.license, homepage="", listed=False, sha256="", why="", notices=[],
        uses=[(item.group, item.text) for item in plugin.access()],
    )  # fmt: skip


def _listed(plugin):
    release = plugin.usable
    shown = release or plugin.releases[0]
    return SimpleNamespace(
        name=plugin.name, label=plugin.label, description=plugin.description, publisher=plugin.publisher, ours=plugin.ours,
        version=shown.version, license=shown.said.get("license", "") if release else plugin.license, homepage=plugin.homepage,
        listed=True, sha256=release.sha256 if release else "", why="" if release else plugin.why,
        uses=[(item["group"], item["text"]) for item in release.said["access"]] if release else [],
        notices=plugin.notices_of(shown.version),
    )  # fmt: skip


def directory_shown():
    """What both tabs say of the list: when it was last had (`checked`, None before there's one), whether this process is
    asking for the first one now, and what was wrong the last time."""
    asking, copy = directory.asking(), directory.copy()  # in this order: one that ends in between has left its copy
    asking = asking and copy is None
    return {
        "checked": copy.checked if copy is not None else None,
        "asking": asking,
        "problem": "" if asking else directory.problem(),
    }


def _back():
    """The tab a form was on."""
    return url_for("admin.plugins_page" if request.form.get("back") == "installed" else "admin.browse_plugins")


def _every(copy, updates):
    """Every plugin there is, by label, each with where it stands: `can` be installed, is `installed` (and has a `newer` version), or
    neither (`why`)."""
    root, found = current_app.config["PLUGIN_CODE"], {}
    if copy is not None:
        found = {name: _listed(p) for name, p in copy.directory.plugins.items() if p.releases}
    for name, plugin in registry.available().items():
        # Not one just uninstalled, whose code this process still has until it's replaced; the list may have it.
        if not registry.installed_here(name) or (packages.current(root, name) and name not in found):
            found[name] = _here(name, plugin)
    waiting = {u.name for u in updates}
    for name, p in found.items():
        p.newer = name in waiting
        p.again = state.status(name) == state.MISSING
        p.installed = state.installed(name) and not p.again
        p.can = not p.installed and not p.why
    return sorted(found.values(), key=lambda p: (p.label.casefold(), p.name))


@admin_bp.get("/admin/plugins/browse")
@superuser_required
def browse_plugins():
    db = get_db()
    directory.ask_if_old(db)
    updates = fetching.updates()
    every = _every(directory.copy(), updates)
    words = " ".join(request.args.get("q", "").split())[:100]
    found = directory.search(every, words)
    pages = max(1, -(-len(found) // PER_PAGE))
    page = min(max(request.args.get("page", 1, type=int), 1), pages)
    active = runs.active_id(db, PluginRun)
    items = db.get(PluginRun, active).items if active is not None else []
    return render_template(
        "admin/browse_plugins.html",
        plugins=found[(page - 1) * PER_PAGE : page * PER_PAGE],
        total=len(found),
        first=(page - 1) * PER_PAGE + 1,
        page=page,
        pages=pages,
        words=words,
        install=request.args.get("install"),
        installing={i["name"]: "Updating…" if i["before"] else "Installing…" for i in items},
        updates=updates,
        list=directory_shown(),
        automatic=directory.automatic(db),
    )


@admin_bp.post("/admin/plugins/browse/install/<name>")
@superuser_required
def install_listed(name):
    try:
        run_id = fetching.start({name: request.form.get("sha256", "")}, user_id=g.user.id)
    except (lifecycle.PluginError, runs.Busy) as error:
        flash(str(error))
        return redirect(url_for("admin.browse_plugins"))
    return redirect(url_for("admin.plugins_page", run=run_id))


@admin_bp.post("/admin/plugins/browse/check")
@superuser_required
def check_directory():
    """Ask for the list now: someone pressed the button, so this waits for the answer."""
    get_db().rollback()
    if not directory.refresh():  # else the page says why
        flash("Checked for updates.")
    return redirect(_back())


@admin_bp.post("/admin/plugins/browse/automatic")
@superuser_required
def directory_automatic():
    get_db().rollback()
    with write_transaction() as db:
        directory.set_automatic(db, request.form.get("automatic") == "1")
    return saved(_back())
