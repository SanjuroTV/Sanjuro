"""A collection's page: a smart one's videos, or a hand-ordered one's entries (videos and series), a page at a time;
and a set's page, laid out like a series' (`set_page`).

The caller checks the collection may be seen. Its editor (titles, settings, where it's a row) is the web's own.
"""

from flask import g, url_for

from ... import public_ids
from ...library import art, collection_store, contexts, lists, meta, resume, rules, sets
from ...library.paging import PAGE_SIZE, decode_cursor, fetch_page
from ..common import can_create_collections, editable_hand_ordered
from .cards import Cards, entry_ids, watch_later_id
from .rows import collection_listing


def count_unit(match):
    """The noun for a list of videos. A single kind rule names that kind."""
    kinds = {
        condition.get("value")
        for condition in match or []
        if condition.get("field") == meta.KIND_FIELD and condition.get("op") == "is"
    }
    if len(kinds) == 1 and kinds <= set(meta.KINDS):
        return kinds.pop()
    return "video"


def header(collection):
    """`{"id", "title", "description", "smart", "library", "my_list", "visibility", "image": {"wide"},
    "remove_from"}`: `remove_from` is its id when this person may take entries out."""
    ref = public_ids.encode("collection", collection.id)
    wide = (
        url_for("browse.collection_thumb", collection_id=collection.id, size="wide", v=art.token(collection.art_still))
        if collection.art_still
        else None
    )
    return {
        "id": ref,
        "title": collection.title,
        "description": collection.description,
        "smart": collection.is_smart,
        "library": collection.owner_id is None,
        "my_list": collection.is_my_list,
        "visibility": collection.visibility,
        "image": {"wide": wide},
        "remove_from": ref if editable_hand_ordered(collection) else None,
    }


def collection(db, collection, after=None, before=None, *, editing=False):
    """`{"collection": header, "page", "resume", ...}` and, for a smart collection, `cards`, `count` (None for a
    search rule, which isn't counted), `unit` and `summary` (its rules in words); for a hand-ordered one, `entries`.
    `resume` is a visible set's video to resume or play next, as on a series page (`{"card" (with "description"),
    "position_s", "play"}`), on its first page; otherwise None. `editing` (the editor's tiles) leaves out progress."""
    found = {"collection": header(collection), "resume": None}
    if collection.is_smart:
        listing, query = collection_listing(db, collection)
        page = fetch_page(db, listing, after=after, before=before, limit=PAGE_SIZE)
        ids = [row[0] for row in page.rows]
        match = (collection.rules or {}).get("match", [])
        fields = meta.fields_by_key(db, {c["field"] for c in match})
        found.update(
            page=page,
            cards=Cards(db, ids).videos(ids),
            count=query.count(db) if not query.is_search else None,
            unit=count_unit(match),
            summary=rules.describe(collection.rules, fields),
        )
    else:
        page = fetch_page(db, lists.collection_entries(collection.id), after=after, before=before, limit=PAGE_SIZE)
        profile = g.get("profile")
        target = None
        if not editing and page.prev_cursor is None and profile is not None and sets.active(collection):
            target = resume.set_resume(db, profile.id, collection.id)
        cards = _cards(db, page.rows, progress=not editing, extra=[target.video_id] if target else [])
        found.update(page=page, entries=cards.entries(page.rows))
        if target is not None:
            card = cards.featured(target.video_id)
            if card is not None:
                found["resume"] = {"card": card, "position_s": target.position_s, "play": target.play}
    return found


def _cards(db, rows, progress=True, extra=()):
    """One `Cards` for a page of entries, and any `extra` videos (the resume card's)."""
    video_ids, series_ids, set_ids = entry_ids(rows)
    return Cards(db, video_ids + list(extra), series_ids, collection_ids=set_ids, progress=progress)


def _entries(db, rows, progress=True):
    return _cards(db, rows, progress=progress).entries(rows)


def collection_more(db, collection, after, *, editing=False):
    """The next page as you scroll: `{"page", "cards" | "entries"}`, or None when the cursor doesn't fit."""
    if collection.is_smart:
        listing = collection_listing(db, collection)[0]
    else:
        listing = lists.collection_entries(collection.id)
    if decode_cursor(after, len(listing.keys)) is None:
        return None
    page = fetch_page(db, listing, after=after, limit=PAGE_SIZE)
    if collection.is_smart:
        ids = [row[0] for row in page.rows]
        return {"page": page, "cards": Cards(db, ids).videos(ids)}
    return {"page": page, "entries": _entries(db, page.rows, progress=not editing)}


SET_ENTRIES = 25  # a set page's list, and each load as it scrolls


def set_entries(db, collection, after=None):
    """A set's entries in its order, 25 at a time: `{"entries", "next"}`, or None when the cursor doesn't fit.
    `ix_collection_items_position`, bounded by the collection."""
    listing = lists.collection_entries(collection.id)
    if after and decode_cursor(after, len(listing.keys)) is None:
        return None
    page = fetch_page(db, listing, after=after, limit=SET_ENTRIES)
    return {"entries": _entries(db, page.rows), "next": page.next_cursor or None}


def set_page(db, collection):
    """A set's page: `{"collection": header, "set": {"count", "seconds", "saved"}, "resume", "entries", "next"}`.

    `resume` is what Play opens, as a series page's: `{"card" (with "description"), "position_s", "play", "state"}`,
    `state` "resume", "next", "start" (its first video: not started) or "again" (its first video: they finished
    its last). None when it has nothing to play. `entries` are its first 25 (`set_entries`); `next` continues
    them. `saved` says it's in this person's My List (None when they have none to keep).
    """
    page = fetch_page(db, lists.collection_entries(collection.id), limit=SET_ENTRIES)
    profile = g.get("profile")
    target = resume.set_resume(db, profile.id, collection.id) if profile is not None and sets.active(collection) else None
    if target is not None:
        play_id, position, play = target.video_id, target.position_s, target.play
        state = "next" if target.play else "resume"
    else:
        # Its first video: the first entry on this page that plays (a series entry gives its first episode).
        play_id = None
        for row in page.rows:
            picked = contexts.collection_follow_first(db, row)
            if picked is not None:
                play_id = picked
                break
        position, play = 0, True
        started = profile is not None and resume.set_started(db, profile.id, collection.id)
        state = "again" if started else "start"
    cards = _cards(db, page.rows, extra=[play_id] if play_id is not None else [])
    found = {"collection": header(collection), "resume": None}
    if play_id is not None:
        card = cards.featured(play_id)
        if card is not None:
            found["resume"] = {"card": card, "position_s": position, "play": play, "state": state}
    later = watch_later_id(db) if can_create_collections() else None
    found["set"] = {
        "count": lists.collection_counts(db, [collection]).get(collection.id, 0),
        "seconds": collection.set_seconds,
        "saved": (
            collection_store.item_id_for(db, later, set_id=collection.id) is not None
            if can_create_collections() and later is not None
            else (False if can_create_collections() else None)
        ),
    }
    found["entries"] = cards.entries(page.rows)
    found["next"] = page.next_cursor or None
    return found
