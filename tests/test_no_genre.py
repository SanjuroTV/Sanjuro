"""Movies' Everything else: the movies with no genre, kept on the internal `no_genre` kind value by `meta`."""

import re

import pytest
from flask import current_app
from sqlalchemy import select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.library import genres, lists, meta, pages
from sanjuro.library.paging import ORDERS, fetch_page
from sanjuro.models import FieldValue, Video

from .library_helpers import add_video, assert_counters_match_recount
from .test_library_data import assert_indexed
from .test_page_rows import save_rows, shelf_titles, site  # noqa: F401  (a fixture)


def listed(order="title"):
    with current_app.app_context():  # a context of its own: one keeps its read snapshot
        db = get_db()
        query = lists.movies_without_genre(db, order)
        if query is None:
            return []
        found = [db.get(Video, row[0]).title for row in fetch_page(db, query.listing(), limit=50).rows]
        assert query.count(db) == len(found)
        return found


@pytest.fixture
def bare(site):  # noqa: F811
    """The site with two movies that have no genre, and an episode and a video that don't either."""
    with site.app_context(), write_transaction() as db:
        for title in ("Bare One", "Bare Two"):
            site.films[title] = add_video(db, f"{title}.mp4", title, year=1990).id
        add_video(db, "clip.mp4", "Clip", kind="video")
    return site


def test_every_write_keeps_the_list(bare):
    def change(name, **changes):
        with write_transaction() as db:
            meta.apply_changes(db, db.get(Video, bare.films[name]), changes)
            assert_counters_match_recount(db)

    with bare.app_context():
        assert listed() == ["Bare One", "Bare Two"]
        change("Bare One", genre=["Drama"])
        assert listed() == ["Bare Two"]
        change("Bare One", genre=[])
        change("Ran", genre=[], title="Aardvark", year=1901)
        assert listed() == ["Aardvark", "Bare One", "Bare Two"]
        change("Ran", title="Zebra")
        assert listed() == ["Bare One", "Bare Two", "Zebra"]
        change("Ran", kind="video")
        assert listed() == ["Bare One", "Bare Two"]
        change("Ran", kind="movie")
        assert listed() == ["Bare One", "Bare Two", "Zebra"]
        with write_transaction() as db:
            meta.set_visible(db, db.get(Video, bare.films["Bare One"]), False)
            assert_counters_match_recount(db)
        assert listed() == ["Bare Two", "Zebra"]
        with write_transaction() as db:
            meta.delete_video(db, db.get(Video, bare.films["Ran"]))
            assert_counters_match_recount(db)
        assert listed() == ["Bare Two"]


def test_a_video_shown_with_another_record_follows_it(bare):
    with bare.app_context():
        for target, expected in (("Bare Two", ["Bare One", "Bare Two", "Bare Two"]), ("Alien", ["Bare One", "Bare Two"])):
            with write_transaction() as db:
                meta.copy_metadata(db, db.get(Video, bare.films["Ran"]), db.get(Video, bare.films[target]))
                assert_counters_match_recount(db)
            assert listed() == expected
        # Bare One moves between two records without a genre: its sort title follows.
        with write_transaction() as db:
            meta.copy_metadata(db, db.get(Video, bare.films["Bare One"]), db.get(Video, bare.films["Bare Two"]))
            assert_counters_match_recount(db)
        # Each is edited on its own.
        with write_transaction() as db:
            meta.apply_changes(db, db.get(Video, bare.films["Bare One"]), {"genre": ["Drama"]})
            assert_counters_match_recount(db)
        assert listed() == ["Bare Two"]


def test_removing_or_merging_a_genre_keeps_the_list(bare):
    def act(action, genre, **data):
        with bare.app_context():
            field = genres.genre_field(get_db()).id
            value_id = get_db().scalar(select(FieldValue.id).where(FieldValue.field_id == field, FieldValue.value == genre))
        bare.alice.post("/library/genres", data={"action": action, "value_id": value_id, **data})
        with bare.app_context(), write_transaction() as db:
            assert_counters_match_recount(db)

    act("remove", "Horror")  # Alien's only genre
    with bare.app_context():
        assert listed() == ["Alien", "Bare One", "Bare Two"]
    act("rename", "Western", name="Drama")  # a merge: Rio Bravo has a genre throughout
    with bare.app_context():
        assert listed() == ["Alien", "Bare One", "Bare Two"]


def test_internal_kinds_are_never_suggested(bare):
    def suggested(q):
        return [row["value"] for row in bare.alice.get("/library/metadata/values", query_string={"field": "kind", "q": q}).json]

    with bare.app_context(), write_transaction() as db:
        meta._in_set_value_id(db)
    assert suggested("mov") == ["movie"]
    assert suggested("no") == [] and suggested("in") == []


def test_recount_makes_the_links_again(bare):
    with bare.app_context():
        with write_transaction() as db:
            marker = db.scalar(select(FieldValue.id).where(FieldValue.value == meta.NO_GENRE))
            db.execute(text("DELETE FROM field_values WHERE id = :id"), {"id": marker})
        assert listed() == []
        with write_transaction() as db:
            meta.recount(db)
        assert listed() == ["Bare One", "Bare Two"]


def test_the_row_is_last_and_gone_when_every_movie_has_a_genre(site):  # noqa: F811
    assert "Everything else" not in shelf_titles(site.bob.get("/movies").data.decode())
    with site.app_context(), write_transaction() as db:
        for i in range(8):
            add_video(db, f"bare{i}.mp4", f"Bare {i}", year=1990 + i)
    page = site.bob.get("/movies").data.decode()
    assert shelf_titles(page)[-1] == "Everything else"
    row = page.split('href="/movies/no-genre?order=added"', 1)[1]
    assert "Bare 7" in row and "Bare 1<" not in row and "Ikiru" not in row
    more, cursor = re.search(r'data-more="([^"]+)" data-cursor="([^"]+)"', row).groups()
    assert more.startswith("/movies/more?") and "no_genre=1" in more
    rest = site.bob.get(f"{more.replace('&amp;', '&')}&after={cursor}")
    assert rest.status_code == 200
    assert "Bare 1" in rest.data.decode() and "Bare 0" in rest.data.decode() and "Ikiru" not in rest.data.decode()

    every = site.bob.get("/movies/no-genre?order=title").data.decode()
    assert "8 movies" in every and "Movies with no genre." in every and "Ikiru" not in every
    # A page arranged before the row existed has it last; taken off, it stays off.
    save_rows(site.alice, "movies", ["b:other_genres", "b:recent"])
    assert shelf_titles(site.bob.get("/movies").data.decode())[-1] == "Everything else"
    assert "Movies with no genre" in site.alice.get("/arrange/movies").data.decode()
    save_rows(site.alice, "movies", ["b:no_genre", "b:recent", "b:other_genres"], off=["b:no_genre"])
    assert "Everything else" not in shelf_titles(site.bob.get("/movies").data.decode())


def test_the_page_is_empty_without_such_a_movie(site):  # noqa: F811
    page = site.bob.get("/movies/no-genre")
    assert page.status_code == 200 and "0 movies" in page.data.decode()


def test_the_list_is_an_index_range(bare):
    with bare.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        for order in ORDERS:
            assert_indexed(db, lists.movies_without_genre(db, order).listing(), f"no genre / {order}")
        assert [r.builtin for r in pages.rows_of(db, "movies")][-1] == "no_genre"
