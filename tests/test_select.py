"""Select mode's server side: adding many cards to a collection or My List, and Undo
(docs/plans/2026-12-01-16-00-01-select-cards.md)."""

import json

import pytest
from sqlalchemy import select

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import collection_store
from sanjuro.models import Collection, CollectionItem, EditRun, Video
from sanjuro.web.browse import select as select_routes

from .conftest import grant_to_role, new_client, signup
from .library_helpers import add_video


@pytest.fixture
def site(make_app):
    app = make_app(JOB_RUNNER="inline")
    signup(app.test_client(), "alice")  # admin, a library editor
    signup(app.test_client(), "bob")
    for code in ("video.view", "playlist.edit.own"):
        grant_to_role(app, "user", code)
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    with app.app_context(), write_transaction() as db:
        app.clips = [add_video(db, f"clip{i}.mp4", f"Clip {i}", kind="video").id for i in range(6)]
        app.film = add_video(db, "Ikiru.mp4", "Ikiru", year=1952).id
        app.episode = add_video(db, "Wire/S01E01.mp4", "The Target", kind="episode", series="The Wire", season=1, episode=1)
        app.series_id = app.episode.series_id
    return app


def enc(app, kind, number):
    with app.app_context():
        return public_ids.encode(kind, number)


def items(app, *pairs):
    return [f"{k}:{enc(app, 'video' if k == 'v' else 'series', n)}" for k, n in pairs]


def entries(app, title):
    with app.app_context():
        db = get_db()
        cid = db.scalar(select(Collection.id).where(Collection.title == title))
        return [
            (row.video_id, row.series_id)
            for row in db.scalars(select(CollectionItem).where(CollectionItem.collection_id == cid).order_by(CollectionItem.position))
        ]


def test_ids_go_into_a_new_personal_collection_in_order(site):
    picked = items(site, ("v", site.clips[2]), ("s", site.series_id), ("v", site.clips[0]))
    response = site.bob.post("/collections/add-many", data={"side": "personal", "title": "Mixed", "item": picked})
    body = response.get_json()
    assert response.status_code == 200 and body["message"] == "Added 3 to “Mixed”."
    assert entries(site, "Mixed") == [(site.clips[2], None), (None, site.series_id), (site.clips[0], None)]
    # Again, plus one: the three are skipped.
    again = site.bob.post(
        "/collections/add-many",
        data={"side": "personal", "collection_id": body["collection"]["id"], "item": picked + items(site, ("v", site.clips[4]))},
    ).get_json()
    assert again["message"] == "Added 1 to “Mixed”. 3 were already in it."
    # Undo takes back only that one.
    undone = site.bob.post(again["undo"]["url"], data=again["undo"]["fields"]).get_json()
    assert "Took 1 back" in undone["message"]
    assert len(entries(site, "Mixed")) == 3


def test_sides_are_checked(site):
    picked = items(site, ("v", site.clips[0]))
    assert site.bob.post("/collections/add-many", data={"side": "library", "title": "Nope", "item": picked}).status_code == 403
    assert site.bob.get("/collections/choices?side=library").status_code == 403
    sides = site.bob.get("/collections/choices").get_json()
    assert sides["sides"] == ["personal"] and sides["side"] == "personal"
    with site.app_context(), write_transaction() as db:
        theirs = Collection(id=public_ids.new_id(db, "collection"), title="Alice's", sort_title="Alice's", description="",
                            owner_id=None, visibility="public")  # fmt: skip
        db.add(theirs)
        db.flush()
        theirs_ref = public_ids.encode("collection", theirs.id)
    # A library collection's id on the personal side doesn't fit.
    refused = site.bob.post("/collections/add-many", data={"side": "personal", "collection_id": theirs_ref, "item": picked})
    assert refused.status_code == 400
    assert site.alice.get("/collections/choices?side=library").get_json()["choices"][0]["title"] == "Alice's"


def test_a_new_library_set(site):
    picked = items(site, ("v", site.clips[0]), ("v", site.clips[1]))
    body = site.alice.post("/collections/add-many", data={"side": "library", "title": "Clips", "is_set": "1", "item": picked}).get_json()
    # The videos left Videos for the set: the page reloads to show it (select.js).
    assert body["message"] == "Added 2 to “Clips”." and body["refresh"] is True
    with site.app_context():
        db = get_db()
        made = db.scalar(select(Collection).where(Collection.title == "Clips"))
        assert made.is_set and made.owner_id is None
        assert {v.set_id for v in db.scalars(select(Video).where(Video.id.in_(site.clips[:2])))} == {made.id}
    # Undo takes them out of the set, and so back into Videos.
    undone = site.alice.post(body["undo"]["url"], data=body["undo"]["fields"]).get_json()
    assert undone["refresh"] is True
    with site.app_context():
        assert get_db().get(Video, site.clips[0]).set_id is None


def test_a_whole_list_minus_unticked_ones(site):
    rules = json.dumps({"match": [{"field": "kind", "op": "is", "value": "video"}], "sort": "title"})
    skip = enc(site, "video", site.clips[3])
    body = site.bob.post(
        "/collections/add-many", data={"side": "personal", "title": "All clips", "all": "1", "rules": rules, "except": [skip]}
    ).get_json()
    assert body["message"] == "Added 5 to “All clips”."
    assert [v for v, _ in entries(site, "All clips")] == [c for c in site.clips if c != site.clips[3]]
    bad = site.bob.post("/collections/add-many", data={"side": "personal", "title": "Bad", "all": "1", "rules": "{"})
    assert bad.status_code == 400


def test_a_long_list_runs_in_the_background(site, monkeypatch):
    monkeypatch.setattr(select_routes, "QUICK", 2)
    monkeypatch.setattr(select_routes, "BATCH", 2)
    rules = json.dumps({"match": [{"field": "kind", "op": "is", "value": "video"}], "sort": "title"})
    body = site.alice.post("/collections/add-many", data={"side": "library", "title": "Lots", "all": "1", "rules": rules}).get_json()
    assert "in the background" in body["message"] and body["run"]
    assert [v for v, _ in entries(site, "Lots")] == site.clips
    with site.app_context():
        run = get_db().scalar(select(EditRun).order_by(EditRun.id.desc()).limit(1))
        assert run.state == "finished" and run.changed == 6 and "collection_add" in run.plan
    # It isn't offered as Manage's Undo (it has its own).
    assert "Your last edit" not in site.alice.get("/library/metadata").data.decode()
    site.alice.post(body["undo"]["url"], data=body["undo"]["fields"])
    assert entries(site, "Lots") == []


def test_my_list_puts_them_first(site):
    site.bob.post("/my-list/toggle", data={"video_id": enc(site, "video", site.film)})
    body = site.bob.post("/collections/add-many", data={"my_list": "1", "item": items(site, ("v", site.clips[0]), ("v", site.clips[1]))}).get_json()
    assert body["message"] == "Added 2 to “My List”."
    with site.app_context():
        db = get_db()
        cid = collection_store.watch_later_id(db, db.scalar(select(Collection.owner_id).where(Collection.purpose == "watch_later")))
        order = [r.video_id for r in db.scalars(select(CollectionItem).where(CollectionItem.collection_id == cid).order_by(CollectionItem.position))]
    assert order == [site.clips[0], site.clips[1], site.film]
    site.bob.post(body["undo"]["url"], data=body["undo"]["fields"])
    with site.app_context():
        assert [r.video_id for r in get_db().scalars(select(CollectionItem).where(CollectionItem.collection_id == cid))] == [site.film]


def test_pages_carry_what_select_mode_needs(site):
    page = site.bob.get("/everything?kind=video").data.decode()
    assert "data-select-config" in page and "js/select.js" in page
    assert f'data-select="v:{enc(site, "video", site.clips[0])}"' in page
    assert "data-select-rules=" in page and 'data-select-count="6"' in page
    assert f'data-select="s:{enc(site, "series", site.series_id)}"' in site.bob.get("/series").data.decode()
    assert 'data-library=""' in page and "data-edit-url" not in page  # Bob isn't a library editor
    editor = site.alice.get("/everything").data.decode()
    assert 'data-library="1"' in editor and "data-edit-url" in editor
    # Manage → Metadata no longer adds to collections; select mode does.
    assert 'value="collection_add"' not in site.alice.get("/library/metadata").data.decode()


def test_lists_offer_a_select_button(site, make_app):
    """A Select button on lists starts select mode (select.js shows it); not for people who can't add anywhere."""
    for path in ("/everything?kind=video", "/movies/all", "/series/all"):
        page = site.bob.get(path).data.decode()
        assert '<button type="button" class="select-start" data-select-start hidden>' in page, path
    assert "data-select-start" not in site.bob.get("/my-list").data.decode()  # nothing saved: no cards
    site.bob.post("/my-list/toggle", data={"video_id": enc(site, "video", site.film), "csrf_token": csrf(site.bob)})
    assert "data-select-start" in site.bob.get("/my-list").data.decode()
    viewer = make_app()
    signup(viewer.test_client(), "admin")
    signup(viewer.test_client(), "carol")
    grant_to_role(viewer, "user", "video.view")
    assert "data-select-start" not in new_client(viewer, "carol").get("/movies/all").data.decode()


def csrf(client):
    import re

    return re.search(r'name="csrf_token" value="([^"]+)"', client.get("/account").data.decode()).group(1)
