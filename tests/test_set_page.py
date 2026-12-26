"""A set's page shaped like a series', a set's running time and sets in My List
(docs/plans/2026-12-07-10-00-00-set-page.md)."""

import re

import pytest

from sqlalchemy import select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.library import collection_store, contexts, meta
from sanjuro.models import Collection, Profile, User, Video

from .conftest import grant_to_role, new_client, signup
from .library_helpers import add_video, assert_counters_match_recount
from .test_api import _bearer, _token
from .test_backup import make_backup, restore
from .test_sets import make_set, ref
from .test_sets import site as sets_site  # noqa: F401  (the fixture)

SEGMENTS = ("BB Segment 1", "BB Segment 2", "BB Segment 3")


@pytest.fixture
def site(sets_site):  # noqa: F811
    """The sets' fixture, with playlists, so bob has a My List."""
    grant_to_role(sets_site, "user", "playlist.edit.own")
    return sets_site


def _set(site, *titles, **kwargs):
    with site.app_context(), write_transaction() as db:
        return make_set(db, "Beavis", *(site.clips[t] for t in titles or SEGMENTS), **kwargs).id


def _page(site, set_id, client=None):
    return (client or site.bob).get(f"/c/{ref(site, 'collection', set_id)}").data.decode()


def _seconds(site, set_id):
    with site.app_context():
        return get_db().get(Collection, set_id).set_seconds


# The page


def test_a_set_opens_on_its_own_page(site):
    set_id = _set(site)
    cid = ref(site, "collection", set_id)
    page = _page(site, set_id)
    assert 'class="watch series-page set-page"' in page
    hero = page[page.index('class="series-hero"'):]
    first = ref(site, "video", site.clips["BB Segment 1"])
    assert "Start watching" in hero[:600] and f'href="/watch/{first}?in=collection:{cid}"' in hero[:200]
    assert 'class="wb-play"' not in page  # the picture is Play
    assert '<p class="meta"><span>3 videos</span><span>30 m</span></p>' in page
    assert "/shuffle" not in page and f'data-collection="{cid}"' in page
    # The list on the right: each segment, numbered, the one Play opens marked.
    listed = page[page.index("data-episodes"):page.index("</ol>")]
    assert [m for m in re.findall(r'class="pos">(\d+)<', listed)] == ["1", "2", "3"]
    assert f'href="/watch/{first}?in=collection:{cid}" aria-current="true"' in listed
    # Viewers have no Library tools; editors find them in ⋯, and the status line.
    assert "Edit set" not in page
    editor = _page(site, set_id, site.alice)
    assert "Edit set" in editor and "Change image…" in editor and "Visible" in editor
    # Editing is the shelf editor, as before; a shelf that isn't a set keeps its page.
    assert "data-collection-edit" in site.alice.get(f"/c/{cid}?edit=1").data.decode()
    with site.app_context(), write_transaction() as db:
        shelf = make_set(db, "Not a set", site.clips["MST Short"], is_set=False).id
    assert "set-page" not in _page(site, shelf)


def test_a_sets_list_continues_25_at_a_time(site):
    with site.app_context(), write_transaction() as db:
        ids = [add_video(db, f"many{n}.mp4", f"Many {n}", kind="video").id for n in range(28)]
        set_id = make_set(db, "Many", *ids).id
    page = _page(site, set_id)
    listed = page[page.index("data-episodes"):page.index("</ol>")]
    assert "Many 24<" in listed and "Many 25<" not in listed
    more = re.search(r'data-more="([^"]+)" data-cursor="([^"]+)"', page)
    rest = site.bob.get(more.group(1), query_string={"after": more.group(2), "start": 25})
    body = rest.data.decode()
    assert rest.status_code == 200 and "Many 25<" in body and "Many 27<" in body and "Many 0<" not in body
    assert re.findall(r'class="pos">(\d+)<', body) == ["26", "27", "28"] and "X-Next-Cursor" not in rest.headers
    assert site.bob.get(more.group(1)).status_code == 404
    assert site.bob.get(more.group(1), query_string={"after": "nope"}).status_code == 404


def test_the_set_page_plays_from_where_they_are(site):
    set_id = _set(site)
    second = ref(site, "video", site.clips["BB Segment 2"])
    site.bob.post(f"/watch/{second}/progress", data={"position": "120"})
    page = _page(site, set_id)
    hero = page[page.index('class="series-hero"'):page.index("</a>", page.index('class="series-hero"'))]
    assert "Resume" in hero and "BB Segment 2" in hero and "2:00 of 10:00" in hero
    assert "Play from the start" in page
    for title in SEGMENTS:
        site.bob.post(f"/watch/{ref(site, 'video', site.clips[title])}/progress", data={"position": "590"})
    assert "Watch again" in _page(site, set_id)


def test_a_set_in_my_list_is_a_seek(site):
    set_id = _set(site)
    with site.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        steps = [
            row[3]
            for row in db.execute(
                text("EXPLAIN QUERY PLAN SELECT id FROM collection_items WHERE collection_id = :c AND entry_set_id = 1"),
                {"c": set_id},
            )
        ]
        assert steps and all(s.startswith("SEARCH") for s in steps), steps


# Running time


def test_a_sets_running_time_follows_its_videos(site):
    set_id = _set(site, "BB Segment 1", "BB Segment 2")
    assert _seconds(site, set_id) == 1200
    with site.app_context(), write_transaction() as db:
        meta.set_visible(db, db.get(Video, site.clips["BB Segment 1"]), False)
    assert _seconds(site, set_id) == 600
    with site.app_context(), write_transaction() as db:
        other = make_set(db, "Other", site.clips["BB Segment 2"]).id  # a video is in one set at a time
    assert (_seconds(site, set_id), _seconds(site, other)) == (0, 600)
    with site.app_context(), write_transaction() as db:
        meta.set_visible(db, db.get(Video, site.clips["BB Segment 1"]), True)
        db.get(Collection, other).visibility = "private"
        from sanjuro.library import sets

        sets.settle(db, db.get(Collection, other))  # a hidden set's videos are back in Videos
        meta.delete_video(db, db.get(Video, site.clips["BB Segment 1"]))
        assert_counters_match_recount(db)
    assert (_seconds(site, set_id), _seconds(site, other)) == (0, 0)


# My List


def test_a_set_goes_in_my_list(site):
    set_id = _set(site)
    cid = ref(site, "collection", set_id)
    added = site.bob.post("/my-list/toggle", data={"collection_id": cid}, headers={"X-Fragment": "1"})
    assert added.json["saved"] and added.json["collection_id"] == cid and added.json["kind"] == "set"
    assert f'data-entry="collection:{cid}"' in added.json["card"]
    page = _page(site, set_id)
    assert 'class="my-list-wide" aria-pressed="true"' in page
    my_list = site.bob.get("/my-list").data.decode()
    assert "Beavis" in my_list and f'data-entry="collection:{cid}"' in my_list
    assert "Beavis" not in site.bob.get("/my-list?show=movies").data.decode()
    assert f"/c/{cid}" in site.bob.get("/").data.decode()
    # Playing My List skips the set: it's a card, not a video.
    site.bob.post("/my-list/toggle", data={"video_id": ref(site, "video", site.film)})
    with site.app_context():
        db = get_db()
        later = collection_store.watch_later_id(db, db.scalar(select(Profile.id).where(Profile.name == "bob")))
        assert contexts.collection_follow(db, later, site.film, 5) == []
    # Hidden, it leaves My List's pages; only a visible set can be saved.
    with site.app_context(), write_transaction() as db:
        hidden = make_set(db, "Hidden", site.clips["MST Short"], visibility="private").id
        shelf = make_set(db, "Shelf", site.clips["Home Movie"], is_set=False).id
    assert site.alice.post("/my-list/toggle", data={"collection_id": ref(site, "collection", hidden)}).status_code == 404
    assert site.bob.post("/my-list/toggle", data={"collection_id": ref(site, "collection", shelf)}).status_code == 404
    with site.app_context(), write_transaction() as db:
        db.get(Collection, set_id).visibility = "private"
    assert f'data-entry="collection:{cid}"' not in site.bob.get("/my-list").data.decode()
    with site.app_context(), write_transaction() as db:
        db.get(Collection, set_id).visibility = "public"
    removed = site.bob.post("/my-list/toggle", data={"collection_id": cid}, headers={"X-Fragment": "1"})
    assert removed.json["saved"] is False


def test_the_api_saves_a_set(site):
    set_id = _set(site)
    headers = _bearer(_token(site, "bob"))
    cid = ref(site, "collection", set_id)
    saved = site.test_client().post("/api/v1/my-list", json={"collection": cid}, headers=headers)
    assert saved.status_code == 200 and saved.json["saved"] is True
    home = site.test_client().get("/api/v1/home", headers=headers).json
    entries = [e for s in home["sections"] if s["kind"] == "watch_later" for e in s["entries"]]
    assert [(e["kind"], e["card"]["id"]) for e in entries] == [("collection", cid)]
    both = site.test_client().post("/api/v1/my-list", json={"collection": cid, "video": "x"}, headers=headers)
    assert both.status_code == 400


def test_backup_carries_a_set_in_my_list(site, make_app, tmp_path):
    set_id = _set(site)
    site.bob.post("/my-list/toggle", data={"collection_id": ref(site, "collection", set_id)})
    with site.app_context():
        path = make_backup(site, tmp_path)
    other = make_app()
    signup(other.test_client(), "alice")
    with other.app_context(), write_transaction() as db:
        for title in SEGMENTS:
            add_video(db, f"{title}.mp4", title, kind="video")
    restore(other, path)
    with other.app_context():
        db = get_db()
        bob = db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com"))
        later = collection_store.watch_later_id(db, bob)
        restored = db.scalar(select(Collection.id).where(Collection.title == "Beavis"))
        assert collection_store.item_id_for(db, later, set_id=restored) is not None
        assert db.get(Collection, restored).set_seconds == 1800
    assert new_client(other, "bob")
