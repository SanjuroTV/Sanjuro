"""Collections: your own collections, a page at a time, then other people's public ones; and My List."""

from flask import g

from ... import public_ids
from ...library import lists
from ...library.paging import PAGE_SIZE, Page, decode_cursor, fetch_page
from ..common import can_create_collections
from .cards import Cards, entry_ids, watch_later_id

PUBLIC_ROW = 24


def collections(db, sort, after=None, before=None):
    """`{"mine": {"cards", "page"} or None, "public": [cards]}`.

    `mine` is None for someone who can't make collections. Its `page` is the paging state (`next_cursor`,
    `prev_cursor`). Public ones carry their owner's name. One read for every card on the page.
    """
    page = None
    if can_create_collections():
        page = fetch_page(db, lists.personal_collections(g.profile.id, sort), after=after, before=before, limit=PAGE_SIZE)
    public_page = fetch_page(db, lists.public_collections(g.profile.id), limit=PUBLIC_ROW)
    own_ids = [row[0] for row in page.rows] if page else []
    others_ids = [row[0] for row in public_page.rows]
    cards = Cards(db, collection_ids=own_ids + others_ids, owners=True)
    return {
        "mine": {"cards": cards.collections(own_ids), "page": page} if page is not None else None,
        "public": cards.collections(others_ids),
    }


def mine_more(db, sort, after):
    """The next page of your collections: `(cards, page)`, or None when the cursor doesn't fit."""
    listing = lists.personal_collections(g.profile.id, sort)
    if decode_cursor(after, len(listing.keys)) is None:
        return None
    page = fetch_page(db, listing, after=after, limit=PAGE_SIZE)
    ids = [row[0] for row in page.rows]
    return Cards(db, collection_ids=ids, owners=True).collections(ids), page



def my_list(db, show="all", after=None, before=None, *, scrolling=False):
    """This person's My List: `{"collection": its public id, or None before the first save, "entries", "page"}`.

    `show` keeps movies or series (`lists.my_list_entries`): one range on `(collection_id, position, id)`, then
    the page's cards. With `scrolling`, None when the cursor doesn't fit.
    """
    collection_id = watch_later_id(db)
    if collection_id is None:
        return None if scrolling else {"collection": None, "entries": [], "page": Page([], None, None)}
    listing = lists.my_list_entries(collection_id, show)
    if scrolling and decode_cursor(after, len(listing.keys)) is None:
        return None
    page = fetch_page(db, listing, after=after, before=before, limit=PAGE_SIZE)
    video_ids, series_ids, set_ids = entry_ids(page.rows)
    cards = Cards(db, video_ids, series_ids, collection_ids=set_ids)
    return {"collection": public_ids.encode("collection", collection_id), "entries": cards.entries(page.rows), "page": page}


def entry(db, video_id=None, series_id=None, set_id=None):
    """One My List entry's card, for a page to put first in its My List rows after a +, or None when it isn't shown
    (a hidden video, an unlisted series, a set that's hidden)."""
    cards = Cards(db, [video_id] if video_id else [], [series_id] if series_id else [], collection_ids=[set_id] if set_id else [])
    found = cards.entries([(0, video_id, series_id, 0, set_id)])
    return found[0] if found else None
