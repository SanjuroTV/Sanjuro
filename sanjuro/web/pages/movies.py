"""Movies: the showcase (a carousel, then rows), its rows' next cards, further genre rows, and a page of videos.

A row is

    {"title", "kind": "collection" | "all" | "genre" | "no_genre", "genre" (a genre row's), "order" (its listing's),
     "collection_id" (a collection row's public id), "collection" (that row as `rows.row_collection`, or None),
     "context" (the watch page's `in` for its cards, or None: a movie from a genre row plays on its own),
     "next" (the cursor its next cards load from, or None), "cards"}
"""

from flask import g

from ... import public_ids
from ...library import contexts, lists, loaders, pages, showcases
from ...library.paging import decode_cursor, fetch_page
from .cards import Cards, one_shape, stills
from .rows import SHELF_ROW, collection_listing, row_collection, visible_rows


def _row(shelf, collections, cards):
    collection = collections.get(shelf.collection_id) if shelf.collection_id is not None else None
    if shelf.collection_id is not None:
        kind = "collection"
    elif shelf.no_genre:
        kind = "no_genre"
    elif shelf.genre is None:
        kind = "all"
    else:
        kind = "genre"
    return {
        "title": shelf.title,
        "kind": kind,
        "genre": shelf.genre,
        "order": shelf.order,
        "collection_id": public_ids.encode("collection", shelf.collection_id) if shelf.collection_id is not None else None,
        "collection": row_collection(collection) if collection is not None else None,
        "context": contexts.context_param("collection", shelf.collection_id) if shelf.collection_id is not None else None,
        "next": shelf.next_cursor or None,
        # A smart collection's row may hold more than movies, and its next six may differ: always stills.
        "cards": (stills if collection is not None and collection.is_smart else one_shape)(cards.videos(shelf.video_ids)),
    }


def _rows(db, shelf_rows, cards):
    """These rows with their cards, leaving out any that came out empty. Their collections in one read."""
    ids = [shelf.collection_id for shelf in shelf_rows if shelf.collection_id is not None]
    collections = {collection.id: collection for collection in loaders.load_collections(db, ids)}
    found = [_row(shelf, collections, cards) for shelf in shelf_rows]
    return [row for row in found if row["cards"]]


def _cards_for(db, shelf_rows, extra=()):
    """Cards (with genres, for the year · genres line) for every movie on these rows, and `extra`, in one read."""
    wanted = list(dict.fromkeys([i for shelf in shelf_rows for i in shelf.video_ids] + list(extra)))
    return Cards(db, wanted, genres=True, posters=True)


def showcase(db):
    """`{"featured": [cards with "description"], "rows", "more", "more_at"}`, or None when nothing is a movie,
    or every movie is hidden (their files are missing, as just after a restore).
    `featured` is the day's picks this person hasn't started (`library.featured`), and may be empty.

    `rows` are `showcases.movie_showcase`'s: six movies each, and six genre rows. `more` is the cursor further
    genre rows load from (`genre_rows`), and `more_at` how many rows come before the place they load.
    """
    if lists.movies(db) is None:
        return None
    every = pages.rows_of(db, "movies")
    placed = frozenset(row.value_id for row in every if row.kind == "genre")  # off ones too: they stay off
    featured_ids, shelf_rows, more_genres, more_at = showcases.movie_showcase(
        db, visible_rows(every), profile_id=g.profile.id, placed=placed, shelf_limit=SHELF_ROW
    )
    # Rows that come out empty are dropped, so count where further genre rows load in the rows kept.
    more_at = sum(1 for shelf in shelf_rows[:more_at] if shelf.video_ids)
    cards = _cards_for(db, shelf_rows, featured_ids)
    # Empty when this person has started every title in the day's pool: the page still has its rows.
    # The carousel draws wide stills; its cards are new dicts, so the rows keep their posters.
    featured = stills([card for card in (cards.featured(i) for i in featured_ids) if card is not None])
    rows = _rows(db, shelf_rows, cards)
    # Nothing came out: because no movie is visible, or because the editors turned the rows off? The kind's counter says.
    if not featured and not rows and not lists.kind_counts(db).get("movie"):
        return None
    return {"featured": featured, "rows": rows, "more": more_genres, "more_at": more_at}


def genre_rows(db, after):
    """`(rows, next)`: the next six genre rows after `after`, as on Movies; None when the cursor doesn't fit."""
    if showcases.genre_cursor_key(after) is None:
        return None
    placed = frozenset(row.value_id for row in pages.rows_of(db, "movies") if row.kind == "genre")
    shelf_rows, more = showcases.movie_genre_shelves(db, after=after, shelf_limit=SHELF_ROW, skip=placed)
    return _rows(db, shelf_rows, _cards_for(db, shelf_rows)), more


def _more(db, listing, after, context=None):
    if decode_cursor(after, len(listing.keys)) is None:
        return None
    page = fetch_page(db, listing, after=after, limit=SHELF_ROW)
    ids = [row[0] for row in page.rows]
    return {"cards": one_shape(Cards(db, ids, genres=True, posters=True).videos(ids)), "next": page.next_cursor, "context": context}


def row_more(db, order, genre, after, no_genre=False):
    """A genre, Everything else (`no_genre`) or Recently added row's next six cards: `{"cards", "next", "context"}`, or None when there's no
    such row or the cursor doesn't fit it."""
    if no_genre:
        query = lists.movies_without_genre(db, order)
    else:
        query = lists.movies_in_genre(db, genre, order) if genre else lists.movies(db, order)
    return None if query is None else _more(db, query.listing(), after)


def collection_row_more(db, collection, after):
    """A library collection row's next six cards, as `row_more`. The caller checks it may be seen."""
    listing = collection_listing(db, collection)[0] if collection.is_smart else lists.collection_movies(collection.id)
    found = _more(db, listing, after, contexts.context_param("collection", collection.id))
    if found is not None and collection.is_smart:
        stills(found["cards"])  # as on the page: a smart collection's row is always stills
    if found is not None:
        found["collection"] = row_collection(collection)
    return found


def video_cards(db, page, posters=False):
    """Cards for a page of a video listing, in order (All movies, a genre, Everything else, a field value, Browse, a season)."""
    ids = [row[0] for row in page.rows]
    return one_shape(Cards(db, ids, posters=posters).videos(ids))
