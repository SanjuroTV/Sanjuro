"""The watch page: one video, the facts about it, its subtitle tracks, and what plays next.

`context` is the series or collection it's watched in (the watch page's `?in=`), which decides Up next and Previous.
"""

from pathlib import Path

from flask import current_app, g, request, url_for

from ... import helper, plugin_host, prefs, public_ids
from ...library import collection_store, contexts, display, meta, subtitles
from ...library.paging import decode_cursor, encode_cursor
from ...models import Collection
from ..common import can_see_collection, editable_hand_ordered, video_values
from .cards import Cards, detail_poster, stills

UP_NEXT = 10  # Up next as the page opens: also what autoplay and Next play
UP_NEXT_MORE = 25  # each further load as the list scrolls


def _up_next_cursor(ids, shown):
    """Where Up next continues: the last video shown, and how many were shown in all (for the numbers)."""
    return encode_cursor([ids[-1], shown]) if ids else None


def _context(db, video, param):
    """The Context it's watched in: `param`'s when it resolves and may be seen; with none asked for, an
    episode's series."""
    context = contexts.parse_context(db, param, url_for=url_for)
    if context is not None and context.collection is not None and not can_see_collection(context.collection):
        context = None
    if context is None and not param:
        context = contexts.default_context(db, video, url_for)
    return context


def _removable(db, video_id, param):
    """`{"id", "title"}` of the hand-ordered collection `param` names, when this person can take this video out."""
    kind, _, rest = (param or "").partition(":")
    collection_id = public_ids.decode("collection", rest) if kind == "collection" else None
    if collection_id is None:
        return None
    collection = db.get(Collection, collection_id)
    if collection is None or not can_see_collection(collection) or editable_hand_ordered(collection) is None:
        return None
    if collection_store.item_id_for(db, collection.id, video_id=video_id) is None:
        return None
    return {"id": public_ids.encode("collection", collection.id), "title": collection.title}


def _chapters(doc):
    """`[{start, title}, …]` when the file has two or more chapters, else `[]`.

    One chapter, a missing key and a chapter that isn't a start plus a title all look the same: nothing to mark.
    """
    found = []
    for chapter in (doc or {}).get("chapters") or []:
        if not isinstance(chapter, dict) or not isinstance(chapter.get("title"), str):
            continue
        title = " ".join(chapter["title"].split())
        try:
            start = float(chapter.get("start"))
        except (TypeError, ValueError):
            continue
        if not title or start < 0 or start != start:
            continue
        found.append({"start": start, "title": title})
    return found if len(found) >= 2 else []


def _media(doc, shown=None):
    """What the scan's probe found in the file: `{"container", "video_codec", "audio_codecs", "width", "height",
    "display_width", "display_height"}`, names as ffprobe gives them (`"mov,mp4,m4a,3gp,3g2,mj2"`, `"h264"`,
    `["aac"]`). `width` and `height` are the stored frame's; `display_*` the size the picture is shown at, which a
    plugin may correct (`shown`: the file is then served saying so). Whether a player can
    play it depends on the device and its software, so the server doesn't say; a client asks its own player."""
    doc = doc or {}
    display_width, display_height = display.served(doc, shown)
    return {
        "container": doc.get("container"),
        "video_codec": doc.get("video_codec"),
        "audio_codecs": list(doc.get("audio_codecs") or []),
        "width": doc.get("width"),
        "height": doc.get("height"),
        "display_width": display_width,
        "display_height": display_height,
    }


def _unavailable(video):
    """What the videos' folder is on, when this video's file isn't there because that's away: "drive", "elsewhere" (another computer), "card" or
    "other", else None. Only servers with a helper know (`helper`), and it's asked only when the file isn't there."""
    if not helper.present() or video.file is None or (Path(current_app.config["CONTENT_DIR"]) / video.file.path).is_file():
        return None
    there = helper.glance()
    chosen = there["chosen"] if there else None
    return chosen["kind"] if chosen and not chosen["available"] else None


def away(video):
    """Why a video that's open can't go on: as `_unavailable`, or "file" when its file isn't there and nothing says more, as on a server
    without a helper. None while the file is there."""
    if video.file is None or (Path(current_app.config["CONTENT_DIR"]) / video.file.path).is_file():
        return None
    return _unavailable(video) or "file"


def watch(db, video, param):
    """`{"video": card with "description", "playable" (in a browser) and "media" (what the file is, so a client
    decides whether its own player plays it: see `_media`), "facts", "context", "up_next", "up_next_more",
    "previous", "start", "autoplay_next", "preferences", "segments", "previews", "subtitles", "start_subtitle",
    "default_subtitle", "chapters", "remove_from", "shelves", "plugins", "unavailable"}`. `plugins` is what enabled plugins add, each under
    its name (`plugin_host.page_data`).

    `preferences` are the profile's (`prefs.of`), by key. `start_subtitle` is the subtitle track the player turns on
    (`prefs.start_subtitle`: none while subtitles are off, or when nothing is in the default language), and
    `default_subtitle` the one in the default language, on or off; both by name, or None.

    `facts` are `[{"key", "label", "values"}]`, in the fields' order. `context` is `{"kind", "label", "param",
    "id"}` (the series' or collection's public id), or None: then `up_next` is empty and `previous` None.
    `up_next` holds up to ten cards, and `up_next_more` is the cursor `up_next_page` continues from (None when
    nothing follows them); `previous` is a public id. `start` is where to resume (0 when finished or
    not started). `subtitles` are `[{"name", "label", "srclang"}]`. `chapters` are `[{"start", "title"}]` when
    the file has two or more, else `[]`. `remove_from` names the hand-ordered collection it was opened from,
    when this person may take it out. `segments` are where its parts are, from enabled plugins: `[{"kind": "intro" |
    "credits", "start", "end"}]` (a credits' `end` is None: they run to the end). `previews` are small frames of the
    video for the player's bar, from an enabled plugin (`plugin_host.previews`), or None. A hidden video (only
    library editors see it) has no context, subtitles, chapters, segments, previews or My List.

    `shelves` are what enabled plugins show under the details, as `Cards.shelves`:
    for a visible movie or other video, never an episode (its series' page has them).

    `unavailable` says why it can't play for now (`_unavailable`), or None.
    """
    context = _context(db, video, param)
    up_next = context.up_next(db, video.id, UP_NEXT + 1) if context is not None and video.visible else None
    if up_next is None:
        context = None
    up_next_more = _up_next_cursor(up_next[:UP_NEXT], UP_NEXT) if up_next and len(up_next) > UP_NEXT else None
    up_next = up_next[:UP_NEXT] if up_next is not None else None
    previous_id = context.previous(db, video.id) if context is not None else None
    shelves = plugin_host.shelves("watch", db, video, g.profile.id) if video.visible and video.kind != "episode" else []
    shelf_videos = [i for shelf in shelves for kind, i in shelf["items"] if kind == "video"]
    shelf_series = [i for shelf in shelves for kind, i in shelf["items"] if kind == "series"]
    # Posters for the shelves only: the page's own card and Up next use stills.
    cards = Cards(db, [video.id] + list(up_next or []) + shelf_videos, shelf_series, my_list=bool(video.visible), posters=True)
    card = stills([cards.featured(video.id, hidden=True)])[0]
    card["playable"] = bool(video.visible)
    # A movie's poster, beside the about box (movies only: never an episode's or another video's).
    card["detail_poster"] = (
        detail_poster(_PosterOf(video), url_for("browse.video_poster", video_id=video.id)) if video.kind == "movie" else None
    )
    shown = display.shapes(db, [video]).get(video.id) if video.visible and video.file is not None else None
    card["media"] = _media(video.file.probe, shown) if video.visible and video.file is not None else None
    values = video_values(db, [video])[video.id]
    fields = meta.fields_by_key(db, values)
    found_context = None
    if context is not None:
        found_context = {
            "kind": context.kind,
            "label": context.label,
            "param": context.param,
            "id": public_ids.encode(context.kind, (context.series or context.collection).id),
        }
    seen = card["progress"]
    values_now = prefs.of(db, g.profile.id)
    tracks = subtitles.tracks_for(db, current_app.config["DATA_DIR"], video.file) if video.visible else []
    languages = prefs.device_languages(request.accept_languages)
    return {
        "video": card,
        "unavailable": _unavailable(video),
        "facts": [
            {"key": key, "label": fields[key].label, "values": vals}
            for key, vals in values.items()
            if key in fields and key != meta.KIND_FIELD
        ],
        "context": found_context,
        "up_next": stills(cards.videos(up_next or [])),
        "up_next_more": up_next_more,
        "previous": public_ids.encode("video", previous_id) if previous_id is not None else None,
        "start": seen["position_s"] if seen and not seen["completed"] else 0,
        "autoplay_next": bool(values_now[prefs.AUTOPLAY_NEXT.key]),
        "preferences": values_now,
        "segments": plugin_host.segments(db, [video]).get(video.id, []) if video.visible else [],
        "previews": plugin_host.previews(db, [video]).get(video.id) if video.visible else None,
        "subtitles": [{"name": t["name"], "label": t["label"], "srclang": t["srclang"], "auto": t["auto"]} for t in tracks],
        "start_subtitle": prefs.start_subtitle(values_now, tracks, languages),
        "default_subtitle": prefs.default_subtitle(values_now, tracks, languages),
        "chapters": _chapters(video.file.probe) if video.visible and video.file is not None else [],
        "remove_from": _removable(db, video.id, param) if video.visible else None,
        "shelves": cards.shelves(shelves),
        "plugins": plugin_host.page_data("watch", db, video=video),
    }


def up_next_page(db, video, param, after):
    """Up next's next 25 after the cursor: `{"cards", "next", "shown"}` (`shown`: how many came before them), or
    None when the cursor doesn't fit or its video is no longer in the context.

    The cursor names the last video shown, and the page is that video's own Up next in the context: what the
    watch page would list if autoplay moved on to it. So every context continues the same way, with the reads Up
    next already makes (a seek for the video's key, then an index range after it; a hand-ordered collection's
    entries after its entry)."""
    values = decode_cursor(after, 2)
    if values is None or not all(isinstance(v, int) for v in values) or values[1] < 0:
        return None
    last_id, shown = values
    context = _context(db, video, param) if video.visible else None
    found = context.up_next(db, last_id, UP_NEXT_MORE + 1) if context is not None else None
    if found is None:
        return None
    ids = found[:UP_NEXT_MORE]
    following = _up_next_cursor(ids, shown + len(ids)) if len(found) > UP_NEXT_MORE else None
    return {"cards": Cards(db, ids).videos(ids), "next": following, "shown": shown}


class _PosterOf:
    """A movie's poster sources as `detail_poster` reads them: its chosen poster, else the folder's."""

    def __init__(self, video):
        self.art_poster = video.art_poster
        self.poster_path = video.poster_path
