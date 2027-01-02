"""Featured picks: the nightly build, what a viewer sees, and that nothing on a page view reads the library."""

import random
from pathlib import Path

import pytest
from sqlalchemy import select, text

from sanjuro import runs
from sanjuro.db import get_db, write_transaction
from sanjuro.library import featured, pages, showcases
from sanjuro.library.thumbs import thumb_path
from sanjuro.models import FeaturedPick, FeaturedRun, Series, Video, WatchProgress, utcnow

from .conftest import profile_id
from .test_library_web import library  # noqa: F401
from .library_helpers import add_video, flag_for_review

DAY = "2026-11-30"


@pytest.fixture
def ctx(app):
    with app.app_context():
        yield app


def film(db, data_dir, title, *, director=None, genre="Drama", described=True, still=True, review=False):
    video = add_video(db, f"{title}.mp4", title, values={"director": [director] if director else [], "genre": [genre]})
    video.description = f"{title}, described." if described else ""
    if review:
        flag_for_review(db, video)
    if still:
        path = thumb_path(data_dir, video.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"still")
    return video


def build(app, day=DAY, seed=1):
    run_id = runs.claim("featured", "busy", {"day": day, "counts": {}})
    featured.build(app, run_id, day, random.Random(seed))
    return run_id


def pool(db, page, day=DAY):
    db.rollback()  # a fresh read, after the build's writes
    column = FeaturedPick.video_id if page == "movies" else FeaturedPick.series_id
    return list(db.scalars(select(column).where(FeaturedPick.page == page, FeaturedPick.day == day).order_by(FeaturedPick.rank)))


def test_the_build_keeps_titles_that_make_a_header_one_per_director(ctx):
    data_dir = Path(ctx.config["DATA_DIR"])
    with write_transaction() as db:
        good = [film(db, data_dir, f"Good {i}", director=f"Director {i}").id for i in range(4)]
        twin = film(db, data_dir, "Same director", director="Director 0").id
        bare = film(db, data_dir, "No description", described=False).id
        dark = film(db, data_dir, "No still", still=False).id
        hollow = film(db, data_dir, "An empty file for a still").id  # a power cut could leave one
        thumb_path(data_dir, hollow).write_bytes(b"")
        unsure = film(db, data_dir, "Needs review", review=True).id
        add_video(db, "pilot.mp4", "Pilot", kind="episode", series="Show", season=1, episode=1)
        db.get(Series, db.scalar(select(Series.id))).description = "A show."
    run_id = build(ctx)
    db = get_db()
    movies = pool(db, "movies")
    # One of Director 0's two, and only titles with a description and a still that aren't waiting for review.
    assert set(movies) - {twin} == set(good) - {good[0]} and len({good[0], twin} & set(movies)) == 1
    assert bare not in movies and dark not in movies and hollow not in movies and unsure not in movies
    assert len(pool(db, "series")) == 1
    run = db.get(FeaturedRun, run_id)
    assert run.state == "finished" and run.active is None
    assert run.counts == {"movies": 9, "series": 1, "movie_picks": 4, "series_picks": 1}


def test_the_build_walks_in_batches_and_rests_recent_picks(ctx, monkeypatch):
    data_dir = Path(ctx.config["DATA_DIR"])
    monkeypatch.setattr(featured, "BATCH", 3)
    monkeypatch.setattr(featured, "POOL", 4)
    with write_transaction() as db:
        made = [film(db, data_dir, f"Film {i}", director=f"D{i}", genre=f"G{i}").id for i in range(10)]
    seen = []
    walk = featured._movie_batches

    def counting(db, value_id):
        for ids in walk(db, value_id):
            assert len(ids) <= 3
            seen.extend(ids)
            yield ids

    monkeypatch.setattr(featured, "_movie_batches", counting)
    build(ctx, "2026-11-28")
    first = pool(get_db(), "movies", "2026-11-28")
    assert sorted(seen) == sorted(made) and len(first) == 4
    seen.clear()
    build(ctx, "2026-11-29")
    second = pool(get_db(), "movies", "2026-11-29")
    assert len(second) == 4 and not set(first) & set(second)  # yesterday's picks rest


def test_a_new_build_replaces_the_day_and_drops_old_days(ctx):
    data_dir = Path(ctx.config["DATA_DIR"])
    with write_transaction() as db:
        film(db, data_dir, "Only", director="D")
        db.add(FeaturedPick(page="movies", day="2026-11-01", rank=0, video_id=db.scalar(select(Video.id))))
    build(ctx)
    build(ctx, seed=2)
    db = get_db()
    assert db.scalars(select(FeaturedPick.day).where(FeaturedPick.page == "movies")).all() == [DAY]


def test_viewers_do_not_see_what_they_have_started(library):
    data_dir = Path(library.config["DATA_DIR"])
    with library.app_context():
        with write_transaction() as db:
            films = [film(db, data_dir, f"Pick {i}", director=f"P{i}").id for i in range(7)]
            first = add_video(db, "a1.mp4", "A1", kind="episode", series="Started", season=1, episode=1)
            add_video(db, "b1.mp4", "B1", kind="episode", series="Fresh", season=1, episode=1)
            for series in db.scalars(select(Series)):
                series.description = f"{series.title}, described."
        build(library)
        bob = profile_id(library, "bob")
        db = get_db()
        before = featured.for_viewer(db, "movies", bob, limit=featured.POOL)
        assert set(films) <= set(before)
        with write_transaction() as writing:
            writing.add(WatchProgress(profile_id=bob, video_id=before[0], position_s=0, completed=True, updated_at=utcnow()))
            writing.add(WatchProgress(profile_id=bob, video_id=before[1], position_s=120, completed=False, updated_at=utcnow()))
            writing.add(WatchProgress(profile_id=bob, video_id=first.id, position_s=30, completed=False, updated_at=utcnow()))
        db.rollback()
        assert featured.for_viewer(db, "movies", bob, limit=featured.POOL) == before[2:]
        assert featured.for_viewer(db, "movies", bob) == before[2:7]
        series = [db.get(Series, i).title for i in featured.for_viewer(db, "series", bob)]
        assert "Fresh" in series and "Started" not in series
        assert len(films) == 7
    page = library.bob.get("/series").data.decode()
    assert "Fresh" in page and page.count("data-slide") == len(series)


def test_a_page_keeps_its_rows_when_every_pick_is_started(library):
    data_dir = Path(library.config["DATA_DIR"])
    with library.app_context():
        with write_transaction() as db:
            only = film(db, data_dir, "The only pick", director="X").id
        build(library)
        with write_transaction() as db:
            db.add(WatchProgress(profile_id=profile_id(library, "bob"), video_id=only, position_s=0, completed=True, updated_at=utcnow()))
    page = library.bob.get("/movies").data.decode()
    assert "data-feature" not in page and "Recently added" in page
    assert library.bob.get("/api/v1/movies").status_code in (200, 401)


def test_page_view_reads_are_keyed(ctx):
    data_dir = Path(ctx.config["DATA_DIR"])
    with write_transaction() as db:
        for i in range(4):
            film(db, data_dir, f"F{i}", director=f"D{i}")
        add_video(db, "e.mp4", "E", kind="episode", series="S", season=1, episode=1)
    build(ctx)
    db = get_db()
    db.execute(text("ANALYZE"))
    reads = [
        ("newest pool day", "SELECT max(day) FROM featured_picks WHERE page = :page", {"page": "movies"}),
        (
            "pool",
            "SELECT video_id FROM featured_picks WHERE page = :page AND day = :day ORDER BY rank LIMIT 30",
            {"page": "movies", "day": DAY},
        ),
        (
            "started movies",
            "SELECT video_id FROM watch_progress WHERE profile_id = :profile_id AND video_id IN (1, 2, 3) "
            "AND (completed = 1 OR position_s > 0)",
            {"profile_id": 1},
        ),
        (
            "started series",
            "SELECT EXISTS (SELECT 1 FROM videos v CROSS JOIN watch_progress d ON d.profile_id = :profile_id "
            "AND d.video_id = v.id WHERE v.series_id = :s0 AND (d.completed = 1 OR d.position_s > 0))",
            {"profile_id": 1, "s0": 1},
        ),
        ("any series", "SELECT 1 FROM series WHERE listed = 1 LIMIT 1", {}),
        ("rested", "SELECT video_id FROM featured_picks WHERE page = :page AND day = :day ORDER BY rank",
         {"page": "movies", "day": DAY}),
        ("movie batch", "SELECT video_id FROM video_values WHERE value_id = :v AND visible = 1 AND video_id > :after "
         "ORDER BY video_id LIMIT 500", {"v": 1, "after": 0}),
        ("series batch", "SELECT id FROM series WHERE listed = 1 AND id > :after ORDER BY id LIMIT 500", {"after": 0}),
        ("values of a batch", "SELECT vv.video_id, fv.field_id, vv.value_id FROM video_values vv CROSS JOIN field_values fv "
         "ON fv.id = vv.value_id WHERE vv.video_id IN (1, 2, 3) AND fv.field_id IN (1, 2) ORDER BY vv.video_id, vv.value_id", {}),
    ]
    for label, sql, params in reads:
        steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql), params)]
        bad = [s for s in steps if (s.startswith("SCAN") and "CONSTANT ROW" not in s) or "TEMP B-TREE" in s]
        assert not bad, (label, steps)


def test_movies_page_reads_the_same_however_big_the_library(library):
    """A page view reads the pool and the viewer's progress, not the library: more movies, no more statements."""
    from .test_library_web import statements

    data_dir = Path(library.config["DATA_DIR"])
    with library.app_context():
        with write_transaction() as db:
            for i in range(6):
                film(db, data_dir, f"Before {i}", director=f"B{i}")
        build(library, day="2026-11-29")
    statements(library, library.bob, "/movies")  # warm: field and permission lookups are cached after this
    before = statements(library, library.bob, "/movies")
    with library.app_context():
        with write_transaction() as db:
            for i in range(20):
                film(db, data_dir, f"After {i}", director=f"A{i}")
        build(library)
    assert statements(library, library.bob, "/movies") == before


def test_the_schedule_is_off_unless_nightly(make_app, monkeypatch):
    from sanjuro import background

    started = []
    monkeypatch.setattr(background, "start_thread", lambda app, name, fn: started.append(name))
    quiet = make_app()
    quiet.test_client().get("/login")
    assert started == []
    nightly = make_app(NIGHTLY=True)
    client = nightly.test_client()
    client.get("/login")
    client.get("/login")
    # The media folder's watcher, plugins' services (the tests' example) and every queue start the
    # same way (each waits for its plugin to be turned on).
    assert started == [
        "sanjuro-updates", "featured-schedule", "library-watch", "plugin-directory", "plugin-libraries", "example:example",
        "queue:example.notes", "stuck-services",
    ]


def test_next_run_is_at_four_local(ctx):
    from datetime import datetime, timezone

    now = datetime(2026, 11, 30, 3, 59, tzinfo=timezone.utc)
    assert featured._next_run(now) == datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
    later = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)
    assert featured._next_run(later) == datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)


def test_refresh_command(ctx):
    data_dir = Path(ctx.config["DATA_DIR"])
    with write_transaction() as db:
        film(db, data_dir, "Picked", director="D")
    result = ctx.test_cli_runner().invoke(args=["featured", "refresh"])
    assert result.exit_code == 0, result.output
    assert "1 of 1 movies" in result.output
    assert showcases.movie_showcase(get_db(), pages.rows_of(get_db(), "movies"))[0] == [get_db().scalar(select(Video.id))]
