"""Series' genres, worked out from their episodes (`library.series_genres`), and the Series page's genre rows and
Everything else."""

import re

import pytest
from flask import current_app
from sqlalchemy import event, select, text

from sanjuro import public_ids
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import lists, meta, pages, series_genres, showcases
from sanjuro.models import FieldValue, Series, Video
from sanjuro.plugin_api import library as plugin_library
from sanjuro.plugin_host import access

from .library_helpers import add_video, assert_counters_match_recount
from .test_api import _get, _token
from .test_library_data import assert_indexed, plan
from .test_page_rows import save_rows, shelf_titles, site  # noqa: F401  (a fixture)


def episode(db, show, n, genres=None):
    values = {"genre": genres} if genres else None
    return add_video(db, f"{show}/{n}.mp4", f"{show} {n}", kind="episode", series=show, season=1, episode=n, values=values)


def genres_of(show):
    """A series' genres, by name, or None when there's no such series: in a context of its own, which reads afresh."""
    with current_app.app_context():
        db = get_db()
        series_id = db.scalar(select(Series.id).where(Series.title == show))
        if series_id is None:
            return None
        return list(
            db.scalars(
                text(
                    "SELECT fv.value FROM series_genres g JOIN field_values fv ON fv.id = g.value_id"
                    " WHERE g.series_id = :s ORDER BY fv.value"
                ),
                {"s": series_id},
            )
        )


def genre_id(db, name):
    return db.scalar(select(FieldValue.id).where(FieldValue.value == name, FieldValue.field.has(key="genre")))


def series_ref(app, show):
    with app.app_context():
        return public_ids.encode("series", get_db().scalar(select(Series.id).where(Series.title == show)))


# The rule


def test_the_rule():
    assert series_genres.chosen({}, 4) == set()
    assert series_genres.chosen({1: 4}, 0) == set()
    assert series_genres.chosen({1: 10, 2: 3}, 10) == {1}  # three odd episodes don't make it Horror
    assert series_genres.chosen({1: 5, 2: 5}, 10) == {1, 2}  # half is enough, each on its own
    assert series_genres.chosen({1: 3, 2: 2, 3: 1}, 10) == {1}  # none reaches half: the most common
    assert series_genres.chosen({1: 1, 2: 1}, 10) == {1, 2}  # and every genre that ties for it


# Keeping them


def test_every_write_keeps_a_series_genres(site):  # noqa: F811
    with site.app_context():
        with write_transaction() as db:
            eps = [episode(db, "Peaks", n, ["Drama", "Mystery"]) for n in (1, 2, 3)]
            eps.append(episode(db, "Peaks", 4, ["Horror"]))
            ids = [video.id for video in eps]
            assert_counters_match_recount(db)
        assert genres_of("Peaks") == ["Drama", "Mystery"]

        def change(n, **changes):
            with write_transaction() as db:
                meta.apply_changes(db, db.get(Video, ids[n]), changes)
                assert_counters_match_recount(db)

        change(0, genre=["Drama"])
        assert genres_of("Peaks") == ["Drama", "Mystery"]  # 2 of 4 is half
        change(1, genre=["Drama"])
        assert genres_of("Peaks") == ["Drama"]
        with write_transaction() as db:  # two Drama episodes hidden: one of two is Horror
            for n in (0, 1):
                meta.set_visible(db, db.get(Video, ids[n]), False)
            assert_counters_match_recount(db)
        assert genres_of("Peaks") == ["Drama", "Horror", "Mystery"]
        change(3, series="Elsewhere")  # Horror moves to another series
        assert genres_of("Peaks") == ["Drama", "Mystery"] and genres_of("Elsewhere") == ["Horror"]
        with write_transaction() as db:  # a copy of another's metadata brings its genres
            meta.copy_metadata(db, db.get(Video, ids[2]), db.get(Video, ids[3]))
            assert_counters_match_recount(db)
        # The copy is in the other's series too: Peaks has only hidden episodes left, so no genre.
        assert genres_of("Peaks") == [] and genres_of("Elsewhere") == ["Horror"]
        with write_transaction() as db:  # the last episodes go: the series and its genres' counts with them
            for video_id in ids:
                meta.delete_video(db, db.get(Video, video_id))
            assert_counters_match_recount(db)
        assert genres_of("Peaks") is None and genres_of("Elsewhere") is None


def test_a_series_with_no_episode_shown_has_no_genre(site):  # noqa: F811
    with site.app_context():
        with write_transaction() as db:
            video_id = episode(db, "Lone", 1, ["Comedy"]).id
        assert genres_of("Lone") == ["Comedy"]
        with write_transaction() as db:
            meta.set_visible(db, db.get(Video, video_id), False)
            assert_counters_match_recount(db)
        assert genres_of("Lone") == []
        db = get_db()
        assert db.scalar(select(FieldValue.series_count).where(FieldValue.value == "Comedy")) == 0


def test_a_change_a_plugin_asks_for_keeps_them(site):  # noqa: F811
    """Lookups write episodes' genres from a plugin's scope, which may not write `series_genres` itself: the core does
    it before the commit, in its own scope."""
    with site.app_context():
        with write_transaction() as db:
            video_id = episode(db, "Probe", 1).id
        policy = access.Policy("probe", [], {"videos": None, "media_files": None}, writes=["details"])
        with access.scope(policy), write_transaction() as db:
            plugin_library.change_video(db, db.get(Video, video_id), {"genre": ["Drama"]}, source="lookup:probe")
        assert not policy.refused, list(policy.refused)
        assert genres_of("Probe") == ["Drama"]


def test_recount_makes_them_again(site):  # noqa: F811
    with site.app_context():
        with write_transaction() as db:
            episode(db, "Again", 1, ["Comedy"])
        with write_transaction() as db:
            db.execute(text("DELETE FROM series_genres"))
            db.execute(text("UPDATE series SET no_genre = 0"))
        assert genres_of("Again") == []
        with write_transaction() as db:
            meta.recount(db)
            assert_counters_match_recount(db)
        assert genres_of("Again") == ["Comedy"]


# The Series page


@pytest.fixture
def shows(site):  # noqa: F811
    """The site with two Drama series and a Comedy one; The Wire has no genre."""
    with site.app_context(), write_transaction() as db:
        episode(db, "Drama A", 1, ["Drama"])
        episode(db, "Comedy C", 1, ["Comedy"])
        episode(db, "Drama B", 1, ["Drama"])
    return site


def test_the_page_has_genre_rows_and_everything_else(shows):
    page = shows.bob.get("/series").data.decode()
    assert shelf_titles(page) == ["Recently added", "Drama", "Comedy", "Everything else"]
    drama = page.split('href="/series/genre/Drama"', 1)[1].split("</section>", 1)[0]
    assert drama.index("Drama B") < drama.index("Drama A") and "The Wire" not in drama
    other = page.split('href="/series/no-genre"', 1)[1].split("</section>", 1)[0]
    assert "The Wire" in other and "Drama A" not in other

    every = shows.bob.get("/series/genre/Drama").data.decode()
    assert "2 series" in every and "Drama A" in every and "Comedy C" not in every
    assert "from=genre.Drama" in every
    assert shows.bob.get("/series/genre/Nothing").status_code == 404
    rest = shows.bob.get("/series/no-genre").data.decode()
    assert "1 series" in rest and "Series with no genre." in rest and "The Wire" in rest and "Drama A" not in rest
    # A series opened from them goes back to them.
    back = shows.bob.get(f"/series/{series_ref(shows, 'Drama A')}?from=genre.Drama").data.decode()
    assert 'href="/series/genre/Drama"' in back
    back = shows.bob.get(f"/series/{series_ref(shows, 'The Wire')}?from=no-genre").data.decode()
    assert 'href="/series/no-genre"' in back


def test_a_row_continues_and_further_genres_load(shows):
    with shows.app_context(), write_transaction() as db:
        for n in range(7):
            episode(db, f"More Drama {n}", 1, ["Drama"])
        for name in ("Action", "Crime", "Family", "Fantasy", "History", "Romance"):
            episode(db, f"{name} Show", 1, [name])
    page = shows.bob.get("/series").data.decode()
    titles = shelf_titles(page)
    genres = {"Drama", "Comedy", "Action", "Crime", "Family", "Fantasy", "History", "Romance"}
    # Drama has the most series; the others have one each, the newest genre first. Six rows, the rest as you scroll.
    assert titles[:2] == ["Recently added", "Drama"] and titles[-1] == "Everything else"
    assert len(titles) == 1 + 6 + 1 and set(titles[1:-1]) <= genres
    drama = page.split('href="/series/genre/Drama"', 1)[1]
    more, cursor = re.search(r'data-more="([^"]+)" data-cursor="([^"]+)"', drama).groups()
    rest = shows.bob.get(f"{more.replace('&amp;', '&')}&after={cursor}").data.decode()
    assert "Drama A" in rest and "Drama B" in rest and "Comedy C" not in rest

    further = re.search(r'data-shelf-more data-url="([^"]+)" data-cursor="([^"]+)"', page)
    assert further is not None
    loaded = shows.bob.get(f"{further.group(1)}?after={further.group(2)}&start={len(titles)}")
    assert loaded.status_code == 200 and "<h1" not in loaded.data.decode()
    assert set(shelf_titles(loaded.data.decode())) == genres - set(titles)
    assert "X-Next-Cursor" not in loaded.headers
    assert shows.bob.get("/series/shelves?after=nonsense").status_code == 404


def test_editors_arrange_them(shows):
    with shows.app_context():
        drama = genre_id(get_db(), "Drama")
    arrange = shows.alice.get("/arrange/series").data.decode()
    assert "Series with no genre" in arrange and f'value="g:{drama}"' in arrange
    # A genre placed by hand leads, and Every other genre leaves it out.
    save_rows(shows.alice, "series", [f"g:{drama}", "b:recent", "b:other_genres", "b:no_genre"])
    assert shelf_titles(shows.bob.get("/series").data.decode()) == ["Drama", "Recently added", "Comedy", "Everything else"]
    # Taken off, a placed genre stays off; so do the built-in rows.
    save_rows(shows.alice, "series", [f"g:{drama}", "b:recent", "b:other_genres", "b:no_genre"], off=[f"g:{drama}", "b:no_genre"])
    assert shelf_titles(shows.bob.get("/series").data.decode()) == ["Recently added", "Comedy"]


def test_a_page_arranged_before_gets_them_last(shows):
    save_rows(shows.alice, "series", ["b:recent"])
    with shows.app_context(), write_transaction() as db:
        db.execute(text("DELETE FROM page_rows WHERE page = 'series' AND builtin IN ('other_genres', 'no_genre')"))
        assert [row.builtin for row in pages.rows_of(db, "series")] == ["recent", "unstarted", "other_genres", "no_genre"]


def test_the_api_has_them(shows):
    token = _token(shows, "bob")
    showcase = _get(shows, token, "/api/v1/series")["showcase"]
    assert [(row["kind"], row["title"]) for row in showcase["rows"]] == [
        ("added", "Recently added"), ("genre", "Drama"), ("genre", "Comedy"), ("no_genre", "Everything else"),
    ]  # fmt: skip
    assert showcase["more"] is None and showcase["more_at"] == 3
    drama = _get(shows, token, "/api/v1/series/genre/Drama")
    assert drama["order"] == "added" and [card["title"] for card in drama["cards"]] == ["Drama B", "Drama A"]
    assert [card["title"] for card in _get(shows, token, "/api/v1/series/no-genre")["cards"]] == ["The Wire"]
    _get(shows, token, "/api/v1/series/genre/Nothing", 404)
    _get(shows, token, "/api/v1/series/more?genre=Drama&after=nonsense", 404)
    _get(shows, token, "/api/v1/series/rows?after=nonsense", 404)


# Reads


def test_the_lists_are_index_ranges(shows):
    with shows.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        genre_field = meta.field_by_key(db, "genre").id
        assert_indexed(db, lists.series_in_genre(genre_id(db, "Drama")), "a genre's series")
        assert_indexed(db, lists.series_without_genre(), "series with no genre")
        assert_indexed(db, lists.series_genres_used(genre_field), "genres by series")
        count = plan(db, "SELECT count(*) FROM series WHERE listed = 1 AND no_genre = 1", {})
        assert not [s for s in count if s.startswith("SCAN")], count
        shelves, _more = showcases.series_genre_shelves(db)
        assert [shelf.title for shelf in shelves] == ["Drama", "Comedy"]


def test_working_a_series_out_reads_only_it(shows):
    """Every statement `refresh` makes seeks: nothing reads a whole table."""
    seen = []

    def record(conn, cursor, statement, params, context, executemany):
        if not executemany and statement.lstrip().upper().startswith(("SELECT", "UPDATE", "DELETE", "INSERT")):
            seen.append((statement, params))

    with shows.app_context(), write_transaction() as db:
        series_id = db.scalar(select(Series.id).where(Series.title == "Drama A"))
        db.execute(text("ANALYZE"))
        event.listen(engine(), "before_cursor_execute", record)
        try:
            series_genres.refresh(db, [series_id])
        finally:
            event.remove(engine(), "before_cursor_execute", record)
        assert seen
        for statement, params in seen:
            steps = [row[3] for row in db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + statement, params)]
            assert not [s for s in steps if s.startswith("SCAN")], (statement, steps)


# You haven't started


def test_you_havent_started_is_a_daily_pick_less_what_each_person_started(shows):
    from .test_featured import build

    assert "You haven’t started" not in shelf_titles(shows.bob.get("/series").data.decode())  # before the first build
    with shows.app_context():
        build(shows, day="2026-12-23")
    page = shows.bob.get("/series").data.decode()
    assert shelf_titles(page)[:2] == ["Recently added", "You haven’t started"]
    row = page.split('id="series-shelf-2"', 1)[1].split("</section>", 1)[0]
    assert {"Drama A", "Drama B", "Comedy C", "The Wire"} == {t for t in ("Drama A", "Drama B", "Comedy C", "The Wire") if t in row}
    assert "data-more" not in row and "<a href" not in row.split("</h2>", 1)[0]
    # Bob starts one: it leaves his row, not Carol's.
    with shows.app_context():
        first = ref_of_episode(get_db(), "Drama A")
    shows.bob.post(f"/watch/{first}/progress", data={"position": "60"})
    mine = shows.bob.get("/series").data.decode().split('id="series-shelf-2"', 1)[1].split("</section>", 1)[0]
    assert "Drama A" not in mine and "Drama B" in mine
    assert "Drama A" in shows.carol.get("/series").data.decode().split('id="series-shelf-2"', 1)[1].split("</section>", 1)[0]
    # Each day's pick is its own, and the API has it.
    with shows.app_context():
        db = get_db()
        assert series_daily(db, "2026-12-23") == series_daily(db, "2026-12-23")
    rows = _get(shows, _token(shows, "bob"), "/api/v1/series")["showcase"]["rows"]
    daily = next(row for row in rows if row["kind"] == "unstarted")
    assert daily["next"] is None and "Drama A" not in [card["title"] for card in daily["cards"]]
    assert "A different handful each day" in shows.alice.get("/arrange/series").data.decode()


def ref_of_episode(db, show):
    video_id = db.scalar(select(Video.id).join(Series, Series.id == Video.series_id).where(Series.title == show))
    return public_ids.encode("video", video_id)


def series_daily(db, day):
    from sanjuro.library import featured

    return featured.daily_pool(db, day)


def test_edit_series_shows_its_genres_read_only(shows):
    with shows.app_context(), write_transaction() as db:
        episode(db, "Drama A", 2, ["Drama", "Crime"])
        episode(db, "Drama A", 3, ["Drama"])
    page = shows.alice.get(f"/series/{series_ref(shows, 'Drama A')}/edit").data.decode()
    genres = page.split("Series’ genres", 1)[1].split('<div class="fld">', 1)[0]
    assert '<span class="tok">Drama</span>' in genres and "Crime" not in genres  # one of three isn't half
    assert "<input" not in genres and "<select" not in genres
    page = shows.alice.get(f"/series/{series_ref(shows, 'The Wire')}/edit").data.decode()
    assert "it’s in <b>Everything else</b>" in page


def test_a_series_page_shows_the_series_genres(shows):
    """Its Genre fact is the series' own, not its first episode's: the rows it's in on Series."""
    with shows.app_context(), write_transaction() as db:
        episode(db, "Mixed", 1, ["Comedy"])
        for n in (2, 3):
            episode(db, "Mixed", n, ["Drama", "Crime"])
    facts = _get(shows, _token(shows, "bob"), f"/api/v1/series/{series_ref(shows, 'Mixed')}")["series"]["facts"]
    assert {fact["key"]: fact["values"] for fact in facts}["genre"] == ["Crime", "Drama"]
    page = shows.bob.get(f"/series/{series_ref(shows, 'Mixed')}").data.decode()
    assert "Crime" in page and "Comedy" not in page
    wire = _get(shows, _token(shows, "bob"), f"/api/v1/series/{series_ref(shows, 'The Wire')}")["series"]["facts"]
    assert "genre" not in {fact["key"] for fact in wire}


def test_a_failed_plugin_savepoint_keeps_the_series_to_work_out(site):  # noqa: F811
    """A plugin's hook or event runs in a savepoint; when it fails, the core's write still commits, and so must the
    series' genres it changed."""
    with site.app_context():
        with write_transaction() as db:
            video_id = episode(db, "Saved", 1, ["Drama"]).id
        with write_transaction() as db:
            meta.apply_changes(db, db.get(Video, video_id), {"genre": ["Comedy"]})
            with pytest.raises(RuntimeError), db.begin_nested():
                raise RuntimeError("a plugin failed")
        assert genres_of("Saved") == ["Comedy"]
        with pytest.raises(RuntimeError), write_transaction() as db:  # the whole transaction rolled back: nothing
            meta.apply_changes(db, db.get(Video, video_id), {"genre": ["Drama"]})
            raise RuntimeError("the write failed")
        assert genres_of("Saved") == ["Comedy"]
        assert series_genres.NOTED not in get_db().info


def test_a_day_built_before_the_daily_row_is_built_again(shows):
    from sanjuro.library import featured

    from .test_featured import build

    with shows.app_context():
        with write_transaction() as db:  # described, so they can be featured: the Series pool has them
            db.execute(text("UPDATE series SET description = 'About it.'"))
        build(shows, day="2026-12-23")
        db = get_db()
        assert featured.built_day(db) == "2026-12-23"
        with write_transaction() as writing:
            writing.execute(text("DELETE FROM featured_picks WHERE page = 'unstarted'"))
        db.rollback()
        assert featured.built_day(db) is None  # so the schedule builds the day again, daily pool and all
