"""A queue's pages, the core's for every queue (`sanjuro.queues`): under its owner's address,
`/plugins/<name>/queue` (its first queue) or `/plugins/<name>/queue/<queue>`, with the live status, the panel on
Library's Overview, Pause and Resume, Move to front and Run again. Endpoints are the owner's (`<name>.queue`,
`<name>.queue_live`, …), so its sidebar item can name them and they answer 404 while it's off.

Who may open them is the queue's `who` (`scan`, `edit` or `admin`); its settings stay its owner's page. Reads:
`queues.pages`, and the jobs a form names by primary key.
"""

from functools import wraps

from flask import abort, flash, g, redirect, render_template, request, url_for
from markupsafe import Markup

from ..db import get_db, write_transaction
from ..auth import accounts
from ..models import utcnow
from ..queues import pages, registry, runner, store
from .common import editor_required, scanner_required, superuser_required
from .times import span
from .util import safe_next

GUARDS = {"scan": scanner_required, "edit": editor_required, "admin": superuser_required}
RECENT = 20
ENDPOINTS = ("queue", "queue_live", "queue_panel", "queue_pause", "queue_resume", "queue_front", "queue_again")


def _bound(owner, queue):
    found = registry.of(owner)
    if not found:
        abort(404)
    if queue is None:
        return found[0]
    for bound in found:
        if bound.spec.name == queue:
            return bound
    abort(404)


def _args(bound):
    """The URL arguments of a queue's pages: none for its owner's first queue."""
    return {} if registry.of(bound.owner)[0].key == bound.key else {"queue": bound.spec.name}


def url(bound, endpoint="queue", **values):
    return url_for(f"{bound.owner}.{endpoint}", **_args(bound), **values) if endpoint == "queue" else url_for(
        f"{bound.owner}.{endpoint}", queue=bound.spec.name, **values
    )


def _tabs(bound):
    """The owner's queues, then its Settings (admins), as the page's tabs."""
    from ..plugin_host import registry as plugins

    owned = registry.of(bound.owner)
    tabs = [(url(b), "Queue" if len(owned) == 1 else b.spec.label, b.key == bound.key) for b in owned]
    plugin = plugins.available().get(bound.owner)
    if plugin is not None and plugin.settings_page and g.principal.is_superuser:
        tabs.append((url_for(plugin.settings_page), "Settings", False))
    return tabs


def _after(text):
    rank, _, job_id = (text or "").partition("_")
    try:
        return float(rank), int(job_id)
    except ValueError:
        return None


def page(owner, queue=None):
    db = get_db()
    bound = _bound(owner, queue)
    after = _after(request.args.get("after"))
    start = max(1, request.args.get("from", 1, type=int)) if after is not None else 1
    rows, more = pages.queued_rows(db, bound, after)
    first = after is None
    held = store.page(db, bound.key, "held") if first else []
    held_shown = pages.describe(db, bound, held)
    parts = {"top": [], "held": []}
    for part in bound.spec.parts:
        jobs = held if part.where == "held" else []
        values = bound.call(part.data, db, jobs) if part.data else {}
        if values is not None:
            parts[part.where].append(Markup(bound.context().render(part.template, jobs=jobs, shown=held_shown, queue_url=url(bound), **values)))
    last = rows[-1][0] if rows else None
    return render_template(
        "queues/page.html",
        o=pages.overview(db, bound),
        tabs=_tabs(bound),
        rows=rows,
        start=start,
        first_page=first,
        more_url=url(bound, after=f"{last.rank!r}_{last.id}", **{"from": start + len(rows)}) if more else None,
        start_url=url(bound),
        failed=pages.failed_rows(db, bound, RECENT) if first else [],
        recent=pages.recent_rows(db, bound, RECENT) if first else [],
        held=held,
        held_shown=held_shown,
        parts=parts,
        urls=_urls(bound),
        span=span,
        failed_max=store.FAILED_MAX,
        page_size=store.PAGE,
    )


def _urls(bound):
    return {
        "page": url(bound),
        "live": url(bound, "queue_live"),
        "panel": url(bound, "queue_panel"),
        "pause": url(bound, "queue_pause"),
        "resume": url(bound, "queue_resume"),
        "front": lambda job_id: url(bound, "queue_front", job_id=job_id),
        "again": lambda job_id: url(bound, "queue_again", job_id=job_id),
    }


def live(owner, queue):
    """The status and the now-working block alone, for the page's script to refresh."""
    bound = _bound(owner, queue)
    return render_template("queues/_live.html", o=pages.overview(get_db(), bound), urls=_urls(bound))


def panel(owner, queue):
    bound = _bound(owner, queue)
    return render_template("queues/_panel.html", o=pages.overview(get_db(), bound), urls=_urls(bound))


def _back(bound):
    return safe_next(request.form.get("next")) or url(bound)


def pause(owner, queue):
    bound = _bound(owner, queue)
    get_db().rollback()
    with write_transaction() as db:
        by = {"by": g.user.id, "name": accounts.label(db, g.user.id), "at": utcnow().isoformat() + "+00:00"}
        store.set_paused(db, bound.key, by)
    flash(f"{bound.spec.label} paused. What was running picks up where it stopped when it’s resumed.")
    return redirect(_back(bound))


def resume(owner, queue):
    bound = _bound(owner, queue)
    get_db().rollback()
    with write_transaction() as db:
        store.set_paused(db, bound.key, None)
    runner.wake(bound.key)
    flash(f"{bound.spec.label} resumed.")
    return redirect(_back(bound))


def front(owner, queue, job_id):
    bound = _bound(owner, queue)
    get_db().rollback()
    with write_transaction() as db:
        moved = store.to_front(db, bound.key, job_id, g.user.id)
    if moved:
        runner.wake(bound.key)
    if request.headers.get("X-Requested-With") == "fetch":
        return ("", 204) if moved else abort(409)
    if not moved:
        flash("That isn’t waiting in the queue any more.")
    return redirect(_back(bound) if request.form.get("next") else url(bound) + "#next")


def again(owner, queue, job_id):
    bound = _bound(owner, queue)
    get_db().rollback()
    with write_transaction() as db:
        queued = store.again(db, bound.key, job_id, g.user.id)
    if queued:
        runner.wake(bound.key)
    flash("It goes first in the queue." if queued else "That can’t be run again now.")
    return redirect(_back(bound))


VIEWS = {
    "queue": (page, ("GET",), ("", "/<queue>")),
    "queue_live": (live, ("GET",), ("/<queue>/live",)),
    "queue_panel": (panel, ("GET",), ("/<queue>/panel",)),
    "queue_pause": (pause, ("POST",), ("/<queue>/pause",)),
    "queue_resume": (resume, ("POST",), ("/<queue>/resume",)),
    "queue_front": (front, ("POST",), ("/<queue>/jobs/<int:job_id>/front",)),
    "queue_again": (again, ("POST",), ("/<queue>/jobs/<int:job_id>/again",)),
}


def mount(app, owner, who):
    """Put a queue owner's pages at `/plugins/<owner>/queue…`, as its endpoints, for those `who` may."""
    guard = GUARDS.get(who, scanner_required)
    for endpoint, (view, methods, paths) in VIEWS.items():

        def bound_view(*args, _view=view, **kwargs):
            return _view(owner, *args, **kwargs)

        wrapped = guard(wraps(view)(bound_view))
        for path in paths:
            app.add_url_rule(
                f"/plugins/{owner}/queue{path}", endpoint=f"{owner}.{endpoint}", view_func=wrapped, methods=list(methods),
                **({"defaults": {"queue": None}} if path == "" else {}),
            )  # fmt: skip


def panels():
    """The Overview's panels of the queues that have one (`Queue.overview`), for those with `library.scan`, while
    their owners are on."""
    db = get_db()
    found = []
    for bound in registry.every().values():
        if bound.spec.overview and bound.enabled():
            found.append(Markup(render_template("queues/_panel.html", o=pages.overview(db, bound), urls=_urls(bound))))
    return found
