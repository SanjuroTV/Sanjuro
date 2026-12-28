"""A plugin that uses every part of the plugin API, for the tests: a note per video it heard about, its page and
settings in Library, a panel on a video's edit page, a line on the watch page, its part of a backup, a service,
and a queue (with a walk) that notes each video it's given. It imports only `sanjuro.plugin_api`, as a real one
must."""

from flask import Blueprint, redirect, request, url_for
from sqlalchemy import Integer, String, func, select
from sqlalchemy.orm import Mapped, mapped_column

from sanjuro.plugin_api import BackupSection, Change, Event, NavItem, Plugin, Queue, Read, Reason, Scan, Service, Slot, Walk, context
from sanjuro.plugin_api.models import Base, Video
from sanjuro.plugin_api.queue import Done, Item, Shown
from sanjuro.plugin_api.web import editor_required, render_template, superuser_required

NAME = "example"


class Note(Base):
    __tablename__ = "example_notes"

    video_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(String(200))


def _noted(ctx, db, video_ids=(), video_id=None, series_id=None):
    ids = list(video_ids) + ([video_id] if video_id else [])
    if not ids:
        return
    titles = dict(db.execute(select(Video.id, Video.title).where(Video.id.in_(ids))).all())
    for vid in ids:
        if db.get(Note, vid) is None:
            db.add(Note(video_id=vid, text=f"heard of {titles.get(vid, '?')}"))
    db.flush()


def _watch(ctx, db, video):
    note = db.get(Note, video.id)
    return {"example_note": note.text if note else None}


def _video_panel(ctx, db, video):
    note = db.get(Note, video.id)
    return {"note": note.text if note else "nothing yet"}


def _form_fields(ctx, db, video, form=None):
    note = db.get(Note, video.id)
    return {"note": (form or {}).get("example_note", note.text if note else "")}


def _overview(ctx, db):
    return {"count": db.scalar(select(func.count()).select_from(Note))}


def _before(ctx, db, videos):
    return dict(db.execute(select(Video.id, Video.title).where(Video.id.in_([v.id for v in videos]))).all())


def _after(ctx, db, videos, before, form):
    titles = dict(db.execute(select(Video.id, Video.title).where(Video.id.in_(list(before)))).all())
    for vid, title in titles.items():
        note = db.get(Note, vid) or Note(video_id=vid, text="")
        if form is not None and "example_note" in form:
            note.text = form["example_note"]
        elif title != before[vid]:
            note.text = f"renamed from {before[vid]}"
        db.add(note)
    db.flush()


def _status(ctx, db):
    return f"{db.scalar(select(func.count()).select_from(Note)):,} notes", None


def _export(ctx, db, out):
    notes = [{"video_id": n.video_id, "text": n.text} for n in db.scalars(select(Note).order_by(Note.video_id))]
    out.json("notes.json", notes)
    return {"notes": len(notes)}


def _replace(ctx, db, section):
    notes = section.json("notes.json", [])
    for entry in notes:
        db.add(Note(video_id=entry["video_id"], text=entry["text"]))
    db.flush()
    return {"notes": len(notes)}


def _step(app):
    return 3600


# The queue: a test sets `BEHAVIOUR` to have `process` return something else, or raise.
BEHAVIOUR = {}


def _process(ctx, job, run):
    behaviour = BEHAVIOUR.get(job.subject)
    if callable(behaviour):
        return behaviour(ctx, job, run)
    with ctx.write() as db:
        note = db.get(Note, job.subject) or Note(video_id=job.subject, text="")
        note.text = f"processed for {job.reason}"
        db.add(note)
    return Done(result={"noted": True})


def _describe(ctx, db, jobs):
    titles = dict(db.execute(select(Video.id, Video.title).where(Video.id.in_([j.subject for j in jobs]))).all())
    return {j.id: Shown(titles[j.subject], note="a video") for j in jobs if j.subject in titles}


def _walk_rows(ctx, db, ids):
    return [Item(i, "library") for i in ids]


QUEUE = Queue(
    name="notes",
    label="Notes",
    verb="Noting",
    description="Notes each video it's given.",
    subjects=("video",),
    process=_process,
    describe=_describe,
    reasons=(Reason("watching", "Someone’s watching", "watching", fades_to="library", after_days=30), Reason("new", "New", "new"), Reason("library", "Library")),
    tiers=("", "Other video"),
    when="anytime",
    attempts=2,
    backoff_s=(60,),
    walks=(Walk("library", "videos", "walk", _walk_rows, batch=2, per_turn=2, every="asked"),),
    noun=("video", "videos"),
    who="edit",
)


def _blueprint():
    bp = Blueprint("example", __name__)

    @bp.get("/", strict_slashes=False)
    @editor_required
    def page():
        with context(NAME).read() as db:
            notes = list(db.scalars(select(Note).order_by(Note.video_id).limit(50)))
        return render_template("example/page.html", notes=notes)

    @bp.route("/settings", methods=["GET", "POST"])
    @superuser_required
    def settings():
        ctx = context(NAME)
        if request.method == "POST":
            with ctx.write() as db:
                ctx.settings.set(db, "greeting", request.form.get("greeting", ""))
            return redirect(url_for("example.settings"))
        with ctx.read() as db:
            greeting = ctx.settings.get(db, "greeting", "")
        return render_template("example/settings.html", greeting=greeting)

    return bp


PLUGIN = Plugin(
    name=NAME,
    label="Example",
    version="1",
    description="Keeps a note about each video it hears of.",
    license="Apache-2.0",
    package=__name__,
    tables=("example_notes",),
    reads=(Read("videos", "the title of each video it notes", columns=("id", "title")),),
    scans=(Scan("walk", "videos", "noting every video when asked, two at a time", "2026-12-10"),),
    queues=(QUEUE,),
    events=(
        Event("videos.added", _noted, "to note new videos"),
        Event("my_list.added", _noted, "to note saved videos"),
    ),
    services=(Service("example", _step, start_delay_s=3600),),
    nav=(NavItem("example", "Example", "example.page", "edit", ("example.settings", "example.queue")),),
    settings_page="example.settings",
    status=_status,
    slots=(
        Slot("video_edit", "example/_video.html", _video_panel, "A note on a video’s edit page"),
        Slot("video_form", "example/_fields.html", _form_fields, "A note field in a video’s details"),
        Slot("library_overview", "example/_overview.html", _overview, "A count on Library’s Overview"),
    ),
    changes=Change(_before, _after, "to note a renamed video"),
    scripts=("js/example.js",),
    children=("echo",),
    stylesheet="css/example.css",
    sources={"notes:margin": "Margin notes"},
    page_data={"watch": _watch},
    backup=BackupSection(1, _export, _replace, "its notes"),
    blueprint=_blueprint,
)
