"""Security fixes from the 2026-12-02 review (docs/plans/2026-12-02-23-40-00-security-fixes.md)."""

from sqlalchemy import select

from sanjuro.db import get_db, write_transaction
from sanjuro.extensions import limiter
from sanjuro.models import Collection, Series, WatchProgress

from .conftest import PASSWORD, grant_to_role, profile_id, revoke_from_role, signup, user
from .test_library_web import ids, library, make_collection, wire  # noqa: F401  (library is a fixture)


def test_a_new_collection_names_whose_it_is(library):  # noqa: F811
    """An owner other than "mine" or "library" used to skip both permission checks and make a personal one."""
    revoke_from_role(library, "user", "playlist.edit.own")
    grant_to_role(library, "user", "library.edit")
    for owner in ("xyz", "", "mine"):
        response = library.bob.post("/collections/new", data={"title": f"Sneaky {owner}", "owner": owner})
        assert response.status_code == 400, owner
    with library.app_context():
        assert get_db().scalar(select(Collection.id).where(Collection.owner_id == profile_id(library, "bob"))) is None
    assert library.bob.post("/collections/new", data={"title": "Lib", "owner": "library"}).status_code == 302


def test_adding_to_a_collection_goes_back_only_to_this_site(library):  # noqa: F811
    v = ids(library)
    cid = make_collection(library.bob, title="Favourites")
    for target, expected in (("https://evil.example/", f"/c/{cid}"), ("//evil.example", f"/c/{cid}"), ("/movies", "/movies")):
        response = library.bob.post(
            "/collections/pick", data={"video": v["Ikiru"], "collection_id": cid, "next": target, "side": "personal"}
        )
        assert response.status_code in (302, 409), response.data
        if response.status_code == 302:
            assert response.headers["Location"] == expected
        library.bob.post(f"/c/{cid}/items", data={"action": "remove", "video_id": v["Ikiru"]})


def test_an_unlisted_series_poster_is_for_editors(library):  # noqa: F811
    series_id = wire(library)
    assert library.bob.get(f"/series/{series_id}/poster").status_code == 200
    with library.app_context(), write_transaction() as db:
        db.get(Series, int(series_id)).listed = False
    assert library.bob.get(f"/series/{series_id}/poster").status_code == 404
    assert library.alice.get(f"/series/{series_id}/poster").status_code == 200


def test_choosing_a_collection_image_hides_unlisted_series(library):  # noqa: F811
    series_id = wire(library)
    cid = make_collection(library.bob, title="Shows")
    with library.app_context(), write_transaction() as db:
        db.get(Series, int(series_id)).listed = False
    response = library.bob.get(f"/c/{cid}/image?series={series_id}")
    assert response.status_code == 404
    assert b"Wire" not in response.data


def test_a_place_in_a_video_is_a_finite_number(library):  # noqa: F811
    video_id = ids(library)["Ikiru"]
    for position in ("nan", "inf", "-inf", "-1", "soon"):
        assert library.bob.post(f"/watch/{video_id}/progress", data={"position": position}).status_code == 400, position
    with library.app_context():
        assert get_db().scalar(select(WatchProgress.video_id).where(WatchProgress.video_id == int(video_id))) is None
    assert library.bob.post(f"/watch/{video_id}/progress", data={"position": "12.5"}).status_code == 204


def test_wrong_current_passwords_are_rate_limited_per_account(make_app):
    app = make_app(RATELIMIT_ENABLED=True)
    limiter.reset()
    from .conftest import new_client

    signup(app.test_client(), "alice")
    alice = new_client(app, "alice")
    wrong = {"action": "password", "current": "not my password", "new": "another long password"}
    statuses = [alice.post("/account", data=wrong).status_code for _ in range(6)]
    assert statuses[:5] == [400] * 5 and statuses[5] == 429
    # Only password changes are held back: the rest of the page still saves.
    assert alice.post("/account", data={"action": "sign_out_others"}).status_code == 302
    # Another account isn't held back by alice's guesses (same address).
    signup(app.test_client(), "bob")
    bob = new_client(app, "bob")
    right = {"action": "password", "current": PASSWORD, "new": "another long password"}
    assert bob.post("/account", data=right).status_code == 302


def test_pages_refuse_frames_and_sniffing(app, client):
    signup(app.test_client(), "alice")
    response = client.get("/login")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Content-Security-Policy"] == "frame-ancestors 'none'"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "same-origin"
    assert client.get("/api/v1/server").headers["X-Frame-Options"] == "DENY"


def _counted(client, url):
    import re

    page = client.get(url).data.decode()
    found = re.search(r'<p class="count">([^<]*)</p>', page)
    return found.group(1) if found else None


def test_search_counts_only_collections_you_can_see(library):  # noqa: F811
    """Search used to count every collection whose name matched, so a count gave away the words in other
    people's private collections and hidden library ones."""
    bobs = make_collection(library.bob, title="Zanzibar secrets")
    assert library.carol.post("/collections/new", data={"title": "Zanzibar lib", "owner": "library"}).status_code == 400
    lib = library.alice.post("/collections/new", data={"title": "Zanzibar shelf", "owner": "library", "visibility": "private"})
    assert lib.status_code == 302
    for url in ("/search?q=zanzibar&kind=collection", "/search?q=zanzibar"):
        assert _counted(library.carol, url) == "Nothing starts with that.", url
        assert _counted(library.bob, url) == "1 playlist or shelf", url
        assert _counted(library.alice, url) == "2 playlists and shelves", url  # admins see every collection
    assert b"Zanzibar" not in library.carol.get("/search/suggest?q=zanzibar").data
    assert f"/c/{bobs}".encode() in library.bob.get("/search/suggest?q=zanzibar").data

    # The index follows a collection as it's shown and hidden.
    library.bob.post(f"/c/{bobs}/save", data={"title": "Zanzibar secrets", "visibility": "public"})
    assert _counted(library.carol, "/search?q=zanzibar&kind=collection") == "1 playlist or shelf"
    library.bob.post(f"/c/{bobs}/save", data={"title": "Zanzibar secrets", "visibility": "private"})
    assert _counted(library.carol, "/search?q=zanzibar&kind=collection") == "Nothing starts with that."
    grant_to_role(library, "user", "playlist.edit.any")
    assert _counted(library.carol, "/search?q=zanzibar&kind=collection") == "1 playlist or shelf"


def test_the_index_matches_its_sources(library):  # noqa: F811
    """`library check` compares the index with SOURCES: collections' kinds must agree with the triggers'."""
    from sanjuro.library import search_index

    make_collection(library.bob, title="Private one")
    library.alice.post("/collections/new", data={"title": "Hidden one", "owner": "library", "visibility": "private"})
    library.alice.post("/collections/new", data={"title": "Shown one", "owner": "library"})
    with library.app_context():
        db = get_db()
        assert search_index.stored_rows(db) == search_index.expected_rows(db)
        kinds = {kind for _name, kind, _ref in search_index.stored_rows(db).values() if kind.startswith("collection")}
        bob = user(library, "bob").id
        assert kinds == {"collection", "collection:hidden", f"collection:p{bob}"}


def test_search_with_collection_access_query_plans(library):  # noqa: F811
    """Approved (2026-11-26): FTS5 lookups show as SCAN … VIRTUAL TABLE INDEX. Filtering on who may see a collection
    adds nothing else: no other table, no other scan."""
    from sqlalchemy import text

    from sanjuro.library import search_index

    params = {"match": '"zan"*', "first": "zan%", "kind": "collection", "limit": 49,
              **search_index._seen_params(search_index.Seen(profile_id=1))}  # fmt: skip
    statements = (
        f"SELECT ref FROM ({search_index._RANKED}) WHERE kind = :kind LIMIT :limit",
        f"SELECT {search_index._KIND} AS k, count(*) FROM search_index WHERE search_index MATCH :match "
        f"AND {search_index._SEEN} GROUP BY k",
    )
    with library.app_context():
        db = get_db()
        for sql in statements:
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql), params)]
            scans = [s for s in steps if s.startswith("SCAN") and "VIRTUAL TABLE INDEX" not in s]
            assert steps and not scans, steps
