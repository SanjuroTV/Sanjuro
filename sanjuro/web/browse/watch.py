"""Watching: the watch page, saving your place, My List's +, and a card's menu of actions."""

import math

from flask import abort, flash, g, jsonify, make_response, redirect, render_template, request, url_for

from ... import plugin_host, prefs, public_ids
from ...auth import media_keys
from ...auth.permissions import can, deny
from ...db import get_db
from ...library import collection_store, sets
from ...models import Series
from ..common import (
    add_to_label,
    browse_bp,
    can_create_collections,
    editable_hand_ordered,
    public_arg,
    series_or_404,
    viewer_required,
    visible_collection_or_404,
    visible_video_or_404,
    wants_fragment,
)
from ..util import local_next
from ..pages import collections as collections_data
from ..pages.cards import watch_later_id
from ..pages import watch as watch_data
from ..pages import writes




@browse_bp.get("/watch/<video:video_id>")
@viewer_required
def watch(video_id):
    db = get_db()
    video = visible_video_or_404(db, video_id)
    found = watch_data.watch(db, video, request.args.get("in"))
    context = found["context"]
    link_args = {"in": context["param"]} if context is not None else {}
    if context is not None:
        remembered = {"from": "w" + found["video"]["id"], **link_args}
        if context["kind"] == "series":
            context["url"] = url_for("browse.series_page", series_id=context["id"], **remembered)
        else:
            context["url"] = url_for("browse.collection_page", collection_id=context["id"], **remembered)
    # `?from=start` opens at 0:00 instead of the saved place (Start over). The place moves as you watch, as always.
    start = 0 if request.args.get("from") == "start" else found["start"]
    # `?t=` opens at a time (Library's "Watch from" a video's intro or credits).
    at = request.args.get("t", type=int)
    if at is not None and 0 <= at < (video.duration_s or 0):
        start = at
    page = render_template(
        "browse/watch.html",
        away=found["unavailable"],
        video=found["video"],
        context=context,
        theater=request.cookies.get("watch_view") == "theater",
        next_videos=[(card, url_for("browse.watch", video_id=card["id"], **link_args)) for card in found["up_next"]],
        up_next_more=found["up_next_more"],
        previous_url=url_for("browse.watch", video_id=found["previous"], **link_args) if found["previous"] else None,
        autoplay=found["autoplay_next"],
        # The player's switch for it, while a plugin finds intros.
        skip_intros=found["preferences"][prefs.SKIP_INTROS.key] if plugin_host.offers("segments") else None,
        skips=_skips(found["segments"]),
        previews=found["previews"],
        start=start,
        start_over_url=url_for("browse.watch", video_id=video.id, **link_args, **{"from": "start"}),
        remove_from=found["remove_from"],
        page_data=found,
        facts=found["facts"],
        subtitles=found["subtitles"],
        start_subtitle=found["start_subtitle"],
        default_subtitle=found["default_subtitle"],
        chapters=found["chapters"],
        shelves=found["shelves"],
        # For AirPlay, whose receiver fetches the file without our cookie. Not needed when nobody is signed in.
        media_key=media_keys.make(video.id, g.auth_token, video.duration_s, start) if g.auth_token else None,
    )
    response = make_response(page)
    # Back to this page must fetch it again: a copy from the browser's cache has the position it was first
    # opened at, so the video would start over from there.
    response.headers["Cache-Control"] = "no-store"
    return response


@browse_bp.get("/watch/<video:video_id>/away")
@viewer_required
def watch_away(video_id):
    """What the page says while the video's file isn't there, or 204 when it is. An open page asks when the video stops for no other reason,
    and then again until it's back (away.js, player.js). Reads the video by key, and looks for its file."""
    away = watch_data.away(visible_video_or_404(get_db(), video_id))
    response = make_response(render_template("browse/_away.html", away=away) if away else ("", 204))
    response.headers["Cache-Control"] = "no-store"
    return response


@browse_bp.get("/watch/<video:video_id>/up-next")
@viewer_required
def watch_up_next(video_id):
    """Up next's next 25 items after `after` (`?in=` as the page's), with where the next ones load in
    `X-Next-Cursor`."""
    db = get_db()
    video = visible_video_or_404(db, video_id)
    found = watch_data.up_next_page(db, video, request.args.get("in"), request.args.get("after"))
    if found is None:
        abort(404)
    link_args = {"in": request.args["in"]} if request.args.get("in") else {}
    response = make_response(
        render_template(
            "browse/_up_next_items.html",
            next_videos=[(card, url_for("browse.watch", video_id=card["id"], **link_args)) for card in found["cards"]],
            shown=found["shown"],
        )
    )
    if found["next"]:
        response.headers["X-Next-Cursor"] = found["next"]
    return response


@browse_bp.post("/my-list/toggle")
@viewer_required
def my_list_toggle():
    """Put this video, series or set first in My List, or take it out when it's already there."""
    if not can_create_collections():
        return deny()
    video_id = public_arg(request.form, "video_id", "video")
    series_id = public_arg(request.form, "series_id", "series")
    set_id = public_arg(request.form, "collection_id", "collection")
    if [video_id, series_id, set_id].count(None) != 2:
        abort(400)
    db = get_db()
    if video_id is not None:
        title = visible_video_or_404(db, video_id).title
    elif series_id is not None:
        title = series_or_404(db, series_id).title
    else:
        shown = visible_collection_or_404(db, set_id)
        if not sets.active(shown):
            abort(404)  # only a set goes in My List, and only while it's visible
        title = shown.title
    saved, collection_id = writes.set_my_list(video_id, series_id, set_id=set_id)
    message = f"Added “{title}” to My List." if saved else f"Removed “{title}” from My List."
    if wants_fragment():
        if video_id is not None:
            target = {"video_id": public_ids.encode("video", video_id)}
        elif series_id is not None:
            target = {"series_id": public_ids.encode("series", series_id)}
        else:
            target = {"collection_id": public_ids.encode("collection", set_id)}
        if saved:
            target.update(_my_list_card(collection_id, video_id, series_id, set_id))
        return jsonify(message=message, saved=saved, **target)
    flash(message)
    return redirect(local_next(url_for("browse.home")))


def _my_list_card(collection_id, video_id, series_id, set_id=None):
    """The card a page puts first in its My List rows, and which tabs take it: `kind` is `series`, `set`,
    `episode`, or `video` for anything else. Primary-key reads, plus the My List and progress checks for one card."""
    db = get_db()
    db.rollback()  # read what was just written
    entry = collections_data.entry(db, video_id, series_id, set_id)
    if entry is None:
        return {}
    if entry["kind"] == "series":
        kind = "series"
    elif entry["kind"] == "collection":
        kind = "set"
    else:
        kind = "episode" if entry["card"]["kind"] == "episode" and entry["card"]["episode"] else "video"
    card = render_template(
        "browse/_my_list_card.html", entry=entry, collection=public_ids.encode("collection", collection_id)
    )
    return {"kind": kind, "card": card.strip()}


def _my_list_items(db, video, series, in_my_list=False):
    """My List for this video or series, as the card's row allows.

    In a My List row (`in_my_list`), the card's own entry, which ⋮ can take out. Anywhere else, only what isn't
    saved yet, to add: one item, or two for an episode of a listed series (the series, then the episode). A row
    removes only what it holds; the card's + still shows and changes My List anywhere.

    Reads the list's id once per request and, if there is one, one statement for the entries
    (`collection_store.saved_in`)."""
    if not in_my_list and video is not None and video.kind == "episode" and video.series_id is not None:
        episode_series = db.get(Series, video.series_id)
        if episode_series is None or not episode_series.listed:
            episode_series = None
    else:
        episode_series = None
    list_id = watch_later_id(db)
    video_ids = [video.id] if video is not None else []
    series_ids = [s.id for s in (series, episode_series) if s is not None]
    saved_videos, saved_series = (
        collection_store.saved_in(db, list_id, video_ids, series_ids) if list_id is not None else (set(), set())
    )

    def name(label):
        return f" {label}" if label else ""

    def item(target, ref, saved, label):
        return {
            "kind": "my_list",
            "saved": saved,
            "label": f"Remove{name(label)} from My List" if saved else f"Add{name(label)} to My List",
            "action": url_for("browse.my_list_toggle"),
            "target": target,
            "ref": ref,
            "fields": ((f"{target}_id", ref), ("next", local_next(""))),
        }

    if video is not None:
        # An episode's series first, then the episode, as the watch page's My List menu.
        items = []
        if episode_series is not None:
            items.append(item("series", public_ids.encode("series", episode_series.id), episode_series.id in saved_series, f"“{episode_series.title}”"))
        items.append(item("video", public_ids.encode("video", video.id), video.id in saved_videos, "this episode" if episode_series else ""))
    else:
        items = [item("series", public_ids.encode("series", series.id), series.id in saved_series, "")]
    if in_my_list:
        return items
    return [i for i in items if not i["saved"]]


def _action_items(db, video, series, collection, history=False, started=False, context=None, page=None, in_my_list=False):
    """The verbs for this video or series on this list, in the watch page's order: My List, Add to playlist, Play
    from the beginning, Remove from this list, Remove from Continue watching, Edit details.

    `history`: a Continue watching card (True) or a Watch history one ("log"), which can be removed, or Continue
    watching's next episode ("next"), whose Remove hides its series or set from the row. `started`: the card shows progress, so it can be
    played from the beginning (in `context`, its `?in=`); a started series' card opens on an episode, so its menu
    starts with Episodes & info (its page, `page` when that's the card's link to it)."""
    items = []
    target = (
        {"video": public_ids.encode("video", video.id)}
        if video is not None
        else {"series": public_ids.encode("series", series.id)}
    )
    if can_create_collections():
        items += _my_list_items(db, video, series, in_my_list)
        items.append(
            {
                "kind": "link",
                "label": add_to_label(),
                "href": url_for("browse.collection_pick", **target),
                "add": True,
            }
        )
    if started and video is not None:
        extra = {"in": context} if context else {}
        items.append(
            {
                "kind": "link",
                "label": "Play from the beginning",
                "href": url_for("browse.watch", video_id=video.id, **extra, **{"from": "start"}),
            }
        )
    if started and series is not None:
        # A started series' card opens on an episode; this is the way to its page. `page` is the card's link to it
        # (with its `from`), taken only when it is that series' page.
        own = url_for("browse.series_page", series_id=public_ids.encode("series", series.id))
        href = page if page and (page == own or page.startswith(own + "?")) else own
        items.insert(0, {"kind": "link", "label": "Episodes & info", "href": href})
    if collection is not None and editable_hand_ordered(collection) is not None:
        found = collection_store.item_id_for(
            db,
            collection.id,
            video_id=None if video is None else video.id,
            series_id=None if series is None else series.id,
        )
        if found is not None:
            items.append(
                {
                    "kind": "form",
                    "label": f"Remove from {collection.title}",
                    "action": url_for("browse.collection_items", collection_id=collection.id),
                    "fields": (("action", "remove"), ("item_id", found), ("next", local_next(""))),
                    "effect": "remove",
                }
            )
    if history == "next" and video is not None and g.get("profile") is not None:
        items.append(
            {
                "kind": "form",
                "label": "Remove from Continue watching",
                "action": url_for("browse.continue_dismiss"),
                # The card's `in`: the series or set it's the next of.
                "fields": (("video_id", public_ids.encode("video", video.id)), ("in", context or ""), ("next", local_next(""))),
                "effect": "remove",
            }
        )
    elif history and video is not None and g.get("profile") is not None:
        items.append(
            {
                "kind": "form",
                "label": "Remove from history" if history == "log" else "Remove from Continue watching",
                "action": url_for("browse.history_remove"),
                "fields": (("video_id", public_ids.encode("video", video.id)), ("next", local_next(""))),
                "effect": "remove",
            }
        )
    if can(g.principal, "library.edit"):
        edit = (
            url_for("manage.video_edit", video_id=video.id)
            if video is not None
            else url_for("manage.series_edit", series_id=series.id)
        )
        items.append({"kind": "link", "label": "Edit details", "href": edit})
    return items


@browse_bp.get("/collections/actions")
@viewer_required
def video_actions():
    """The card menu as a page. The popover fetches the same forms as a fragment."""
    db = get_db()
    video_id = public_arg(request.args, "video", "video")
    series_id = public_arg(request.args, "series", "series")
    if (video_id is None) == (series_id is None):
        abort(400)
    if video_id is not None:
        video, series = visible_video_or_404(db, video_id), None
        title = video.title
    else:
        video, series = None, series_or_404(db, series_id)
        title = series.title
    collection = None
    raw_collection = public_arg(request.args, "collection", "collection")
    if request.args.get("collection") and raw_collection is None:
        abort(404)
    if raw_collection is not None:
        collection = visible_collection_or_404(db, raw_collection)
    items = _action_items(
        db, video, series, collection,
        history={"1": True, "log": "log", "next": "next"}.get(request.args.get("history"), False),
        started=request.args.get("started") == "1",
        context=request.args.get("in") or None,
        page=request.args.get("page") or None,
        in_my_list=request.args.get("my_list") == "1",
    )
    template = "browse/_actions.html" if wants_fragment() else "browse/actions.html"
    return render_template(template, title=title, items=items)


@browse_bp.post("/watch/<video:video_id>/progress")
@viewer_required
def save_progress(video_id):
    db = get_db()
    video = visible_video_or_404(db, video_id)
    position = request.form.get("position", type=float)
    # `float` reads "nan" and "inf" too: neither is a place in a video.
    if position is None or not math.isfinite(position) or position < 0:
        abort(400)
    writes.save_progress(video, position, request.form.get("in"))
    return "", 204


def _skips(segments):
    """The player's `data-skips`: the first intro (`{"start", "end"}`) and the credits' start, or None for neither."""
    intro = next(({"start": s["start"], "end": s["end"]} for s in segments if s["kind"] == "intro"), None)
    credits = next(({"start": s["start"]} for s in segments if s["kind"] == "credits"), None)
    return {"intro": intro, "credits": credits} if intro or credits else None
