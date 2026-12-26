import random

import pytest
from sqlalchemy import select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.library import genres, lists, meta, pages, rules, showcases
from sanjuro.library.paging import ORDERS, encode_cursor, fetch_page, page_sql
from sanjuro.models import Field, FieldValue, LibraryStats, Series, Video

from .library_helpers import add_video, assert_counters_match_recount


@pytest.fixture
def ctx(app):
    with app.app_context():
        yield app


def ids(db, query, order=None, **kwargs):
    """Every id in a listing, walking pages of 3."""
    listing = query.listing(order) if isinstance(query, rules.Query) else query
    result, cursor = [], None
    while True:
        page = fetch_page(db, listing, after=cursor, limit=3)
        result += [row[0] for row in page.rows]
        if page.next_cursor is None:
            return result
        cursor = page.next_cursor


def compile_(db, *conditions, sort="newest"):
    return rules.compile_rules(db, rules.validate(db, {"match": list(conditions), "sort": sort}))


def has(field, value):
    return {"field": field, "op": "has", "value": value}


# Fields and values


def test_values_are_validated_and_deduplicated(ctx):
    with write_transaction() as db:
        v = add_video(db, "a.mp4", "A", values={"genre": ["Horror", "horror ", "Drama"], "director": "X"})
        assert meta.values_of(db, [v.id])[v.id] == {"director": ["X"], "genre": ["Drama", "Horror"], "kind": ["movie"]}
        with pytest.raises(meta.MetadataError, match="Unknown field"):
            meta.set_values(db, v, {"colour": ["red"]})
        meta.field_by_key(db, "director").multi = False  # a field that holds one value
        with pytest.raises(meta.MetadataError, match="one value"):
            meta.set_values(db, v, {"director": ["X", "Y"]})
        meta.field_by_key(db, "director").multi = True
        with pytest.raises(meta.MetadataError, match="Kind"):
            meta.set_values(db, v, {"kind": "podcast"})

        w = add_video(db, "b.mp4", "B", values={"genre": ["HORROR"]})
        horror = db.scalars(select(FieldValue).where(FieldValue.value == "horror")).all()
        assert len(horror) == 1 and horror[0].value == "Horror" and horror[0].video_count == 2

        meta.set_values(db, v, {"genre": [], "director": None})
        meta.set_values(db, w, {"genre": None})
        # A value nothing uses goes, unless it's a genre: those are a list kept in Administration → Genres.
        assert db.scalar(select(FieldValue).where(FieldValue.value == "X")) is None
        horror = db.scalar(select(FieldValue).where(FieldValue.value == "Horror"))
        assert (horror.link_count, horror.video_count) == (0, 0)
        assert_counters_match_recount(db)
        with pytest.raises(meta.MetadataError, match="Not a genre: “Hood film”"):
            meta.set_values(db, v, {"genre": ["Drama", "Hood film"]})
        meta.set_values(db, v, {"genre": ["sci-fi", "Crime comedy", "Season 6"]})
        assert meta.values_of(db, [v.id])[v.id]["genre"] == ["Comedy", "Crime", "Science Fiction"]


def test_episode_seconds_round_half_up_as_recount_does(ctx):
    with write_transaction() as db:
        lengths = (0.4, 0.5, 89.5, 1799.49, None, 0)
        for n, length in enumerate(lengths):
            video = add_video(db, f"r/{n}.mp4", f"R{n}", kind="episode", series="Rounding", season=1, episode=n + 1)
            meta.set_visible(db, video, False)
            video.duration_s = length
            db.flush()
            meta.set_visible(db, video, True)
        show = db.scalar(select(Series).where(Series.title == "Rounding"))
        db.refresh(show)
        assert show.visible_seconds == sum(meta.episode_seconds(length) for length in lengths) == 0 + 1 + 90 + 1799
        assert_counters_match_recount(db)


def test_counters_follow_every_kind_of_edit(ctx):
    with write_transaction() as db:
        a = add_video(db, "s/1.mp4", "Pilot", kind="episode", series="Show", season=1, episode=1, values={"genre": ["Drama"]})
        b = add_video(db, "s/2.mp4", "Two", kind="episode", series="Show", season=1, episode=2)
        c = add_video(db, "m.mp4", "Movie", year=1999, values={"genre": ["Drama", "Crime"], "director": "D"})
        show = db.scalar(select(Series).where(Series.title == "Show"))
        assert (show.visible_episodes, show.visible_seconds, show.listed) == (2, 1200, True)

        meta.apply_changes(db, c, {"title": "Better", "year": 2001, "genre": ["Crime"], "director": "E"})
        meta.set_visible(db, a, False)
        meta.set_visible(db, b, False)
        db.refresh(show)
        assert (show.visible_episodes, show.visible_seconds, show.listed) == (0, 0, False)
        meta.set_visible(db, b, True)
        meta.apply_changes(db, b, {"series": "Other"})
        other = db.scalar(select(Series).where(Series.title == "Other"))
        db.refresh(show)
        assert (show.visible_seconds, other.visible_seconds) == (0, 600)
        meta.add_values(db, b, db.scalar(select(Field).where(Field.key == "cast")), ["Ann", "Bo"])
        meta.remove_values(db, b, db.scalar(select(Field).where(Field.key == "cast")), ["ann"])
        assert db.scalar(select(LibraryStats.visible_videos)) == 2
        assert_counters_match_recount(db)

        meta.delete_video(db, c)
        studio = Field(key="studio", label="Studio", multi=True, browsable=True, position=50)
        db.add(studio)
        db.flush()
        meta.add_values(db, b, studio, ["Toho"])
        assert_counters_match_recount(db)
        meta.delete_field(db, studio)
        assert_counters_match_recount(db)


def test_built_in_fields_cant_be_deleted(ctx):
    with write_transaction() as db:
        fields = meta.all_fields(db)
        # Every field a new library has is built in.
        assert {f.key for f in fields} == meta.BUILT_IN_FIELDS
        for field in fields:
            with pytest.raises(meta.MetadataError):
                meta.delete_field(db, field)


def test_field_usage_counts_videos(ctx):
    with write_transaction() as db:
        add_video(db, "a.mp4", "A", values={"genre": ["Drama", "Crime"]})
        add_video(db, "b.mp4", "B", values={"genre": ["Drama"]})
        add_video(db, "c.mp4", "C")
        assert meta.field_usage(db, db.scalar(select(Field).where(Field.key == "genre"))) == 2


# Rules


@pytest.fixture
def films(ctx):
    with write_transaction() as db:
        made = {
            "alien": add_video(db, "alien.mp4", "Alien", year=1979, values={"genre": ["Horror", "Science Fiction"], "director": "Ridley Scott"}),
            "blade": add_video(db, "blade.mp4", "Blade Runner", year=1982, values={"genre": ["Science Fiction"], "director": "Ridley Scott"}),
            "shining": add_video(db, "shining.mp4", "The Shining", year=1980, values={"genre": ["Horror"], "director": "Stanley Kubrick"}),
            "ikiru": add_video(db, "ikiru.mp4", "Ikiru", year=1952, values={"genre": ["Drama"], "director": "Akira Kurosawa"}),
            "nodate": add_video(db, "nodate.mp4", "Undated Horror", values={"genre": ["Horror"]}),
            "clip": add_video(db, "clip.mp4", "Clip", kind="video"),
        }
        return {name: v.id for name, v in made.items()}


def test_rule_operators(films):
    db = get_db()
    f = films
    assert ids(db, compile_(db, has("genre", "horror"))) == [f["shining"], f["alien"], f["nodate"]]
    assert ids(db, compile_(db, has("genre", "Horror"), sort="oldest")) == [f["alien"], f["shining"], f["nodate"]]
    assert ids(db, compile_(db, has("genre", "Horror"), sort="title")) == [f["alien"], f["shining"], f["nodate"]]
    assert ids(db, compile_(db, has("genre", "Horror"), sort="title_desc")) == [f["nodate"], f["shining"], f["alien"]]
    assert ids(db, compile_(db, has("genre", "Horror"), sort="added")) == [f["nodate"], f["shining"], f["alien"]]
    both = compile_(db, has("genre", "Horror"), has("genre", "Science Fiction"))
    assert ids(db, both) == [f["alien"]]
    assert ids(db, compile_(db, {"field": "director", "op": "is", "value": "ridley scott"})) == [f["blade"], f["alien"]]
    assert ids(db, compile_(db, {"field": "director", "op": "is_not", "value": "Ridley Scott"}, has("genre", "Horror"))) == [f["shining"], f["nodate"]]
    assert ids(db, compile_(db, {"field": "genre", "op": "has_not", "value": "Horror"}, sort="title")) == [f["blade"], f["clip"], f["ikiru"]]
    assert ids(db, compile_(db, {"field": "year", "op": "between", "value": [1975, 1981]})) == [f["shining"], f["alien"]]
    assert ids(db, compile_(db, {"field": "year", "op": "between", "value": [1975, 1981]}, sort="title")) == [f["alien"], f["shining"]]
    assert ids(db, compile_(db, {"field": "text", "op": "contains", "value": "runner"})) == [f["blade"]]
    assert ids(db, compile_(db, {"field": "kind", "op": "is", "value": "video"})) == [f["clip"]]
    assert ids(db, lists.movies(db)) == [f["blade"], f["shining"], f["alien"], f["ikiru"], f["nodate"]]
    assert lists.movies(db).count(db) == 5
    assert ids(db, compile_(db, has("genre", "Western"))) == []
    assert ids(db, compile_(db, {"field": "genre", "op": "has_not", "value": "Western"}, sort="title")) == sorted(
        f.values(), key=lambda i: ["alien", "blade", "clip", "ikiru", "shining", "nodate"].index({v: k for k, v in f.items()}[i])
    )


def test_rule_counts(films):
    db = get_db()
    assert compile_(db, has("genre", "Horror")).count(db) == 3
    assert compile_(db).count(db) == 6
    assert compile_(db, {"field": "genre", "op": "has_not", "value": "Horror"}).count(db) == 3
    assert compile_(db, has("genre", "Horror"), has("genre", "Science Fiction")).count(db) == 1
    assert compile_(db, {"field": "year", "op": "between", "value": [1975, 1981]}).count(db) == 2
    assert compile_(db, {"field": "text", "op": "contains", "value": "the"}).count(db) == 1
    assert compile_(db, has("genre", "Western")).count(db) == 0


def test_rules_drive_from_the_rarest_value(films):
    db = get_db()
    query = compile_(db, has("genre", "Horror"), {"field": "director", "op": "is", "value": "Stanley Kubrick"})
    assert query.driver.value == "Stanley Kubrick"


def test_live_membership(films):
    query_rules = rules.validate(get_db(), {"match": [has("genre", "Horror")], "sort": "title"})
    get_db().rollback()
    with write_transaction() as db:
        ikiru = db.get(Video, films["ikiru"])
        meta.add_values(db, ikiru, meta.field_by_key(db, "genre"), ["horror"])
    db = get_db()
    assert films["ikiru"] in ids(db, rules.compile_rules(db, query_rules))
    db.rollback()
    with write_transaction() as db:
        meta.set_visible(db, db.get(Video, films["ikiru"]), False)
    db = get_db()
    assert films["ikiru"] not in ids(db, rules.compile_rules(db, query_rules))
    assert rules.compile_rules(db, query_rules).count(db) == 3


def test_validation_errors(ctx):
    db = get_db()
    bad = {
        "match": [
            {"field": "genre", "op": "near", "value": "Horror"},
            {"field": "director", "op": "is", "value": "X"},  # is and has both work, whatever the field holds
            {"field": "colour", "op": "is", "value": "red"},
            {"field": "year", "op": "between", "value": [1990]},
            {"field": "text", "op": "contains", "value": "  "},
        ],
        "sort": "director",
    }
    with pytest.raises(rules.RuleError) as error:
        rules.validate(db, bad)
    assert len(error.value.errors) == 5


# Pagination


def test_every_order_returns_each_video_once(ctx):
    random.seed(5)
    with write_transaction() as db:
        for i in range(40):
            add_video(
                db,
                f"v{i}.mp4",
                random.choice(["Same", "Other", "Third"]),
                year=random.choice([None, 1990, 1991, 2000]),
                values={"genre": ["Drama"] if i % 2 else ["Drama", "Crime"]},
            )
    db = get_db()
    for order in ORDERS:
        for query in (compile_(db, sort=order), compile_(db, has("genre", "Drama"), sort=order)):
            walked = ids(db, query)
            assert len(walked) == len(set(walked)) == 40
            year_missing = [db.get(Video, i).year is None for i in walked]
            if order in ("newest", "oldest"):
                assert year_missing == sorted(year_missing)


def test_paging_survives_changes_between_pages(ctx):
    with write_transaction() as db:
        made = [add_video(db, f"v{i}.mp4", f"T{i:02}", values={"genre": ["Drama"]}) for i in range(10)]
    db = get_db()
    listing = compile_(db, has("genre", "Drama"), sort="title").listing()
    first = fetch_page(db, listing, limit=4)
    assert [r[0] for r in first.rows] == [v.id for v in made[:4]]
    db.rollback()
    with write_transaction() as db:
        meta.set_visible(db, db.get(Video, made[3].id), False)
        meta.set_visible(db, db.get(Video, made[1].id), False)
        add_video(db, "late.mp4", "T05b", values={"genre": ["Drama"]})
        add_video(db, "early.mp4", "T00a", values={"genre": ["Drama"]})
    db = get_db()
    second = fetch_page(db, listing, after=first.next_cursor, limit=4)
    titles = [db.get(Video, r[0]).title for r in second.rows]
    assert titles == ["T04", "T05", "T05b", "T06"]
    back = fetch_page(db, listing, before=second.prev_cursor, limit=4)
    assert [db.get(Video, r[0]).title for r in back.rows] == ["T00", "T00a", "T02"]


def test_bad_cursors_fall_back_to_the_first_page(films):
    db = get_db()
    listing = compile_(db, sort="title").listing()
    first = fetch_page(db, listing, limit=2)
    for cursor in ("garbage", encode_cursor([1]), encode_cursor([True, 1]), "!!!"):
        assert fetch_page(db, listing, after=cursor, limit=2).rows == first.rows


# Query plans. Every list query must be an index SEARCH in display order.

APPROVED_SCANS = {
    # "Table scans and approvals": text search reads every visible video.
    "search",
    # docs/plans/2026-11-26-23-34-36-library-check.md: `flask library check` (and `recount`, which it runs)
    # read every row of the library's tables. Command line and tests only; `test_check` keeps pages away.
    "library check",
}


def plan(db, sql, params):
    return [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql), params)]


def assert_indexed(db, listing, label):
    for after in (None, ["x"] * len(listing.keys)):
        sql, params = page_sql(listing, after=after)
        steps = plan(db, sql, params)
        bad = [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s]
        assert not bad, f"{label}: {steps}"


def test_query_plans(films):
    db = get_db()
    db.execute(text("ANALYZE"))
    year = {"field": "year", "op": "between", "value": [1970, 1990]}
    cases = {
        "one value": [has("genre", "Horror")],
        "two values": [has("genre", "Horror"), has("genre", "Science Fiction")],
        "value minus value": [has("genre", "Horror"), {"field": "director", "op": "is_not", "value": "Ridley Scott"}],
        "negative only": [{"field": "genre", "op": "has_not", "value": "Horror"}],
        "year range": [year],
        "value and year": [has("genre", "Horror"), year],
        "everything": [],
    }
    for label, match in cases.items():
        for order in ORDERS:
            query = compile_(db, *match, sort=order)
            assert_indexed(db, query.listing(), f"{label} / {order}")
    for order in ORDERS:
        assert_indexed(db, lists.movies(db, order).listing(), f"movies / {order}")
    series = db.scalar(select(Series.id)) or 1
    others = {
        "collection entries": lists.collection_entries(1),
        "collection videos": lists.collection_videos(1),
        "my list": lists.my_list_entries(1),
        "my list, movies": lists.my_list_entries(1, "movies"),
        "my list, series": lists.my_list_entries(1, "series"),
        "recent collections": lists.recent_collections(1),
        "recent library collections": lists.recent_collections(None),
        "prefixed collections": lists.collections_prefixed(1, "week", "weel"),
        "prefixed library collections": lists.collections_prefixed(None, "week", "weel"),
        "series episodes": lists.series_episodes(series),
        "one season": lists.series_episodes(series, 1),
        "continue watching": lists.continue_watching(1),
        "continued series, partway": lists.continued_series(1, False),
        "continued series, finished": lists.continued_series(1, True),
        "continued sets, partway": lists.continued_sets(1, False),
        "continued sets, finished": lists.continued_sets(1, True),
        "history": lists.history(1),
        "history, in progress": lists.history(1, "progress"),
        "history, watched": lists.history(1, "done"),
        "field values": lists.field_values(1),
        "series list": lists.series_list(),
        "series title desc": lists.series_list(descending=True),
        "series added": lists.series_added(),
        "collection series": lists.collection_series(1),
        "collection movies": lists.collection_movies(1),
        "personal collections, recent": lists.personal_collections(1),
        "personal collections, A-Z": lists.personal_collections(1, "title"),
        "public collections": lists.public_collections(1),
        "public collections, signed out": lists.public_collections(),
        "library collections": lists.collections_of(None),
        "user collections": lists.collections_of(1),
        "review group": lists.review_group(1),
        "folder": lists.folder("Anime/"),
    }
    for label, listing in others.items():
        assert_indexed(db, listing, label)


def test_series_added_is_the_newest_listed_series(ctx):
    with write_transaction() as db:
        add_video(db, "first.mp4", "First ep", kind="episode", series="First Show", season=1, episode=1)
        add_video(db, "second.mp4", "Second ep", kind="episode", series="Second Show", season=1, episode=1)
        hidden = add_video(db, "hidden.mp4", "Hidden ep", kind="episode", series="Hidden Show", season=1, episode=1)
        db.get(Series, hidden.series_id).listed = False
    db = get_db()
    # No featured picks built yet: the carousel is the newest listed series (see test_featured for the picks).
    featured, shelves, _more, _at = showcases.series_showcase(db, pages.rows_of(db, "series"))
    assert [db.get(Series, i).title for i in featured] == ["Second Show", "First Show"]
    assert [shelf.title for shelf in shelves] == ["Recently added", "Everything else"]  # none has a genre
    assert [db.get(Series, i).title for i in shelves[0].series_ids] == ["Second Show", "First Show"]
    one = showcases.series_showcase(db, pages.rows_of(db, "series"), feature_limit=1)[0]
    assert [db.get(Series, i).title for i in one] == ["Second Show"]


def test_movies_listing_is_absent_until_a_movie_exists(ctx):
    assert lists.movies(get_db()) is None
    assert showcases.movie_showcase(get_db(), pages.rows_of(get_db(), "movies")) == ([], [], None, 0)


def test_movie_showcase_is_the_newest_five_and_skips_episode_genres(ctx):
    with write_transaction() as db:
        years = [2001, 1999, 2010, 1980, 1970, 2020]
        for i, year in enumerate(years):
            add_video(db, f"{i}.mp4", f"Film {i}", year=year, values={"genre": ["Drama"]})
        add_video(db, "show.mp4", "Pilot", kind="episode", series="Show", season=1, episode=1, values={"genre": ["Talk Show"]})
        add_video(db, "show2.mp4", "Next", kind="episode", series="Show", season=1, episode=2, values={"genre": ["Talk Show"]})
        add_video(db, "west.mp4", "Rio Bravo", year=1959, values={"genre": ["Western"]})
    db = get_db()
    featured, shelves, more, _at = showcases.movie_showcase(db, pages.rows_of(db, "movies"))
    assert more is None
    # No featured picks built yet: the newest five movies, never an episode.
    assert [db.get(Video, i).title for i in featured] == ["Rio Bravo", "Film 5", "Film 4", "Film 3", "Film 2"]
    titles = [shelf.title for shelf in shelves]
    assert titles[0] == "Recently added"
    assert "Talk Show" not in titles
    assert titles.index("Drama") < titles.index("Western")
    drama = next(shelf for shelf in shelves if shelf.title == "Drama")
    assert drama.order == "added"
    assert [db.get(Video, i).title for i in drama.video_ids][:2] == ["Film 5", "Film 4"]


KINDS = ("Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Family")


def test_movie_rows_continue_after_six(ctx):
    with write_transaction() as db:
        for i in range(8):
            add_video(db, f"g{i}.mp4", f"Genre {i:02}", year=2000, values={"genre": [KINDS[i]]})
        for i in range(8):
            add_video(db, f"p{i}.mp4", f"Packed {i}", year=1990, values={"genre": ["Drama"]})
    db = get_db()
    _featured, shelves, more, _at = showcases.movie_showcase(db, pages.rows_of(db, "movies"), shelf_limit=6, only=None)
    names = [shelf for shelf in shelves if shelf.genre]
    # Most used first; genres used as often, the newest on the list first.
    assert [shelf.title for shelf in names] == ["Drama", "Family", "Documentary", "Crime", "Comedy", "Biography"]
    assert more
    packed = names[0]
    assert [db.get(Video, i).title for i in packed.video_ids] == [f"Packed {i}" for i in range(7, 1, -1)]
    assert packed.next_cursor
    rest, done = showcases.movie_genre_shelves(db, after=more, shelf_limit=6, only=None)
    assert [shelf.title for shelf in rest] == ["Animation", "Adventure", "Action"]
    assert done is None
    assert showcases.movie_genre_shelves(db, after="not-a-cursor", only=None) == ([], None)
    following = fetch_page(db, lists.movies_in_genre(db, "Drama", "added").listing(), after=packed.next_cursor, limit=6)
    assert [db.get(Video, row[0]).title for row in following.rows] == ["Packed 1", "Packed 0"]


def test_movie_shelves_keep_the_preferred_names(ctx):
    with write_transaction() as db:
        add_video(db, "drama.mp4", "A Drama", year=1990, values={"genre": ["Drama"]})
        add_video(db, "stray.mp4", "A Stray", year=1991, values={"genre": ["Hood film"]})
    _featured, shelves, _more, _at = showcases.movie_showcase(get_db(), pages.rows_of(get_db(), "movies"))
    titles = [shelf.title for shelf in shelves]
    assert "Drama" in titles
    assert "Hood film" not in titles


def test_movie_showcase_queries_are_indexed(films):
    db = get_db()
    db.execute(text("ANALYZE"))
    featured, shelves, more, _at = showcases.movie_showcase(db, pages.rows_of(db, "movies"), only=None)
    assert more is None
    assert set(featured) == {films[name] for name in ("alien", "blade", "shining", "ikiru", "nodate")}
    value_id = lists.movies(db, "added").driver.id
    for label, sql, params in (
        ("listed series ids", "SELECT id FROM series WHERE listed = 1 ORDER BY id", {}),
        (
            "visible movie ids",
            "SELECT video_id FROM video_values WHERE value_id = :value_id AND visible = 1 ORDER BY video_id",
            {"value_id": value_id},
        ),
    ):
        steps = plan(db, sql, params)
        assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)
    assert [shelf.title for shelf in shelves] == ["Recently added", "Horror", "Science Fiction", "Drama"]
    for genre in ("Horror", "Science Fiction", "Drama"):
        query = lists.movies_in_genre(db, genre, "added")
        assert_indexed(db, query.listing(), f"movies in {genre}")
        counted = query.listing("added")
        steps = plan(db, f"SELECT count(*) FROM {counted.from_} WHERE {' AND '.join(counted.where)}", counted.params)
        assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (genre, steps)
    genre_id = db.scalar(select(Field.id).where(Field.key == "genre"))
    assert_indexed(db, lists.field_values(genre_id), "genre values")
    assert_indexed(db, genres.most_used(genre_id), "genres, most used first")
    steps = plan(
        db,
        "SELECT fv.value FROM video_values vv "
        "CROSS JOIN field_values fv ON fv.id = vv.value_id "
        "WHERE vv.video_id = :video_id AND fv.field_id = :field_id",
        {"video_id": films["alien"], "field_id": genre_id},
    )
    assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], steps
    assert meta.genres_of(db, [films["alien"], films["blade"]])[films["alien"]] == ["Horror", "Science Fiction"]


def test_search_is_the_approved_scan(films):
    db = get_db()
    query = compile_(db, {"field": "text", "op": "contains", "value": "x"})
    assert query.is_search
    assert "search" in APPROVED_SCANS


def test_counts_use_counters_or_ranges(films):
    db = get_db()
    horror = db.scalar(select(FieldValue.id).where(FieldValue.value == "Horror"))
    steps = plan(db, "SELECT count(DISTINCT video_id) FROM video_values WHERE value_id IN (:a) AND visible = 1", {"a": horror})
    assert all(not s.startswith("SCAN") for s in steps), steps
