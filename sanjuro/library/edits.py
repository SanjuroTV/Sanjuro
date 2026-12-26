"""Edits to many videos at once: their records, background runs, and undo.

Every edit to several videos gets an `edit_runs` row. Small ones are applied in the request and recorded as
finished; large ones run in a background thread in batches, one at a time (the unique `active` column).
Each batch is its own write transaction with its progress in the same transaction, so a run that stops part
way says exactly how far it got.

A `Change` is what the editor asked for (read from its form by `web.manage.metadata.read_change`); `apply_bulk`
applies one to a batch of videos, through `meta`. Before a video changes, its old values go into `edit_undo`, so the edit can be undone: Undo puts them back,
in the request or, for a large edit, as a background run of its own.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from .. import runs
from ..db import engine, write_transaction
from ..models import EditRun, EditUndo, utcnow
from . import genres, loaders, meta, review

BATCH = 200
# Undo is offered on the list for this long after an edit.
UNDO_FOR = timedelta(days=1)


class EditBusy(Exception):
    pass


class CannotUndo(Exception):
    pass


@dataclass(frozen=True)
class RunStatus:
    id: int
    state: str
    active: bool
    started_at: datetime
    finished_at: datetime | None
    started_by: int | None
    summary: str
    total: int
    done: int
    changed: int
    back: str | None
    error: str | None
    undone_by: int | None
    undo_of: int | None
    # What `total` counts: "videos", or "records" for a genre change (`library.genres`), which
    # has no undo. Runs from before metadata was kept on videos may have deleted unlinked records ("unlinked").
    unit: str = "videos"
    # What `changed` counts them as: "changed", or "deleted" (those).
    verb: str = "changed"

    @property
    def undoable(self):
        return (
            self.unit == "videos" and not self.active and self.undone_by is None and self.undo_of is None
            and self.changed > 0
        )  # fmt: skip


def _unit(plan):
    """What a run's total counts: videos (undone in Manage), records (genre changes, and deleting unlinked records once) or
    entries (adding to a collection, `web.browse.select`, which has its own Undo)."""
    if "genre" in plan or "unlinked" in plan:
        return "records"
    return "entries" if "collection_add" in plan else "videos"


def _status(run):
    return RunStatus(
        id=run.id, state=run.state, active=run.active is not None, started_at=run.started_at,
        finished_at=run.finished_at, started_by=run.started_by, summary=run.summary, total=run.total,
        done=run.done, changed=run.changed, back=run.back, error=run.error, undone_by=run.undone_by,
        undo_of=run.undo_of, unit=_unit(run.plan or {}), verb="deleted" if "unlinked" in (run.plan or {}) else "changed",
    )  # fmt: skip


def reap_stale():
    """Mark a running edit that stopped reporting as interrupted, freeing the slot."""
    runs.reap_stale(EditRun)


def get(run_id):
    reap_stale()
    with Session(engine()) as read:
        run = read.get(EditRun, run_id)
        return _status(run) if run is not None else None


def latest_for(db, user_id):
    """The newest edit, if it's this person's and can still be undone: `max(id)`, then one row."""
    run_id = db.scalar(select(func.max(EditRun.id)))
    run = db.get(EditRun, run_id) if run_id is not None else None
    if run is None or run.started_by != user_id or run.finished_at is None or run.finished_at < utcnow() - UNDO_FOR:
        return None
    status = _status(run)
    return status if status.undoable else None


# Recording


def record(db, user_id, ids, change, back, summary):
    """A finished-to-be run for an edit applied in this write transaction. Returns its id."""
    now = utcnow()
    run = EditRun(
        state="running", active=None, started_at=now, heartbeat_at=now, started_by=user_id, summary=summary,
        plan={"ids": [], "change": change.to_json()}, total=len(ids), done=0, changed=0, back=back,
    )  # fmt: skip
    db.add(run)
    db.flush()
    return run.id


def finished(db, run_id, changed):
    run = db.get(EditRun, run_id)
    run.state, run.done, run.changed, run.finished_at = "finished", run.total, changed, utcnow()


def remember(db, run_id, video_id, before):
    """Keep a video's values before this run first changed it. A later batch never overwrites them."""
    db.execute(sqlite_insert(EditUndo).values(run_id=run_id, video_id=video_id, before=before).on_conflict_do_nothing())


# The change itself, and applying it


STRIP_NUMBER = r"^\s*\d+\s*[-–.:)]\s*"


@dataclass
class Change:
    """One edit to several videos: field ops, column values, titles and the review flag. JSON for background runs."""

    ops: dict = field(default_factory=dict)  # key -> {"set": [values]} or {"add": [...], "remove": [casefolded]}
    columns: dict = field(default_factory=dict)  # kind, year, series, season_no, description
    reviewed: bool = False
    title: dict | None = None  # {"mode", "find", "replace"}
    skip_titles: list = field(default_factory=list)  # video ids whose title is left alone

    def __bool__(self):
        return bool(self.ops or self.columns or self.reviewed or self.title)

    def to_json(self):
        return {"ops": self.ops, "columns": self.columns, "reviewed": self.reviewed, "title": self.title, "skip_titles": self.skip_titles}

    @classmethod
    def from_json(cls, data):
        return cls(**data)

    def new_title(self, title):
        """The title after find and replace, or None when it doesn't change (or would be empty)."""
        if not self.title:
            return None
        mode, find, replace = self.title["mode"], self.title.get("find", ""), self.title.get("replace", "")
        if mode == "strip_number":
            changed = re.sub(STRIP_NUMBER, "", title, count=1)
        elif mode == "regex":
            changed = re.sub(find, replace, title)
        else:
            changed = title.replace(find, replace)
        changed = meta.clean_text(changed)
        return changed if changed and changed != title else None

    def changes_for(self, video, have):
        """`apply_changes` input for one video, given its current values: only what differs."""
        changes = {}
        for key, value in self.columns.items():
            current = video.series.title if key == "series" and video.series else (None if key == "series" else getattr(video, key))
            if key == "series":
                current = current or ""
            if current != value:
                changes[key] = value
        for key, op in self.ops.items():
            current = have.get(key, [])
            if "set" in op:
                wanted = op["set"]
            else:
                remove = set(op.get("remove", []))
                wanted = [v for v in current if v.casefold() not in remove]
                held = {v.casefold() for v in wanted}
                wanted += [v for v in op.get("add", []) if v.casefold() not in held]
            if [v.casefold() for v in wanted] != [v.casefold() for v in current] or wanted != current and "set" in op:
                changes[key] = wanted
        if video.id not in self.skip_titles:
            title = self.new_title(video.title)
            if title is not None:
                changes["title"] = title
        return changes


def before_of(video, have, changes, groups):
    """What Undo needs to put back: the old value of everything this change touches, and the review groups a
    video marked reviewed was in."""
    before = {"columns": {}, "fields": {}}
    for key in changes:
        if key == "series":
            before["columns"]["series"] = video.series.title if video.series else ""
        elif key in meta.COLUMN_KEYS:
            before["columns"][key] = getattr(video, key)
        else:
            before["fields"][key] = have.get(key, [])
    if groups:
        before["review"] = {"groups": [review.key_of(g) for g in groups]}
    return before


def apply_bulk(db, ids, change, run_id=None):
    """Apply a change to these videos in the caller's write transaction. Returns how many changed.

    With `run_id`, each changed video's old values are kept in `edit_undo` first.
    """
    videos = loaders.load_videos(db, ids)
    current = meta.values_of(db, ids)
    series = {s.id: s for s in loaders.load_series(db, {v.series_id for v in videos if v.series_id})}
    # The review groups of the videos being marked reviewed: one `ix_review_items_video` read.
    groups = review.groups_of(db, ids) if change.reviewed else {}
    changed = 0
    for video in videos:
        if video.series_id in series:
            set_committed_value(video, "series", series[video.series_id])
        changes = change.changes_for(video, current[video.id])
        reviewing = groups.get(video.id, [])
        if run_id is not None and (changes or reviewing):
            remember(db, run_id, video.id, before_of(video, current[video.id], changes, reviewing))
        touched = meta.apply_changes(db, video, changes) if changes else False
        changed += bool(touched or reviewing)
    if groups:
        review.clear(db, list(groups))
    return changed


# Running in the background


def _claim(user_id, summary, plan, total, back, undo_of=None):
    try:
        return runs.claim(
            "edit",
            "Another edit to many videos is still running. Try again when it’s done.",
            {"started_by": user_id, "summary": summary, "plan": plan, "total": total, "done": 0, "changed": 0,
             "back": back, "undo_of": undo_of},
        )  # fmt: skip
    except runs.Busy as error:
        raise EditBusy(str(error)) from None


# What does each kind of edit (its plan's `kind`): `job(run_id)`, which reads the rest of the plan from the run.
# They're registered as the app is made.
JOBS = {}


def job(kind):
    """Register the function that does a kind of edit."""

    def register(fn):
        JOBS[kind] = fn
        return fn

    return register


@runs.work("edit")
def _work(app, run_id):
    try:
        with Session(engine()) as read:
            kind = read.get(EditRun, run_id).plan.get("kind")
        if kind not in JOBS:
            raise LookupError(f"this server doesn’t know how to do this kind of edit ({kind}).")
        JOBS[kind](run_id)
    except Exception as error:  # noqa: BLE001  (any failure ends the run and is shown on its page)
        current_app.logger.exception("Edit run %s failed", run_id)
        _finish(run_id, error=f"Stopped: {error}")
        return
    _finish(run_id)


def start(app, user_id, ids, change, back, summary=""):
    """Record the edit and start applying it. Returns the run id; raises EditBusy if one is running."""
    run_id = _claim(user_id, summary or f"{len(ids):,} videos", {"kind": "change", "ids": list(ids), "change": change.to_json()}, len(ids), back)
    runs.launch("edit", run_id)
    return run_id


def start_job(kind, user_id, summary, plan, total, back):
    """Start another kind of edit as a background run, one at a time with the others: the job registered for it
    (`job`) does the work, reporting with `progress`. Returns the run id; raises EditBusy."""
    run_id = _claim(user_id, summary, {"kind": kind, **plan}, total, back)
    runs.launch("edit", run_id)
    return run_id


def progress(db, run_id, done, changed):
    """Add a batch's counts to a run. False when the run has stopped, so the job should too."""
    return _progress(db, run_id, done, changed)


def _progress(db, run_id, done, changed):
    run = db.get(EditRun, run_id)
    if run.state != "running":
        return False
    run.done += done
    run.changed += changed
    run.heartbeat_at = utcnow()
    return True


@job("change")
def _apply_run(run_id):
    with Session(engine()) as read:
        plan = read.get(EditRun, run_id).plan
    ids, change = plan["ids"], Change.from_json(plan["change"])
    for start in range(0, len(ids), BATCH):
        chunk = ids[start : start + BATCH]
        with write_transaction() as db:
            changed = apply_bulk(db, chunk, change, run_id)
            if not _progress(db, run_id, len(chunk), changed):
                return


def _finish(run_id, *, error=None):
    with write_transaction() as db:
        run = db.get(EditRun, run_id)
        if not runs.end(run, "failed" if error else "finished", error):
            return
        if run.undo_of is not None and not error:
            db.get(EditRun, run.undo_of).undone_by = run.id


# Undo


def _undo_rows(db, run_id, after_video, limit):
    """The next batch of a run's undo rows: the `(run_id, video_id)` primary-key range."""
    return list(
        db.scalars(
            select(EditUndo)
            .where(EditUndo.run_id == run_id, EditUndo.video_id > after_video)
            .order_by(EditUndo.video_id)
            .limit(limit)
        )
    )


def _restore(db, rows):
    """Put back each video's old values. Returns how many changed."""
    videos = {v.id: v for v in loaders.load_videos(db, [row.video_id for row in rows])}
    changed = 0
    for row in rows:
        video = videos.get(row.video_id)
        if video is None:
            continue
        before = row.before
        changes = dict(before.get("columns", {}))
        changes.update(before.get("fields", {}))
        # A genre since removed or renamed waits in Unmapped rather than stopping the undo.
        touched = meta.apply_changes(db, video, changes, source="undo") if changes else False
        was = before.get("review")
        if was is not None:
            review.restore(db, video, _groups_before(was))
            touched = True
        changed += bool(touched)
    return changed


def _groups_before(was):
    """The groups an undo puts a video back in. Runs from before groups kept `path_hints` and `review_note`."""
    if "groups" in was:
        return was["groups"]
    keys = [{"kind": review.FOLDER, "name": h.get("name", ""), "folder": h.get("folder", "")} for h in was.get("path_hints") or []]
    if was.get("review_note") in (review.CHANGED, review.AMBIGUOUS):
        keys.append({"kind": was["review_note"]})
    return keys or [{"kind": review.RESTORED}]


def undo_count(db, run_id):
    return db.scalar(select(func.count()).select_from(EditUndo).where(EditUndo.run_id == run_id))


def undo(app, user_id, run_id, quick_limit):
    """Undo a run: in this request when it changed few videos, else in the background.

    Returns `(new run id, ran in the background)`. Raises CannotUndo or EditBusy.
    """
    with Session(engine()) as read:
        run = read.get(EditRun, run_id)
        if run is None:
            raise CannotUndo("There’s no such edit.")
        status = _status(run)
        total = undo_count(read, run_id)
    if not status.undoable or not total:
        raise CannotUndo("This edit can’t be undone: it’s running, already undone, or an undo itself.")
    summary = f"Undo: {status.summary}"
    if total > quick_limit:
        new_id = _claim(user_id, summary, {"kind": "undo", "undo_of": run_id}, total, status.back, undo_of=run_id)
        runs.launch("edit", new_id)
        return new_id, True
    with write_transaction() as db:
        now = utcnow()
        new = EditRun(
            state="finished", active=None, started_at=now, finished_at=now, heartbeat_at=now, started_by=user_id,
            summary=summary, plan={"undo_of": run_id}, total=total, done=total, changed=0, back=status.back, undo_of=run_id,
        )  # fmt: skip
        db.add(new)
        db.flush()
        new.changed = _restore(db, _undo_rows(db, run_id, 0, total))
        db.get(EditRun, run_id).undone_by = new.id
        return new.id, False


@job("undo")
def _undo_run(run_id):
    with Session(engine()) as read:
        original = read.get(EditRun, run_id).plan["undo_of"]
    last = 0
    while True:
        with write_transaction() as db:
            rows = _undo_rows(db, original, last, BATCH)
            if not rows:
                return
            last = rows[-1].video_id
            if not _progress(db, run_id, len(rows), _restore(db, rows)):
                return


# Genres


@job("genre")
def _genre_run(run_id):
    """Merging or removing a genre, or mapping a term, a batch at a time (`genres.apply_batch`)."""
    with Session(engine()) as read:
        plan = read.get(EditRun, run_id).plan["genre"]
    while True:
        with write_transaction() as db:
            done, changed, finished = genres.apply_batch(db, plan)
            if not progress(db, run_id, done, changed) or finished:
                return
