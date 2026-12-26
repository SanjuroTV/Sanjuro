"""Series: the showcase (a carousel, then rows), a row's next series, a page of All series, and one series' page
(laid out like the watch page: its picture with what Play opens, its facts, and one season's episodes), a
season's next episodes, and for the API's older shape a row per season and the further seasons.

A showcase row is `{"title", "kind": "added" | "collection" | "genre" | "no_genre" | "unstarted", "genre" (a genre row's),
"collection_id", "collection" (as `rows.row_collection`, or None), "n" (its place among the page's rows), "next",
"cards"}`. A season row is
`{"title", "season", "next", "cards"}`.
"""

from flask import g, url_for

from ... import plugin_host, public_ids
from ...models import Video
from ...library import contexts, lists, loaders, meta, pages, series_genres, showcases
from ...library import resume as resume_points
from ...library.paging import decode_cursor, encode_cursor, fetch_page
from .cards import Cards, detail_poster, stills
from .rows import SHELF_ROW, row_collection, visible_rows


def _rows(db, shelf_rows, cards, start=0):
    """These rows with their cards, leaving out any that came out empty. Their collections in one read."""
    ids = [shelf.collection_id for shelf in shelf_rows if shelf.collection_id is not None]
    collections = {collection.id: collection for collection in loaders.load_collections(db, ids)}
    rows = []
    for n, shelf in enumerate(shelf_rows, start=start + 1):
        found = cards.series_list(shelf.series_ids)
        if not found:
            continue
        collection = collections.get(shelf.collection_id) if shelf.collection_id is not None else None
        if shelf.collection_id is not None:
            kind = "collection"
        elif shelf.genre is not None:
            kind = "genre"
        elif shelf.no_genre:
            kind = "no_genre"
        elif shelf.unstarted:
            kind = "unstarted"
        else:
            kind = "added"
        rows.append(
            {
                "title": shelf.title,
                "kind": kind,
                "genre": shelf.genre,
                "collection_id": public_ids.encode("collection", shelf.collection_id) if shelf.collection_id is not None else None,
                "collection": row_collection(collection) if collection is not None else None,
                "n": n,
                "next": shelf.next_cursor or None,
                "cards": found,
            }
        )
    return rows


def _placed(every):
    """The genres the page places itself, shown or not: Every other genre leaves them out."""
    return frozenset(row.value_id for row in every if row.kind == "genre")


def showcase(db):
    """`{"featured": [series cards with "description"], "rows", "more", "more_at"}`, or None when there are no
    series. `featured` is the day's picks this person hasn't started (`library.featured`), and may be empty. `more`
    is the cursor further genre rows load from (`genre_rows`), and `more_at` how many rows come before that place."""
    if not showcases.any_series(db):
        return None
    every = pages.rows_of(db, "series")
    featured_ids, shelf_rows, more, more_at = showcases.series_showcase(
        db, visible_rows(every), profile_id=g.profile.id, placed=_placed(every), shelf_limit=SHELF_ROW
    )
    wanted = list(dict.fromkeys(list(featured_ids) + [i for shelf in shelf_rows for i in shelf.series_ids]))
    cards = Cards(db, series_ids=wanted, posters=True)
    rows = _rows(db, shelf_rows, cards)
    # Rows that come out empty are dropped, so count where further genre rows load in the rows kept.
    kept = {row["n"] for row in rows}
    more_at = sum(1 for n in range(1, more_at + 1) if n in kept)
    # The carousel draws wide stills; its cards are new dicts, so the rows keep their posters.
    featured = stills([card for card in (cards.featured_series(i) for i in featured_ids) if card is not None])
    return {"featured": featured, "rows": rows, "more": more, "more_at": more_at}


def genre_rows(db, after, start=0):
    """`(rows, next)`: the next six genre rows after `after`, as on Series; None when the cursor doesn't fit. `start`
    is how many rows the page already has, for each row's `n`."""
    if showcases.genre_cursor_key(after) is None:
        return None
    shelf_rows, more = showcases.series_genre_shelves(db, after=after, shelf_limit=SHELF_ROW, skip=_placed(pages.rows_of(db, "series")))
    cards = Cards(db, series_ids=list(dict.fromkeys(i for shelf in shelf_rows for i in shelf.series_ids)), posters=True)
    return _rows(db, shelf_rows, cards, start), more


def row_listing(db, genre=None, no_genre=False):
    """The listing a Recently added, genre (`genre`) or Everything else (`no_genre`) row continues on, or None when
    there's no such genre."""
    if no_genre:
        return lists.series_without_genre()
    if genre:
        found = lists.series_genre(db, genre)
        return None if found is None else lists.series_in_genre(found[0])
    return lists.series_added()


def genre_listing(db, genre):
    """`(listing, count)` for a genre's series, newest first, or None when there's no such genre."""
    found = lists.series_genre(db, genre)
    if found is None:
        return None
    value_id, count = found
    return lists.series_in_genre(value_id), count


def series_cards(db, page):
    """Series cards for a page of a series listing, in order (All series)."""
    ids = [row[0] for row in page.rows]
    return Cards(db, series_ids=ids, posters=True).series_list(ids)


def row_more(db, listing, after, collection=None):
    """A row's next six series: `{"cards", "next", "collection"}`, or None when the cursor doesn't fit."""
    if decode_cursor(after, len(listing.keys)) is None:
        return None
    page = fetch_page(db, listing, after=after, limit=SHELF_ROW)
    return {
        "cards": series_cards(db, page),
        "next": page.next_cursor,
        "collection": row_collection(collection) if collection is not None else None,
    }


def season_title(number):
    return f"Season {number}" if number else "Other"


def _season_slice(seasons, after):
    """The next six seasons, and a cursor when more remain. None when `after` is present and not a season cursor."""
    if after:
        values = decode_cursor(after, 1)
        if values is None or not isinstance(values[0], int):
            return None
        seasons = [number for number in seasons if number > values[0]]
    shown = seasons[:SHELF_ROW]
    more = encode_cursor([shown[-1]]) if len(seasons) > SHELF_ROW else None
    return shown, more


def _season_pages(db, series, numbers):
    """The first six episodes of each of these seasons: one index range per season."""
    return [(number, fetch_page(db, lists.series_episodes(series.id, number), limit=SHELF_ROW)) for number in numbers]


def _season_rows(pages, cards):
    rows = []
    for number, page in pages:
        found = cards.videos(row[0] for row in page.rows)
        if found:
            rows.append({"title": season_title(number), "season": number, "next": page.next_cursor or None, "cards": found})
    return rows


EPISODES = 25  # a series page's episode list, and each load as it scrolls

# Fields whose values differ from one episode to the next: not facts about the series.
EPISODE_ONLY_FIELDS = {meta.KIND_FIELD, "director", "writer"}


def _series_facts(db, series_id, first_id):
    """The first episode's values, as the watch page's `facts`, for the fields that describe a whole series, in the
    fields' order; but its genres are the series' own (`series_genres`, worked out from every episode), the ones whose
    rows it's in on Series. One read of the episode's links (by primary key), one of the series' genres
    (`ix_series_genres_series`)."""
    values = {key: vals for key, vals in meta.values_of(db, [first_id])[first_id].items() if key != "genre"}
    genres = series_genres.names_of(db, series_id)
    if genres:
        values["genre"] = genres
    fields = meta.fields_by_key(db, values)
    keys = sorted((key for key in values if key in fields and key not in EPISODE_ONLY_FIELDS), key=lambda key: (fields[key].position, fields[key].id))
    return [{"key": key, "label": fields[key].label, "values": values[key]} for key in keys]


def _episodes_page(db, series, season, after=None):
    """A season's next 25 episode ids: `ix_videos_series`, by `(series_id, visible, season_no)`, in episode order.
    None when the cursor doesn't fit."""
    listing = lists.series_episodes(series.id, season)
    if after and decode_cursor(after, len(listing.keys)) is None:
        return None
    return fetch_page(db, listing, after=after, limit=EPISODES)


def season_episodes(db, series, season, after=None):
    """A season's episodes, 25 at a time: `{"season", "cards", "next"}`, or None when the cursor doesn't fit."""
    page = _episodes_page(db, series, season, after)
    if page is None:
        return None
    ids = [row[0] for row in page.rows]
    return {"season": season, "cards": Cards(db, ids).videos(ids), "next": page.next_cursor or None}


def series_page(db, series, season=None, *, rows=False):
    """One series: `{"series", "resume", "seasons", "episodes"}`, and with `rows` (the API's older shape) `"rows"`
    and `"more"`.

    `series` is `{"id", "title", "description", "listed", "saved", "image", "years", "seasons", "episodes",
    "seconds", "facts", "poster"}`, and what enabled plugins add (`plugin_host.page_data("series")`: Ratings' `rating`, as
    the watch page's); `image` a series card's,
    `years` `[first, last]` from its first and last episodes (None when neither has one), `seasons` the numbered
    seasons, `seconds` its running time, `facts` as the watch page's (from its first episode, but genres the series' own).

    `resume` is the episode the page's Play opens, `{"card" (with "description"), "position_s", "play", "state"}`:
    `state` "resume" (`position_s` in), "next" (the first episode after the one they finished that they haven't seen
    this time round, as Continue watching offers), "start" (its first episode: they haven't started it) or "again"
    (its first episode: nothing after the one they finished is left to see). `play` is true for
    all but "resume". None when it has no episodes.

    `seasons` lists `{"number", "title"}`. `episodes` is one season's first 25, as `season_episodes`: `season`
    when it has episodes, else the resume episode's season, else the first. `shelves` are what enabled plugins show
    after the seasons (Ratings' **More like this**), as `Cards.shelves`; none for an unlisted series.
    """
    numbers = lists.season_numbers(db, series.id)
    ends = lists.series_ends(db, series.id)
    target = resume_points.series_resume(db, g.profile.id, series.id)
    resume_id = None
    if target is not None:
        resume_id, position, play = target.video_id, target.position_s, target.play
        state = "next" if target.play else "resume"
    elif ends is not None:
        resume_id, position, play = ends[0][0], 0, True
        state = "again" if resume_points.series_started(db, g.profile.id, series.id) else "start"
    if season not in numbers:
        # The resume episode is in the session already (`series_resume` read it), or is the first episode.
        resume_video = db.get(Video, resume_id) if resume_id is not None else None
        season = resume_video.season_no if resume_video is not None else None
        if season not in numbers:
            season = numbers[0] if numbers else None
    page = _episodes_page(db, series, season) if season is not None else None
    episode_ids = [row[0] for row in page.rows] if page is not None else []
    shelves = plugin_host.shelves("series", db, series, g.profile.id) if series.listed else []
    shelf_videos = [i for shelf in shelves for kind, i in shelf["items"] if kind == "video"]
    shelf_series = [i for shelf in shelves for kind, i in shelf["items"] if kind == "series"]
    # Posters for the shelves (More like this); episodes are never posters.
    cards = Cards(db, episode_ids + ([resume_id] if resume_id is not None else []) + shelf_videos, [series.id] + shelf_series, posters=True)
    resume = None
    if resume_id is not None:
        card = cards.featured(resume_id)
        if card is not None:
            resume = {"card": card, "position_s": position, "play": play, "state": state}
    # The page's own card is drawn wide (its poster is `poster`, below): a still.
    show = stills([cards.series(series.id) or {}])[0]
    found = sorted(year for (_id, year) in ends if year) if ends is not None else []
    result = {
        "series": {
            "id": public_ids.encode("series", series.id),
            "title": series.title,
            "description": series.description,
            "listed": bool(series.listed),
            "saved": bool(series.listed) and bool(show.get("saved")),
            "image": show.get("image") or {"poster": None, "still": None, "wide": None},
            "years": [found[0], found[-1]] if found else None,
            "seasons": show.get("seasons", 0),
            "episodes": series.visible_episodes,
            "seconds": series.visible_seconds,
            "facts": _series_facts(db, series.id, ends[0][0]) if ends is not None else [],
            # Its poster beside the about box, whatever the Posters preference says; None without one.
            "poster": detail_poster(series, url_for("browse.series_poster", series_id=series.id)),
        },
        "resume": resume,
        "seasons": [{"number": number, "title": season_title(number)} for number in numbers],
        "episodes": (
            {"season": season, "cards": cards.videos(episode_ids), "next": page.next_cursor or None} if page is not None else None
        ),
        "shelves": cards.shelves(shelves),
    }
    # What enabled plugins add: to the series (`"series"`, Ratings' `rating`), and to the page's data.
    added = plugin_host.page_data("series", db, series=series)
    result["series"].update(added.pop("series", None) or {})
    result.update(added)
    if rows:
        shown, more = _season_slice(numbers, None)
        pages = _season_pages(db, series, shown)
        row_cards = Cards(db, [row[0] for _number, page in pages for row in page.rows])
        result["rows"] = _season_rows(pages, row_cards)
        result["more"] = more
    return result


def seasons_more(db, series, after):
    """`(rows, next)`: the next six season rows after `after`, or None when it isn't a season cursor."""
    sliced = _season_slice(lists.season_numbers(db, series.id), after)
    if sliced is None:
        return None
    shown, more = sliced
    pages = _season_pages(db, series, shown)
    cards = Cards(db, [row[0] for _number, page in pages for row in page.rows])
    return _season_rows(pages, cards), more


def episodes_more(db, series, season, after):
    """A season row's next six episodes: `{"cards", "next", "context"}`, or None when the cursor doesn't fit."""
    listing = lists.series_episodes(series.id, season)
    if decode_cursor(after, len(listing.keys)) is None:
        return None
    page = fetch_page(db, listing, after=after, limit=SHELF_ROW)
    ids = [row[0] for row in page.rows]
    return {"cards": Cards(db, ids).videos(ids), "next": page.next_cursor, "context": contexts.context_param("series", series.id)}
