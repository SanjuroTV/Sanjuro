"""Phase 3 of editing metadata: look-alike values and series, splitting combined names, and undo."""

import re
from pathlib import Path

from sqlalchemy import select, text

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import collection_store, meta, review
from sanjuro.web.manage import metadata
from sanjuro.fold import fold
from sanjuro.models import Collection, CollectionItem, EditRun, EditUndo, Field, FieldValue, Series, Video

from .library_helpers import add_video, assert_counters_match_recount, flag_for_review, review_kinds
from .test_library_web import ids, library, wire  # noqa: F401  (the fixture)


def field_id(app, key):
    with app.app_context():
        return get_db().scalar(select(Field.id).where(Field.key == key))


def value_row(app, key, value):
    with app.app_context():
        db = get_db()
        return db.scalar(select(FieldValue).join(Field).where(Field.key == key, FieldValue.value == value))


def test_fold():
    assert fold("Science-Fiction") == fold("science fiction") == fold("Science Fiction ") == "sciencefiction"
    assert fold("Beavis & Butt-head") == fold("Beavis and Butt-Head") == "beavisandbutthead"
    assert fold("Akira Kurosawa") == fold("Akira  KUROSAWA") and fold("Amélie") == "amelie"


def test_folds_follow_inserts_and_renames(library):
    with library.app_context(), write_transaction() as db:
        add_video(db, "sf.mp4", "SF", values={"cast": ["Science-Fiction"]})
        row = db.scalar(select(FieldValue).where(FieldValue.value == "Science-Fiction"))
        assert row.fold == "sciencefiction"
        row.value = "Sci-Fi Things"
        db.flush()
        assert row.fold == "scifithings"
        assert meta.series_by_title(db, "Beavis & Butt-head").fold == "beavisandbutthead"


# A field's values


def test_lookalikes_merge_and_counters(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, v["Ikiru"]), {"cast": ["Takashi Shimura", "Toshiro Mifune"]})
        meta.apply_changes(db, db.get(Video, v["Rashomon"]), {"cast": ["Takashi Shimura", "Toshirō Mifune"]})
    cast = field_id(library, "cast")
    page = library.alice.get(f"/library/fields/{cast}/values").data.decode()
    assert "Look alike" in page and "Toshiro Mifune" in page and "Toshirō Mifune" in page
    loser = value_row(library, "cast", "Toshirō Mifune")
    merged = library.alice.post(f"/library/fields/{cast}/values", data={"action": "rename", "value_id": loser.id, "name": "Toshiro Mifune"})
    assert merged.status_code == 302
    with library.app_context():
        db = get_db()
        assert meta.values_of(db, [v["Rashomon"]])[v["Rashomon"]]["cast"] == ["Takashi Shimura", "Toshiro Mifune"]
        assert db.scalar(select(FieldValue).where(FieldValue.value == "Toshirō Mifune", FieldValue.field_id == cast)) is None
        assert db.scalar(select(FieldValue.video_count).where(FieldValue.value == "Toshiro Mifune")) == 2
        db.rollback()
        with write_transaction() as writing:
            assert_counters_match_recount(writing)
    assert "Look alike" not in library.alice.get(f"/library/fields/{cast}/values").data.decode()


def test_rename_remove_and_search(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, v["Ikiru"]), {"cast": ["Takashi Shimura"]})
        meta.apply_changes(db, db.get(Video, v["Seven Samurai"]), {"cast": ["Takashi Shimura", "Toshiro Mifune"]})
    cast = field_id(library, "cast")
    mifune = value_row(library, "cast", "Toshiro Mifune")
    library.alice.post(f"/library/fields/{cast}/values", data={"action": "rename", "value_id": mifune.id, "name": "Mifune"})
    with library.app_context():
        assert meta.values_of(get_db(), [v["Seven Samurai"]])[v["Seven Samurai"]]["cast"] == ["Mifune", "Takashi Shimura"]
    page = library.alice.get(f"/library/fields/{cast}/values?q=mif").data.decode()
    assert "Mifune" in page and ">Takashi Shimura<" not in page
    shimura = value_row(library, "cast", "Takashi Shimura")
    library.alice.post(f"/library/fields/{cast}/values", data={"action": "remove", "value_id": shimura.id})
    with library.app_context():
        values = meta.values_of(get_db(), [v["Ikiru"], v["Seven Samurai"]])
        assert "cast" not in values[v["Ikiru"]] and values[v["Seven Samurai"]]["cast"] == ["Mifune"]
    assert library.bob.get(f"/library/fields/{cast}/values").status_code == 403
    # Genres are a closed list, kept in Administration → Genres.
    genre = field_id(library, "genre")
    assert library.alice.get(f"/library/fields/{genre}/values").headers["Location"].endswith("/library/genres")
    kind = field_id(library, "kind")
    assert library.alice.get(f"/library/fields/{kind}/values").status_code == 404


def test_split_combined_names_and_allow_several(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, v["Rashomon"]), {"director": ["Ted Stearn & Tony Kluck"]})
        db.add(Field(key="studio", label="Studio", multi=False, browsable=True, position=9))
    director = field_id(library, "director")
    page = library.alice.get(f"/library/fields/{director}/values").data.decode()
    assert "Several names in one" in page and 'value="Ted Stearn; Tony Kluck"' in page
    row = value_row(library, "director", "Ted Stearn & Tony Kluck")
    library.alice.post(f"/library/fields/{director}/values", data={"action": "split", "value_id": row.id, "parts": "Ted Stearn; Tony Kluck"})
    with library.app_context():
        assert meta.values_of(get_db(), [v["Rashomon"]])[v["Rashomon"]]["director"] == ["Ted Stearn", "Tony Kluck"]
    studio = field_id(library, "studio")
    assert "Allow several values" in library.alice.get(f"/library/fields/{studio}/values").data.decode()
    library.alice.post(f"/library/fields/{studio}/values", data={"action": "several"})
    with library.app_context():
        assert get_db().get(Field, studio).multi


# Series


def test_lookalike_series_merge_moves_everything_and_deletes_it(library):
    show = wire(library)
    with library.app_context(), write_transaction() as db:
        stray = add_video(db, "stray.mp4", "Stray", kind="episode", series="Wire Videos", season=3, episode=1)
        other_id = stray.series_id
        hidden = add_video(db, "lost.mp4", "Lost", kind="episode", series="Wire Videos", season=3, episode=2)
        meta.set_visible(db, hidden, False)
        # Ids from `new_id`, as the app makes them, so the high-water mark stays above them.
        both = Collection(id=public_ids.new_id(db, "collection"), title="Both", sort_title="Both", description="", owner_id=None, visibility="private")
        only = Collection(id=public_ids.new_id(db, "collection"), title="Only", sort_title="Only", description="", owner_id=None, visibility="private")
        db.add_all([both, only])
        db.flush()
        for collection, series_ids in ((both, (show, other_id)), (only, (other_id,))):
            for sid in series_ids:
                collection_store.append_entry(db, collection.id, series_id=sid, added_by=None)
        both_id, only_id, hidden_id = both.id, only.id, hidden.id
    # The merged series' chosen still goes with it; this series' stays.
    images = Path(library.config["DATA_DIR"]) / "art" / "series"
    theirs, ours = images / str(other_id) / "still-0123abcd.jpg", images / str(int(show)) / "still-0123abcd.jpg"
    for image in (theirs, ours):
        image.parent.mkdir(parents=True)
        image.write_bytes(b"jpeg")
    page = library.alice.get(f"/series/{show}/edit").data.decode()
    assert "Look-alike series" in page and "Wire Videos" in page
    assert library.alice.post(f"/series/{show}/edit", data={"action": "merge", "other": "Wire Videos"}).status_code == 302
    with library.app_context():
        db = get_db()
        assert db.get(Series, other_id) is None
        assert db.scalar(select(Video.series_id).where(Video.title == "Stray")) == show
        assert db.get(Video, hidden_id).series_id == show
        items = db.execute(select(CollectionItem.collection_id, CollectionItem.series_id).where(CollectionItem.collection_id.in_([both_id, only_id]))).all()
        assert sorted(items) == sorted([(both_id, show), (only_id, show)])
        db.rollback()
        with write_transaction() as writing:
            assert_counters_match_recount(writing)
    assert not theirs.parent.exists() and ours.exists()


# Look-alikes when editing several


def test_review_warns_about_a_lookalike_new_value(library):
    v = ids(library)
    # A genre is never "like" one: it's resolved through the list ("drama!" is Drama).
    review = library.alice.post("/library/metadata/edit", data={"video_id": [v["Ikiru"]], "new.genre": "drama!", "action": "review"}).data.decode()
    assert "looks like genre" not in review
    review = library.alice.post("/library/metadata/edit", data={"video_id": [v["Ikiru"]], "new.director": "Akira-Kurosawa", "action": "review"}).data.decode()
    assert "“Akira-Kurosawa” looks like director “Akira Kurosawa”" in review


# Undo


def test_undo_a_quick_edit(library):
    v = ids(library)
    films = [v["Ikiru"], v["Rashomon"]]
    with library.app_context(), write_transaction() as db:
        flag_for_review(db, db.get(Video, v["Ikiru"]), "folder", name="Japan", folder="Japan/")
    library.alice.post(
        "/library/metadata/edit",
        data={"video_id": films, "action": "apply", "new.genre": "Crime", "remove.genre": ["drama"], "set.year": "1960", "reviewed": "1",
              "title.mode": "text", "title.find": "Ikiru", "title.replace": "Ikiru!", "next": "/library/metadata"},
    )
    page = library.alice.get("/library/metadata").data.decode()
    assert "Your last edit" in page and "Genre +Crime −drama" in page
    run_id = int(re.search(r"/library/metadata/runs/(\d+)/undo", page).group(1))
    done = library.alice.post(f"/library/metadata/runs/{run_id}/undo")
    assert done.status_code == 302
    with library.app_context():
        db = get_db()
        values = meta.values_of(db, films)
        assert values[v["Ikiru"]]["genre"] == ["Drama"] and values[v["Rashomon"]]["genre"] == ["Drama"]
        ikiru = db.get(Video, v["Ikiru"])
        assert (ikiru.title, ikiru.year, review_kinds(db, ikiru.id)) == ("Ikiru", 1952, ["folder"])
        assert review.find(db, "folder", name="Japan", folder="Japan/").videos == 1  # back in the same group
        run = db.get(EditRun, run_id)
        assert run.undone_by is not None and db.get(EditRun, run.undone_by).undo_of == run_id
    assert "Your last edit" not in library.alice.get("/library/metadata").data.decode()
    again = library.alice.post(f"/library/metadata/runs/{run_id}/undo")
    assert again.status_code == 302
    assert "can’t be undone" in library.alice.get(again.headers["Location"]).data.decode()


def test_undo_a_large_edit_in_the_background(library, monkeypatch):
    library.config["JOB_RUNNER"] = "inline"
    monkeypatch.setattr(metadata, "QUICK_LIMIT", 1)
    monkeypatch.setattr("sanjuro.library.edits.BATCH", 2)
    started = library.alice.post("/library/metadata/edit", data={"all": "1", "view": "movies", "new.genre": "Crime", "action": "apply"})
    run_id = int(started.headers["Location"].rsplit("/", 1)[1])
    with library.app_context():
        assert get_db().scalar(select(text("count(*)")).select_from(EditUndo).where(EditUndo.run_id == run_id)) == 3
    undone = library.alice.post(f"/library/metadata/runs/{run_id}/undo")
    assert undone.status_code == 302 and undone.headers["Location"] != started.headers["Location"]
    page = library.alice.get(undone.headers["Location"]).data.decode()
    assert "Undone" in page and "3 changed" in page
    v = ids(library)
    with library.app_context():
        values = meta.values_of(get_db(), [v["Ikiru"], v["Rashomon"], v["Seven Samurai"]])
        assert not any("Crime" in found["genre"] for found in values.values())


def test_phase_three_query_plans(library):
    with library.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        for label, sql in {
            "look-alike groups": "SELECT fold FROM field_values WHERE field_id = 1 GROUP BY fold HAVING count(*) > 1 ORDER BY fold LIMIT 50",
            "look-alike rows": "SELECT id FROM field_values WHERE field_id = 1 AND fold IN ('a', 'b')",
            "a look-alike": "SELECT id FROM field_values WHERE field_id = 1 AND fold = 'drama' LIMIT 1",
            "values page": "SELECT id, video_count, link_count, value FROM field_values d WHERE d.field_id = 1 ORDER BY d.value, d.id LIMIT 101",
            "values from a prefix": "SELECT id FROM field_values d WHERE d.field_id = 1 AND d.value >= 'dr' AND d.value < 'ds' ORDER BY d.value, d.id LIMIT 101",
            "a value's videos": "SELECT video_id FROM video_values WHERE value_id = 1",
            "series fold range": "SELECT id FROM series WHERE fold >= 'wire' AND fold < 'wirf' AND id != 1 LIMIT 20",
            "series fold prefixes": "SELECT id FROM series WHERE fold IN ('wireab', 'wireabc') AND id != 1",
            "collection entries of a series": "SELECT id FROM collection_items WHERE series_id = 1",
            "undo rows": "SELECT * FROM edit_undo WHERE run_id = 1 AND video_id > 0 ORDER BY video_id LIMIT 200",
            "undo count": "SELECT count(*) FROM edit_undo WHERE run_id = 1",
            "latest edit": "SELECT max(id) FROM edit_runs",
        }.items():
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)


# Needs review


def test_review_groups_folder_names_across_every_flagged_video(library):
    with library.app_context(), write_transaction() as db:
        before = review.total(db)
        for i in range(60):
            flag_for_review(db, add_video(db, f"New Shows/x{i}.mp4", f"X{i}"), "folder", name="New Shows", folder="New Shows/")
        odd = add_video(db, "Noir Pack/y.mp4", "Y")
        flag_for_review(db, odd, "folder", name="Noir Pack", folder="Noir Pack/")
        new_shows_id = review.find(db, "folder", name="New Shows", folder="New Shows/").id
        noir_id = review.find(db, "folder", name="Noir Pack", folder="Noir Pack/").id
        assert review.total(db) == before + 61
    page = library.alice.get("/library/review").data.decode()
    new_shows = page.split("<h3>“New Shows”</h3>")[1].split("</li>")[0]
    assert ">60 videos</a>" in new_shows  # every video of the group, not a page of them
    assert 'name="action" value="ignore" formnovalidate>Ignore</button>' in new_shows
    noir = page.split("<h3>“Noir Pack”</h3>")[1].split("</li>")[0]
    assert f"/library/review/{noir_id}/decide" in page and "Suggested" not in page
    assert 'class="md-btn" name="action" value="ignore" formnovalidate>Ignore</button>' in noir
    library.alice.post(f"/library/review/{new_shows_id}/decide", data={"action": "ignore"})
    with library.app_context():
        db = get_db()
        assert review.total(db) == before + 1 and review.find(db, "folder", name="New Shows", folder="New Shows/") is None
