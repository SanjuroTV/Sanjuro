"""Choosing images: a frame from a video, for a movie or episode, a series or a collection.

Nothing here runs unless someone chooses: without a choice, every card keeps
the image it gets automatically (see `art`). Movies and episodes have a still;
series have a still and a poster, as series cards already show posters;
collections have a still.

Who can choose: library editors for videos and series; for a collection,
whoever can edit it (`can_edit_collection`).
"""

from functools import lru_cache
from pathlib import Path

from flask import Response, abort, current_app, flash, jsonify, redirect, render_template, request, url_for

from .. import plugin_host, public_ids
from ..auth.permissions import deny_item
from ..db import get_db, write_transaction
from ..models import Collection, Series, Video
from ..library import art, display, lists, loaders, meta, rules
from .common import (
    art_v,
    browse_bp,
    can_edit_collection,
    editor_required,
    is_editor,
    manage_bp,
    page_of,
    videos_for,
    viewer_required,
    visible_collection_or_404,
    visible_video_or_404,
)

# The scan's still comes from 10% in; the picker starts there too.
START_SHARE = 0.1


def _source(video):
    """The video's file, inside the media folder, or None."""
    root = Path(current_app.config["CONTENT_DIR"]).resolve()
    path = (root / video.file.path).resolve()
    return path if root in path.parents and path.is_file() else None


def _duration(video):
    return video.duration_s or (video.file.probe or {}).get("duration") or 0


# Frames for the picker


@browse_bp.get("/frame/<video:video_id>")
@viewer_required
def frame(video_id):
    """One frame at `?t=` seconds, `?w=` 320 or 1280 pixels wide."""
    db = get_db()
    video = visible_video_or_404(db, video_id)
    width = request.args.get("w", 320, type=int)
    time_s = request.args.get("t", 0.0, type=float)
    duration = _duration(video)
    if width not in art.FRAME_WIDTHS or time_s != time_s:
        abort(404)
    time_s = min(max(time_s, 0.0), duration) if duration else max(time_s, 0.0)
    source = _source(video)
    dar = display.dar_of(db, video)
    db.rollback()  # don't hold a read transaction while ffmpeg runs
    data = art.frame(source, time_s, width, dar) if source else None
    if data is None:
        abort(404)
    return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@lru_cache(maxsize=64)
def _frame_info(path, size, mtime, duration, width, height):
    """Black bars and frame rate for one version of a file; cached, as finding bars takes about a second."""
    return {"box": art.bars(path, duration, width, height), "fps": art.frame_rate(path)}


@browse_bp.get("/frame/<video:video_id>/info")
@viewer_required
def frame_info(video_id):
    """`{"box": [x, y, w, h] or null, "fps": n or null}`: the picture inside any black bars, and frames per second."""
    db = get_db()
    video = visible_video_or_404(db, video_id)
    source = _source(video)
    probe = video.file.probe or {}
    duration = _duration(video)
    db.rollback()
    if source is None:
        return jsonify({"box": None, "fps": None})
    stat = source.stat()
    found = _frame_info(str(source), stat.st_size, stat.st_mtime, duration, probe.get("width"), probe.get("height"))
    return jsonify({"box": list(found["box"]) if found["box"] else None, "fps": found["fps"]})


# Saving


def _box(form):
    return [form.get(key, "") for key in ("x", "y", "w", "h")]


def _save(owner, owner_id, shape, apply, form):
    """Grab the posted frame into the owner's files, then point the owner at them.

    `apply(db, value)` writes the new value and returns the old one. Returns an
    error message or None. Old files are removed only after the change commits;
    new ones are removed if it doesn't.
    """
    db = get_db()
    data_dir = current_app.config["DATA_DIR"]
    if form.get("action") == "reset":
        db.rollback()
        with write_transaction() as db:
            old = apply(db, None)
        art.remove(data_dir, old)
        return None
    video_id = public_ids.decode("video", form.get("video", ""))
    video = db.get(Video, video_id) if video_id is not None else None
    if video is None or not video.visible:
        return "That video isn't available."
    source = _source(video)
    if source is None:
        return "That video's file can't be read."
    duration = _duration(video)
    try:
        time_s = float(form.get("t", ""))
    except ValueError:
        return "Choose a frame first."
    if time_s != time_s or time_s < 0 or (duration and time_s > duration):
        return "That time isn't in the video."
    dar = display.dar_of(db, video)
    db.rollback()  # don't hold a read transaction while ffmpeg runs
    try:
        value = art.grab(data_dir, source, owner, owner_id, shape, time_s, _box(form), dar)
    except art.ArtError as error:
        return str(error)
    try:
        with write_transaction() as db:
            old = apply(db, value)
    except BaseException:
        art.remove(data_dir, value)
        raise
    art.remove(data_dir, old)
    return None


def _shape(allowed):
    shape = request.values.get("shape", allowed[0])
    if shape not in allowed:
        abort(404)
    return shape


def _start_time(video):
    """`?t=` (from the watch page or a previous visit), else where the scan's still comes from."""
    duration = _duration(video)
    time_s = request.args.get("t", type=float)
    if time_s is None or time_s != time_s or time_s < 0:
        time_s = duration * START_SHARE if duration else 0.0
    return min(time_s, duration) if duration else time_s


def _picker(*, video, target, shapes, shape, back, action, again):
    return render_template(
        "images/pick.html",
        video=video,
        target=target,
        shapes=shapes,
        shape=shape,
        back=back,
        action=action,
        again=again,
        duration=_duration(video),
        start=_start_time(video),
        # A corrected shape names its frames' addresses, so frames the browser kept at the old shape aren't reused.
        frame_shape=display.dar_of(get_db(), video),
    )


def _source_video(db):
    """The video in `?video=`, which the picker takes its frames from."""
    video_id = public_ids.decode("video", request.args.get("video", ""))
    video = db.get(Video, video_id) if video_id is not None else None
    if video is None or not video.visible:
        abort(404)
    return video


# Movies and episodes: the still belongs to the video.


def video_slots(video):
    still = url_for("browse.thumb", video_id=video.id, **art_v(video.art_still))
    return [
        {
            "shape": "still",
            "image": still,
            "custom": bool(video.art_still),
            "detail": "A frame you chose." if video.art_still else "Picked automatically by the scan, about 10% in.",
            "choose": url_for("manage.video_image", video_id=video.id),
        }
    ]


@manage_bp.route("/library/videos/<video:video_id>/image", methods=["GET", "POST"])
@editor_required
def video_image(video_id):
    db = get_db()
    video = db.get(Video, video_id)
    if video is None:
        abort(404)
    back = url_for("manage.video_edit", video_id=video_id)
    if request.method == "POST":
        shape = _shape(["still", "poster"])
        if shape == "poster" and request.form.get("action") != "reset":
            abort(404)  # a movie's poster comes from a lookup; it can only be removed here

        def apply(db, value):
            video = db.get(Video, video_id)
            if shape == "poster":
                # A person removed it: plugins see the change (a later lookup leaves the poster alone).
                with plugin_host.changing(db, [video]):
                    return meta.set_poster(db, video, value)
            return meta.set_art(db, video, value)

        error = _save("video", video.id, shape, apply, request.form)
        if shape == "poster" and not error:
            flash("Poster removed.")
            return redirect(back)
        flash(error or ("Back to the automatic image." if request.form.get("action") == "reset" else "Image saved."))
        return redirect(back if not error else url_for("manage.video_image", video_id=video_id, t=request.form.get("t")))
    if not video.visible:
        flash("This video's file is missing or can't be played, so frames can't be taken from it.")
        return redirect(back)
    return _picker(
        video=video,
        target=video.title,
        shapes=["still"],
        shape="still",
        back=back,
        action=url_for("manage.video_image", video_id=video_id),
        again=None,
    )


# Series: a still and a poster, taken from any of its episodes.


def series_slots(db, series):
    first = lists.episode_thumbs(db, [series.id]).get(series.id)
    still = url_for("browse.series_still", series_id=series.id, **art_v(series.art_still)) if series.art_still or first else None
    poster = series.art_poster or series.poster_path
    return [
        {
            "shape": "still",
            "image": still,
            "custom": bool(series.art_still),
            "detail": "A frame you chose." if series.art_still else "The first episode's image.",
            "choose": url_for("manage.series_image", series_id=series.id, shape="still") + "#choose",
        },
        {
            "shape": "poster",
            "image": url_for("browse.series_poster", series_id=series.id, **art_v(series.art_poster)) if poster else None,
            "custom": bool(series.art_poster),
            "detail": (
                "Chosen, or from a lookup. Kept for later: cards show the still for now."
                if series.art_poster
                else "The folder's poster.jpg. Kept for later: cards show the still for now." if series.poster_path
                else "None yet."
            ),
            "choose": url_for("manage.series_image", series_id=series.id, shape="poster") + "#choose",
        },
    ]


def _season_url(extra):
    """Links for the season tabs, keeping the page's other choices."""

    def season_url(number):
        return url_for(request.endpoint, **request.view_args, season=number, **extra) + "#choose"

    return season_url


def _editable_series(db, series_id):
    series = db.get(Series, series_id)
    if series is None:
        abort(404)
    return series


def _episode_choices(db, series_id, link):
    """Season tabs and one page of a season's episodes, each linking to the picker."""
    seasons = lists.season_numbers(db, series_id)
    season = request.args.get("season", type=int)
    if season not in seasons:
        season = seasons[0] if seasons else None
    if season is None:
        return {"seasons": [], "season": None, "page": None, "videos": [], "link": link}
    page = page_of(db, lists.series_episodes(series_id, season))
    return {
        "seasons": seasons,
        "season": season,
        "page": page,
        "videos": videos_for(db, [row[0] for row in page.rows]),
        "link": link,
    }


@manage_bp.route("/series/<series:series_id>/image", methods=["GET", "POST"])
@editor_required
def series_image(series_id):
    db = get_db()
    series = _editable_series(db, series_id)
    back = url_for("manage.series_image", series_id=series_id)
    if request.method == "POST":
        shape = _shape(["still", "poster"])
        column = "art_still" if shape == "still" else "art_poster"

        def apply(db, value):
            row = db.get(Series, series_id)
            old = getattr(row, column)
            setattr(row, column, value)
            return old

        error = _save("series", series_id, shape, apply, request.form)
        flash(error or ("Back to the automatic image." if request.form.get("action") == "reset" else "Image saved."))
        return redirect(back)
    shape = request.args.get("shape") if request.args.get("shape") in ("still", "poster") else "still"
    choices = _episode_choices(
        db,
        series.id,
        lambda video: url_for(
            "manage.series_image_pick", series_id=series_id, video=public_ids.encode("video", video.id), shape=shape
        ),
    )
    return render_template(
        "images/choose.html",
        target=series.title,
        target_href=url_for("browse.series_page", series_id=series_id),
        slots=series_slots(db, series),
        action=back,
        intro="Cards show the still: a frame you choose, otherwise the first episode's. A poster is kept for later; cards don't show posters yet.",
        choose_heading="Choose a frame from an episode",
        choices=choices,
        season_url=_season_url({"shape": shape}),
    )


@manage_bp.get("/series/<series:series_id>/image/pick")
@editor_required
def series_image_pick(series_id):
    db = get_db()
    series = _editable_series(db, series_id)
    video = _source_video(db)
    return _picker(
        video=video,
        target=series.title,
        shapes=["still", "poster"],
        shape=_shape(["still", "poster"]),
        back=url_for("manage.series_image", series_id=series_id),
        action=url_for("manage.series_image", series_id=series_id),
        again=url_for("manage.series_image", series_id=series_id, season=video.season_no, shape=request.args.get("shape")) + "#choose",
    )


# Collections: a still, taken from any of its videos.


def collection_slots(collection):
    image = None
    if collection.art_still or not collection.is_smart:
        image = url_for("browse.collection_thumb", collection_id=collection.id, **art_v(collection.art_still))
    return [
        {
            "shape": "still",
            "image": image,
            "custom": bool(collection.art_still),
            "detail": (
                "A frame you chose."
                if collection.art_still
                else "The first entry's image." if not collection.is_smart
                else "None: smart playlists and shelves show their name until you choose a frame."
            ),
            "choose": url_for("browse.collection_image", collection_id=collection.id) + "#choose",
        }
    ]


def _editable_collection(db, collection_id):
    collection = visible_collection_or_404(db, collection_id)
    if not can_edit_collection(collection):
        return None
    return collection


@browse_bp.route("/c/<collection:collection_id>/image", methods=["GET", "POST"])
@viewer_required
def collection_image(collection_id):
    db = get_db()
    collection = _editable_collection(db, collection_id)
    if collection is None:
        return deny_item()
    back = url_for("browse.collection_image", collection_id=collection_id)
    if request.method == "POST":
        def apply(db, value):
            row = db.get(Collection, collection_id)
            old = row.art_still
            row.art_still = value
            return old

        error = _save("collection", collection_id, _shape(["still"]), apply, request.form)
        flash(error or ("Back to the automatic image." if request.form.get("action") == "reset" else "Image saved."))
        return redirect(back)

    def link(video):
        return url_for("browse.collection_image_pick", collection_id=collection_id, video=public_ids.encode("video", video.id))

    series_id = public_ids.decode("series", request.args.get("series", ""))
    series = db.get(Series, series_id) if series_id is not None else None
    if series is not None and not series.listed and not is_editor():
        abort(404)  # an unlisted series' title and episodes are for library editors, as its page is
    if series is not None:
        # A series entry: choose one of its episodes.
        choices = _episode_choices(db, series.id, link)
        choices["series"] = series
        tab_args = {"series": public_ids.encode("series", series.id)}
        entries = None
    elif collection.is_smart:
        page = page_of(db, rules.compile_rules(db, collection.rules).listing())
        choices = {"page": page, "videos": videos_for(db, [row[0] for row in page.rows]), "link": link, "seasons": []}
        tab_args, entries = {}, None
    else:
        page = page_of(db, lists.collection_entries(collection.id))
        entries = _visible_entries(db, page.rows)
        choices = {"page": page, "videos": [], "link": link, "seasons": []}
        tab_args = {}
    return render_template(
        "images/choose.html",
        target=collection.title,
        target_href=url_for("browse.collection_page", collection_id=collection_id),
        slots=collection_slots(collection),
        action=back,
        intro="Cards show its first entry unless you choose a frame from one of its videos.",
        choose_heading=f"Choose a frame from {series.title}" if series is not None else "Choose a frame from one of its videos",
        choices=choices,
        entries=entries,
        season_url=_season_url(tab_args),
        series_link=lambda show: url_for("browse.collection_image", collection_id=collection_id, series=public_ids.encode("series", show.id)) + "#choose",
        all_entries=url_for("browse.collection_image", collection_id=collection_id) + "#choose" if series is not None else None,
    )


@browse_bp.get("/c/<collection:collection_id>/image/pick")
@viewer_required
def collection_image_pick(collection_id):
    db = get_db()
    collection = _editable_collection(db, collection_id)
    if collection is None:
        return deny_item()
    video = _source_video(db)
    return _picker(
        video=video,
        target=collection.title,
        shapes=["still"],
        shape="still",
        back=url_for("browse.collection_image", collection_id=collection_id),
        action=url_for("browse.collection_image", collection_id=collection_id),
        again=url_for("browse.collection_image", collection_id=collection_id) + "#choose",
    )


def _visible_entries(db, rows):
    """Shown entries for one page of a hand-ordered collection, in list order, for choosing its image.

    Rows are `(id, video_id, series_id, position)`. Hidden videos and unlisted
    series are skipped. A series with no visible episode is skipped; the card
    uses that episode as its thumbnail and opens the series page. Episodes get
    their series attached in the same read (`videos_for`).
    """
    videos = {video.id: video for video in videos_for(db, [row[1] for row in rows if row[1]])}
    shows = {show.id: show for show in loaders.load_series(db, [row[2] for row in rows if row[2]])}
    first = lists.episode_thumbs(db, [show.id for show in shows.values() if show.listed])
    return _entries_from(rows, videos, shows, first)


def _entries_from(rows, videos, shows, first):
    """Entries for these rows, from videos, series and first episodes already read."""
    entries = []
    for item_id, video_id, series_id, *_rest in rows:
        if video_id:
            video = videos.get(video_id)
            if video is None or not video.visible:
                continue
            entries.append({"kind": "video", "id": item_id, "title": video.title, "video": video})
        elif series_id:
            show = shows.get(series_id)
            opening = first.get(series_id)
            if show is None or not show.listed or opening is None:
                continue
            entries.append(
                {"kind": "series", "id": item_id, "title": show.title, "series": show, "thumb": opening}
            )
    return entries
