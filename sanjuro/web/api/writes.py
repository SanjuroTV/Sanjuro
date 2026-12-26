"""What watching changes, from the app: My List, where you are in a video, Autoplay next (`pages/writes.py`)."""

import math

from flask import g, jsonify, request

from ... import prefs, public_ids
from ...db import get_db
from ...library import sets
from ..common import api_bp, can_create_collections, series_or_404, visible_collection_or_404, visible_video_or_404
from ..pages import writes
from .common import error, viewer_required


def _body():
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else None


@api_bp.post("/my-list")
@viewer_required
def my_list():
    """`{"video": id}`, `{"series": id}` or `{"collection": id}` (a visible set), with `"saved": true | false` (leave
    it out to turn it over) → `{"saved"}`, what it is now. A save goes first in My List."""
    if not can_create_collections():
        return error(403, "no_access")
    body = _body()
    if body is None or sum(key in body for key in ("video", "series", "collection")) != 1:
        return error(400, "bad_request", "Name one video, series or set.")
    saved = body.get("saved")
    if saved is not None and not isinstance(saved, bool):
        return error(400, "bad_request", "saved is true or false.")
    db = get_db()
    if "video" in body:
        video_id = public_ids.decode("video", str(body["video"]))
        if video_id is None:
            return error(404)
        visible_video_or_404(db, video_id)
        now, _collection = writes.set_my_list(video_id=video_id, saved=saved)
    elif "series" in body:
        series_id = public_ids.decode("series", str(body["series"]))
        if series_id is None:
            return error(404)
        series_or_404(db, series_id)
        now, _collection = writes.set_my_list(series_id=series_id, saved=saved)
    else:
        set_id = public_ids.decode("collection", str(body["collection"]))
        if set_id is None:
            return error(404)
        if not sets.active(visible_collection_or_404(db, set_id)):
            return error(404)
        now, _collection = writes.set_my_list(set_id=set_id, saved=saved)
    return jsonify(saved=now)


@api_bp.post("/videos/<video:video_id>/progress")
@viewer_required
def progress(video_id):
    """`{"position": seconds, "in": "series:<id>" | "collection:<id>"}` → 204. As the web player does: send it once
    10 seconds have played, then as it plays, on pause, on leaving, and at the end. Past 92% it counts as watched."""
    body = _body()
    position = body.get("position") if body else None
    if isinstance(position, bool) or not isinstance(position, (int, float)) or not math.isfinite(position) or position < 0:
        return error(400, "bad_request", "position is a number of seconds.")
    context = body.get("in") if isinstance(body.get("in"), str) else None
    writes.save_progress(visible_video_or_404(get_db(), video_id), float(position), context)
    return "", 204


@api_bp.post("/continue/dismiss")
@viewer_required
def continue_dismiss():
    """`{"video": id, "in": context}`, a `continue` card whose `next` is set, and its `context` → 204: its series or
    set leaves Continue watching, its history kept, until something in it is watched again."""
    body = _body()
    video_id = public_ids.decode("video", str(body.get("video") or "")) if body else None
    if video_id is None or not writes.dismiss_continuing(video_id, str(body.get("in") or "") or None):
        return error(404)
    return "", 204


@api_bp.get("/me/preferences")
@viewer_required
def preferences():
    """`{"preferences": [{"key", "label", "hint", "kind", "choices", "default", "value", "page", "plugin"}]}`:
    every preference of the profile watching, with what a client needs to show and change it."""
    db = get_db()
    known = prefs.definitions()
    return jsonify(preferences=prefs.describe(known.values(), prefs.of(db, g.profile.id)))


@api_bp.patch("/me/preferences")
@viewer_required
def change_preferences():
    """`{"values": {key: value}}` → `{"values", "errors"}`: saves those that fit, for the profile watching. `400`
    when none did."""
    body = _body()
    values = body.get("values") if body else None
    if not isinstance(values, dict) or not values:
        return error(400, "bad_request", "values is an object of preferences by key.")
    saved, errors = writes.save_prefs(values)
    return jsonify(values=saved, errors=errors), (400 if errors and not saved else 200)


@api_bp.put("/me/autoplay")
@viewer_required
def autoplay():
    """`{"on": true | false}` → `{"autoplay_next"}`: play the next item when one ends, on every device, for the
    profile watching. Shorthand for `PATCH /me/preferences` with `core.autoplay_next`."""
    body = _body()
    if body is None or not isinstance(body.get("on"), bool):
        return error(400, "bad_request", "on is true or false.")
    writes.save_prefs({prefs.AUTOPLAY_NEXT.key: body["on"]})
    return jsonify(autoplay_next=body["on"])
