"""Featured picks: the titles the Movies and Series carousels show. Once they're stored, the `featured.built`
event tells plugins (Ratings builds each person's recommendations then).

A background run (`build`) walks every visible movie and every listed series in keyset batches, scores each
title that can make a header, and stores a ranked pool per page for the day (`featured_picks`). It runs nightly
in the container (`schedule`, behind `NIGHTLY`), or by `flask featured refresh`. No request reads the whole
library: a page view reads the newest pool (at most `POOL` rows by key) and leaves out what the viewer has
started (`for_viewer`). With no pool yet it falls back to the first page of Recently added, filtered the same way.
An enabled plugin may offer each person's own titles first (`plugin_host.featured`; Ratings' recommendations): those
that can make a header (`can_feature`) lead, and the pool fills the rest.

Reads, by statement:
- the walk: `(value_id, visible, video_id)` of `ix_video_values_added` from the last id seen, `BATCH` at a time;
  for series `(listed, id)` of `ix_series_added`. Each batch's columns by primary key, and their directors and
  genres on `video_values`' primary key `(video_id, value_id)`.
- the pool: `max(day)` for the page, then that day's ranks, on `featured_picks`' primary key `(page, day, rank)`.
  Series' You haven't started row is a pool of its own (`DAILY`): random listed series, read the same way.
- a plugin's offer (at most `POOL` ids), whether each can make a header: `videos` by primary key `IN`, and the
  movie kind on `video_values`' primary key `(video_id, value_id)`; `series` by primary key `IN`.
- the viewer's movies: `watch_progress` by primary key `(profile_id, video_id)` for the pool's ids, and what
  enabled plugins say they don't want (`plugin_host.not_wanted`; Ratings' Not for me, by primary key).
- the viewer's series: per pool series, its episodes on `ix_videos_series`, each joined to `watch_progress` by
  primary key. One statement for the pool, a column per series.
"""

import heapq
import random
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import bindparam, delete, func, select, text
from sqlalchemy.orm import Session

from .. import background, plugin_host, runs
from ..db import engine, write_transaction
from ..models import FeaturedPick, FeaturedRun, ReviewItem, Series, Video
from . import lists, meta
from .paging import fetch_page
from .thumbs import thumb_path

# Titles per page kept in a day's pool: enough that a viewer who has started many still gets a full carousel.
POOL = 30
# Series' You haven't started row: a random pool of listed series per day (stored as its own page), of which each
# person sees up to DAILY_SHOWN they haven't started.
DAILY = "unstarted"
DAILY_POOL = 60
DAILY_SHOWN = 12
# How many the carousel shows.
SHOWN = 5
# How many of each pool plugins hear of (`featured.built`).
FEATURED_FIRST = 10
# Ids read per statement while walking the library.
BATCH = 500
# The best this many candidates are kept while walking, for the variety pass.
KEEP = 300
# Days of pools kept; titles featured in the last REST_DAYS rest.
KEEP_DAYS = 7
REST_DAYS = 3
# When the day's build runs (local time), and how long after the server starts it builds a missing pool.
RUN_AT_HOUR = 4
START_DELAY_S = 60


def today(now=None):
    """The local day, as `YYYY-MM-DD` (the server's time zone: `TZ` in the container)."""
    return (now or datetime.now().astimezone()).strftime("%Y-%m-%d")


# --- The build -------------------------------------------------------------------------------------------------


def _movie_batches(db, kind_value_id):
    """Visible movie ids, `BATCH` at a time, from the start of `ix_video_values_added`'s range for the kind."""
    after = 0
    while True:
        ids = list(
            db.scalars(
                text(
                    "SELECT video_id FROM video_values WHERE value_id = :value_id AND visible = 1 AND video_id > :after "
                    "ORDER BY video_id LIMIT :limit"
                ),
                {"value_id": kind_value_id, "after": after, "limit": BATCH},
            )
        )
        if not ids:
            return
        yield ids
        after = ids[-1]


def _series_batches(db):
    """Listed series ids, `BATCH` at a time, on `ix_series_added (listed, id)`."""
    after = 0
    while True:
        ids = list(
            db.scalars(
                text("SELECT id FROM series WHERE listed = 1 AND id > :after ORDER BY id LIMIT :limit"),
                {"after": after, "limit": BATCH},
            )
        )
        if not ids:
            return
        yield ids
        after = ids[-1]


def _values_of(db, video_ids, field_ids):
    """`{video_id: {field_id: [value_id, ...]}}` for these videos and fields: `video_values`' primary key."""
    found = {}
    if not video_ids or not field_ids:
        return found
    rows = db.execute(
        text(
            "SELECT vv.video_id, fv.field_id, vv.value_id FROM video_values vv "
            "CROSS JOIN field_values fv ON fv.id = vv.value_id "
            "WHERE vv.video_id IN :ids AND fv.field_id IN :fields ORDER BY vv.video_id, vv.value_id"
        ).bindparams(bindparam("ids", expanding=True), bindparam("fields", expanding=True)),
        {"ids": list(video_ids), "fields": list(field_ids)},
    )
    for video_id, field_id, value_id in rows:
        found.setdefault(video_id, {}).setdefault(field_id, []).append(value_id)
    return found


def _rested(db, page, day):
    """Titles this page featured in the last REST_DAYS days before `day`: at most REST_DAYS pools."""
    start = datetime.strptime(day, "%Y-%m-%d")
    days = [(start - timedelta(days=n)).strftime("%Y-%m-%d") for n in range(1, REST_DAYS + 1)]
    column = FeaturedPick.video_id if page == "movies" else FeaturedPick.series_id
    rested = set()
    for one in days:  # a statement per day, each a range of the primary key `(page, day, rank)`
        rested.update(
            db.scalars(
                select(column).where(FeaturedPick.page == page, FeaturedPick.day == one).order_by(FeaturedPick.rank)
            )
        )
    return rested


def _score(item_id, top_id, rested, rng):
    """Newer titles first, with some chance in it; a title featured lately rests."""
    fresh = item_id / top_id if top_id else 0.0
    return fresh + 0.8 * rng.random() - (2.0 if item_id in rested else 0.0)


def _varied(candidates, limit):
    """Up to `limit` of `(score, id, director, genre)`, best first, with at most one per director and genres
    spread out: each earlier pick of the same genre costs 0.6."""
    left = sorted(candidates, reverse=True)
    picked, directors, genres = [], set(), {}
    while left and len(picked) < limit:
        best, best_at = None, None
        for at, (score, item_id, director, genre) in enumerate(left):
            if director is not None and director in directors:
                continue
            value = score - 0.6 * genres.get(genre, 0)
            if best is None or value > best:
                best, best_at = value, at
        if best_at is None:
            break
        _score_, item_id, director, genre = left.pop(best_at)
        picked.append(item_id)
        if director is not None:
            directors.add(director)
        genres[genre] = genres.get(genre, 0) + 1
    return picked


# Whether a video is in a Needs review group: a seek on `ix_review_items_video` per row read.
_NEEDS_REVIEW = select(ReviewItem.group_id).where(ReviewItem.video_id == Video.id).exists().label("needs_review")


def _has_still(data_dir, video):
    return bool(video.art_still) or thumb_path(data_dir, video.id).is_file()


def _movie_can_feature(data_dir, row):
    """Whether a movie can make a header: a description and a still, and not waiting for review."""
    return not row.needs_review and bool((row.description or "").strip()) and _has_still(data_dir, row)


def _series_can_feature(row):
    """Whether a listed series can make a header: a description, and an episode shown (its picture is its chosen
    still or its first episode's, so any listed series has one)."""
    return bool((row.description or "").strip()) and bool(row.visible_episodes)


def can_feature(db, data_dir, page, ids):
    """The ids of these that can make the page's header, as the nightly build decides: for `movies`, visible
    movies (`_movie_can_feature`); for `series`, listed series (`_series_can_feature`). A set.

    Reads by primary key, however many there are: the movie kind on `video_values` `(video_id, value_id)`, then
    `videos`; or `series`.
    """
    ids = list(dict.fromkeys(ids))
    if not ids:
        return set()
    if page == "series":
        rows = db.execute(
            select(Series.id, Series.description, Series.visible_episodes).where(Series.id.in_(ids), Series.listed.is_(True))
        ).all()
        return {row.id for row in rows if _series_can_feature(row)}
    kind = lists.movies(db)
    if kind is None:
        return set()
    movies = list(
        db.scalars(
            text("SELECT video_id FROM video_values WHERE video_id IN :ids AND value_id = :value_id AND visible = 1")
            .bindparams(bindparam("ids", expanding=True)),
            {"ids": ids, "value_id": kind.driver.id},
        )
    )
    if not movies:
        return set()
    rows = db.execute(
        select(Video.id, Video.description, Video.art_still, _NEEDS_REVIEW).where(Video.id.in_(movies))
    ).all()
    return {row.id for row in rows if _movie_can_feature(data_dir, row)}


def movie_pool(db, data_dir, day, rng):
    """`(pool, looked)`: the day's ranked movie ids, and how many movies were looked at."""
    kind = lists.movies(db)
    if kind is None:
        return [], 0
    director = meta.field_by_key(db, "director")
    genre = meta.field_by_key(db, "genre")
    fields = [f.id for f in (director, genre) if f is not None]
    top_id = db.scalar(select(func.max(Video.id))) or 0
    rested = _rested(db, "movies", day)
    kept, looked = [], 0
    for ids in _movie_batches(db, kind.driver.id):
        looked += len(ids)
        rows = db.execute(
            select(Video.id, Video.description, Video.art_still, _NEEDS_REVIEW).where(Video.id.in_(ids))
        ).all()
        values = _values_of(db, [row.id for row in rows], fields)
        for row in rows:
            if not _movie_can_feature(data_dir, row):
                continue
            mine = values.get(row.id, {})
            directors = mine.get(director.id, []) if director is not None else []
            genres = mine.get(genre.id, []) if genre is not None else []
            entry = (_score(row.id, top_id, rested, rng), row.id, directors[0] if directors else None, genres[0] if genres else None)
            if len(kept) < KEEP:
                heapq.heappush(kept, entry)
            else:
                heapq.heappushpop(kept, entry)
        db.rollback()  # a read transaction per batch, not one for the whole walk
    return _varied(kept, POOL), looked


def series_pool(db, day, rng):
    """`(pool, looked)`: the day's ranked series ids, and how many series were looked at."""
    top_id = db.scalar(select(func.max(Series.id))) or 0
    rested = _rested(db, "series", day)
    kept, looked = [], 0
    for ids in _series_batches(db):
        looked += len(ids)
        rows = db.execute(
            select(Series.id, Series.description, Series.visible_episodes).where(Series.id.in_(ids))
        ).all()
        for row in rows:
            if not _series_can_feature(row):
                continue
            entry = (_score(row.id, top_id, rested, rng), row.id, None, None)
            if len(kept) < KEEP:
                heapq.heappush(kept, entry)
            else:
                heapq.heappushpop(kept, entry)
        db.rollback()
    return [item for _score_, item, _d, _g in sorted(kept, reverse=True)[:POOL]], looked


def daily_pool(db, day):
    """`DAILY_POOL` listed series picked at random for the day's You haven't started row: the ids of
    `ix_series_added (listed, id)`, `BATCH` at a time, each given a random key (the `DAILY_POOL` lowest kept). Its
    own generator, seeded by the day, so the carousel's draws don't change it."""
    rng = random.Random(f"{DAILY}:{day}")
    kept = []
    for ids in _series_batches(db):
        for series_id in ids:
            entry = (-rng.random(), series_id)
            if len(kept) < DAILY_POOL:
                heapq.heappush(kept, entry)
            else:
                heapq.heappushpop(kept, entry)
        db.rollback()
    return [series_id for _key, series_id in sorted(kept, reverse=True)]


def _store(day, movies, series, data_dir=None, daily=()):
    """Replace the day's pools, and drop pools older than KEEP_DAYS, in one transaction."""
    oldest = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    with write_transaction() as db:
        db.execute(delete(FeaturedPick).where(FeaturedPick.page.in_(("movies", "series", DAILY)), FeaturedPick.day == day))
        for page in ("movies", "series", DAILY):
            db.execute(delete(FeaturedPick).where(FeaturedPick.page == page, FeaturedPick.day < oldest))
        db.add_all(FeaturedPick(page="movies", day=day, rank=n, video_id=i) for n, i in enumerate(movies))
        db.add_all(FeaturedPick(page="series", day=day, rank=n, series_id=i) for n, i in enumerate(series))
        db.add_all(FeaturedPick(page=DAILY, day=day, rank=n, series_id=i) for n, i in enumerate(daily))
        # The first few of each pool are the likeliest to be shown: plugins may act on them (Captions moves them up
        # its queue).
        plugin_host.emit(db, "featured.built", movie_ids=movies[:FEATURED_FIRST], series_ids=series[:FEATURED_FIRST])


def build(app, run_id, day, rng=None):
    """Build and store the day's pools, then finish the run."""
    rng = rng or random.Random()
    try:
        with Session(engine()) as read:
            movies, looked_movies = movie_pool(read, app.config["DATA_DIR"], day, rng)
            series, looked_series = series_pool(read, day, rng)
            daily = daily_pool(read, day)
        _store(day, movies, series, app.config["DATA_DIR"], daily)
        counts = {"movies": looked_movies, "series": looked_series, "movie_picks": len(movies), "series_picks": len(series)}
        with write_transaction() as db:
            run = db.get(FeaturedRun, run_id)
            run.counts = counts
            runs.end(run, "finished")
    except Exception as error:
        with write_transaction() as db:
            runs.end(db.get(FeaturedRun, run_id), "failed", f"{type(error).__name__}: {error}")
        raise


def start(app, day=None):
    """Claim a build of `day`'s pools (today by default) and run it in the background. Returns the run id.

    Raises `runs.Busy` while one is running, or a restore is.
    """
    day = day or today()
    run_id = runs.claim("featured", "Featured picks are being built.", {"day": day, "counts": {}})
    runs.launch("featured", run_id, day=day)
    return run_id


@runs.work("featured")
def _work(app, run_id, day):
    build(app, run_id, day)


def built_day(db):
    """The newest day a pool was built for, or None: a `max` seek on each page's key. A day whose Series pool has no
    You haven't started pool beside it (built before that row existed) isn't built: any listed series fills both."""
    days = {page: db.scalar(select(func.max(FeaturedPick.day)).where(FeaturedPick.page == page)) for page in ("movies", "series", DAILY)}
    if days["series"] and days[DAILY] != days["series"]:
        return None
    found = [days[page] for page in ("movies", "series") if days[page]]
    return min(found) if found else None


# --- A page view -----------------------------------------------------------------------------------------------


def _pool(db, page, limit=POOL):
    """The newest pool for the page, in rank order: a `max(day)` seek, then at most `limit` rows of its key."""
    day = db.scalar(select(func.max(FeaturedPick.day)).where(FeaturedPick.page == page))
    if day is None:
        return None
    column = FeaturedPick.video_id if page == "movies" else FeaturedPick.series_id
    rows = db.scalars(
        select(column).where(FeaturedPick.page == page, FeaturedPick.day == day).order_by(FeaturedPick.rank).limit(limit)
    )
    return [i for i in rows if i is not None]


def _started_videos(db, profile_id, video_ids):
    """Which of these videos this person has started or finished: `watch_progress`' primary key."""
    if not video_ids:
        return set()
    return set(
        db.scalars(
            text(
                "SELECT video_id FROM watch_progress WHERE profile_id = :profile_id AND video_id IN :ids "
                "AND (completed = 1 OR position_s > 0)"
            ).bindparams(bindparam("ids", expanding=True)),
            {"profile_id": profile_id, "ids": list(video_ids)},
        )
    )


def _started_series(db, profile_id, series_ids):
    """Which of these series this person has started. One statement, a column per series: whether any of its
    episodes (`ix_videos_series`) has progress (primary key). Columns, not `IN`, so each is a seek at any size."""
    series_ids = list(series_ids)
    if not series_ids:
        return set()
    columns = ", ".join(
        f"EXISTS (SELECT 1 FROM videos v CROSS JOIN watch_progress d ON d.profile_id = :profile_id AND d.video_id = v.id "
        f"WHERE v.series_id = :s{n} AND (d.completed = 1 OR d.position_s > 0))"
        for n in range(len(series_ids))
    )
    params = {"profile_id": profile_id, **{f"s{n}": series_id for n, series_id in enumerate(series_ids)}}
    found = db.execute(text(f"SELECT {columns}"), params).one()
    return {series_id for series_id, started in zip(series_ids, found) if started}


def for_viewer(db, page, profile_id, limit=SHOWN):
    """Up to `limit` ids for the page's carousel, in order: what an enabled plugin offers this person
    (`plugin_host.featured`) that can make a header (`can_feature`), then the newest pool (or, with none, the first
    page of Recently added), less what this person has started or turned down."""
    offered = plugin_host.featured(db, profile_id, page) if profile_id is not None else None
    pool = _pool(db, page)
    if pool is None:
        if page == "movies":
            kind = lists.movies(db, "added")
            listing = kind.listing() if kind is not None else None
        else:
            listing = lists.series_added()
        pool = [row[0] for row in fetch_page(db, listing, limit=POOL).rows] if listing is not None else []
    if offered:
        offered = offered[:POOL]
        able = can_feature(db, current_app.config["DATA_DIR"], page, offered)
        pool = list(dict.fromkeys([i for i in offered if i in able] + pool))
    if profile_id is not None and pool:
        started = (_started_videos if page == "movies" else _started_series)(db, profile_id, pool)
        # And what enabled plugins say they don't want (Ratings' Not for me).
        started |= plugin_host.not_wanted(db, profile_id, "video" if page == "movies" else "series", pool)
        pool = [i for i in pool if i not in started]
    return pool[:limit]


def unstarted_for_viewer(db, profile_id, limit=DAILY_SHOWN):
    """Up to `limit` series for the You haven't started row, in the day's random order: the newest daily pool (none
    before the first build), less what this person has started or turned down."""
    pool = _pool(db, DAILY, DAILY_POOL) or []
    if profile_id is not None and pool:
        skip = _started_series(db, profile_id, pool) | plugin_host.not_wanted(db, profile_id, "series", pool)
        pool = [i for i in pool if i not in skip]
    return pool[:limit]


# --- The schedule ----------------------------------------------------------------------------------------------

def _next_run(now):
    return background.next_at(RUN_AT_HOUR, now)


def _step(app):
    """Build today's pools unless they're built or a build is running, then wait for RUN_AT_HOUR local time.
    A build that fails to start is logged; the next turn retries."""
    try:
        with Session(engine()) as read:
            if built_day(read) != today():
                start(app)
    except runs.Busy:
        pass
    except Exception:  # noqa: BLE001  (logged; the schedule goes on)
        current_app.logger.exception("Featured picks build failed to start")
    now = datetime.now().astimezone()
    return max(1.0, (_next_run(now) - now).total_seconds())


# Started once per process when `NIGHTLY` is on: builds a missing pool shortly after start, then daily.
SERVICE = background.Service("featured-schedule", _step, start_delay_s=START_DELAY_S, label="Featured picks")
