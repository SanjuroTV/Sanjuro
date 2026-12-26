"""Sets: library collections whose videos leave Browse → Videos (docs/plans/2026-12-01-16-00-00-sets.md)."""

import pytest
from sqlalchemy import select, text

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import collection_store, lists, meta, sets
from sanjuro.models import Collection, CollectionItem, Video, utcnow

from .conftest import PASSWORD, grant_to_role, new_client, signup
from .library_helpers import add_video, assert_counters_match_recount
from .test_backup import make_backup, restore
from .test_library_data import plan


@pytest.fixture
def site(make_app):
    app = make_app()
    signup(app.test_client(), "alice")  # first account: admin, a library editor
    signup(app.test_client(), "bob")
    grant_to_role(app, "user", "video.view")
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    with app.app_context(), write_transaction() as db:
        app.clips = {}
        for title in ("BB Segment 1", "BB Segment 2", "BB Segment 3", "MST Short", "Home Movie"):
            app.clips[title] = add_video(db, f"{title}.mp4", title, kind="video").id
        app.film = add_video(db, "Ikiru.mp4", "Ikiru", year=1952).id
    return app


def ref(app, kind, number):
    with app.app_context():
        return public_ids.encode(kind, number)


def make_set(db, title, *video_ids, is_set=True, visibility="public"):
    now = utcnow()
    found = Collection(
        id=public_ids.new_id(db, "collection"), title=title, sort_title=title, description="", owner_id=None,
        visibility=visibility, is_set=is_set, created_at=now, updated_at=now,
    )  # fmt: skip
    db.add(found)
    db.flush()
    collection_store.append_items(db, found.id, list(video_ids), None)
    return found


def videos_list(app, client=None):
    """Titles on Browse → Videos."""
    body = (client or app.bob).get("/everything?kind=video").data.decode()
    with app.app_context():
        titles = [t for t in (get_db().get(Video, i).title for i in app.clips.values()) if f">{t}<" in body]
    return titles, body


def check(app):
    with app.app_context(), write_transaction() as db:
        assert_counters_match_recount(db)


def test_a_sets_videos_leave_videos_and_the_strip_leads_to_them(site):
    with site.app_context(), write_transaction() as db:
        bb = make_set(db, "Beavis Music Videos", *(site.clips[f"BB Segment {n}"] for n in (1, 2, 3)))
        bb_ref = public_ids.encode("collection", bb.id)
    titles, body = videos_list(site)
    assert titles == ["MST Short", "Home Movie"] or sorted(titles) == ["Home Movie", "MST Short"]
    assert 'id="sets-title">Sets<' in body and "Beavis Music Videos" in body and f"/c/{bb_ref}" in body
    assert "Video set · 3 items" in body
    # The count says all five, three of them in sets; Select all matching is the two the list shows.
    assert "5 videos" in body and 'data-select-count="2"' in body
    with site.app_context():
        assert lists.kind_counts(get_db())["video"] == 5
        assert lists.videos_in_sets(get_db()) == 3
    assert "5 videos" in site.bob.get("/search/browse").data.decode()
    # Everything and search keep them, saying where they are.
    everything = site.bob.get("/everything").data.decode()
    assert "BB Segment 1" in everything and "In Beavis Music Videos" in everything
    assert "In Beavis Music Videos" in site.bob.get("/search?q=segment").data.decode()
    check(site)


def test_hiding_unticking_removing_and_deleting_put_videos_back(site):
    with site.app_context(), write_transaction() as db:
        bb = make_set(db, "Beavis", site.clips["BB Segment 1"], site.clips["BB Segment 2"])
        cid = public_ids.encode("collection", bb.id)
    assert "BB Segment 1" not in videos_list(site)[0]
    site.alice.post(f"/library/collections/{cid}/visibility", data={"visible": "0"})
    assert {"BB Segment 1", "BB Segment 2"} <= set(videos_list(site)[0])
    assert "Sets" not in videos_list(site)[1].split("<main", 1)[1].split("browse-kinds")[1][:400]
    check(site)
    site.alice.post(f"/library/collections/{cid}/visibility", data={"visible": "1"})
    assert "BB Segment 1" not in videos_list(site)[0]
    # The editor: Kind back to Collection.
    site.alice.post(f"/c/{cid}/save", data={"title": "Beavis", "visibility": "public", "set_sent": "1", "is_set": "0"})
    assert {"BB Segment 1", "BB Segment 2"} <= set(videos_list(site)[0])
    site.alice.post(f"/c/{cid}/save", data={"title": "Beavis", "visibility": "public", "set_sent": "1", "is_set": "1"})
    assert "BB Segment 2" not in videos_list(site)[0]
    check(site)
    # One entry out.
    clip = ref(site, "video", site.clips["BB Segment 2"])
    site.alice.post(f"/c/{cid}/items", data={"action": "remove", "video_id": clip})
    titles = videos_list(site)[0]
    assert "BB Segment 2" in titles and "BB Segment 1" not in titles
    # Deleted.
    site.alice.post(f"/c/{cid}/delete")
    assert "BB Segment 1" in videos_list(site)[0]
    with site.app_context():
        assert get_db().scalar(select(Video.id).where(Video.set_id.is_not(None))) is None
    check(site)


def test_a_video_is_in_one_set_at_a_time(site):
    one, two = site.clips["BB Segment 1"], site.clips["BB Segment 2"]
    with site.app_context(), write_transaction() as db:
        first = make_set(db, "First", one, two)
        second = make_set(db, "Second")
        first_id, second_id = first.id, second.id
    with site.app_context(), write_transaction() as db:
        collection_store.append_items(db, second_id, [one], None)
    with site.app_context():
        db = get_db()
        assert collection_store.video_ids_in(db, first_id, [one, two]) == {two}
        assert db.get(Video, one).set_id == second_id and db.get(Video, two).set_id == first_id
    # Making a collection a set takes its videos out of other sets, and says so.
    with site.app_context(), write_transaction() as db:
        plain = make_set(db, "Plain", two, is_set=False)
        plain_ref = public_ids.encode("collection", plain.id)
    response = site.alice.post(
        f"/c/{plain_ref}/save", data={"title": "Plain", "visibility": "public", "set_sent": "1", "is_set": "1"},
        follow_redirects=True,
    )  # fmt: skip
    assert "Moved 1 from “First”" in response.data.decode()
    with site.app_context():
        assert get_db().get(Video, two).set_id == plain.id
    # A movie in a set keeps its place in Movies, and doesn't move other sets' entries away by being a movie.
    check(site)


def test_hidden_sets_still_claim_their_videos(site):
    one = site.clips["BB Segment 1"]
    with site.app_context(), write_transaction() as db:
        shown = make_set(db, "Shown", one)
        hidden = make_set(db, "Hidden", visibility="private")
        collection_store.append_items(db, hidden.id, [one], None)
        shown_id = shown.id
    with site.app_context():
        db = get_db()
        assert collection_store.video_ids_in(db, shown_id, [one]) == set()
        assert db.get(Video, one).set_id is None  # its set is hidden: back in Videos
    assert "BB Segment 1" in videos_list(site)[0]
    check(site)


def test_kind_changes_keep_the_link_in_step(site):
    one = site.clips["BB Segment 1"]
    with site.app_context(), write_transaction() as db:
        make_set(db, "Beavis", one)
    with site.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, one), {"kind": "movie"})
        assert_counters_match_recount(db)
    assert "BB Segment 1" in site.bob.get("/movies/all").data.decode()
    with site.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, one), {"kind": "video"})
        assert_counters_match_recount(db)
    assert "BB Segment 1" not in videos_list(site)[0]
    with site.app_context():
        assert lists.kind_counts(get_db())["video"] == 5  # all five videos, the one in Beavis too
        assert lists.videos_in_sets(get_db()) == 1  # back on `in_set`


def test_a_set_video_from_search_plays_in_the_set(site):
    ids = [site.clips[f"BB Segment {n}"] for n in (1, 2, 3)]
    with site.app_context(), write_transaction() as db:
        bb = make_set(db, "Beavis", *ids)
        cid = public_ids.encode("collection", bb.id)
    page = site.bob.get(f"/watch/{ref(site, 'video', ids[0])}").data.decode()
    assert f"collection:{cid}" in page and "BB Segment 2" in page
    # A loose video has no context.
    loose = site.bob.get(f"/watch/{ref(site, 'video', site.clips['Home Movie'])}").data.decode()
    assert f"collection:{cid}" not in loose


def test_the_watch_page_names_a_videos_set_under_its_title(site):
    ids = [site.clips[f"BB Segment {n}"] for n in (1, 2)]
    with site.app_context(), write_transaction() as db:
        bb = make_set(db, "Beavis", *ids)
        shelf = make_set(db, "Shelf", ids[0], is_set=False)
        cid, sid = public_ids.encode("collection", bb.id), public_ids.encode("collection", shelf.id)
    vid = ref(site, "video", ids[0])

    def meta(page):
        return page.split('<p class="meta">', 1)[1].split("</p>", 1)[0]

    # In its set, and opened from somewhere else (a shelf): the set is named either way, linked back to here.
    for args in ("", f"?in=collection:{sid}"):
        page = site.bob.get(f"/watch/{vid}{args}").data.decode()
        line = meta(page)
        assert f'href="/c/{cid}?from=w{vid}' in line and ">Beavis</a>" in line
        assert 'data-series="Beavis"' in page
        assert 'aria-current' not in page.split('data-label="Movies"', 1)[1].split(">", 1)[0]
    shelf_line = meta(site.bob.get(f"/watch/{vid}?in=collection:{sid}").data.decode())
    assert f"in=collection:{sid}" in shelf_line.replace("%3A", ":")
    # A loose video names no set.
    loose = site.bob.get(f"/watch/{ref(site, 'video', site.clips['Home Movie'])}").data.decode()
    assert "/c/" not in meta(loose) and "data-series" not in loose


def test_a_set_videos_my_list_offers_the_set_or_the_video(site):
    grant_to_role(site, "user", "playlist.edit.own")
    ids = [site.clips[f"BB Segment {n}"] for n in (1, 2)]
    with site.app_context(), write_transaction() as db:
        bb = make_set(db, "Beavis", *ids)
        shelf = make_set(db, "Shelf", *ids, is_set=False)
        cid, sid = public_ids.encode("collection", bb.id), public_ids.encode("collection", shelf.id)
    vid = ref(site, "video", ids[0])

    def watch_menu():
        page = site.bob.get(f"/watch/{vid}").data.decode()
        return page.split("data-my-list-menu", 1)[1].split("</details>", 1)[0]

    menu = watch_menu()
    assert "<summary>" in menu and menu.index("<span>Beavis</span>") < menu.index("<span>This video</span>")
    assert f'data-collection="{cid}"' in menu and f'data-video="{vid}"' in menu
    site.bob.post("/my-list/toggle", data={"collection_id": cid})
    menu = watch_menu()
    assert "<summary data-on>" in menu
    assert menu.split(f'data-collection="{cid}"', 1)[1].split("</button>", 1)[0].count('aria-pressed="true"') == 1
    assert menu.split(f'data-video="{vid}"', 1)[1].split("</button>", 1)[0].count('aria-pressed="false"') == 1
    # A card's + in a shelf asks the same, ✓ while the set is saved.
    page = site.bob.get(f"/c/{sid}").data.decode()
    card = page.split(f'data-video="{vid}"', 1)[0].rsplit("data-my-list-menu", 1)[1]
    assert "data-on" in card and f'data-collection="{cid}"' in card and "<span>This video</span>" in page
    # A loose video keeps the one button.
    loose = site.bob.get(f"/watch/{ref(site, 'video', site.clips['Home Movie'])}").data.decode()
    assert "data-my-list-menu" not in loose and "my-list-wide" in loose


def test_the_editor_and_form_offer_kind_for_library_collections(site):
    with site.app_context(), write_transaction() as db:
        bb = make_set(db, "Beavis", site.clips["BB Segment 1"], is_set=False)
        cid = public_ids.encode("collection", bb.id)
    editor = site.alice.get(f"/c/{cid}?edit=1").data.decode()
    assert 'name="is_set" value="1"' in editor and "Video set" in editor
    form = site.alice.get("/collections/new?owner=library").data.decode()
    assert 'name="is_set"' in form and "New shelf" in form
    assert 'name="is_set"' not in site.alice.get("/collections/new").data.decode()  # New playlist
    response = site.alice.post(
        "/collections/new", data={"title": "Shorts", "owner": "library", "visibility": "public", "set_sent": "1", "is_set": "1"}
    )
    assert response.status_code == 302
    with site.app_context():
        made = get_db().scalar(select(Collection).where(Collection.title == "Shorts"))
        assert made.is_set
    # Personal collections can't be sets.
    grant_to_role(site, "user", "playlist.edit.own")
    site.bob.post("/collections/new", data={"title": "Mine", "owner": "mine", "set_sent": "1", "is_set": "1"})
    with site.app_context():
        assert not get_db().scalar(select(Collection).where(Collection.title == "Mine")).is_set


def test_manage_lists_videos_in_sets(site):
    with site.app_context(), write_transaction() as db:
        make_set(db, "Beavis", site.clips["BB Segment 1"])
    page = site.alice.get("/library/metadata?view=sets").data.decode()
    assert "In sets" in page and "BB Segment 1" in page and "Home Movie" not in page
    other = site.alice.get("/library/metadata?view=other").data.decode()
    assert "Home Movie" in other and "BB Segment 1" not in other


def test_backup_carries_sets(site, make_app, tmp_path):
    with site.app_context():
        with write_transaction() as db:
            make_set(db, "Beavis", site.clips["BB Segment 1"], site.clips["BB Segment 2"])
        path = make_backup(site, tmp_path)
    other = make_app()
    signup(other.test_client(), "alice")
    with other.app_context(), write_transaction() as db:
        for title in ("BB Segment 1", "BB Segment 2", "Home Movie"):
            add_video(db, f"{title}.mp4", title, kind="video")
    restore(other, path)
    with other.app_context():
        db = get_db()
        found = db.scalar(select(Collection).where(Collection.title == "Beavis"))
        assert found.is_set
        assert {v.title for v in db.scalars(select(Video).where(Video.set_id == found.id))} == {"BB Segment 1", "BB Segment 2"}
    again = restore(other, path)  # restoring twice gives the same
    assert again["library_collections"]["chips"] == restore(other, path)["library_collections"]["chips"]
    with other.app_context():
        assert get_db().scalar(select(Collection.is_set).where(Collection.title == "Beavis"))
    with other.app_context(), write_transaction() as db:
        assert_counters_match_recount(db)


def test_set_queries_use_their_indexes(site):
    with site.app_context(), write_transaction() as db:
        bb = make_set(db, "Beavis", site.clips["BB Segment 1"])
        cid = bb.id
    with site.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        cases = {
            "visible sets": (
                "SELECT id FROM collections WHERE is_set = 1 AND owner_id IS NULL AND visibility = 'public'"
                " ORDER BY sort_title, id LIMIT 48",
                {},
            ),
            "a set's videos": ("SELECT id FROM videos WHERE set_id = :c", {"c": cid}),
            "a set's entries": (
                "SELECT video_id FROM collection_items WHERE collection_id = :c AND video_id IS NOT NULL",
                {"c": cid},
            ),
            "saved sets": (
                "SELECT 2, entry_set_id FROM collection_items WHERE collection_id = :c AND entry_set_id IN (:c, :d)",
                {"c": cid, "d": cid + 1},
            ),
            "claim": (
                "SELECT o.id, o.collection_id FROM collection_items o INDEXED BY ix_collection_items_by_video"
            " WHERE o.video_id IN (SELECT video_id FROM collection_items WHERE collection_id = :c AND video_id IS NOT NULL)"
            " AND o.collection_id != :c"
            " AND (SELECT c.is_set FROM collections c WHERE c.id = o.collection_id) = 1",
                {"c": cid},
            ),
        }
        for label, (sql, params) in cases.items():
            steps = plan(db, sql, params)
            bad = [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s]
            assert not bad, f"{label}: {steps}"
        assert sets.visible_sets(db) == [cid]
        assert CollectionItem is not None


def test_home_videos_row_leads_with_its_sets(site):
    with site.app_context(), write_transaction() as db:
        beavis = make_set(db, "Beavis", site.clips["BB Segment 1"], site.clips["BB Segment 2"])
        beavis_ref = public_ids.encode("collection", beavis.id)
    page = site.bob.get("/").data.decode()
    row = page[page.index('id="videos-title"') :]
    assert row.index(f"/c/{beavis_ref}") < row.index(">MST Short<")  # the set's line first, then the videos
    assert ">BB Segment 1<" not in row
    token = site.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]

    def api_videos():
        home = site.test_client().get("/api/v1/home", headers={"Authorization": f"Bearer {token}"}).get_json()
        return next(s for s in home["sections"] if s["kind"] == "videos")

    assert [s["title"] for s in api_videos()["sets"]] == ["Beavis"]

    # Every video in a set: the row is still there, with only its sets.
    with site.app_context(), write_transaction() as db:
        make_set(db, "The rest", site.clips["BB Segment 3"], site.clips["MST Short"], site.clips["Home Movie"])
    videos = api_videos()
    assert videos["cards"] == [] and [s["title"] for s in videos["sets"]] == ["Beavis", "The rest"]
