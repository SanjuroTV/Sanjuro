"""One video's metadata, and copying a video's metadata to others."""

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select

from ... import plugin_host, public_ids
from ...db import get_db, write_transaction
from ...library import genres, lists, loaders, meta, review
from ...library.paging import fetch_page
from ...models import Series, Video
from .. import images
from ..common import editor_required, manage_bp
from ..util import safe_next
from . import metadata
from .shared import Invalid, int_or_none


@manage_bp.route("/library/videos/<video:video_id>", methods=["GET", "POST"])
@editor_required
def video_edit(video_id):
    db = get_db()
    video = db.get(Video, video_id)
    if video is None:
        abort(404)
    fields = [f for f in meta.all_fields(db) if f.key != meta.KIND_FIELD]
    errors = []
    # The Metadata list this video was opened from, for previous/next.
    list_query = request.values.get("list", "")
    if request.method == "POST":
        form = request.form
        db.rollback()
        try:
            changes = {
                "title": form.get("title", ""),
                "kind": form.get("kind", ""),
                "year": int_or_none(form.get("year"), "Year"),
                "series": form.get("series", ""),
                "season_no": int_or_none(form.get("season_no"), "Season") or 0,
                "episode_no": int_or_none(form.get("episode_no"), "Episode") or 0,
                "description": (form.get("description") or "").strip(),
            }
            for f in fields:
                # A closed field (genres) posts its ticked chips; the others, text with ";" between values.
                changes[f.key] = form.getlist(f"field_{f.key}") if f.closed else form.get(f"field_{f.key}", "").split(";")
            with write_transaction() as db:
                video = db.get(Video, video_id)
                # Plugins see what a person changed (a later lookup leaves those fields alone).
                with plugin_host.changing(db, [video], form):
                    meta.apply_changes(db, video, changes)
                if not form.get("needs_review"):
                    review.clear(db, [video.id])
        except (Invalid, meta.MetadataError) as error:
            errors = getattr(error, "errors", [str(error)])
        else:
            flash("Saved.")
            following = public_ids.decode("video", form.get("then") or "")
            target = following if form.get("action") == "next" and following is not None else video_id
            return redirect(url_for("manage.video_edit", video_id=target, **({"list": list_query} if list_query else {})))
        db = get_db()
        video = db.get(Video, video_id)
    values = meta.values_of(db, [video.id])[video.id]
    previous, following = metadata.neighbours(db, list_query, video.id)
    closed = {}
    for f in fields:
        if f.closed:
            chosen = request.form.getlist(f"field_{f.key}") if errors else values.get(f.key, [])
            found = genres.chips(db, f, after=request.args.get("genres_after"), chosen_names=chosen)
            closed[f.key] = {"chips": found, "chosen": {name.lower() for name in chosen}}
    groups = review.groups_of(db, [video.id]).get(video.id, [])
    titles = review.series_titles(db, groups)
    return render_template(
        "manage/video.html",
        video=video,
        review_groups=[(g, review.label(g, titles)) for g in groups],
        list_query=list_query,
        previous=previous,
        following=following,
        image_slots=images.video_slots(video),
        image_action=url_for("manage.video_image", video_id=video.id),
        fields=fields,
        values=values,
        closed=closed,
        kinds=meta.KINDS,
        errors=errors,
        form=request.form if errors else None,
    ), (400 if errors else 200)


PICK_LIMIT = 20


def _picked_videos(db, values):
    return loaders.load_videos(db, public_ids.decode_all("video", values))


@manage_bp.get("/library/link")
@editor_required
def link_pick():
    """Pick the video to copy metadata from, for some videos: a title-prefix search."""
    db = get_db()
    videos = _picked_videos(db, request.args.getlist("video"))
    if not videos:
        abort(400)
    q = meta.clean_text(request.args.get("q", ""))
    bounds = lists.title_bounds(q)
    if bounds:
        ids = [row[0] for row in fetch_page(db, lists.videos_titled(*bounds), limit=PICK_LIMIT).rows]
    else:
        ids = []
    sources = loaders.load_videos(db, ids)
    return render_template(
        "manage/link.html",
        videos=videos,
        q=q,
        sources=sources,
        series=_series_titles(db, sources),
        next=safe_next(request.args.get("next")),
    )


@manage_bp.post("/library/link")
@editor_required
def link_apply():
    """Give the videos a copy of another's metadata. Each is edited on its own from then on."""
    videos_arg = request.form.getlist("video")
    source_id = public_ids.decode("video", request.form.get("source") or "")
    back = safe_next(request.form.get("next")) or url_for("manage.metadata_list")
    get_db().rollback()
    with write_transaction() as db:
        source = db.get(Video, source_id) if source_id is not None else None
        if source is None:
            abort(404)
        videos = [video for video in _picked_videos(db, videos_arg) if video.id != source.id]
        with plugin_host.changing(db, videos):
            for video in videos:
                meta.copy_metadata(db, video, source)
        for video in videos:
            plugin_host.emit(db, "videos.copied", video_id=video.id, source_id=source.id)
        title = source.title
    flash(f"Copied the metadata of “{title}” to {len(videos)} video{'' if len(videos) == 1 else 's'}.")
    return redirect(back)


def _series_titles(db, videos):
    ids = {video.series_id for video in videos if video.series_id}
    return {s.id: s.title for s in db.scalars(select(Series).where(Series.id.in_(ids)))} if ids else {}
