"""The library's pages as JSON: Home, Movies, Series, Collections, a series, a collection, a video.

Each returns what its page function in `web/pages/` returns. A list or row that continues carries `next`, the
cursor to pass back as `after`; None at the end. A cursor that doesn't fit its list is a 404.
"""

from flask import jsonify, request

from ...db import get_db
from ...library import lists
from ...library.paging import PAGE_SIZE, decode_cursor, fetch_page, order_named
from ...models import Collection
from ..common import api_bp, can_see_collection, finding, series_or_404, visible_collection_or_404, visible_video_or_404
from ..pages import collection as collection_data
from ..pages import collections as collections_data
from ..pages import home as home_data
from ..pages import movies as movies_data
from ..pages import series as series_data
from ..pages import watch as watch_data
from .common import error, viewer_required

SERIES_ORDERS = ("title", "title_desc", "added")


def _after():
    return request.args.get("after") or None


def _page(db, listing, after):
    """A page of a listing from `after` (the start without one), or None when the cursor doesn't fit."""
    if after is not None and decode_cursor(after, len(listing.keys)) is None:
        return None
    return fetch_page(db, listing, after=after, limit=PAGE_SIZE)


def _found(value):
    return jsonify(value) if value is not None else error(404)


def _more(found):
    """A row's next cards: `{"cards", "next"}`, and its context when it has one."""
    if found is None:
        return error(404)
    return jsonify({key: found[key] for key in ("cards", "next", "context") if key in found})


@api_bp.get("/home")
@viewer_required
def home():
    """`{"sections", "finding"}`: Home's rows in the editors' order (`pages/home.py`), and why Movies or Series may be
    empty for now (`scanning.finding`; None when neither is)."""
    sections = home_data.home(get_db())
    empty = any(s["kind"] in ("movies", "series") and not s["cards"] for s in sections)
    return jsonify(sections=sections, finding=finding() if empty else None)


@api_bp.get("/movies")
@viewer_required
def movies():
    """`{"showcase", "finding"}`: the carousel and rows, or None when nothing is a movie (`pages/movies.py`), and then
    why, if they may still come (`scanning.finding`). Its `more` is the cursor further genre rows load from
    (`/movies/rows`)."""
    showcase = movies_data.showcase(get_db())
    return jsonify(showcase=showcase, finding=finding() if showcase is None else None)


@api_bp.get("/movies/rows")
@viewer_required
def movies_rows():
    """`{"rows", "next"}`: the six genre rows after `after`."""
    found = movies_data.genre_rows(get_db(), _after())
    if found is None:
        return error(404)
    rows, more = found
    return jsonify(rows=rows, next=more)


@api_bp.get("/movies/more")
@viewer_required
def movies_more():
    """A Recently added, genre or Everything else row's next six: `?order=` and `genre=` as the row has them (or
    `no_genre=1` for Everything else), and `after`."""
    order = order_named(request.args.get("order")).name
    return _more(movies_data.row_more(get_db(), order, request.args.get("genre") or None, _after(), no_genre=request.args.get("no_genre") == "1"))


@api_bp.get("/movies/collections/<collection:collection_id>/more")
@viewer_required
def movies_collection_more(collection_id):
    """A library collection row's next six on Movies."""
    db = get_db()
    collection = db.get(Collection, collection_id)
    if collection is None or collection.owner_id is not None or not can_see_collection(collection):
        return error(404)
    return _more(movies_data.collection_row_more(db, collection, _after()))


def _video_page(db, query, order):
    if query is None:
        return jsonify(order=order, cards=[], next=None)
    page = _page(db, query.listing(), _after())
    if page is None:
        return error(404)
    return jsonify(order=order, cards=movies_data.video_cards(db, page), next=page.next_cursor)


@api_bp.get("/movies/all")
@viewer_required
def movies_all():
    """Every movie, a page at a time: `{"order", "cards", "next"}`. `?order=` newest, oldest, title, title_desc
    or added."""
    db = get_db()
    order = order_named(request.args.get("order")).name
    return _video_page(db, lists.movies(db, order), order)


@api_bp.get("/movies/genre/<path:genre>")
@viewer_required
def movies_genre(genre):
    """One genre's movies, as `/movies/all`."""
    db = get_db()
    order = order_named(request.args.get("order")).name
    query = lists.movies_in_genre(db, genre, order)
    return error(404) if query is None else _video_page(db, query, order)


@api_bp.get("/movies/no-genre")
@viewer_required
def movies_no_genre():
    """Everything else, the movies with no genre, as `/movies/all`."""
    db = get_db()
    order = order_named(request.args.get("order")).name
    return _video_page(db, lists.movies_without_genre(db, order), order)


@api_bp.get("/series")
@viewer_required
def series():
    """`{"showcase", "finding"}`: the carousel and rows, or None when there are no series (`pages/series.py`), and then
    why, if they may still come (`scanning.finding`). Its `more` is the cursor further genre rows load from
    (`/series/rows`)."""
    showcase = series_data.showcase(get_db())
    return jsonify(showcase=showcase, finding=finding() if showcase is None else None)


@api_bp.get("/series/rows")
@viewer_required
def series_rows():
    """`{"rows", "next"}`: the six genre rows after `after`."""
    found = series_data.genre_rows(get_db(), _after(), max(request.args.get("start", 0, type=int) or 0, 0))
    if found is None:
        return error(404)
    rows, more = found
    return jsonify(rows=rows, next=more)


@api_bp.get("/series/more")
@viewer_required
def series_more():
    """The next six series of Recently added, a genre's row (`genre=`) or Everything else (`no_genre=1`)."""
    db = get_db()
    listing = series_data.row_listing(db, request.args.get("genre") or None, request.args.get("no_genre") == "1")
    return error(404) if listing is None else _more(series_data.row_more(db, listing, _after()))


def _series_page(db, listing):
    page = _page(db, listing, _after())
    if page is None:
        return error(404)
    return jsonify(order="added", cards=series_data.series_cards(db, page), next=page.next_cursor)


@api_bp.get("/series/genre/<path:genre>")
@viewer_required
def series_genre(genre):
    """Every series with this genre, newest first: `{"order", "cards", "next"}`."""
    db = get_db()
    found = series_data.genre_listing(db, genre)
    return error(404) if found is None else _series_page(db, found[0])


@api_bp.get("/series/no-genre")
@viewer_required
def series_no_genre():
    """Everything else, the series with no genre, newest first, as `/series/genre/<genre>`."""
    db = get_db()
    return _series_page(db, lists.series_without_genre())


@api_bp.get("/series/collections/<collection:collection_id>/more")
@viewer_required
def series_collection_more(collection_id):
    """A library collection row's next six on Series."""
    db = get_db()
    collection = db.get(Collection, collection_id)
    if collection is None or collection.owner_id is not None or collection.is_smart or not can_see_collection(collection):
        return error(404)
    return _more(series_data.row_more(db, lists.collection_series(collection_id), _after(), collection))


@api_bp.get("/series/all")
@viewer_required
def series_all():
    """Every series, a page at a time: `{"order", "cards", "next"}`. `?order=` title, title_desc or added."""
    db = get_db()
    order = request.args.get("order") if request.args.get("order") in SERIES_ORDERS else "title"
    listing = lists.series_added() if order == "added" else lists.series_list(descending=order == "title_desc")
    page = _page(db, listing, _after())
    if page is None:
        return error(404)
    return jsonify(order=order, cards=series_data.series_cards(db, page), next=page.next_cursor)


@api_bp.get("/series/<series:series_id>")
@viewer_required
def series_page(series_id):
    """One series: `{"series", "resume", "seasons", "episodes", "rows", "more"}` (`pages/series.py`). `?season=`
    picks the season `episodes` holds, which continues at `/series/<id>/seasons/<n>`; `more` continues the rows
    at `/series/<id>/seasons`."""
    db = get_db()
    series = series_or_404(db, series_id)
    season = request.args.get("season", type=int)
    if "season" in request.args and season is None:
        return error(404)
    page = series_data.series_page(db, series, season, rows=True)
    if season is not None and (page["episodes"] is None or page["episodes"]["season"] != season):
        return error(404)
    return jsonify(page)


@api_bp.get("/series/<series:series_id>/seasons")
@viewer_required
def series_seasons(series_id):
    """`{"rows", "next"}`: the six season rows after `after`."""
    db = get_db()
    found = series_data.seasons_more(db, series_or_404(db, series_id), _after())
    if found is None:
        return error(404)
    rows, more = found
    return jsonify(rows=rows, next=more)


@api_bp.get("/series/<series:series_id>/seasons/<int:season>")
@viewer_required
def series_season(series_id, season):
    """`{"season", "cards", "next"}`: a season's episodes, 25 at a time, from `after`."""
    db = get_db()
    found = series_data.season_episodes(db, series_or_404(db, series_id), season, _after())
    if found is None or (not found["cards"] and _after() is None):
        return error(404)
    return jsonify(found)


@api_bp.get("/series/<series:series_id>/seasons/<int:season>/more")
@viewer_required
def series_episodes_more(series_id, season):
    """A season row's next six episodes."""
    db = get_db()
    return _more(series_data.episodes_more(db, series_or_404(db, series_id), season, _after()))


@api_bp.get("/collections")
@viewer_required
def collections():
    """`{"mine": {"cards", "next"} or None, "public"}`: your collections (`?sort=` recent or title, `after` for
    the next page), then other people's public ones."""
    db = get_db()
    sort = request.args.get("sort") if request.args.get("sort") in ("recent", "title") else "recent"
    after = _after()
    if after is not None:
        found = collections_data.mine_more(db, sort, after)
        if found is None:
            return error(404)
        cards, page = found
        return jsonify(mine={"cards": cards, "next": page.next_cursor}, public=None)
    found = collections_data.collections(db, sort)
    mine = found["mine"]
    return jsonify(
        mine={"cards": mine["cards"], "next": mine["page"].next_cursor} if mine else None,
        public=found["public"],
    )


@api_bp.get("/collections/<collection:collection_id>")
@viewer_required
def collection(collection_id):
    """A collection: `{"collection", "cards" (smart) | "entries" (hand-ordered), "next", ...}`
    (`pages/collection.py`); `after` for the next page."""
    db = get_db()
    found_collection = visible_collection_or_404(db, collection_id)
    after = _after()
    if after is not None:
        found = collection_data.collection_more(db, found_collection, after)
        if found is None:
            return error(404)
        found["collection"] = collection_data.header(found_collection)
        found["resume"] = None
    else:
        found = collection_data.collection(db, found_collection)
    page = found.pop("page")
    return jsonify({**found, "next": page.next_cursor})


@api_bp.get("/videos/<video:video_id>")
@viewer_required
def video(video_id):
    """One video, as the watch page has it (`pages/watch.py`). `?in=` the series or collection it's watched in
    (`series:<id>` or `collection:<id>`), as the cards' `context` gives it."""
    db = get_db()
    return jsonify(watch_data.watch(db, visible_video_or_404(db, video_id), request.args.get("in")))


@api_bp.get("/videos/<video:video_id>/away")
@viewer_required
def video_away(video_id):
    """`{"away"}`: why a video that's open can't go on, or None while its file is there. To ask again and again while it's away."""
    return {"away": watch_data.away(visible_video_or_404(get_db(), video_id))}


@api_bp.get("/videos/<video:video_id>/up-next")
@viewer_required
def video_up_next(video_id):
    """Up next's next 25 cards after `after` (`up_next_more`, then each page's `next`), in the same `?in=`."""
    db = get_db()
    return _more(watch_data.up_next_page(db, visible_video_or_404(db, video_id), request.args.get("in"), _after()))
