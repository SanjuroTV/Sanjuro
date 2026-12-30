"""Signed video addresses, for AirPlay: the Apple TV fetches the file without our cookie."""

import html
import re
import time
from datetime import timedelta

from sqlalchemy import text

from sanjuro import activity
from sanjuro.auth import media_keys
from sanjuro.db import get_db

from .conftest import profile_id, revoke_from_role, set_pref
from .test_library_web import FILES, ids, library  # noqa: F401  (the fixture)


def media_url(client, video_id):
    page = client.get(f"/watch/{video_id}").data.decode()
    return html.unescape(re.search(r'<video[^>]* src="([^"]+)"', page).group(1))


def test_the_watch_page_gives_an_address_that_works_without_the_cookie(library):
    v = ids(library)["Ikiru"]
    url = media_url(library.bob, v)
    assert "?k=" in url
    stranger = library.test_client()  # an Apple TV: no cookie
    assert stranger.get(f"/media/{v}").status_code == 302  # to sign in, as before
    got = stranger.get(url, headers={"Range": "bytes=0-9"})
    assert got.status_code == 206 and got.data == FILES["Ikiru (1952).mp4"][:10]
    # Only for that video.
    other = ids(library)["Rashomon"]
    assert stranger.get(url.replace(f"/media/{v}", f"/media/{other}")).status_code == 302
    # A changed key is refused.
    assert stranger.get(url[:-2] + ("A" if url[-2] != "A" else "B") + url[-1]).status_code == 302


def test_a_key_ends_with_its_session_or_the_permission(library):
    v = ids(library)["Ikiru"]
    url = media_url(library.bob, v)
    stranger = library.test_client()
    assert stranger.get(url).status_code == 200
    revoke_from_role(library, "user", "video.view")
    assert stranger.get(url).status_code == 302
    url = media_url(library.alice, v)  # an admin keeps it
    library.alice.post("/logout")
    assert stranger.get(url).status_code == 302


def test_a_key_ends_in_time(library, monkeypatch):
    v = ids(library)["Ikiru"]
    url = media_url(library.bob, v)
    stranger = library.test_client()
    later = time.time() + timedelta(hours=7).total_seconds()
    monkeypatch.setattr(media_keys.time, "time", lambda: later)
    assert stranger.get(url).status_code == 302


def test_lifetime_is_six_hours_or_what_is_left_plus_two():
    assert media_keys.lifetime(None, 0) == timedelta(hours=6)
    assert media_keys.lifetime(90 * 60, 0) == timedelta(hours=6)
    assert media_keys.lifetime(10 * 3600, 3600) == timedelta(hours=11)


def test_checking_a_key_seeks(library):
    with library.app_context():
        db = get_db()
        for sql in (
            "SELECT token_hash FROM sessions WHERE token_hash = 'x'",
            "SELECT id FROM users WHERE id = 1",
        ):
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not [s for s in steps if s.startswith("SCAN")], (sql, steps)


def test_the_player_has_a_big_play_button_and_a_hidden_airplay_button(library):
    page = library.bob.get(f"/watch/{ids(library)['Ikiru']}").data.decode()
    assert 'class="vp-big"' in page and 'x-webkit-airplay="allow"' in page
    assert re.search(r'data-vp="airplay" hidden', page)


def test_whoever_plays_is_watching(library, monkeypatch):
    v = ids(library)["Ikiru"]
    url = media_url(library.bob, v)
    monkeypatch.setattr(activity, "_playing", {})
    library.test_client().get(f"/media/{v}")  # refused
    assert activity.watching() == 0
    # From the first request on; an Apple TV and the browser that sent the video there are one person.
    for client in (library.bob, library.test_client()):
        assert client.get(url).status_code == 200
        assert activity.watching() == 1
    monkeypatch.setattr(activity, "_playing", {})
    assert library.test_client().get(url).status_code == 200 and activity.watching() == 1
    library.alice.get(f"/media/{v}")
    assert activity.watching() == 2


def test_someone_whose_history_is_paused_is_watching_too(library, monkeypatch):
    set_pref(library, profile_id(library, "bob"), "core.history_paused", True)
    monkeypatch.setattr(activity, "_playing", {})
    v = ids(library)["Ikiru"]
    assert library.bob.post(f"/watch/{v}/progress", data={"position": "30"}).status_code == 204
    assert activity.watching() == 1
