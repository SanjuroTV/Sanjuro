"""Genres: a closed list, mappings, Unmapped, and Administration → Genres (docs/plans/2026-11-30-22-06-44-metadata-lookups.md)."""

import re

from sqlalchemy import select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.library import genres, meta
from sanjuro.models import FieldValue, GenreMapping, GenreUnmapped, GenreWaiting, Video

from .library_helpers import assert_counters_match_recount
from .test_library_data import plan
from .test_library_web import ids, library, statements  # noqa: F401  (the fixture)


def values(app, video_id):
    with app.app_context():
        return meta.values_of(get_db(), [video_id])[video_id].get("genre", [])


def unmapped_rows(app):
    with app.app_context():
        return {row.term: row.waiting for row in get_db().scalars(select(GenreUnmapped))}


# The migration


# Writing genres


def test_terms_resolve_through_the_list_and_the_mappings(app):
    with app.app_context(), write_transaction() as db:
        found = genres.resolve(db, ["sci fi", "DRAMA", "Crime comedy", "Short", "Hood film", "comedy"])
        assert found.names == ["Science Fiction", "Drama", "Comedy", "Crime"]
        assert found.unmapped == [("hoodfilm", "Hood film")]


def test_a_person_cant_write_an_unmapped_term_but_a_restore_waits_for_it(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        ikiru = db.get(Video, v["Ikiru"])
        try:
            meta.apply_changes(db, ikiru, {"genre": ["Drama", "Kaiju"]})
        except meta.MetadataError as error:
            assert "Not a genre: “Kaiju”" in str(error)
        else:
            raise AssertionError("refused")
    with library.app_context(), write_transaction() as db:
        for title in ("Ikiru", "Rashomon"):
            work = db.get(Video, v[title])
            meta.apply_changes(db, work, {"genre": ["Drama", "Kaiju", "Giant Monsters"]}, source="restore")
    assert values(library, v["Ikiru"]) == ["Drama"]
    assert unmapped_rows(library) == {"Kaiju": 2, "Giant Monsters": 2}
    # Someone sets Rashomon's genres by hand: it stops waiting.
    with library.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, v["Rashomon"]), {"genre": ["Drama", "Mystery"]})
    assert unmapped_rows(library) == {"Kaiju": 1, "Giant Monsters": 1}

    page = library.alice.get("/library/genres").data.decode()
    assert "Unmapped" in page and "Kaiju" in page and "A restored backup" in page and "1 record waiting" in page
    # Mapping Kaiju to Fantasy and Science Fiction gives them to the record still waiting.
    with library.app_context():
        db = get_db()
        picks = [db.scalar(select(FieldValue.id).where(FieldValue.value == name)) for name in ("Fantasy", "Science Fiction")]
    done = library.alice.post("/library/genres", data={"action": "map", "fold": "kaiju", "genre": picks})
    assert done.status_code == 302 and "1 record changed" in library.alice.get("/library/genres").data.decode()
    assert values(library, v["Ikiru"]) == ["Drama", "Fantasy", "Science Fiction"]
    assert values(library, v["Rashomon"]) == ["Drama", "Mystery"]
    assert unmapped_rows(library) == {"Giant Monsters": 1}
    with library.app_context(), write_transaction() as db:
        assert genres.resolve(db, ["KAIJU"]).names == ["Fantasy", "Science Fiction"]
    # Left out: forgotten, and left out from now on.
    library.alice.post("/library/genres", data={"action": "leave_out", "fold": "giantmonsters"})
    assert unmapped_rows(library) == {}
    with library.app_context(), write_transaction() as db:
        assert genres.resolve(db, ["Giant monsters"]).names == [] and not genres.resolve(db, ["Giant monsters"]).unmapped
        assert_counters_match_recount(db)


def test_a_term_can_become_a_genre(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, v["Ikiru"]), {"genre": ["Drama", "Kaiju"]}, source="lookup:omdb")
    library.alice.post("/library/genres", data={"action": "adopt", "fold": "kaiju"})
    assert values(library, v["Ikiru"]) == ["Drama", "Kaiju"]
    assert unmapped_rows(library) == {}


def test_a_plugin_names_where_its_genres_come_from(library):
    """`Plugin.sources`, on or off; a source no plugin here names shows its last part."""
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, v["Ikiru"]), {"genre": ["Kaiju"]}, source="notes:margin")
        meta.apply_changes(db, db.get(Video, v["Rashomon"]), {"genre": ["Whodunit"]}, source="gone:almanac")
    page = library.alice.get("/library/genres").data.decode()
    assert "Margin notes" in page and ">almanac</span>" in page and "gone:almanac" not in page


# Changing the list


def genre_id(app, name):
    with app.app_context():
        return get_db().scalar(select(FieldValue.id).where(FieldValue.value == name, FieldValue.field_id == genres.genre_field(get_db()).id))


def test_rename_merge_and_remove(library):
    v = ids(library)
    library.alice.post("/library/genres", data={"action": "rename", "value_id": genre_id(library, "Action"), "name": "Action & Adventure"})
    assert values(library, v["Seven Samurai"]) == ["Action & Adventure", "Drama"]
    with library.app_context(), write_transaction() as db:
        # The old name maps to the new one.
        assert genres.resolve(db, ["action"]).names == ["Action & Adventure"]
    # Renaming onto another genre merges them; mappings to it move too.
    library.alice.post("/library/genres", data={"action": "rename", "value_id": genre_id(library, "Action & Adventure"), "name": "adventure"})
    assert values(library, v["Seven Samurai"]) == ["Adventure", "Drama"]
    assert genre_id(library, "Action & Adventure") is None
    with library.app_context(), write_transaction() as db:
        assert genres.resolve(db, ["Action", "Action & Adventure"]).names == ["Adventure"]
    # Removing a genre takes it off every record, and mappings left with nothing go (back to Unmapped next time).
    library.alice.post("/library/genres", data={"action": "remove", "value_id": genre_id(library, "Adventure")})
    assert values(library, v["Seven Samurai"]) == ["Drama"]
    with library.app_context(), write_transaction() as db:
        assert genres.resolve(db, ["Action"]).unmapped == [("action", "Action")]
        assert_counters_match_recount(db)
    # Adding one: a mapping of the same name goes.
    library.alice.post("/library/genres", data={"action": "add", "name": "Sci fi!"})
    with library.app_context(), write_transaction() as db:
        assert db.get(GenreMapping, "scifi") is None and genres.resolve(db, ["Sci-Fi"]).names == ["Sci fi!"]
    assert "is already a genre" in library.alice.post("/library/genres", data={"action": "add", "name": "drama"}, follow_redirects=True).data.decode()


def test_big_changes_run_in_the_background(library, monkeypatch):
    library.config["JOB_RUNNER"] = "inline"
    monkeypatch.setattr(genres, "BATCH", 1)
    v = ids(library)
    done = library.alice.post("/library/genres", data={"action": "rename", "value_id": genre_id(library, "Drama"), "name": "Crime"})
    assert "/library/metadata/runs/" in done.headers["Location"]
    page = library.alice.get(done.headers["Location"]).data.decode()
    assert "Changes applied" in page and "3 of 3 records checked" in page and "Undo" not in page
    assert all(values(library, v[title]) == (["Action", "Crime"] if title == "Seven Samurai" else ["Crime"]) for title in ("Ikiru", "Rashomon", "Seven Samurai"))
    assert genre_id(library, "Drama") is None


def test_mappings_are_edited(library):
    crime, comedy = genre_id(library, "Crime"), genre_id(library, "Comedy")
    library.alice.post("/library/genres", data={"action": "mapping", "term": "Heist", "genre": [crime]})
    library.alice.post("/library/genres", data={"action": "mapping", "term": "Crime caper", "genre": [crime, comedy]})
    page = library.alice.get("/library/genres").data.decode()
    assert "Heist" in page and "Crime caper" in page
    library.alice.post("/library/genres", data={"action": "mapping", "fold": "heist", "term": "Heist", "genre": []})
    with library.app_context(), write_transaction() as db:
        assert genres.resolve(db, ["heist", "crime caper"]).names == ["Comedy", "Crime"]
        assert db.get(GenreMapping, "heist") is not None
    library.alice.post("/library/genres", data={"action": "delete_mapping", "fold": "heist"})
    with library.app_context(), write_transaction() as db:
        assert genres.resolve(db, ["heist"]).unmapped == [("heist", "heist")]
    refused = library.alice.post("/library/genres", data={"action": "mapping", "term": "drama", "genre": [crime]}, follow_redirects=True)
    assert "already means itself" in refused.data.decode()


def test_panels_open_in_place_or_on_reload(library):
    drama = genre_id(library, "Drama")
    page = library.alice.get(f"/library/genres?open=genre:{drama}").data.decode()
    assert 'name="action" value="rename"' in page and 'data-open="true"' in page
    closed = library.alice.get("/library/genres").data.decode()
    assert 'name="action" value="rename"' not in closed and "data-gn-toggle" in closed
    panel = library.alice.get("/library/genres/panel?open=mapping:scifi").data.decode()
    assert "“Sci-Fi” becomes" in panel and re.search(r'value="\d+" checked><span>Science Fiction<', panel)
    assert library.alice.get("/library/genres/panel?open=mapping:nothing").status_code == 404
    assert library.bob.get("/library/genres").status_code == 403


def test_chips_come_most_used_first_a_page_at_a_time(library, monkeypatch):
    monkeypatch.setattr(genres, "PAGE", 3)
    v = ids(library)
    page = library.alice.get(f"/library/videos/{v['Ikiru']}").data.decode()
    chips = re.findall(r'name="field_genre" value="([^"]+)"( checked)?', page)
    assert chips == [("Drama", " checked"), ("Action", ""), ("Western", "")]
    src = re.search(r'data-gn-more data-src="([^"]+)"', page).group(1).replace("&amp;", "&")
    more = library.alice.get(src)
    body = more.data.decode()
    assert more.headers["X-Next-Cursor"] and "<html" not in body
    assert re.findall(r'value="([^"]+)"', body) == ["War", "Travel", "Thriller"]
    assert library.alice.get("/library/genres/chips?name=field_genre").status_code == 404
    # Without JavaScript, More genres reloads the editor with the next page; the video's own stay shown.
    href = re.search(r'class="gn-more" href="([^"]+)"', page).group(1).replace("&amp;", "&")
    later = re.findall(r'name="field_genre" value="([^"]+)"( checked)?', library.alice.get(href).data.decode())
    assert later == [("War", ""), ("Travel", ""), ("Thriller", ""), ("Drama", " checked")]


# Reads


def test_genre_reads_are_indexed(library):
    with library.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        field_id = genres.genre_field(db).id
        checks = {
            "resolve: genres": ("SELECT value FROM field_values WHERE field_id = :f AND fold IN ('a', 'b')", {"f": field_id}),
            "resolve: mappings": ("SELECT fold FROM genre_mappings WHERE fold IN ('a', 'b')", {}),
            "targets": ("SELECT value_id FROM genre_mapping_targets WHERE fold IN ('a', 'b')", {}),
            "a genre's mappings": ("SELECT fold FROM genre_mapping_targets WHERE value_id = 1", {}),
            "waiting for a term": ("SELECT video_id FROM genre_waiting WHERE fold = 'a' ORDER BY video_id LIMIT 200", {}),
            "a video's waiting": ("SELECT fold FROM genre_waiting WHERE video_id = 1", {}),
            "a genre's videos": ("SELECT video_id FROM video_values WHERE value_id = 1 ORDER BY visible, video_id LIMIT 200", {}),
        }
        for label, (sql, params) in checks.items():
            steps = plan(db, sql, params)
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)
        from .test_library_data import assert_indexed

        assert_indexed(db, genres.most_used(field_id), "genres, most used first")
        assert_indexed(db, genres.mappings(field_id), "mappings")
        assert_indexed(db, genres.unmapped(field_id), "unmapped")


def test_the_genres_page_reads_the_same_however_many_rows(library):
    url = "/library/genres"
    with library.app_context(), write_transaction() as db:
        work = db.scalar(select(Video))
        meta.apply_changes(db, work, {"genre": ["Kaiju"]}, source="restore")
    before = statements(library, library.alice, url)
    with library.app_context(), write_transaction() as db:
        for n in range(5):
            meta.apply_changes(db, work, {"genre": [f"Odd {n}"]}, source="restore")
            genres.set_mapping(db, f"Other name {n}", [genres.genre_field(db) and db.scalar(select(FieldValue.id).where(FieldValue.value == "Drama"))])
        genres.add_genre(db, "Samurai")
        assert db.scalar(select(text("count(*)")).select_from(GenreWaiting)) == 6
    assert statements(library, library.alice, url) == before
