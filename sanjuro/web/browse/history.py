"""Watch history: everything a person has started or watched, newest first, by day; Remove and Clear all.

One row per person and video (`watch_progress`), the most recent viewing. Removing a row forgets the video
entirely: it leaves History and Continue watching, and plays from the start next time.
See docs/plans/2026-11-26-08-55-33-history.md.
"""

from flask import abort, flash, g, jsonify, make_response, redirect, render_template, request, url_for
from sqlalchemy import delete

from ... import public_ids
from ...auth.permissions import deny
from ...db import get_db, write_transaction
from ...models import Video, WatchProgress
from ..util import local_next
from ...library import lists, loaders, resume
from ..common import browse_bp, can_see_collection, page_of, viewer_required
from ..pages import writes
from ..pages.cards import Cards
from .. import times

PAGE = 50
SHOWS = (("all", "All"), ("progress", "In progress"), ("done", "Watched"))


def _day_label(day, today):
    gap = (today - day).days
    if gap == 0:
        return "Today"
    if gap == 1:
        return "Yesterday"
    if 1 < gap < 7:
        return day.strftime("%A")
    label = f"{day.strftime('%B')} {day.day}"
    return label if day.year == today.year else f"{label}, {day.year}"


def _clock(moment):
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02} {'AM' if moment.hour < 12 else 'PM'}{times.zone_suffix()}"


def _days(db, rows):
    """The rows as `[{"key", "label", "entries"}]`, by day in the viewer's time zone (UTC when it's unknown).

    Each row's video is a card (`web/pages/cards.py`), with its progress from the row itself: videos and their
    series in one read, then the collections rows were opened from in one more.
    """
    cards = Cards(db, [row[0] for row in rows], progress=False, my_list=False)
    collection_ids = {}
    for row in rows:
        kind, _, ref = (row[3] or "").partition(":")
        if kind == "collection":
            number = public_ids.decode("collection", ref)
            if number is not None:
                collection_ids[row[3]] = number
    collections = {c.id: c for c in loaders.load_collections(db, list(set(collection_ids.values())))}
    today = times.now().date()
    days = []
    for video_id, position, completed, context, updated_at, times_finished in rows:
        card = cards.video(video_id)
        if card is None:
            continue
        card["progress"] = {"position_s": position or 0, "completed": bool(completed), "times_finished": times_finished}
        local = times.local(updated_at)  # rows read with raw SQL come back as text
        key = local.date().isoformat()
        if not days or days[-1]["key"] != key:
            days.append({"key": key, "label": _day_label(local.date(), today), "entries": []})
        opened_in = None
        collection = collections.get(collection_ids.get(context or ""))
        if collection is not None and can_see_collection(collection):
            opened_in = collection.title
        link = {"video_id": card["id"]}
        if context and (opened_in or context.startswith("series:")):
            link["in"] = context
        days[-1]["entries"].append(
            {
                "video": card,
                "position": position,
                "completed": completed,
                "opened_in": opened_in,
                "time": _clock(local),
                "context": link.get("in"),
            }
        )
    return days


@browse_bp.get("/history")
@viewer_required
def history_page():
    """What you've watched (H2). Older rows load as the end comes into view (pager.js)."""
    if g.get("profile") is None:
        return deny()
    show = request.args.get("show", "all")
    if show not in dict(SHOWS):
        show = "all"
    db = get_db()
    page = page_of(db, lists.history(g.profile.id, show), limit=PAGE)
    days = _days(db, page.rows)
    if request.headers.get("X-Fragment") == "1":
        response = make_response(render_template("browse/_history_days.html", days=days))
        if page.next_cursor:
            response.headers["X-Next-Cursor"] = page.next_cursor
        return response
    return render_template("browse/history.html", days=days, page=page, show=show, shows=SHOWS)


@browse_bp.post("/history/remove")
@viewer_required
def history_remove():
    """Forget one video: out of History and Continue watching, and its resume point gone."""
    if g.get("profile") is None:
        return deny()
    video_id = public_ids.decode("video", request.form.get("video_id") or "")
    if video_id is None:
        abort(400)
    db = get_db()
    db.rollback()
    with write_transaction() as writing:
        writing.execute(delete(WatchProgress).where(WatchProgress.profile_id == g.profile.id, WatchProgress.video_id == video_id))
        video = writing.get(Video, video_id)
        if video is not None:
            resume.forget(writing, g.profile.id, video)
    message = "Removed from your history."
    if request.headers.get("X-Fragment") == "1":
        return jsonify(message=message, effect="remove")
    flash(message)
    return redirect(local_next(url_for("browse.history_page")))


@browse_bp.post("/continue/dismiss")
@viewer_required
def continue_dismiss():
    """Take a next episode off Continue watching: its series and set stay off it, their history kept, until something
    in them is watched again."""
    if g.get("profile") is None:
        return deny()
    video_id = public_ids.decode("video", request.form.get("video_id") or "")
    if video_id is None:
        abort(400)
    if not writes.dismiss_continuing(video_id, request.form.get("in")):
        abort(404)
    message = "Removed from Continue watching."
    if request.headers.get("X-Fragment") == "1":
        return jsonify(message=message, effect="remove")
    flash(message)
    return redirect(local_next(url_for("browse.home")))


@browse_bp.post("/history/clear")
@viewer_required
def history_clear():
    """Forget everything this person has watched. A range on the primary key's leading column."""
    if g.get("profile") is None:
        return deny()
    db = get_db()
    db.rollback()
    with write_transaction() as writing:
        writing.execute(delete(WatchProgress).where(WatchProgress.profile_id == g.profile.id))
        resume.forget_all(writing, g.profile.id)
    flash("Your history is cleared.")
    return redirect(url_for("browse.history_page"))


