"""Series: the list and its rows, All series, a series' page, its seasons and episodes."""

from flask import abort, g, make_response, redirect, render_template, request, url_for

from ... import public_ids
from ...db import get_db
from ...library import contexts, lists
from ...library import resume as resume_points
from ...models import Collection
from ..common import (
    browse_bp,
    fragment_page,
    fragment_response,
    page_of,
    series_or_404,
    viewer_required,
    wants_fragment,
)
from ..pages import series as series_data
from .collections import series_back
from .shared import video_list


def _linked_row(row):
    """A Series showcase row with the web's links: its heading's (`url`) and where its next series load (`more`)."""
    if row["kind"] == "added":
        url, more = url_for("browse.series_all", order="added"), url_for("browse.series_more")
    elif row["kind"] == "genre":
        url, more = url_for("browse.series_genre", genre=row["genre"]), url_for("browse.series_more", genre=row["genre"])
    elif row["kind"] == "no_genre":
        url, more = url_for("browse.series_no_genre"), url_for("browse.series_more", no_genre=1)
    elif row["kind"] == "unstarted":  # the whole row is there: its heading opens nothing, and nothing more loads
        url, more = None, None
    else:
        url = url_for("browse.collection_page", collection_id=row["collection_id"], **{"from": "series"})
        more = url_for("browse.series_collection_more", collection_id=row["collection_id"])
    return {**row, "url": url, "more": more if row["next"] else None, "cursor": row["next"] or ""}


def _cards_response(template, found, **context):
    response = make_response(render_template(template, **context))
    if found["next"]:
        response.headers["X-Next-Cursor"] = found["next"]
    return response


@browse_bp.get("/series")
@viewer_required
def series_list():
    """The day's featured series in a carousel, then the rows library editors arranged: Recently added, library
    collections of series, You haven't started, genres (further genre rows load as you scroll) and Everything else.

    The Recently added heading opens every series in that order; a genre's, every series with it.
    """
    showcase = series_data.showcase(get_db())
    if showcase is not None:
        showcase["rows"] = [_linked_row(row) for row in showcase["rows"]]
    return render_template("browse/series_list.html", showcase=showcase)


SERIES_ORDERS = (
    ("title", "Title A to Z"),
    ("title_desc", "Title Z to A"),
    ("added", "Recently added"),
)


def _series_order():
    """The series catalog order. Anything else is title A to Z."""
    name = request.args.get("order")
    return name if name in ("title_desc", "added") else "title"


def _series_catalog_listing(order):
    """Every listed series in one indexed order.

    Title either way is `series_list` on `ix_series_listed`. Newest first is
    `series_added` on `ix_series_added`, the same range as the Recently added row.
    """
    if order == "added":
        return lists.series_added()
    return lists.series_list(descending=order == "title_desc")


@browse_bp.get("/series/all")
@viewer_required
def series_all():
    """Every listed series. A fragment request returns the next cards."""
    db = get_db()
    order = _series_order()
    listing = _series_catalog_listing(order)
    series_origin = "all" if order == "title" else f"all.{order}"
    return _grid_page(
        db, listing, heading="All series", count=lists.listed_series_count(db), origin=series_origin, order=order,
        orders=SERIES_ORDERS,
    )  # fmt: skip


def _grid_page(db, listing, *, heading, count, origin, note=None, order=None, orders=None):
    """A grid of series (All series, a genre's, Everything else's). A fragment request returns the next cards."""
    if wants_fragment():
        page = fragment_page(db, listing)
        return fragment_response(
            render_template("browse/_series_cards.html", cards=series_data.series_cards(db, page), origin=origin),
            page,
        )
    page = page_of(db, listing)
    return render_template(
        "browse/series_all.html",
        heading=heading,
        note=note,
        page=page,
        count=count,
        cards=series_data.series_cards(db, page),
        series_origin=origin,
        order=order,
        orders=orders,
    )


@browse_bp.get("/series/genre/<path:genre>")
@viewer_required
def series_genre(genre):
    """Every series with this genre, newest first: the same index range as its row on /series."""
    db = get_db()
    found = series_data.genre_listing(db, genre)
    if found is None:
        abort(404)
    listing, count = found
    return _grid_page(db, listing, heading=genre, count=count, origin=f"genre.{genre}")


@browse_bp.get("/series/no-genre")
@viewer_required
def series_no_genre():
    """Everything else: series with no genre, newest first. The same index range as that row on /series."""
    db = get_db()
    return _grid_page(
        db, lists.series_without_genre(), heading="Everything else", note="Series with no genre.",
        count=lists.series_without_genre_count(db), origin="no-genre",
    )  # fmt: skip


@browse_bp.get("/series/shelves")
@viewer_required
def series_shelves():
    """The next six genre rows. Same reads as the rows on /series."""
    db = get_db()
    start = max(request.args.get("start", 0, type=int) or 0, 0)
    found = series_data.genre_rows(db, request.args.get("after"), start)
    if found is None:
        abort(404)
    rows, more = found
    response = make_response(render_template("browse/_series_rows.html", shelves=[_linked_row(row) for row in rows]))
    if more:
        response.headers["X-Next-Cursor"] = more
    return response


def _series_card_page(db, listing, collection=None):
    """The next six series in one row. 404 when the cursor does not fit the listing."""
    found = series_data.row_more(db, listing, request.args.get("after"), collection)
    if found is None:
        abort(404)
    remove_from = (found["collection"] or {}).get("remove_from")
    return _cards_response("browse/_series_cards.html", found, cards=found["cards"], remove_from=remove_from)


@browse_bp.get("/series/more")
@viewer_required
def series_more():
    """The next six series in Recently added, a genre's row (`genre=`) or Everything else (`no_genre=1`). The same
    index range as that row."""
    db = get_db()
    listing = series_data.row_listing(db, request.args.get("genre") or None, request.args.get("no_genre") == "1")
    if listing is None:
        abort(404)
    return _series_card_page(db, listing)


@browse_bp.get("/series/collection/<collection:collection_id>/more")
@viewer_required
def series_collection_more(collection_id):
    """The next six series in a library collection. The same index range as that row."""
    db = get_db()
    collection = db.get(Collection, collection_id)
    if collection is None or collection.owner_id is not None or collection.is_smart:
        abort(404)
    return _series_card_page(db, lists.collection_series(collection_id), collection)


def _episodes_response(series_id, found):
    """A season's episode list items, with where the next ones load in `X-Next-Cursor`."""
    response = make_response(
        render_template(
            "browse/_series_episodes.html", episodes=found["cards"], series={"id": series_id}, highlight=None
        )
    )
    if found["next"]:
        response.headers["X-Next-Cursor"] = found["next"]
    return response


@browse_bp.get("/series/<series:series_id>")
@viewer_required
def series_page(series_id):
    """One series, laid out like the watch page: its picture with what Play opens, its facts and description,
    and one season's episodes (`?season=`; a fragment request returns just that list)."""
    db = get_db()
    series = series_or_404(db, series_id)
    season = request.args.get("season", type=int)
    if "season" in request.args and season is None:
        abort(404)
    page = series_data.series_page(db, series, season)
    if season is not None and (page["episodes"] is None or page["episodes"]["season"] != season):
        abort(404)
    episodes = page["episodes"]
    if wants_fragment():
        if episodes is None:
            abort(404)
        return _episodes_response(page["series"]["id"], episodes)
    return render_template(
        "browse/series.html",
        series=page["series"],
        resume=page["resume"],
        seasons=page["seasons"],
        episodes=episodes,
        context="series:" + page["series"]["id"],
        back=series_back(db),
        shelves=page["shelves"],
        page_data=page,
    )


@browse_bp.get("/series/<series:series_id>/play")
@viewer_required
def series_play(series_id):
    """A started series' card: the episode to resume or play next, on the watch page; the series page when
    there's nothing to resume or play next (nothing after the episode they finished is left to see, or that
    episode was hidden)."""
    db = get_db()
    series = series_or_404(db, series_id)
    target = resume_points.series_resume(db, g.profile.id, series.id)
    ref = public_ids.encode("series", series.id)
    if target is None:
        return redirect(url_for("browse.series_page", series_id=ref))
    return redirect(url_for("browse.watch", video_id=public_ids.encode("video", target.video_id), **{"in": f"series:{ref}"}))


@browse_bp.get("/series/<series:series_id>/season/<int:season>")
@viewer_required
def series_season(series_id, season):
    """One season, in episode order. Older links: the series page shows each season itself now."""
    db = get_db()
    series = series_or_404(db, series_id)
    count = lists.season_episode_count(db, series.id, season)
    if not count:
        abort(404)
    title = series_data.season_title(season)
    return video_list(
        db,
        lists.series_episodes(series.id, season),
        lambda: count,
        heading=title,
        page_title=f"{series.title} · {title}",
        unit="episode",
        context=contexts.context_param("series", series.id),
        back=(url_for("browse.series_page", series_id=series.id), series.title),
    )


@browse_bp.get("/series/<series:series_id>/more")
@viewer_required
def series_episodes_more(series_id):
    """A season's next 25 episodes for the series page's list. The same index range as the list."""
    db = get_db()
    series = series_or_404(db, series_id)
    season = request.args.get("season", type=int)
    after = request.args.get("after")
    if season is None or not after:
        abort(404)
    found = series_data.season_episodes(db, series, season, after)
    if found is None:
        abort(404)
    return _episodes_response(public_ids.encode("series", series.id), found)
