"""Home: its rows in the order library editors chose (Arrange rows), each with its cards."""

from flask import g

from ... import plugin_host, public_ids
from ...library import lists, sets
from ...library.continuing import continuing
from ...library.paging import Page, fetch_page
from ..common import can_create_collections
from .cards import Cards, one_shape, stills, watch_later_id
from .rows import collection_listing, row_collection, shown_rows

SHELF = 12
CONTINUE_CAP = 20


def home(db):
    """Home's sections, in order: `{"kind", ...}` with the section's cards.

    `continue`: `cards`, each with `context` (the `in` it opens in) and `next` (`"episode"` or `"set"`: the one after
    a finished one, from the start; else None), and `more` (History has more) (`library/continuing.py`).
    `watch_later` (My List): `entries`, `collection` (its public id, or None before the first save), `limit`.
    Kept when empty, so a + on the page can fill it.
    `collection` (a library collection's row): `collection` (`{"id", "title", "smart", "remove_from"}`, the last
    its id when this person may take entries out, else None), `cards`.
    `movies`: `cards`. `videos`: `sets` (collection cards for the visible sets, A–Z, at most 12; shown on a line
    of their own before the videos) and `cards`. `series`: `cards` (series cards).
    A plugin's row (`plugin_host.rows`; Ratings' `for_you` and `because`), one section or more: `plugin` (its
    name), `title`, `anchor` (`{"kind", "id", "title"}` the row is about, or None) and `entries` (`{"kind":
    "video" | "series", "card"}`), at most a shelf.
    Rows that come out empty are left out, except My List, Movies and Series (Videos stays with only sets).

    Each row reads its own index range; the cards for all of them are then read once.
    """
    rows = shown_rows(db, "home")
    added = plugin_host.rows("home")
    sections = []
    for row in rows:
        if row.kind == "builtin" and row.builtin == "continue":
            # At most 20; the rest is in History. Series and sets bring their next episode or video.
            items, more = continuing(db, g.profile.id, CONTINUE_CAP)
            sections.append({"kind": "continue", "page": None, "continuing": items, "more": more})
        elif row.kind == "builtin" and row.builtin == "watch_later":
            if not can_create_collections():
                continue
            later_id = watch_later_id(db)
            page = fetch_page(db, lists.collection_entries(later_id), limit=SHELF) if later_id is not None else Page([], None, None)
            sections.append({"kind": "watch_later", "page": page, "collection_id": later_id, "limit": SHELF})
        elif row.kind == "builtin" and row.builtin == "movies":
            query = lists.movies(db)
            page = None if query is None else fetch_page(db, query.listing(), limit=SHELF)
            sections.append({"kind": "movies", "page": page})
        elif row.kind == "builtin" and row.builtin == "videos":
            # Everything that isn't a movie or an episode; shown only when there is some.
            query = lists.of_kind(db, "video")
            page = None if query is None else fetch_page(db, query.listing(), limit=SHELF)
            # The visible sets lead the row, a line of their own: the videos in them are left out of the rest.
            sections.append({"kind": "videos", "page": page, "sets": sets.visible_sets(db, limit=SHELF)})
        elif row.kind == "builtin" and row.builtin == "series":
            sections.append({"kind": "series", "page": fetch_page(db, lists.series_list(), limit=SHELF)})
        elif row.kind == "builtin" and row.builtin in added:
            plugin = added[row.builtin][0].name
            for found in plugin_host.row_sections("home", row.builtin, db, g.profile.id):
                # Twice a shelf: some may have been finished or hidden since they were picked.
                sections.append({
                    "kind": row.builtin, "page": None, "plugin": plugin, "title": str(found.get("title") or ""),
                    "anchor": found.get("anchor"), "items": list(found["items"])[: SHELF * 2],
                })  # fmt: skip
        elif row.kind == "collection":
            if row.collection.is_smart:
                listing, _query = collection_listing(db, row.collection)
            else:
                listing = lists.collection_videos(row.collection.id)
            sections.append({"kind": "collection", "page": fetch_page(db, listing, limit=SHELF), "row": row.collection})

    # My List's rows are entries, `(id, video_id, series_id, position)`: their videos and series join the reads.
    video_ids, series_ids, entry_sets = [], [], []
    for section in sections:
        video_ids += [item.video_id for item in section.get("continuing", [])]
        for kind, item_id in section.get("items", []) + ([section["anchor"]] if section.get("anchor") else []):
            (video_ids if kind == "video" else series_ids).append(item_id)
        page = section["page"]
        if page is None:
            continue
        if section["kind"] == "series":
            series_ids += [r[0] for r in page.rows]
        elif section["kind"] == "watch_later":
            video_ids += [r[1] for r in page.rows if r[1]]
            series_ids += [r[2] for r in page.rows if r[2]]
            entry_sets += [r[4] for r in page.rows if r[4]]
        else:
            video_ids += [r[0] for r in page.rows]
    set_ids = [i for section in sections for i in section.get("sets", [])] + entry_sets
    # Posters on rows of movies or series alone (Movies, Series, a plugin's of only those); Continue watching, My List
    # and collections' rows mix kinds, so they keep stills.
    cards = Cards(db, video_ids, series_ids, collection_ids=set_ids, posters=True)

    shown = []
    for section in sections:
        page, kind = section.pop("page"), section["kind"]
        if kind == "series":
            section["cards"] = cards.series_list(r[0] for r in page.rows)
        elif kind == "watch_later":
            section["entries"] = cards.entries(page.rows)
            stills(entry["card"] for entry in section["entries"] if entry["kind"] != "collection")
            later_id = section.pop("collection_id")
            section["collection"] = public_ids.encode("collection", later_id) if later_id is not None else None
        elif kind == "continue":
            section["cards"] = stills([
                {**card, "context": item.context, "next": item.next}
                for item in section.pop("continuing") if (card := cards.video(item.video_id))
            ])  # fmt: skip
        elif section.get("plugin"):
            section["entries"] = _entries(cards, section.pop("items"))
            one_shape(entry["card"] for entry in section["entries"] if entry["kind"] != "collection")
            if section["anchor"] is not None:
                section["anchor"] = _anchor(cards, section["anchor"])
                if section["anchor"] is None:
                    continue
        elif kind == "collection":
            collection = section.pop("row")
            section["collection"] = row_collection(collection)
            section["cards"] = stills(cards.videos(r[0] for r in page.rows))
        else:
            section["cards"] = one_shape(cards.videos(r[0] for r in page.rows)) if page else []
            if kind == "videos":
                section["sets"] = cards.collections(section["sets"])
        if kind in ("movies", "series", "watch_later") or section.get("cards") or section.get("sets") or section.get("entries"):
            shown.append(section)
    return shown


def _entries(cards, items):
    """Entries for a plugin's row, at most a shelf: what's since been finished, hidden or unlisted drops."""
    entries = cards.entries([(None, item_id if kind == "video" else None, item_id if kind == "series" else None, 0, None) for kind, item_id in items])
    entries = [e for e in entries if not (e["kind"] == "video" and (e["card"]["progress"] or {}).get("completed"))]
    for entry in entries:
        entry.pop("item", None)
    return entries[:SHELF]


def _anchor(cards, anchor):
    """`{"kind", "id", "title"}` of what a plugin's row is about (Because you liked), or None when it's gone."""
    kind, item_id = anchor
    card = cards.video(item_id) if kind == "video" else cards.series(item_id)
    return {"kind": kind, "id": card["id"], "title": card["title"]} if card is not None else None
