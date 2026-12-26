"""Movies: the showcase and its shelves, a genre, Everything else, All movies, and the rows loaded as you scroll."""

from flask import abort, make_response, redirect, render_template, request, url_for

from ...db import get_db
from ...library import lists, meta
from ...library.paging import DEFAULT_ORDER, order_named
from ...models import Collection
from ..common import browse_bp, can_see_collection, viewer_required
from ..pages import movies as movies_page
from .shared import orders, video_list


def _linked(row):
    """A Movies row with the web's links: its heading's (`url`) and where its next cards load (`more`)."""
    if row["kind"] == "collection":
        url = url_for("browse.collection_page", collection_id=row["collection_id"], **{"from": "movies"})
        more = url_for("browse.movies_collection_more", collection_id=row["collection_id"])
    elif row["kind"] == "all":
        url = url_for("browse.movies_all", order=row["order"])
        more = url_for("browse.movies_more", order=row["order"])
    elif row["kind"] == "no_genre":
        url = url_for("browse.movies_no_genre", order=row["order"])
        more = url_for("browse.movies_more", order=row["order"], no_genre=1)
    else:
        url = url_for("browse.movies_genre", genre=row["genre"], order=row["order"])
        more = url_for("browse.movies_more", order=row["order"], genre=row["genre"])
    return {**row, "url": url, "more": more if row["next"] else None, "cursor": row["next"] or ""}


def _cards_response(found):
    response = make_response(
        render_template(
            "browse/_video_cards.html",
            cards=found["cards"],
            context=found["context"],
            remove_from=(found.get("collection") or {}).get("remove_from"),
        )
    )
    if found["next"]:
        response.headers["X-Next-Cursor"] = found["next"]
    return response


@browse_bp.get("/movies/genre/<path:genre>")
@viewer_required
def movies_genre(genre):
    """Movies of one genre. The same index range as a genre row on /movies."""
    db = get_db()
    order = order_named(request.args.get("order"))
    query = lists.movies_in_genre(db, genre, order.name)
    if query is None:
        abort(404)
    return video_list(
        db,
        query.listing(),
        lambda: query.count(db),
        heading=genre,
        unit="movie",
        posters=True,
        select_rules={"match": [{"field": "kind", "op": "is", "value": "movie"}, {"field": "genre", "op": "has", "value": genre}], "sort": order.name},
        order=order.name,
        orders=orders(),
        back=(url_for("browse.movies"), "Movies"),
    )


@browse_bp.get("/movies/no-genre")
@viewer_required
def movies_no_genre():
    """Everything else: movies with no genre. The same index range as that row on /movies."""
    db = get_db()
    order = order_named(request.args.get("order"))
    query = lists.movies_without_genre(db, order.name)
    return video_list(
        db,
        None if query is None else query.listing(),
        lambda: query.count(db),
        heading="Everything else",
        note="Movies with no genre.",
        unit="movie",
        posters=True,
        select_rules={"match": [{"field": "kind", "op": "is", "value": meta.NO_GENRE}], "sort": order.name},
        order=order.name,
        orders=orders(),
        back=(url_for("browse.movies"), "Movies"),
    )


@browse_bp.get("/movies/all")
@viewer_required
def movies_all():
    """Every visible movie, one page at a time. A fragment request returns the next cards."""
    db = get_db()
    order = order_named(request.args.get("order"))
    query = lists.movies(db, order.name)
    return video_list(
        db,
        None if query is None else query.listing(),
        lambda: query.count(db),
        heading="All movies",
        unit="movie",
        posters=True,
        select_rules={"match": [{"field": "kind", "op": "is", "value": "movie"}], "sort": order.name},
        order=order.name,
        orders=orders(),
        back=(url_for("browse.movies"), "Movies"),
    )


@browse_bp.get("/movies/more")
@viewer_required
def movies_more():
    """The next six movies in one row. The same index range as that row."""
    db = get_db()
    order = order_named(request.args.get("order"))
    found = movies_page.row_more(db, order.name, request.args.get("genre") or None, request.args.get("after"), no_genre=request.args.get("no_genre") == "1")
    if found is None:
        abort(404)
    return _cards_response(found)


@browse_bp.get("/movies/collection/<collection:collection_id>/more")
@viewer_required
def movies_collection_more(collection_id):
    """The next six movies in a library collection. The same index range as that row."""
    db = get_db()
    collection = db.get(Collection, collection_id)
    if collection is None or collection.owner_id is not None or not can_see_collection(collection):
        abort(404)
    found = movies_page.collection_row_more(db, collection, request.args.get("after"))
    if found is None:
        abort(404)
    return _cards_response(found)


@browse_bp.get("/movies/shelves")
@viewer_required
def movies_shelves():
    """The next six genre rows. Same reads as the rows on /movies."""
    db = get_db()
    found = movies_page.genre_rows(db, request.args.get("after"))
    if found is None:
        abort(404)
    rows, more = found
    start = request.args.get("start", 0, type=int) or 0
    response = make_response(
        render_template("browse/_movie_shelves.html", shelves=[_linked(row) for row in rows], shelf_start=max(start, 0))
    )
    if more:
        response.headers["X-Next-Cursor"] = more
    return response


@browse_bp.get("/movies")
@viewer_required
def movies():
    order = request.args.get("order")
    paging = request.args.get("after") or request.args.get("before")
    if paging or (order and order_named(order).name != DEFAULT_ORDER):
        args = {key: request.args.get(key) for key in ("order", "after", "before") if request.args.get(key)}
        if "order" in args:
            args["order"] = order_named(args["order"]).name
        return redirect(url_for("browse.movies_all", **args))
    showcase = movies_page.showcase(get_db())
    if showcase is not None:
        showcase["rows"] = [_linked(row) for row in showcase["rows"]]
    return render_template("browse/movies.html", showcase=showcase)
