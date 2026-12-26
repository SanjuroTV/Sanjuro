"""Movies' and Series' showcases: the featured row, the shelves of library collections and genres, and the
genre shelves loaded as you scroll. Built on `lists`' listings."""

from dataclasses import dataclass

from sqlalchemy import text

from . import featured as featured_picks, genres, meta, rules
from .paging import decode_cursor, encode_cursor, fetch_page
from .lists import (
    collection_movies,
    collection_series,
    movies,
    movies_in_genre,
    movies_without_genre,
    series_added,
    series_genres_used,
    series_in_genre,
    series_without_genre,
)


def any_series(db):
    """Whether any series is listed: one seek on `ix_series_added (listed, id)`."""
    return db.scalar(text("SELECT 1 FROM series WHERE listed = 1 LIMIT 1")) is not None


@dataclass(frozen=True)
class SeriesShelf:
    """One sideways row on the series page. `next_cursor` continues it: the same index range, after the last id."""

    title: str
    series_ids: list[int]
    next_cursor: str | None = None
    collection_id: int | None = None
    genre: str | None = None
    no_genre: bool = False
    unstarted: bool = False


def series_showcase(db, rows, *, profile_id=None, placed=None, feature_limit=5, shelf_limit=6, genre_limit=None):
    """The series page: the day's featured series this person hasn't started, then its rows in the editors' order.

    `rows` are the page's shown rows (`pages.rows_of`, filtered by the caller):
    - `recent`: `series_added`
    - a hand-ordered collection: `collection_series`
    - a genre: `series_in_genre`
    - `other_genres`: `series_genre_shelves`, skipping `placed`: the value ids of every genre the page names, shown or
      not (by default, the genre rows in `rows`)
    - `no_genre`: `series_without_genre`, titled Everything else; no row when every series has a genre
    - `unstarted`: `featured.unstarted_for_viewer`, the day's random pool less what this person has started; no row
      before the first nightly build, or when they've started them all
    Each is one index range. The carousel is `featured.for_viewer`. Returns `(featured, shelves, more_genres,
    more_at)` as `movie_showcase` does; `([], [], None, 0)` when nothing is listed.
    """
    if not any_series(db):
        return [], [], None, 0
    featured = featured_picks.for_viewer(db, "series", profile_id, feature_limit)
    if placed is None:
        placed = frozenset(row.value_id for row in rows if row.kind == "genre")
    shelves, more_genres, more_at = [], None, None
    for row in rows:
        if row.kind == "builtin" and row.builtin == "recent":
            recent = fetch_page(db, series_added(), limit=shelf_limit)
            shelves.append(SeriesShelf("Recently added", [r[0] for r in recent.rows], next_cursor=recent.next_cursor))
        elif row.kind == "builtin" and row.builtin == "other_genres":
            found, more_genres = series_genre_shelves(db, limit=genre_limit or GENRE_SHELF_LIMIT, shelf_limit=shelf_limit, skip=placed)
            shelves.extend(found)
            more_at = len(shelves)
        elif row.kind == "builtin" and row.builtin == "no_genre":
            page = fetch_page(db, series_without_genre(), limit=shelf_limit)
            if page.rows:
                shelves.append(SeriesShelf(row.label, [r[0] for r in page.rows], next_cursor=page.next_cursor, no_genre=True))
        elif row.kind == "builtin" and row.builtin == "unstarted":
            ids = featured_picks.unstarted_for_viewer(db, profile_id)
            if ids:
                shelves.append(SeriesShelf(row.label, ids, unstarted=True))
        elif row.kind == "genre":
            page = fetch_page(db, series_in_genre(row.value_id), limit=shelf_limit)
            if page.rows:
                shelves.append(SeriesShelf(row.value, [r[0] for r in page.rows], next_cursor=page.next_cursor, genre=row.value))
        elif row.kind == "collection" and not row.collection.is_smart:
            page = fetch_page(db, collection_series(row.collection.id), limit=shelf_limit)
            if page.rows:
                shelves.append(
                    SeriesShelf(
                        row.collection.title,
                        [r[0] for r in page.rows],
                        next_cursor=page.next_cursor,
                        collection_id=row.collection.id,
                    )
                )
    return featured, shelves, more_genres, len(shelves) if more_at is None else more_at


def series_genre_shelves(db, *, after=None, limit=None, shelf_limit=6, skip=frozenset()):
    """The next genre rows on the series page, the genres most series have first.

    Genres are read a page at a time from `ix_field_values_series (field_id, series_count, id)` walked backwards from
    the cursor, leaving out `skip` (genres the page places itself). Each row is `series_in_genre`, newest first, on
    `series_genres`' primary key. `after` is the encoded `(series_count, id)` of the last genre already shown.
    Returns `(shelves, next_cursor)`.
    """
    limit = limit or GENRE_SHELF_LIMIT
    genre_field = meta.field_by_key(db, "genre")
    if genre_field is None:
        return [], None
    cursor = None
    if after:
        key = genre_cursor_key(after)
        if key is None:
            return [], None
        cursor = encode_cursor(list(key))
    listing = series_genres_used(genre_field.id)
    shelves, last = [], None
    while True:
        page = fetch_page(db, listing, after=cursor, limit=GENRE_PAGE)
        for value_id, value, count in page.rows:
            if value_id in skip:
                continue
            found = fetch_page(db, series_in_genre(value_id), limit=shelf_limit)
            ids = [row[0] for row in found.rows]
            if not ids:
                continue
            if len(shelves) >= limit:
                return shelves, encode_cursor(list(last))
            shelves.append(SeriesShelf(value, ids, next_cursor=found.next_cursor, genre=value))
            last = (count, value_id)
        if page.next_cursor is None:
            return shelves, None
        cursor = page.next_cursor


FEATURED_LIMIT = 5


GENRE_SHELF_LIMIT = 6


@dataclass(frozen=True)
class MovieShelf:
    """One sideways row on the movies page.

    `next_cursor` continues this row: the same index range, after the last id shown.
    """

    title: str
    video_ids: list[int]
    order: str
    genre: str | None = None
    next_cursor: str | None = None
    collection_id: int | None = None
    no_genre: bool = False


def movie_showcase(db, rows, *, profile_id=None, placed=None, feature_limit=FEATURED_LIMIT, shelf_limit=12, genre_limit=GENRE_SHELF_LIMIT, only=None):
    """The movies page above the full catalog: the day's featured movies this person hasn't started, then its
    rows in the editors' order.

    `rows` are the page's shown rows (`pages.rows_of`, filtered by the caller):
    - `recent`: visible movies on the kind value's added index
    - a collection: `collection_movies`, or a smart collection's compiled rules
    - a genre: `movies_in_genre`
    - `other_genres`: `movie_genre_shelves`, skipping `placed`: the value ids of every genre the
      page names, shown or not (by default, the genre rows in `rows`)
    - `no_genre`: `movies_without_genre`, titled Everything else; no row when every movie has a genre
    Each is one index range. The carousel is `featured.for_viewer`.
    Returns `(featured, shelves, more_genres, more_at)`: `more_at` is how many shelves come
    before the place further genre rows load. `([], [], None, 0)` when nothing is a movie.
    """
    added = movies(db, "added")
    if added is None:
        return [], [], None, 0
    featured = featured_picks.for_viewer(db, "movies", profile_id, feature_limit)
    if placed is None:
        placed = frozenset(row.value_id for row in rows if row.kind == "genre")
    shelves, more_genres, more_at = [], None, None
    for row in rows:
        if row.kind == "builtin" and row.builtin == "recent":
            page = fetch_page(db, added.listing(), limit=shelf_limit)
            if page.rows:
                shelves.append(MovieShelf("Recently added", [r[0] for r in page.rows], "added", next_cursor=page.next_cursor))
        elif row.kind == "builtin" and row.builtin == "other_genres":
            found, more_genres = movie_genre_shelves(db, limit=genre_limit, shelf_limit=shelf_limit, only=only, skip=placed)
            shelves.extend(found)
            more_at = len(shelves)
        elif row.kind == "builtin" and row.builtin == "no_genre":
            query = movies_without_genre(db, "added")
            page = None if query is None else fetch_page(db, query.listing(), limit=shelf_limit)
            if page is not None and page.rows:
                shelves.append(MovieShelf(row.label, [r[0] for r in page.rows], "added", next_cursor=page.next_cursor, no_genre=True))
        elif row.kind == "genre":
            query = movies_in_genre(db, row.value, "added")
            page = None if query is None else fetch_page(db, query.listing(), limit=shelf_limit)
            if page is not None and page.rows:
                shelves.append(MovieShelf(row.value, [r[0] for r in page.rows], "added", genre=row.value, next_cursor=page.next_cursor))
        elif row.kind == "collection":
            if row.collection.is_smart:
                query = rules.compile_rules(db, row.collection.rules)
                listing = query.listing()
            else:
                listing = collection_movies(row.collection.id)
            page = fetch_page(db, listing, limit=shelf_limit)
            if page.rows:
                shelves.append(
                    MovieShelf(
                        row.collection.title,
                        [r[0] for r in page.rows],
                        "added",
                        next_cursor=page.next_cursor,
                        collection_id=row.collection.id,
                    )
                )
    return featured, shelves, more_genres, len(shelves) if more_at is None else more_at


def movie_genre_shelves(db, *, after=None, limit=GENRE_SHELF_LIMIT, shelf_limit=12, only=None, skip=frozenset()):
    """The next genre rows on the movies page, most-used genres first.

    Genres are read a page at a time, most used first, from `ix_field_values_used (field_id, video_count, id)`
    walked backwards from the cursor, until `limit` rows have movies (a genre used only by series has none).
    `only` keeps just these names (None keeps every genre). Each row is `movies_in_genre` in added order:
    `video_id` descending on `ix_video_values_added`. `after` is the encoded `(video_count, id)` of the last
    genre already shown. `skip` holds the value ids of genres the page places itself (Arrange rows), which this
    leaves out. Returns `(shelves, next_cursor)`.
    """
    genre_field = meta.field_by_key(db, "genre")
    if genre_field is None:
        return [], None
    allowed = None if only is None else {name.casefold() for name in only}
    cursor = None
    if after:
        key = genre_cursor_key(after)
        if key is None:
            return [], None
        cursor = encode_cursor(list(key))
    kind_field = meta.field_by_key(db, meta.KIND_FIELD)
    if kind_field is not None:
        meta.remember_values(db, kind_field.id, ["movie"])
    listing = genres.most_used(genre_field.id).also("d.video_count > 0")
    shelves, last = [], None
    while True:
        page = fetch_page(db, listing, after=cursor, limit=GENRE_PAGE)
        # Each row compiles a rule that looks its genre up; read the page's at once first.
        meta.remember_values(db, genre_field.id, [row[1] for row in page.rows])
        for value_id, value, count, _links in page.rows:
            if value_id in skip or (allowed is not None and str(value).casefold() not in allowed):
                continue
            query = movies_in_genre(db, value, "added")
            if query is None:
                continue
            found = fetch_page(db, query.listing(), limit=shelf_limit)
            ids = [row[0] for row in found.rows]
            if not ids:
                continue
            if len(shelves) >= limit:
                return shelves, encode_cursor(list(last))
            shelves.append(MovieShelf(value, ids, "added", genre=value, next_cursor=found.next_cursor))
            last = (count, value_id)
        if page.next_cursor is None:
            return shelves, None
        cursor = page.next_cursor


# Genres read per statement while looking for the next genre rows.
GENRE_PAGE = 24


def genre_cursor_key(after):
    """A genre cursor's `(video_count, value id)`, or None when `after` is absent or malformed."""
    if not after:
        return None
    values = decode_cursor(after, 2)
    if values is None or not all(isinstance(v, int) for v in values):
        return None
    return tuple(values)
