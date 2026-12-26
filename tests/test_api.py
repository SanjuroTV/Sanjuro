"""The JSON API (`/api/v1/`), for clients other than the web: signing in with a token, and what it returns."""

from datetime import timedelta

from sqlalchemy import event, select, update

from sanjuro.db import engine, get_db, write_transaction
from sanjuro.extensions import limiter
from sanjuro.library import collection_store
from sanjuro.models import AuthSession, Video, WatchProgress, utcnow

from .conftest import PASSWORD, email_of, grant_to_role, new_client, pref, profile_id, revoke_from_role, signup, user
from .library_helpers import add_video
from .test_library_web import ids, library, wire  # noqa: F401  (library is a fixture)
from .stocked_library import stocked  # noqa: F401  (a fixture)


def _token(app, username, password=PASSWORD):
    response = app.test_client().post("/api/v1/session", json={"identifier": email_of(username), "password": password})
    assert response.status_code == 200, response.json
    return response.json["token"]


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _viewer(app, name="bob"):
    signup(app.test_client(), "alice")  # first account: admin
    signup(app.test_client(), name)
    grant_to_role(app, "user", "video.view")
    return _token(app, name)


def test_chapters_are_on_the_watch_payload_when_there_are_two(library):
    v = ids(library)
    token = _token(library, "bob")
    with library.app_context(), write_transaction() as db:
        video = db.scalar(select(Video).where(Video.title == "Ikiru"))
        video.file.probe = {
            **(video.file.probe or {}),
            "chapters": [{"start": 0, "title": "Opening"}, {"start": 1350, "title": "The office"}],
        }
    watch = _get(library, token, f"/api/v1/videos/{v['Ikiru']}")
    assert watch["chapters"] == [{"start": 0.0, "title": "Opening"}, {"start": 1350.0, "title": "The office"}]
    with library.app_context(), write_transaction() as db:
        video = db.scalar(select(Video).where(Video.title == "Ikiru"))
        video.file.probe = {**(video.file.probe or {}), "chapters": [{"start": 0, "title": "Only"}]}
    assert _get(library, token, f"/api/v1/videos/{v['Ikiru']}")["chapters"] == []


def test_the_server_says_it_is_sanjuro_without_sign_in(client):
    response = client.get("/api/v1/server")
    assert response.status_code == 200 and response.json == {"app": "sanjuro", "api": 1, "outage": None, "setup": True}
    signup(client, "alice")
    assert client.get("/api/v1/server").json["setup"] is False


def test_signing_in_returns_a_token_that_is_a_session(app, client):
    signup(app.test_client(), "alice")
    response = client.post("/api/v1/session", json={"identifier": "alice@example.com", "password": PASSWORD})
    assert response.status_code == 200 and response.json["user"] == {"name": "alice", "email": "alice@example.com", "username": "alice"}
    assert "Set-Cookie" not in response.headers
    with app.app_context():
        sessions = get_db().scalars(select(AuthSession).where(AuthSession.user_id == user(app, "alice").id)).all()
    assert len(sessions) == 2  # the sign-up's, and this one


def test_signing_in_takes_a_form_too_and_refuses_bad_credentials(app, client):
    signup(app.test_client(), "alice")
    assert client.post("/api/v1/session", data={"identifier": "alice@example.com", "password": PASSWORD}).status_code == 200
    wrong = client.post("/api/v1/session", json={"identifier": "alice@example.com", "password": "not the password"})
    assert wrong.status_code == 401 and wrong.json["error"] == "invalid"
    missing = client.post("/api/v1/session", json={"identifier": "alice@example.com"})
    assert missing.status_code == 400 and missing.json["error"] == "missing"
    assert client.post("/api/v1/session", data="not json", content_type="application/json").status_code == 400


def test_a_token_signs_in_api_and_media_requests_but_a_cookie_does_not_sign_in_the_api(app):
    token = _viewer(app)
    bare = app.test_client()
    assert bare.get("/api/v1/nothing-here").status_code == 404
    assert bare.get("/api/v1/nothing-here").json["error"] == "404"  # the API answers in JSON, even with no view
    browser = new_client(app, "bob")
    # The cookie works for pages but not for the API: this sign-out has a cookie and no bearer token.
    assert browser.get("/").status_code == 200
    assert browser.delete("/api/v1/session").status_code == 204
    assert browser.get("/").status_code == 200  # the cookie's session wasn't touched
    # A bearer token works on pages' media and image routes (the app's player and pictures).
    assert bare.get("/thumb/AAAA", headers=_bearer(token)).status_code in (200, 404)
    assert bare.get("/", headers=_bearer(token)).status_code == 200
    assert "Set-Cookie" not in bare.get("/", headers=_bearer(token)).headers


def test_signing_out_ends_the_token(app):
    token = _viewer(app)
    client = app.test_client()
    assert client.get("/", headers=_bearer(token)).status_code == 200
    assert client.delete("/api/v1/session", headers=_bearer(token)).status_code == 204
    assert client.get("/", headers=_bearer(token)).status_code == 302
    assert client.delete("/api/v1/session", headers=_bearer(token)).status_code == 204


def test_a_token_ends_with_a_password_reset_and_when_it_expires(app, cli):
    token = _viewer(app)
    client = app.test_client()
    result = cli.invoke(args=["users", "reset-password", "bob"], input="a brand new password\n" * 2)
    assert result.exit_code == 0, result.output
    assert client.get("/", headers=_bearer(token)).status_code == 302
    token = _token(app, "bob", "a brand new password")
    with app.app_context(), write_transaction() as db:
        db.execute(update(AuthSession).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert client.get("/", headers=_bearer(token)).status_code == 302


def test_the_api_needs_no_csrf_token(app):
    signup(app.test_client(), "alice")
    app.config["WTF_CSRF_ENABLED"] = True
    response = app.test_client().post("/api/v1/session", json={"identifier": "alice@example.com", "password": PASSWORD})
    assert response.status_code == 200


def test_signing_in_is_rate_limited(make_app):
    app = make_app(RATELIMIT_ENABLED=True)
    limiter.reset()
    signup(app.test_client(), "alice")
    client = app.test_client()
    statuses = [client.post("/api/v1/session", json={"identifier": "nobody@example.com", "password": "wrong"}).status_code for _ in range(11)]
    assert statuses[:10] == [401] * 10
    last = client.post("/api/v1/session", json={"identifier": "nobody@example.com", "password": "wrong"})
    assert last.status_code == 429 and last.json["error"] == "429"


# The library's pages


def _get(app, token, url, status=200):
    response = app.test_client().get(url, headers=_bearer(token))
    assert response.status_code == status, (url, response.status_code, response.data[:300])
    return response.json


def test_the_librarys_pages_need_a_token_and_video_view(library):  # noqa: F811
    for url in ("/api/v1/home", "/api/v1/movies", "/api/v1/series", "/api/v1/collections"):
        response = library.test_client().get(url)
        assert response.status_code == 401 and response.json["error"] == "signed_out", url
    signup(library.test_client(), "dora")
    revoke_from_role(library, "user", "video.view")
    assert _get(library, _token(library, "dora"), "/api/v1/home", 403)["error"] == "no_access"


def test_home_has_the_web_homes_rows_with_cards(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    sections = _get(stocked, token, "/api/v1/home")["sections"]
    kinds = [s["kind"] for s in sections]
    assert {"continue", "watch_later", "collection", "movies", "series"} <= set(kinds)
    cont = next(s for s in sections if s["kind"] == "continue")["cards"]
    assert {c["title"] for c in cont} >= {"Ikiru", "Rashomon"} and all(c["progress"] for c in cont)
    card = next(c for c in cont if c["title"] == "Ikiru")
    assert card["kind"] == "movie" and card["saved"] and card["image"]["still"].startswith("/thumb/")
    assert card["image"]["wide"].endswith("size=wide") and card["id"] == str(ids(stocked)["Ikiru"])
    later = next(s for s in sections if s["kind"] == "watch_later")
    assert {e["kind"] for e in later["entries"]} == {"video", "series"}
    row = next(s for s in sections if s["kind"] == "collection")
    assert row["collection"]["title"] == "Kurosawa" and row["collection"]["remove_from"] is None


def test_movies_showcase_rows_and_grids_continue_by_cursor(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    showcase = _get(stocked, token, "/api/v1/movies")["showcase"]
    assert showcase["featured"] and all("description" in c for c in showcase["featured"])
    added = next(r for r in showcase["rows"] if r["kind"] == "all")
    assert len(added["cards"]) == 6 and added["next"]
    # Posters (on by default) for the rows; the carousel draws wide stills, and its cards say so.
    assert {c["shape"] for c in added["cards"]} == {"poster"}
    assert all(c["shape"] == "still" and c["image"]["poster"] is None for c in showcase["featured"])
    more = _get(stocked, token, f"/api/v1/movies/more?order={added['order']}&after={added['next']}")
    assert more["cards"] and {c["id"] for c in more["cards"]}.isdisjoint(c["id"] for c in added["cards"])
    rows = _get(stocked, token, f"/api/v1/movies/rows?after={showcase['more']}")
    assert rows["rows"] and all(r["kind"] == "genre" for r in rows["rows"])
    collection_row = next(r for r in showcase["rows"] if r["kind"] == "collection")
    nxt = _get(stocked, token, f"/api/v1/movies/collections/{collection_row['collection_id']}/more?after={collection_row['next']}")
    assert nxt["cards"] and nxt["context"].startswith("collection:")
    every = _get(stocked, token, "/api/v1/movies/all?order=title")
    titles = [c["title"] for c in every["cards"]]
    assert titles == sorted(titles, key=str.casefold) and every["next"] is None and every["order"] == "title"
    assert _get(stocked, token, "/api/v1/movies/genre/Drama")["cards"]
    _get(stocked, token, "/api/v1/movies/genre/Nonsense", 404)
    assert all(r["kind"] != "no_genre" for r in showcase["rows"])
    with stocked.app_context(), write_transaction() as db:
        for i in range(8):
            add_video(db, f"bare{i}.mp4", f"Bare {i}", year=1990 + i)
    bare = _get(stocked, token, "/api/v1/movies")["showcase"]["rows"][-1]
    assert (bare["kind"], bare["title"], bare["genre"]) == ("no_genre", "Everything else", None)
    rest = _get(stocked, token, f"/api/v1/movies/more?order={bare['order']}&no_genre=1&after={bare['next']}")
    assert [c["title"] for c in bare["cards"] + rest["cards"]] == [f"Bare {i}" for i in range(7, -1, -1)]
    assert len(_get(stocked, token, "/api/v1/movies/no-genre?order=title")["cards"]) == 8
    _get(stocked, token, "/api/v1/movies/all?after=garbage", 404)
    _get(stocked, token, "/api/v1/movies/more?after=garbage", 404)


def test_series_showcase_a_series_and_its_seasons(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    showcase = _get(stocked, token, "/api/v1/series")["showcase"]
    added = next(r for r in showcase["rows"] if r["kind"] == "added")
    assert {c["shape"] for c in added["cards"]} == {"poster"}
    assert showcase["featured"] and all(c["shape"] == "still" and c["image"]["poster"] is None for c in showcase["featured"])
    assert _get(stocked, token, f"/api/v1/series/more?after={added['next']}")["cards"]
    shows = next(r for r in showcase["rows"] if r["kind"] == "collection")
    assert _get(stocked, token, f"/api/v1/series/collections/{shows['collection_id']}/more?after={shows['next']}")["cards"]
    assert _get(stocked, token, "/api/v1/series/all?order=added")["cards"]
    page = _get(stocked, token, f"/api/v1/series/{wire(stocked)}")
    assert page["series"]["title"] == "Wire" and page["series"]["saved"] and page["more"]
    assert page["resume"]["card"]["title"] == "Episode 1" and not page["resume"]["play"]
    first = page["rows"][0]
    assert first["season"] == 1 and first["next"]
    more = _get(stocked, token, f"/api/v1/series/{wire(stocked)}/seasons/1/more?after={first['next']}")
    assert more["cards"] and more["context"] == f"series:{wire(stocked)}"
    assert _get(stocked, token, f"/api/v1/series/{wire(stocked)}/seasons?after={page['more']}")["rows"]
    # The page as the web has it: its facts, its seasons and one season's episodes, 25 at a time.
    show = page["series"]
    assert (show["seasons"], show["episodes"], show["seconds"]) == (8, 16, 3 * 5400 + 13 * 600)
    assert set(show) >= {"image", "years", "facts", "seconds"} and page["resume"]["state"] == "resume"
    assert show["image"]["poster"] is None  # the page's card is drawn wide; its poster is `poster`
    assert [s["number"] for s in page["seasons"]] == list(range(1, 9)) and page["episodes"]["season"] == 1
    assert len(page["episodes"]["cards"]) == 9 and page["episodes"]["next"] is None
    eighth = _get(stocked, token, f"/api/v1/series/{wire(stocked)}?season=8")["episodes"]
    assert [c["title"] for c in eighth["cards"]] == ["Wire season 8"]
    _get(stocked, token, f"/api/v1/series/{wire(stocked)}?season=99", status=404)
    season = _get(stocked, token, f"/api/v1/series/{wire(stocked)}/seasons/2")
    assert season["season"] == 2 and season["cards"] and season["next"] is None
    _get(stocked, token, f"/api/v1/series/{wire(stocked)}/seasons/99", status=404)
    _get(stocked, token, f"/api/v1/series/{wire(stocked)}/seasons/1?after=nope", status=404)


def test_up_next_pages_on(library):  # noqa: F811
    """`up_next_more` continues Up next 25 at a time at `/videos/<id>/up-next`, in the same context."""
    with library.app_context(), write_transaction() as db:
        add_video(db, "long/e1.mp4", "Long 1", kind="episode", series="Long", season=1, episode=1)
        for n in range(2, 40):
            add_video(db, f"long/e{n}.mp4", f"Long {n}", kind="episode", series="Long", season=1, episode=n)
    first_id = ids(library)["Long 1"]
    token = _token(library, "bob")
    watch = _get(library, token, f"/api/v1/videos/{first_id}")
    assert [c["title"] for c in watch["up_next"]] == [f"Long {n}" for n in range(2, 12)] and watch["up_next_more"]
    param = watch["context"]["param"]
    more = _get(library, token, f"/api/v1/videos/{first_id}/up-next?in={param}&after={watch['up_next_more']}")
    assert [c["title"] for c in more["cards"]] == [f"Long {n}" for n in range(12, 37)] and more["next"]
    rest = _get(library, token, f"/api/v1/videos/{first_id}/up-next?in={param}&after={more['next']}")
    assert [c["title"] for c in rest["cards"]] == ["Long 37", "Long 38", "Long 39"] and rest["next"] is None
    _get(library, token, f"/api/v1/videos/{first_id}/up-next?in={param}&after=nope", 404)
    assert _get(library, token, f"/api/v1/videos/{ids(library)['Long 30']}")["up_next_more"] is None


def test_collections_a_collection_and_a_video(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    found = _get(stocked, token, "/api/v1/collections")
    assert {c["title"] for c in found["mine"]["cards"]} == {"Bob's", "Dramas"}
    assert [c["owner"] for c in found["public"]] == ["carol"]
    c = stocked.collections
    hand = _get(stocked, token, f"/api/v1/collections/{c['bobs']}")
    assert hand["collection"]["title"] == "Bob's" and hand["collection"]["remove_from"] == str(c["bobs"])
    assert {e["kind"] for e in hand["entries"]} == {"video", "series"} and hand["next"] is None
    smart = _get(stocked, token, f"/api/v1/collections/{c['smart']}")
    assert smart["collection"]["smart"] and smart["cards"] and smart["unit"] == "video"
    _get(stocked, _token(stocked, "carol"), f"/api/v1/collections/{c['bobs']}", 404)  # private to Bob
    v = ids(stocked)
    watch = _get(stocked, token, f"/api/v1/videos/{v['Ikiru']}?in=collection:{c['shown']}")
    assert watch["video"]["title"] == "Ikiru" and watch["video"]["playable"] and watch["start"] == 60
    assert watch["context"]["kind"] == "collection" and watch["up_next"] and watch["autoplay_next"] is True
    # The page's own card and Up next are drawn as stills, posters on or not.
    assert watch["video"]["kind"] == "movie" and watch["video"]["shape"] == "still" and watch["video"]["image"]["poster"] is None
    assert "movie" in {c["kind"] for c in watch["up_next"]} and {c["shape"] for c in watch["up_next"]} == {"still"}
    assert {"key": "director", "label": "Director", "values": ["Akira Kurosawa"]} in watch["facts"]
    episode = _get(stocked, token, f"/api/v1/videos/{stocked.first_episode}")
    assert episode["context"]["kind"] == "series" and episode["subtitles"][0]["name"] == "en.vtt"
    assert episode["chapters"] == []
    _get(stocked, token, f"/api/v1/videos/{stocked.hidden_video}", 404)  # hidden: editors only
    assert _get(stocked, _token(stocked, "alice"), f"/api/v1/videos/{stocked.hidden_video}")["video"]["playable"] is False


def _statements(app, token, url):
    seen = []
    with app.app_context():
        target = engine()

    def count(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    event.listen(target, "before_cursor_execute", count)
    try:
        _get(app, token, url)
    finally:
        event.remove(target, "before_cursor_execute", count)
    return len(seen)


def test_the_librarys_pages_read_their_cards_in_bulk(stocked):  # noqa: F811
    """More cards in the same rows must not mean more statements, as for the web's pages."""
    token = _token(stocked, "bob")
    c = stocked.collections
    urls = [
        "/api/v1/home", "/api/v1/movies", "/api/v1/movies/all", "/api/v1/movies/genre/Drama", "/api/v1/series",
        "/api/v1/series/all", "/api/v1/series/genre/Drama", "/api/v1/series/no-genre", f"/api/v1/series/{wire(stocked)}", "/api/v1/collections",
        f"/api/v1/collections/{c['bobs']}", f"/api/v1/collections/{c['smart']}",
        f"/api/v1/videos/{stocked.first_episode}", f"/api/v1/videos/{ids(stocked)['Ikiru']}?in=collection:{c['shown']}",
    ]
    with stocked.app_context(), write_transaction() as db:  # a series with a genre: Series' Drama row and page
        add_video(db, "drama0.mp4", "Drama 0", kind="episode", series="Drama Show 0", season=1, episode=1, values={"genre": ["Drama"]})
    _get(stocked, token, "/api/v1/home")  # Home lists the person for recommendations on a first visit: once
    before = {url: _statements(stocked, token, url) for url in urls}
    with stocked.app_context(), write_transaction() as db:
        added = [add_video(db, f"bulk{i}.mp4", f"Bulk Drama {i}", year=1990 + i, values={"genre": ["Drama"]}) for i in range(4)]
        for n in range(3):
            add_video(db, f"Wire/Season 1/b{n}.mp4", f"Bulk Episode {n}", kind="episode", series="Wire", season=1, episode=30 + n)
            add_video(db, f"drama{n + 1}.mp4", f"Drama {n + 1}", kind="episode", series=f"Drama Show {n + 1}", season=1, episode=1, values={"genre": ["Drama"]})
            add_video(db, f"bare{n}.mp4", f"Bare {n}", kind="episode", series=f"Bare Show {n}", season=1, episode=1)
        db.flush()
        for video in added[:2]:
            for target in (c["bobs"], c["shown"]):
                collection_store.append_entry(db, int(target), video_id=video.id, added_by=None)
        bobs_list = collection_store.watch_later_id(db, profile_id(stocked, "bob"))
        collection_store.prepend_entry(db, bobs_list, video_id=added[2].id, added_by=None)
        added_ids = [video.id for video in added]
    for video_id in added_ids[:2]:
        with stocked.app_context(), write_transaction() as db:
            db.add(WatchProgress(profile_id=profile_id(stocked, "bob"), video_id=video_id, position_s=30, completed=False, updated_at=utcnow()))
    after = {url: _statements(stocked, token, url) for url in urls}
    assert after == before


# What watching changes


def test_my_list_saves_takes_out_and_turns_over(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    client = stocked.test_client()
    rashomon = str(ids(stocked)["Rashomon"])

    def post(body):
        return client.post("/api/v1/my-list", json=body, headers=_bearer(token))

    assert post({"video": rashomon, "saved": True}).json == {"saved": True}
    assert post({"video": rashomon, "saved": True}).json == {"saved": True}  # already there: no change
    later = next(s for s in _get(stocked, token, "/api/v1/home")["sections"] if s["kind"] == "watch_later")
    assert later["entries"][0]["card"]["title"] == "Rashomon"  # a save goes first
    assert post({"video": rashomon}).json == {"saved": False}
    assert post({"series": str(wire(stocked)), "saved": False}).json == {"saved": False}
    assert post({"video": rashomon, "series": str(wire(stocked))}).status_code == 400
    assert post({"video": rashomon, "saved": "yes"}).status_code == 400
    assert post({"video": "nonsense"}).status_code == 404
    assert post({"video": str(stocked.hidden_video)}).status_code == 404


def test_progress_is_recorded_and_counts_as_watched_near_the_end(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    client = stocked.test_client()
    video = str(ids(stocked)["Rashomon"])
    url = f"/api/v1/videos/{video}/progress"
    assert client.post(url, json={"position": 120.5, "in": f"collection:{stocked.collections['shown']}"}, headers=_bearer(token)).status_code == 204
    assert _get(stocked, token, f"/api/v1/videos/{video}")["start"] == 120.5
    assert client.post(url, json={"position": 5390}, headers=_bearer(token)).status_code == 204  # of 5400 s
    watched = _get(stocked, token, f"/api/v1/videos/{video}")
    assert watched["start"] == 0 and watched["video"]["progress"]["completed"] is True
    for bad in ({"position": -1}, {"position": "60"}, {"position": True}, {}, None):
        assert client.post(url, json=bad, headers=_bearer(token)).status_code == 400, bad
    assert client.post(url, json={"position": 1}).status_code == 401


def test_autoplay_next_is_the_profiles_setting(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    client = stocked.test_client()
    assert client.put("/api/v1/me/autoplay", json={"on": False}, headers=_bearer(token)).json == {"autoplay_next": False}
    assert _get(stocked, token, f"/api/v1/videos/{ids(stocked)['Ikiru']}")["autoplay_next"] is False
    assert pref(stocked, profile_id(stocked, "bob"), "core.autoplay_next") is False
    assert client.put("/api/v1/me/autoplay", json={"on": "no"}, headers=_bearer(token)).status_code == 400


def test_preferences_through_the_api(stocked):  # noqa: F811
    token = _token(stocked, "bob")
    client = stocked.test_client()
    listed = {p["key"]: p for p in _get(stocked, token, "/api/v1/me/preferences")["preferences"]}
    language = listed["core.subtitle_language"]
    assert language["page"] is True and language["value"] == "device" and language["kind"] == "language"
    assert language["choices"][0] == {"value": "device", "label": "My device’s language"}
    assert {"value": "de", "label": "German"} in language["choices"]
    assert listed["core.subtitles"]["page"] is False and listed["core.subtitles"]["value"] is True
    patch = client.patch("/api/v1/me/preferences", json={"values": {"core.subtitle_language": "es", "core.subtitles": "x"}}, headers=_bearer(token))
    assert patch.status_code == 200 and patch.json["values"] == {"core.subtitle_language": "es"}
    assert set(patch.json["errors"]) == {"core.subtitles"}
    watch = _get(stocked, token, f"/api/v1/videos/{ids(stocked)['Ikiru']}")
    assert watch["preferences"]["core.subtitle_language"] == "es" and watch["start_subtitle"] is None
    assert "subtitles_choice" not in watch
    for bad in ({"values": {"core.nope": True}}, {"values": {}}, {}, None):
        assert client.patch("/api/v1/me/preferences", json=bad, headers=_bearer(token)).status_code == 400, bad
    assert client.put("/api/v1/me/subtitles", json={"subtitles": "en"}, headers=_bearer(token)).status_code in (404, 405)


def test_a_video_says_what_its_file_is_for_the_app_to_decide_whether_it_plays(stocked):  # noqa: F811
    from sanjuro.models import Video

    token = _token(stocked, "bob")
    with stocked.app_context(), write_transaction() as db:
        video = db.get(Video, int(ids(stocked)["Ikiru"]))
        video.file.probe = {
            **(video.file.probe or {}), "container": "matroska,webm", "video_codec": "vp9", "audio_codecs": ["opus"],
            "width": 1920, "height": 1080,
        }
    media = _get(stocked, token, f"/api/v1/videos/{ids(stocked)['Ikiru']}")["video"]["media"]
    assert media == {
        "container": "matroska,webm", "video_codec": "vp9", "audio_codecs": ["opus"], "width": 1920, "height": 1080,
        "display_width": 1920, "display_height": 1080,
    }  # fmt: skip
    hidden = _get(stocked, _token(stocked, "alice"), f"/api/v1/videos/{stocked.hidden_video}")["video"]
    assert hidden["playable"] is False and hidden["media"] is None
