"""What a queue's page, its panel on Library's Overview and its line on Plugins › Manage show. Reads: the queue's
row by primary key, the running job and the head (seeks on `ix_queue_jobs_queue`), the schedule by primary key;
the page's jobs are `store.page`'s, `store.failed`'s and `store.finished`'s, described by the queue's `describe` in
one call each; failed ones are counted no further than `store.FAILED_MAX`."""

from datetime import timedelta

from flask import current_app

from .. import schedule
from ..models import utcnow
from ..web.times import format_local, local, now as local_now, span, window_text
from . import FRONT, Shown, runner, store

STATES = {
    "working": (None, "on"),
    "paused": ("Paused", "warn"),
    "window": ("Waiting for tonight", "idle"),
    "watching": ("Waiting: someone’s watching", "idle"),
    "busy": ("Waiting: a backup is being restored", "idle"),
    "outage": ("Waiting: an outage is on", "idle"),
    "off": ("Off", "idle"),
    "empty": ("All caught up", "on"),
    "resting": ("Waiting to try again", "idle"),
    "waiting": ("Waiting its turn", "idle"),
    "unavailable": ("Not available on this server", "warn"),
    "libraries": ("Waiting for its libraries", "idle"),
    "no_worker": ("Not running on this server", "idle"),
}
# States that change by themselves, which the page's script refreshes (`queue.js`).
LIVE = ("working", "watching", "window", "paused", "busy", "outage", "empty", "resting", "waiting", "libraries")


def label(bound, state, failed=0):
    text, tone = STATES.get(state, (state.capitalize(), "idle"))
    if state == "empty" and failed:
        text, tone = "Nothing left to do", "warn"
    return (bound.spec.verb if state == "working" else text), tone


def failed_text(failed):
    """`3 failed`, or `100+ failed` where the count stops."""
    return f"{failed:,}{'+' if failed >= store.FAILED_MAX else ''} failed"


def tried_again(moment):
    """When something is tried again, with the day unless that's today."""
    today = local(moment).date() == local_now().date()
    return f"at {format_local(moment, 'time')}" if today else format_local(moment, "short")


def _detail(db, bound, state, s, now_local, failed=0):
    spec = bound.spec
    sched = schedule.load(db)
    window = window_text(sched)
    if state == "working":
        if spec.when == "anytime":
            return "One at a time"
        if sched.in_window(now_local):
            return f"Tonight’s window: {window}"
        return f"Outside the {window} window: nobody’s watching"
    if state == "paused":
        paused = s.paused or {}
        at = format_local(paused.get("at"), "time") if paused.get("at") else ""
        who = paused.get("name")
        by = f"By {who}{' at ' + at if at else ''} · " if who else ""
        return f"{by}nothing runs until it’s resumed"
    if state == "window":
        start = sched.next_start(now_local)
        return f"Runs {window} · starts in {span((start - now_local).total_seconds())}"
    if state == "watching":
        return f"Outside {window} it runs only once nothing has been played for 10 minutes"
    if state == "off":
        return spec.off_text if bound.enabled() else "Turned off in Plugins › Manage"
    if state == "empty":
        return failed_text(failed) if failed else spec.caught_up
    if state == "unavailable":
        return spec.unavailable
    if state == "libraries":
        from ..plugin_host import libraries

        return (libraries.waiting(bound.owner) or ("",))[0]
    if state == "resting":
        again = store.next_try(db, bound.key)
        if again is not None:
            return f"What failed is tried again {tried_again(again)}"
        return "What it needs is resting; it carries on by itself"
    if state == "waiting":
        from . import registry

        other = registry.get(s.waiting_for) if s.waiting_for else None
        return f"{other.spec.label} is running; this goes next" if other else "Another task is running; this goes next"
    if state == "no_worker":
        return f"This server runs no background jobs (SANJURO_NIGHTLY is off); `flask plugins run {bound.owner}` takes one turn"
    return ""


def weight_text(spec, weight):
    """A weight as the queue counts it: "3 h 20 min of video", "42 episodes"."""
    unit = spec.weight
    if unit.unit == "seconds":
        return f"{span(weight)} {unit.label}".strip()
    return f"{int(weight):,} {unit.label}".strip()


def _clear_in(db, spec, s, now_local):
    """How long the queue would take: at last night's pace, or with none yet, the queue's own estimate in the
    nightly window. Nothing for a queue that works any time or counts no weight."""
    if spec.when != "nightly" or not s.queued_weight or (not spec.weight.per_s and not s.last_night_weight):
        return None, ""
    _done, weight = store.last_night(s, now_local)
    if weight:
        per_night, how = weight, "at last night’s pace"
    else:
        per_night, how = (schedule.load(db).length_s() or 6 * 3600) * spec.weight.per_s, "estimated, in the nightly window"
    nights = s.queued_weight / per_night
    if nights < 1:
        return "tonight", how
    if nights < 14:
        n = round(nights)
        return f"~{n} night{'' if n == 1 else 's'}", how
    return f"~{round(nights / 7)} wk", how


def describe(db, bound, jobs):
    """`{job id: Shown}` for these jobs, from the queue's `describe`; a plain title for any it leaves out."""
    jobs = [j for j in jobs if j is not None]
    found = bound.call(bound.spec.describe, db, jobs) if jobs else {}
    noun = bound.spec.noun[0]
    return {j.id: (found or {}).get(j.id) or Shown(f"A {noun} no longer in the library") for j in jobs}


def outcome_text(bound, job):
    """What happened to a finished job: `(text, is a problem)`."""
    if bound.spec.outcome is not None:
        found = bound.call(bound.spec.outcome, job)
        if found is not None:
            return found
    if job.outcome == "done":
        return "Done", False
    if job.outcome == "failed":
        return f"failed: {job.detail or 'an error on the server'}", True
    if job.outcome == "gone":
        return f"skipped: {job.detail or 'no longer in the library'}", False
    return (f"{job.outcome}: {job.detail}" if job.detail else (job.outcome or "")), False


def reason_text(bound, job):
    labels = bound.spec.reason_labels()
    text = labels.get(job.reason, job.reason)
    tiers = bound.spec.tiers
    if job.reason not in FRONT and 0 < job.tier < len(tiers) and tiers[job.tier]:
        return f"{tiers[job.tier]} · {text}"
    return text


def overview(db, bound):
    """The status block's and the panel's data."""
    spec = bound.spec
    s = store.status(db, bound.key)
    state = runner.current_state(db, bound, s)
    now_local = runner.local_now()
    failed = store.failed_count(db, bound.key)
    text, tone = label(bound, state, failed)
    running = store.running(db, bound.key)
    head = store.page(db, bound.key, "queued", limit=1)
    head = head[0] if head else None
    # What "now" shows: the job running, or one stopped partway (it picks up there).
    now_job = running or (head if head is not None and head.checkpoint else None)
    shown = describe(db, bound, [now_job, head])
    now = None
    if now_job is not None:
        live = running is not None and s.job_id == now_job.id
        done, of = (s.progress_done, s.progress_of) if live else (now_job.done, now_job.of)
        now = {
            "job": now_job,
            "shown": shown[now_job.id],
            "running": running is not None and state == "working",
            "pct": min(100, int(done * 100 / of)) if of else 0,
            "done": done,
            "of": of,
            "note": s.progress_note if live else "",
            "reason": reason_text(bound, now_job),
        }
    last_done, last_weight = store.last_night(s, now_local)
    clear, clear_how = _clear_in(db, spec, s, now_local)
    walking = any(_walking(db, bound, w) for w in spec.walks)
    return {
        "key": bound.key,
        "owner": bound.owner,
        "name": spec.name,
        "spec": spec,
        "enabled": bound.enabled() and state != "off" and bool(runner.switch(db, bound)),
        "paused": bool(s.paused),
        "state": state,
        "label": text,
        "tone": tone,
        "detail": _detail(db, bound, state, s, now_local, failed),
        "queued": s.queued,
        "queued_weight": weight_text(spec, s.queued_weight) if s.queued_weight else "",
        "held": s.held,
        "failed": failed,
        "last_done": last_done,
        "last_weight": weight_text(spec, last_weight) if last_weight else "",
        "clear_in": clear,
        "clear_how": clear_how,
        "nightly": spec.when == "nightly",
        "walking": walking,
        "now": now,
        "next": shown[head.id] if head is not None and head is not now_job and (now_job is None or head.id != now_job.id) else None,
        "live": state in LIVE,
        "worker": bool(current_app.config.get("NIGHTLY")),
    }


def _walking(db, bound, walk):
    from . import walks

    return walks.state(db, bound.key, walk)[0] and walk.every != "night"


def status_line(db, bound):
    """Plugins › Manage's line for a queue: what's in it and what it's doing, and a warning when this server can't
    do its work."""
    spec = bound.spec
    s = store.status(db, bound.key)
    state = runner.current_state(db, bound, s)
    text, _tone = label(bound, state, store.failed_count(db, bound.key))
    one, many = spec.noun
    parts = [f"{s.queued:,} {one if s.queued == 1 else many} in the queue" if s.queued else "Nothing in the queue"]
    if s.held:
        parts.append(f"{s.held:,} waiting for someone")
    if state == "unavailable":
        return " · ".join(parts), spec.unavailable or "it can’t run on this server"
    return " · ".join(parts + [text]), None


def failed_rows(db, bound, limit=20):
    """The newest jobs that failed every attempt: `(job, Shown, why, when it's queued again)`."""
    jobs = store.failed(db, bound.key, limit)
    shown = describe(db, bound, jobs)
    days = timedelta(days=bound.spec.retry_failed_days)
    return [(j, shown[j.id], outcome_text(bound, j)[0], format_local(j.finished_at + days, "date")) for j in jobs]


def recent_rows(db, bound, limit=20):
    jobs = store.finished(db, bound.key, limit)
    shown = describe(db, bound, jobs)
    return [(j, shown[j.id], *outcome_text(bound, j)) for j in jobs]


def queued_rows(db, bound, after=None, limit=None):
    """A page of Up next: `(rows, more)`, each row `(job, Shown, reason text, note)`."""
    limit = limit or store.PAGE
    jobs = store.page(db, bound.key, "queued", after=after, limit=limit + 1)
    more = len(jobs) > limit
    jobs = jobs[:limit]
    shown = describe(db, bound, jobs)
    return [(j, shown[j.id], reason_text(bound, j), _note(j, shown[j.id])) for j in jobs], more


def _note(job, shown):
    parts = [shown.note] if shown.note else []
    if job.of and job.done and job.checkpoint:
        parts.append(f"stopped at {int(job.done * 100 / job.of)}%, picks up there")
    if job.retry_at is not None and job.retry_at > utcnow():
        if job.attempts:
            parts.append(f"failed: {job.detail or 'an error on the server'}")
        parts.append(f"tries again {tried_again(job.retry_at)}")
    return " · ".join(parts)
