"""The Metadata list, editing several videos at once, value suggestions and previous/next."""

import re
from urllib.parse import parse_qs, urlparse

from sqlalchemy import select, text
from werkzeug.datastructures import MultiDict

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import finder, meta, review
from sanjuro.web.manage import metadata
from sanjuro.library.paging import page_sql
from sanjuro.models import EditRun, ScanRun, Series, Video, utcnow

from .library_helpers import add_video, flag_for_review, review_kinds
from .test_library_web import ids, library, statements, wire  # noqa: F401  (the fixture)


def titles(body):
    """Titles in the list, in order."""
    return re.findall(r'<a href="/library/videos/[^"]+"><b>([^<]+)</b></a>', body)


def listed(client, query=""):
    response = client.get(f"/library/metadata{query}", follow_redirects=True)
    assert response.status_code == 200, query
    return titles(response.data.decode())


# The list


def test_list_filters(library):
    alice = library.alice
    assert set(listed(alice)) >= {"Ikiru", "Seven Samurai", "Rashomon"}
    assert listed(alice, "?view=movies") == ["Ikiru", "Rashomon", "Seven Samurai"]
    assert listed(alice, "?view=movies&sort=title_desc") == ["Seven Samurai", "Rashomon", "Ikiru"]
    assert listed(alice, "?f=genre:Action") == ["Seven Samurai"]
    assert listed(alice, "?f=genre:Drama&f=director:Akira+Kurosawa&view=movies") == ["Ikiru", "Rashomon", "Seven Samurai"]
    assert listed(alice, "?f=genre:Nothing") == []
    assert listed(alice, "?folder=Kurosawa") == ["Rashomon"]
    assert listed(alice, "?folder=Kurosawa/&f=genre:Action") == []
    episodes = listed(alice, f"?series={wire(library)}")
    assert len(episodes) == 3
    assert listed(alice, "?q=iki") == ["Ikiru"]
    assert listed(alice, "?view=movies&year=1950-1952") == ["Ikiru", "Rashomon"]
    assert listed(alice, "?view=movies&year_from=1954") == ["Seven Samurai"]  # the rail form redirects first
    assert "Ikiru" not in listed(alice, "?noyear=1")
    page = alice.get("/library/metadata?view=movies&f=genre:Action").data.decode()
    assert "Genre: Action" in page and "1 video" in page
    assert library.bob.get("/library/metadata").status_code == 403


def test_needs_review_counts_and_lists_playable_videos_only(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        for title in ("Ikiru", "Rashomon"):
            flag_for_review(db, db.get(Video, v[title]), "folder", name="Japan", folder="Japan/")
        meta.set_visible(db, db.get(Video, v["Rashomon"]), False)
        group = review.find(db, "folder", name="Japan", folder="Japan/")
        assert group.videos == 1 and review.total(db) == 1
    assert listed(library.alice, f"?review={group.id}") == ["Ikiru"]
    assert listed(library.alice, f"?review={group.id}&f=genre:Drama") == ["Ikiru"]
    page = library.alice.get(f"/library/metadata?review={group.id}").data.decode()
    assert "Needs review: “Japan” in Japan/" in page
    assert 'class="md-review-note"' not in page  # a folder name is decided on Needs review, not here
    manage = library.alice.get("/library").data.decode()
    assert re.search(r"Needs review</span><span class=\"adm-tc\">1 video<", manage)
    with library.app_context(), write_transaction() as db:
        meta.set_visible(db, db.get(Video, v["Rashomon"]), True)
        assert review.find(db, "folder", name="Japan", folder="Japan/").videos == 2 and review.total(db) == 2


def test_rail_forms_and_old_scopes_redirect(library):
    alice = library.alice
    found = alice.get("/library/metadata?field=director&value=Akira+Kurosawa&view=movies")
    assert found.status_code == 302
    query = parse_qs(urlparse(found.headers["Location"]).query)
    assert query == {"view": ["movies"], "f": ["director:Akira Kurosawa"], "sort": ["title"]}
    years = alice.get("/library/metadata?year_from=1950&year_to=1952")
    assert parse_qs(urlparse(years.headers["Location"]).query)["year"] == ["1950-1952"]
    for scope, want in (
        ("folder:Wire/", {"folder": ["Wire/"]}),
        ("review", {"view": ["review"]}),
        ("field:genre:Drama", {"f": ["genre:Drama"]}),
        ("all", {}),
    ):
        moved = alice.get(f"/library/manage?scope={scope}")
        assert moved.status_code == 302 and "/library/metadata" in moved.headers["Location"], scope
        assert parse_qs(urlparse(moved.headers["Location"]).query) == want, scope
    assert alice.get("/library/manage?scope=nonsense").status_code == 404


def test_the_list_reads_in_bulk(library):
    url = "/library/metadata?view=movies"
    statements(library, library.alice, url)  # the first request also refreshes the session
    before = statements(library, library.alice, url)
    with library.app_context(), write_transaction() as db:
        for i in range(4):
            add_video(db, f"more{i}.mp4", f"More {i}", year=1990 + i, values={"genre": ["Drama"], "director": "Someone"})
    assert statements(library, library.alice, url) == before


# Editing several


def test_the_editor_shows_what_the_ticked_videos_have(library):
    v = ids(library)
    page = library.alice.post("/library/metadata/edit", data={"video_id": [v["Ikiru"], v["Seven Samurai"]]})
    assert page.status_code == 200
    body = page.data.decode()
    assert "Edit 2 videos" in body
    assert re.search(r"Drama <span class=\"of\">all</span>", body)
    assert re.search(r"Action <span class=\"of\">1 of 2</span>", body)
    assert 'name="add.genre" value="Action"' in body and 'name="add.genre" value="Drama"' not in body
    assert re.search(r"Akira Kurosawa <span class=\"of\">all</span>", body)  # both directed by Kurosawa
    assert library.alice.post("/library/metadata/edit", data={}).status_code == 302


def test_applying_to_several(library):
    v = ids(library)
    films = [v["Ikiru"], v["Seven Samurai"]]
    done = library.alice.post(
        "/library/metadata/edit",
        data={
            "video_id": films,
            "action": "apply",
            "add.genre": ["Action"],
            "remove.genre": ["drama"],
            "new.genre": "Crime; Jidaigeki; crime",
            "set.year": "1960",
            "new.director": "Kurosawa",
            "remove.director": ["Akira Kurosawa"],
            "next": "/library/metadata?view=movies",
        },
    )
    assert done.status_code == 302 and done.headers["Location"].endswith("/library/metadata?view=movies")
    with library.app_context():
        db = get_db()
        values = meta.values_of(db, films)
        for film in films:
            assert set(values[film]["genre"]) == {"Action", "Crime", "Jidaigeki"}
            assert values[film]["director"] == ["Kurosawa"]
            assert db.get(Video, film).year == 1960
        assert meta.values_of(db, [v["Rashomon"]])[v["Rashomon"]]["genre"] == ["Drama"]  # not ticked

    library.alice.post("/library/metadata/edit", data={"video_id": films, "action": "apply", "remove.director": ["kurosawa"], "clear.year": "1"})
    with library.app_context():
        db = get_db()
        assert "director" not in meta.values_of(db, films)[films[0]]
        assert db.get(Video, films[0]).year is None

    nothing = library.alice.post("/library/metadata/edit", data={"video_id": films, "action": "apply"})
    assert nothing.status_code == 400 and b"Nothing to change" in nothing.data
    bad = library.alice.post("/library/metadata/edit", data={"video_id": films, "action": "apply", "set.year": "soon"})
    assert bad.status_code == 400 and b"whole number" in bad.data
    assert library.bob.post("/library/metadata/edit", data={"video_id": films, "action": "apply", "set.year": "1"}).status_code == 403


def test_applying_to_everything_a_list_matches(library, monkeypatch):
    done = library.alice.post(
        "/library/metadata/edit",
        data={"all": "1", "view": "movies", "f": ["genre:Drama"], "action": "apply", "new.genre": "Crime"},
    )
    assert done.status_code == 302
    v = ids(library)
    with library.app_context():
        values = meta.values_of(get_db(), list(v.values()))
        movies = [v[t] for t in ("Ikiru", "Seven Samurai", "Rashomon")]
        assert all("Crime" in values[m]["genre"] for m in movies)
        assert not any("Crime" in values[i].get("genre", []) for i in v.values() if i not in movies)
    monkeypatch.setattr(metadata, "MAX_EDIT", 2)
    capped = library.alice.post("/library/metadata/edit", data={"all": "1", "view": "movies", "next": "/library/metadata"})
    assert capped.status_code == 302
    assert "more than 2" in library.alice.get("/library/metadata").data.decode()


def test_kind_series_and_review_in_bulk(library):
    v = ids(library)
    films = [v["Ikiru"], v["Rashomon"]]
    with library.app_context(), write_transaction() as db:
        flag_for_review(db, db.get(Video, v["Ikiru"]))
    library.alice.post(
        "/library/metadata/edit",
        data={"video_id": films, "action": "apply", "set.kind": "episode", "set.series": "Kurosawa Collection", "set.season_no": "1", "reviewed": "1"},
    )
    with library.app_context():
        db = get_db()
        for film in films:
            video = db.get(Video, film)
            assert video.kind == "episode" and video.series.title == "Kurosawa Collection" and video.season_no == 1
        assert review_kinds(db, v["Ikiru"]) == [] and review.total(db) == 0


# Suggestions


def test_suggestions(library):
    alice = library.alice
    assert alice.get("/library/metadata/values?field=genre&q=dr").get_json() == [{"value": "Drama", "count": 3}]
    assert alice.get("/library/metadata/values?field=director&q=AKIRA").get_json()[0]["value"] == "Akira Kurosawa"
    assert alice.get("/library/metadata/values?field=series&q=wi").get_json() == [{"value": "Wire", "count": 3}]
    assert alice.get("/library/metadata/values?field=genre&q=").get_json() == []
    assert alice.get("/library/metadata/values?field=nope&q=a").status_code == 404
    assert library.bob.get("/library/metadata/values?field=genre&q=dr").status_code == 403


def test_folder_suggestions(library):
    def folders(q):
        response = library.alice.get("/library/metadata/values", query_string={"field": "folder", "q": q})
        return [row["value"] for row in response.get_json()]

    assert folders("") == ["Kurosawa/", "Wire/"]  # files at the top are skipped
    assert folders("wi") == ["Wire/"]  # any case
    assert folders("Wire/") == ["Wire/Season 1/", "Wire/Season 2/"]
    assert folders("Wire/season 2") == ["Wire/Season 2/"]
    assert folders("Kurosawa/") == []  # only files inside
    assert folders("Nope/") == []
    with library.app_context():
        db = get_db()
        steps = plan(db, "SELECT path FROM media_files WHERE path >= 'Wire/' AND path < 'Wire0' ORDER BY path LIMIT 1", {})
        assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], steps


# One video, in a list


def test_previous_and_next_follow_the_list(library):
    v = ids(library)
    page = library.alice.get(f"/library/videos/{v['Rashomon']}?list=view%3Dmovies").data.decode()
    assert f'href="/library/videos/{v["Ikiru"]}?list=view%3Dmovies"' in page
    assert f'href="/library/videos/{v["Seven Samurai"]}?list=view%3Dmovies"' in page
    assert "Save and next" in page
    saved = library.alice.post(
        f"/library/videos/{v['Rashomon']}",
        data={"title": "Rashomon", "kind": "movie", "year": "1950", "field_genre": "Drama", "field_director": "Akira Kurosawa",
              "list": "view=movies", "then": str(v["Seven Samurai"]), "action": "next"},
    )
    assert saved.status_code == 302 and saved.headers["Location"].endswith(f"/library/videos/{v['Seven Samurai']}?list=view%3Dmovies")
    last = library.alice.get(f"/library/videos/{v['Seven Samurai']}?list=view%3Dmovies").data.decode()
    assert "Save and next" not in last
    alone = library.alice.get(f"/library/videos/{v['Rashomon']}").data.decode()
    assert "Save and next" not in alone and "ed-nav" not in alone


def scan_that_added(app, count):
    """A finished run whose recorded range covers the `count` newest visible videos. Returns (run id, titles)."""
    with app.app_context(), write_transaction() as db:
        newest = db.execute(select(Video.id, Video.title).where(Video.visible.is_(True)).order_by(Video.id.desc())).all()
        top = newest[0][0]
        before = newest[count][0] if count < len(newest) else 0
        now = utcnow()
        run = ScanRun(started_at=now, finished_at=now, state="finished", counts={"added": count, "seen": 1}, errors="",
                      video_id_before=before, video_id_after=top)
        db.add(run)
        db.flush()
        return run.id, [title for _id, title in newest[:count]]


def test_a_scans_new_videos(library):
    """Manage library links to the videos the last scan added; the Metadata list shows them, newest first."""
    run_id, added = scan_that_added(library, 3)
    page = library.alice.get("/library").data.decode()
    assert f'href="/library/metadata?scan={run_id}">Review the 3 new videos</a>' in page
    body = library.alice.get(f"/library/metadata?scan={run_id}").data.decode()
    assert titles(body) == added
    assert f"From scan #{run_id}" in body and "Order: Newest added" in body
    # It narrows the other filters, and drops out when removed.
    assert listed(library.alice, f"?scan={run_id}&view=movies") == [t for t in added if t in ("Ikiru", "Seven Samurai", "Rashomon")]
    assert len(listed(library.alice, "?scan=999")) > 3
    # A scan that added nothing, or ran before ranges were recorded, links to nothing.
    with library.app_context(), write_transaction() as db:
        db.add(ScanRun(started_at=utcnow(), finished_at=utcnow(), state="finished", counts={"added": 0}, errors="", video_id_before=5, video_id_after=5))
    assert "new video" not in library.alice.get("/library").data.decode()


# Query plans


def plan(db, sql, params):
    return [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql), params)]


def test_metadata_query_plans(library):
    """Every list the filters make is an index range in display order; text search is the approved scan."""
    series = wire(library)
    run_id, _added = scan_that_added(library, 2)
    with library.app_context(), write_transaction() as db:
        for video_id in ids(library).values():
            flag_for_review(db, db.get(Video, video_id), "folder", name="Japan", folder="Japan/")
            flag_for_review(db, db.get(Video, video_id))
        group = str(review.find(db, "folder", name="Japan", folder="Japan/").id)
    combos = [
        {},
        {"view": "movies"},
        {"view": "movies", "f": ["genre:Drama"]},
        {"f": ["genre:Drama", "director:Akira Kurosawa"]},
        {"view": "episodes", "year": "1950-1960"},
        {"noyear": "1"},
        {"noyear": "1", "f": ["genre:Drama"]},
        {"review": group},
        {"review": group, "f": ["genre:Drama"]},
        {"review": group, "year": "1950-1960", "noyear": "1"},
        {"folder": "Kurosawa/"},
        {"folder": "Kurosawa/", "f": ["genre:Drama"], "noyear": "1"},
        {"series": str(series)},
        {"series": str(series), "f": ["genre:Drama"], "review": group},
        {"folder": "Kurosawa/", "review": group},
        {"scan": str(run_id)},
        {"scan": str(run_id), "review": group, "f": ["genre:Drama"]},
        {"scan": str(run_id), "folder": "Kurosawa/"},
        {"scan": str(run_id), "series": str(series)},
    ]
    with library.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        for combo in combos:
            for sort in finder.SORTS:
                filters = finder.parse(db, MultiDict({**combo, "sort": sort}))
                found = finder.compile_filters(db, filters)
                for after in (None, ["x"] * len(found.listing.keys)):
                    steps = plan(db, *page_sql(found.listing, after=after))
                    bad = [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s]
                    assert not bad, (combo, sort, steps)
                listing = found.listing
                counted = plan(db, *finder.count_sql(listing))
                # "SCAN (subquery-1)" reads the walked rows, not a table.
                assert not [s for s in counted if s.startswith("SCAN") and "subquery" not in s], (combo, "count", counted)
                keyed = listing.also(f"{found.id_column} = :_current", _current=1)
                steps = plan(db, f"SELECT {', '.join(keyed.keys)} FROM {keyed.from_} WHERE {' AND '.join(keyed.where)} LIMIT 1", keyed.params)
                assert not [s for s in steps if s.startswith("SCAN")], (combo, "key", steps)
        others = {
            "review total": ("SELECT review_videos FROM library_stats WHERE id = 1", {}),
            # One seek per id. An IN of a few ids scans a tiny analyzed table on some SQLite versions.
            "video's groups": (
                "SELECT group_id FROM review_items WHERE video_id = 1 "
                "UNION ALL SELECT group_id FROM review_items WHERE video_id = 2 "
                "UNION ALL SELECT group_id FROM review_items WHERE video_id = 3",
                {},
            ),
            "value suggestions": (
                "SELECT value, video_count FROM field_values WHERE field_id = 1 AND value >= 'dr' AND value < 'ds' ORDER BY value LIMIT 40",
                {},
            ),
            "series suggestions": (
                "SELECT title, visible_episodes FROM series WHERE title >= 'wi' AND title < 'wj' ORDER BY title LIMIT 40",
                {},
            ),
            "neighbour": page_sql(finder.compile_filters(db, finder.parse(db, MultiDict({"view": "movies"}))).listing, after=["x", 1], limit=1),
        }
        for label, (sql, params) in others.items():
            steps = plan(db, sql, params)
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)


# Reviewing, titles, and edits in the background


def test_review_shows_what_would_change_and_applies_nothing(library):
    v = ids(library)
    films = [v["Ikiru"], v["Seven Samurai"]]
    form = {"video_id": films, "new.genre": "Crime", "remove.genre": ["drama"], "title.mode": "text", "title.find": "Seven", "title.replace": "7", "next": "/library/metadata"}
    page = library.alice.post("/library/metadata/edit", data={**form, "action": "review"})
    assert page.status_code == 200
    body = page.data.decode()
    assert "Review changes" in body and "<b>2 videos</b>" in body
    assert "+ Crime" in body and "added to 2 videos" in body and "removed from 2 videos" in body
    assert "<del>Seven Samurai</del>" in body and "<td>7 Samurai</td>" in body
    assert 'name="new.genre" value="Crime"' in body  # carried to Apply
    with library.app_context():
        assert meta.values_of(get_db(), films)[films[0]]["genre"] == ["Drama"]
    # Back to editing keeps what was entered.
    back = library.alice.post("/library/metadata/edit", data=form).data.decode()
    assert 'name="new.genre" value="Crime"' in back


def test_titles_find_replace_and_strip_numbers_with_opt_out(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        for title, new in (("Ikiru", "11 - Ikiru"), ("Rashomon", "04. Rashomon")):
            meta.apply_changes(db, db.get(Video, v[title]), {"title": new})
    films = [v["Ikiru"], v["Rashomon"], v["Seven Samurai"]]
    review = library.alice.post("/library/metadata/edit", data={"video_id": films, "title.mode": "strip_number", "action": "review"}).data.decode()
    assert "<del>11 - Ikiru</del>" in review and "<del>04. Rashomon</del>" in review and "Seven Samurai</del>" not in review
    library.alice.post(
        "/library/metadata/edit",
        data={"video_id": films, "title.mode": "strip_number", "action": "apply", "title_rows": [str(v["Ikiru"]), str(v["Rashomon"])], "title_ok": [str(v["Ikiru"])]},
    )
    with library.app_context():
        db = get_db()
        assert db.get(Video, v["Ikiru"]).title == "Ikiru"
        assert db.get(Video, v["Rashomon"]).title == "04. Rashomon"  # unticked on the review page
    library.alice.post("/library/metadata/edit", data={"video_id": films, "title.mode": "regex", "title.find": r"^(\d+)\. (.*)$", "title.replace": r"\2 (\1)", "action": "apply"})
    with library.app_context():
        assert get_db().get(Video, v["Rashomon"]).title == "Rashomon (04)"
    bad = library.alice.post("/library/metadata/edit", data={"video_id": films, "title.mode": "regex", "title.find": "(", "action": "apply"})
    assert bad.status_code == 400 and "pattern" in bad.data.decode()


def test_large_edits_run_in_the_background(library, monkeypatch):
    library.config["JOB_RUNNER"] = "inline"
    monkeypatch.setattr(metadata, "QUICK_LIMIT", 1)
    monkeypatch.setattr("sanjuro.library.edits.BATCH", 2)
    editor = library.alice.post("/library/metadata/edit", data={"all": "1", "view": "movies"}).data.decode()
    assert "runs in the background" in editor and 'name="all" value="1"' in editor and 'name="video_id"' not in editor
    started = library.alice.post("/library/metadata/edit", data={"all": "1", "view": "movies", "new.genre": "Crime", "action": "apply", "next": "/library/metadata?view=movies"})
    assert started.status_code == 302 and "/library/metadata/runs/" in started.headers["Location"]
    page = library.alice.get(started.headers["Location"]).data.decode()
    assert "Changes applied" in page and "3 of 3 videos checked" in page and "3 changed" in page and 'href="/library/metadata?view=movies"' in page
    v = ids(library)
    with library.app_context():
        values = meta.values_of(get_db(), [v["Ikiru"], v["Rashomon"], v["Seven Samurai"]])
        assert all("Crime" in found["genre"] for found in values.values())
        run = get_db().scalar(select(EditRun))
        assert run.active is None and run.state == "finished" and run.done == run.total == 3
    with library.app_context(), write_transaction() as db:
        db.add(EditRun(state="running", active=1, summary="", plan={}, total=1, done=0, changed=0, heartbeat_at=utcnow()))
    busy = library.alice.post("/library/metadata/edit", data={"all": "1", "view": "movies", "new.genre": "Western", "action": "apply"})
    assert busy.status_code == 400 and "still running" in busy.data.decode()
    assert library.alice.get("/library/metadata/runs/999").status_code == 404
    assert library.bob.get(started.headers["Location"]).status_code == 403


# A series


def test_series_editor_details_and_shared_values(library):
    show = wire(library)
    page = library.alice.get(f"/series/{show}/edit")
    assert page.status_code == 200
    body = page.data.decode()
    assert "Every episode" in body and "Season 1" in body and "Season 2" in body
    assert library.bob.get(f"/series/{show}/edit").status_code == 403
    saved = library.alice.post(f"/series/{show}/edit", data={"action": "details", "title": "The Wire", "sort_title": "Wire", "description": "Baltimore"})
    assert saved.status_code == 302
    with library.app_context():
        series = get_db().get(Series, show)
        assert (series.title, series.sort_title, series.description) == ("The Wire", "Wire", "Baltimore")
    # A series nothing uses gives its title up; one in use offers to merge in under its name.
    with library.app_context(), write_transaction() as db:
        unused = meta.series_by_title(db, "Other Show").id
    assert library.alice.post(f"/series/{show}/edit", data={"action": "details", "title": "other show"}).status_code == 302
    with library.app_context():
        assert get_db().get(Series, unused) is None and get_db().get(Series, show).title == "other show"
    with library.app_context(), write_transaction() as db:
        extra = add_video(db, "extra.mp4", "Extra", kind="episode", series="Wire Extras", season=9, episode=1)
        extras, extras_pid = extra.series_id, public_ids.encode("series", extra.series_id)
    clash = library.alice.post(f"/series/{show}/edit", data={"action": "details", "title": "wire extras", "sort_title": "Extras", "description": "More"})
    body = clash.data.decode()
    assert clash.status_code == 400 and "already a series called “Wire Extras”, with 1 episode." in body
    assert 'value="merge_rename"' in body and f"/series/{extras_pid}" in body
    merged = library.alice.post(f"/series/{show}/edit", data={"action": "merge_rename", "title": "wire extras", "sort_title": "Extras", "description": "More"})
    assert merged.status_code == 302
    with library.app_context():
        db = get_db()
        series = db.get(Series, show)
        assert db.get(Series, extras) is None
        assert (series.title, series.sort_title, series.description) == ("wire extras", "Extras", "More")
        assert db.scalar(select(Video.series_id).where(Video.title == "Extra")) == show
    library.alice.post(f"/series/{show}/edit", data={"action": "details", "title": "The Wire", "sort_title": "Wire", "description": "Baltimore"})
    every = library.alice.post("/library/metadata/edit", data={"all": "1", "series": str(show), "heading": "Every episode of The Wire"}).data.decode()
    assert "Every episode of The Wire" in every and "4 videos" in every  # three, and the one merged in


def test_series_episodes_edit_in_place_renumber_and_merge(library):
    show = wire(library)
    with library.app_context():
        db = get_db()
        eps = list(db.scalars(select(Video).where(Video.series_id == show).order_by(Video.season_no, Video.episode_no)))
        first, second = (public_ids.encode("video", e.id) for e in eps[:2])
        first_id = eps[0].id
    form = {"action": "episodes", "row": [first, second], f"season.{first}": "1", f"episode.{first}": "2", f"title.{first}": "The Target", f"year.{first}": "2002",
            f"season.{second}": "1", f"episode.{second}": "2", f"title.{second}": eps[1].title, f"year.{second}": ""}
    assert library.alice.post(f"/series/{show}/edit?season=1", data=form).status_code == 302
    page = library.alice.get(f"/series/{show}/edit?season=1").data.decode()
    assert "used more than once" in page
    with library.app_context():
        video = get_db().get(Video, first_id)
        assert (video.title, video.episode_no, video.year) == ("The Target", 2, 2002)
    library.alice.post(f"/series/{show}/edit?season=1", data={"action": "renumber", "season": "1"})
    with library.app_context():
        numbers = [v.episode_no for v in get_db().scalars(select(Video).where(Video.series_id == show, Video.season_no == 1).order_by(Video.episode_no, Video.id))]
        assert numbers == [1, 2]
    assert "used more than once" not in library.alice.get(f"/series/{show}/edit?season=1").data.decode()

    with library.app_context(), write_transaction() as db:
        add_video(db, "dup.mp4", "Stray", kind="episode", series="Wire Extras", season=3, episode=1)
    merged = library.alice.post(f"/series/{show}/edit", data={"action": "merge", "other": "Wire Extras"})
    assert merged.status_code == 302
    with library.app_context():
        stray = get_db().scalar(select(Video).where(Video.title == "Stray"))
        assert stray.series_id == show
    missing = library.alice.post(f"/series/{show}/edit", data={"action": "merge", "other": "Nope"})
    assert missing.status_code == 400 and "no series" in missing.data.decode()
    assert library.alice.post(f"/series/{show}/edit", data={"action": "merge", "other": "Wire"}).status_code == 400


def test_series_filter_by_name_and_season(library):
    show = wire(library)
    found = library.alice.get("/library/metadata?series_title=wire")
    assert found.status_code == 302 and f"series={show}" in found.headers["Location"]
    assert len(listed(library.alice, f"?series={show}&season=1")) == 2
    page = library.alice.get(f"/library/metadata?series={show}&season=2").data.decode()
    assert "Season 2" in page and "Edit this series" in page


def test_series_editor_query_plans(library):
    with library.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        for label, (sql, params) in {
            "seasons": ("SELECT season_no, count(*) FROM videos WHERE series_id = 1 AND visible = 1 GROUP BY season_no ORDER BY season_no", {}),
            "series by title": ("SELECT id FROM series WHERE title = 'Wire' AND id != 2", {}),
            "a series' videos": ("SELECT id FROM videos WHERE series_id = 1", {}),
            "running edit": ("SELECT id FROM edit_runs WHERE active = 1", {}),
            "series in use, by a video": ("SELECT id FROM videos WHERE series_id = 1 LIMIT 1", {}),
        }.items():
            steps = plan(db, sql, params)
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)
