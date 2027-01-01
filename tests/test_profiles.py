"""Profiles: several people on one account (docs/plans/2026-12-04-18-26-19-profiles.md)."""

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select, text

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.models import Collection, Profile, ProfilePref, User, WatchProgress, utcnow

from .conftest import PASSWORD, email_of, grant_to_role, login, new_client, pref, profile_id, revoke_from_role, set_pref, signup, user
from .library_helpers import add_video
from .test_backup import make_backup, restore

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg isn't installed")


@pytest.fixture
def site(make_app):
    app = make_app()
    signup(app.test_client(), "alice")  # the first account: admin
    signup(app.test_client(), "bob")
    grant_to_role(app, "user", "video.view")
    grant_to_role(app, "user", "playlist.edit.own")
    with app.app_context(), write_transaction() as db:
        app.film = add_video(db, "Ikiru.mp4", "Ikiru", year=1952).id
        app.other = add_video(db, "Ran.mp4", "Ran", year=1985).id
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    return app


def ref(app, kind, number):
    with app.app_context():
        return public_ids.encode(kind, number)


def add_profile(client, name, **extra):
    return client.post("/profiles/new", data={"name": name, **extra})


def profiles_of(app, username):
    with app.app_context():
        return [(p.id, p.name) for p in get_db().scalars(select(Profile).where(Profile.account_id == user(app, username).id).order_by(Profile.id))]


def pick(client, profile, **extra):
    return client.post(f"/profiles/{profile}/pick", data=extra)


# Accounts and their first profile


def test_every_account_starts_with_its_own_profile_and_never_sees_the_picker(site):
    assert profiles_of(site, "bob") == [(profile_id(site, "bob"), "bob")]
    home = site.bob.get("/")
    assert home.status_code == 200 and "Good" in home.data.decode() and ", bob" in home.data.decode()
    menu = home.data.decode()
    assert 'href="/profiles/manage?next=/"' in menu and "Switch to" not in menu  # one profile: none to switch to


def test_a_second_profile_means_picking_after_signing_in(site):
    assert add_profile(site.bob, "Mari").status_code == 302
    bobs, mari = [pid for pid, _name in profiles_of(site, "bob")]
    # This device stays on the profile it was on.
    assert site.bob.get("/").status_code == 200
    # The menu lists the others, never the one watching, then Manage profiles.
    menu = site.bob.get("/movies").data.decode()
    assert f'action="/profiles/{mari}/pick"' in menu and f'action="/profiles/{bobs}/pick"' not in menu
    assert menu.index('class="acct-head"') < menu.index("Switch to Mari") < menu.index("Manage profiles") < menu.index("Watch history")
    assert "Select Profile" not in menu
    chosen = site.bob.get("/profiles").data.decode()
    assert 'id="pf-title">Select Profile' in chosen and 'aria-pressed="false"' in chosen
    # A new sign-in picks first: every page goes to Who's watching?, keeping where it was going.
    fresh = site.test_client()
    login(fresh, "bob")
    away = fresh.get("/movies")
    assert away.status_code == 302 and "/profiles?next=/movies" in away.headers["Location"]
    picker = fresh.get("/profiles").data.decode()
    assert 'id="pf-title">Who’s watching?' in picker and "Mari" in picker and ">bob<" in picker
    assert "Manage profiles" in picker and 'aria-pressed="false"' in picker
    went = pick(fresh, mari, next="/movies")
    assert went.status_code == 302 and went.headers["Location"] == "/movies"
    assert ", Mari" in fresh.get("/").data.decode()
    # The account page and signing out work before picking.
    other = site.test_client()
    login(other, "bob")
    assert other.get("/account").status_code == 200
    assert other.post("/logout").status_code == 302
    assert bobs


def test_picking_only_your_own_accounts_profiles(site):
    add_profile(site.alice, "Mia")
    alices = [pid for pid, _name in profiles_of(site, "alice")]
    for profile in alices:
        assert pick(site.bob, profile).status_code == 404  # an admin's too: admins edit profiles, they don't watch as them
    assert pick(site.bob, profile_id(site, "bob")).status_code == 302


def test_what_someone_watches_and_keeps_is_their_profiles(site):
    add_profile(site.bob, "Mari")
    bobs, mari = [pid for pid, _name in profiles_of(site, "bob")]
    film = ref(site, "video", site.film)
    site.bob.post(f"/watch/{film}/progress", data={"position": "600"})
    site.bob.post("/my-list/toggle", data={"video_id": film})
    made = site.bob.post("/collections/new", data={"title": "Bob's picks", "owner": "mine"})
    assert made.status_code == 302
    picks = made.headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    as_mari = site.test_client()
    login(as_mari, "bob")
    pick(as_mari, mari)
    assert "Ikiru" not in as_mari.get("/history").data.decode()
    assert "Continue watching" not in as_mari.get("/").data.decode()
    assert "Ikiru" not in as_mari.get("/my-list").data.decode()
    assert "Bob's picks" not in as_mari.get("/collections").data.decode()
    # Bob's private playlist is his profile's: Mari can't open or change it, though she's on his account.
    assert as_mari.get(f"/c/{picks}").status_code == 404
    assert as_mari.post(f"/c/{picks}/delete").status_code in (403, 404)
    as_mari.post(f"/watch/{ref(site, 'video', site.other)}/progress", data={"position": "30"})
    with site.app_context():
        db = get_db()
        assert db.get(WatchProgress, (bobs, site.film)) is not None and db.get(WatchProgress, (mari, site.film)) is None
        assert db.get(WatchProgress, (mari, site.other)) is not None and db.get(WatchProgress, (bobs, site.other)) is None
        owners = set(db.scalars(select(Collection.owner_id).where(Collection.owner_id.in_([bobs, mari]))))
        assert owners == {bobs}
    # Bob's side is as he left it.
    assert "Ikiru" in site.bob.get("/history").data.decode()
    assert "Ran" not in site.bob.get("/history").data.decode()


def test_autoplay_is_the_profiles(site):
    add_profile(site.bob, "Mari")
    bobs, mari = [pid for pid, _name in profiles_of(site, "bob")]
    # The switch beside Up next, without the player's script: saved, and back to the video.
    back = site.bob.post("/preferences", data={"key": "core.autoplay_next", "value": "0", "next": "/watch/x"})
    assert back.status_code == 302 and back.headers["Location"].endswith("/watch/x")
    assert pref(site, bobs, "core.autoplay_next") is False and pref(site, mari, "core.autoplay_next") is True


def test_preferences_are_the_watching_profiles(site):
    add_profile(site.bob, "Mari")
    bobs, mari = [pid for pid, _name in profiles_of(site, "bob")]
    page = site.bob.get("/preferences").data.decode()
    assert "<h1>Preferences</h1>" in page and 'name="core.subtitle_language"' in page and "My device’s language" in page
    assert 'name="core.subtitles"' not in page and 'name="core.autoplay_next"' not in page  # set on the watch page
    saved = site.bob.post("/preferences", data={"core.subtitle_language": "fr"}, headers={"X-Autosave": "1"})
    assert saved.json == {"errors": {}, "fields": {}}
    refused = site.bob.post("/preferences", data={"core.subtitle_language": "French"}, headers={"X-Autosave": "1"})
    assert "core.subtitle_language" in refused.json["errors"]
    assert pref(site, bobs, "core.subtitle_language") == "fr" and pref(site, mari, "core.subtitle_language") == "device"
    one = site.bob.post("/preferences", data={"key": "core.subtitles", "value": "0"}, headers={"X-Fragment": "1"})
    assert one.json == {"values": {"core.subtitles": False}, "errors": {}}
    unknown = site.bob.post("/preferences", data={"key": "core.nope", "value": "1"}, headers={"X-Fragment": "1"})
    assert unknown.status_code == 400
    # Back to the default: the row goes, so only what differs is kept.
    site.bob.post("/preferences", data={"core.subtitle_language": "device"}, headers={"X-Autosave": "1"})
    with site.app_context():
        assert get_db().scalars(select(ProfilePref.key).where(ProfilePref.profile_id == bobs)).all() == ["core.subtitles"]
    menu = site.bob.get("/").data.decode()
    assert 'class="acct-pref"' in menu and 'aria-label="Preferences"' in menu


def test_the_theme_is_the_profiles(site):
    def html(client, url="/"):
        return client.get(url).data.decode().split("<head>")[0]

    assert "data-follow-system" in html(site.bob) and "data-theme=" not in html(site.bob)
    page = site.bob.get("/preferences").data.decode()
    assert 'name="core.theme" value="system" checked' in page and "for that video only" not in page
    assert page.index(">Browsing<") < page.index(">Appearance<")
    saved = site.bob.post("/preferences", data={"core.theme": "dark"}, headers={"X-Autosave": "1"})
    assert saved.json["errors"] == {} and "theme=dark" in saved.headers["Set-Cookie"]
    assert 'data-theme="dark"' in html(site.bob) and "prefers-color-scheme" not in site.bob.get("/").data.decode()
    # On another device too, whatever it remembered.
    phone = site.test_client()
    login(phone, "bob")
    phone.set_cookie("theme", "light")
    home = phone.get("/")
    assert 'data-theme="dark"' in home.data.decode() and "theme=dark" in home.headers["Set-Cookie"]
    # One that isn't offered is refused.
    assert "core.theme" in site.bob.post("/preferences", data={"core.theme": "purple"}, headers={"X-Autosave": "1"}).json["errors"]
    assert 'data-theme="dark"' in html(site.bob)
    # Switching from the menu comes back to the page, in the other profile's theme.
    add_profile(site.bob, "Mari")
    bobs, mari = [pid for pid, _name in profiles_of(site, "bob")]
    assert pick(site.bob, mari, next="/movies").headers["Location"] == "/movies"
    movies = site.bob.get("/movies")
    assert "data-follow-system" in movies.data.decode() and "theme=;" in movies.headers["Set-Cookie"]
    pick(site.bob, bobs)
    site.bob.get("/")
    # Signed out, the last one shown stays.
    site.bob.post("/logout")
    assert 'data-theme="dark"' in html(site.bob, "/login")


def test_paused_history_is_the_profiles(site):
    set_pref(site, profile_id(site, "bob"), "core.history_paused", True)
    site.bob.post(f"/watch/{ref(site, 'video', site.film)}/progress", data={"position": "30"})
    with site.app_context():
        assert get_db().scalar(select(WatchProgress.video_id)) is None


# Managing profiles


def test_adding_renaming_and_the_limits(site):
    page = site.bob.get("/profiles/manage").data.decode()
    assert 'id="pf-title">Select Profile' in page and "Manage profiles" in page and "Add profile" in page
    # Adding or saving a profile goes back to the tiles, out of Manage profiles; Cancel stays in it.
    add = page[page.index('<dialog id="profile-new"'):]
    add = add[: add.index("</dialog>")]
    assert 'name="next" value="/profiles"' in add and 'href="/profiles/manage" data-close-dialog>Cancel' in add
    assert 'aria-pressed="true"' in page and "is-managing" in page
    for name in ("Mari", "Tigran", "Lilit", "Aram"):
        assert add_profile(site.bob, name).status_code == 302
    full = site.bob.get("/profiles/manage").data.decode()
    assert "Add profile" not in full
    refused = add_profile(site.bob, "Sixth")
    assert refused.status_code == 400 and "5 profiles" in refused.data.decode()
    names = [name for _pid, name in profiles_of(site, "bob")]
    assert names == ["bob", "Mari", "Tigran", "Lilit", "Aram"]  # in the order they were made
    mari = profiles_of(site, "bob")[1][0]
    taken = site.bob.post(f"/profiles/{mari}", data={"name": "TIGRAN"})
    assert taken.status_code == 400 and "That name is taken on this server." in taken.data.decode()
    assert 'value="TIGRAN"' in taken.data.decode()  # what was typed stays, in the dialog it came from
    # Unique across the server: another account's profile names are taken too, in any case.
    signup(site.test_client(), "carol")
    elsewhere = site.bob.post(f"/profiles/{mari}", data={"name": "CAROL"})
    assert elsewhere.status_code == 400 and "That name is taken on this server." in elsewhere.data.decode()
    assert site.bob.post(f"/profiles/{mari}", data={"name": "  Mariam  ", "color": "#3b6f72"}).status_code == 302
    with site.app_context():
        found = get_db().get(Profile, mari)
        assert (found.name, found.color) == ("Mariam", "#3b6f72")
    bad = site.bob.post(f"/profiles/{mari}", data={"name": ""})
    assert bad.status_code == 400
    odd = site.bob.post(f"/profiles/{mari}", data={"name": "Mariam", "color": "red; background: url(x)"})
    assert odd.status_code == 302
    with site.app_context():
        assert get_db().get(Profile, mari).color == "#3b6f72"  # only the palette's colors


def test_managing_takes_the_permission(site):
    revoke_from_role(site, "user", "profile.manage")
    assert site.bob.get("/profiles/manage").status_code == 302
    assert add_profile(site.bob, "Mari").status_code == 403
    bobs = profile_id(site, "bob")
    assert site.bob.post(f"/profiles/{bobs}", data={"name": "Robert"}).status_code == 404
    picker = site.bob.get("/profiles").data.decode()
    assert "Manage profiles" not in picker and "Add profile" not in picker
    assert "Manage profiles" not in site.bob.get("/").data.decode()
    # With someone to switch to, the menu still offers them, without managing. The picker doesn't edit.
    grant_to_role(site, "user", "profile.manage")
    assert add_profile(site.bob, "Mari").status_code == 302
    revoke_from_role(site, "user", "profile.manage")
    home = site.bob.get("/").data.decode()
    assert "Switch to Mari" in home and "Manage profiles" not in home
    switching = site.bob.get("/profiles").data.decode()
    assert 'id="pf-title">Select Profile' in switching
    assert "Add profile" not in switching and 'aria-pressed' not in switching


def test_nobody_changes_another_accounts_profiles_but_admins(site):
    alices = profile_id(site, "alice")
    bobs = profile_id(site, "bob")
    assert site.bob.post(f"/profiles/{alices}", data={"name": "Mine"}).status_code == 404
    assert site.bob.post(f"/profiles/{alices}/delete").status_code == 404
    # A form naming another account adds to your own.
    assert add_profile(site.bob, "Sneaky", account=str(user(site, "alice").id)).status_code == 302
    assert [n for _p, n in profiles_of(site, "alice")] == ["alice"]
    # Admins do, from Library → Users, and land back there.
    back = f"/admin/users/{user(site, 'bob').id}"
    assert site.alice.post(f"/profiles/{bobs}", data={"name": "Robert", "next": back}).headers["Location"] == back
    made = add_profile(site.alice, "Kid", account=str(user(site, "bob").id), next=back)
    assert made.headers["Location"] == back
    assert [n for _p, n in profiles_of(site, "bob")] == ["Robert", "Sneaky", "Kid"]
    page = site.alice.get(back).data.decode()
    assert "Profiles" in page and "Robert" in page and "Kid" in page and "3 of 5" in page
    # An error there comes back as a message on that page.
    taken = add_profile(site.alice, "kid", account=str(user(site, "bob").id), next=back)
    assert taken.headers["Location"] == back


def test_deleting_a_profile_takes_what_was_its_and_sends_its_devices_to_the_picker(site):
    add_profile(site.bob, "Mari")
    bobs, mari = [pid for pid, _name in profiles_of(site, "bob")]
    as_mari = site.test_client()
    login(as_mari, "bob")
    pick(as_mari, mari)
    film = ref(site, "video", site.film)
    as_mari.post(f"/watch/{film}/progress", data={"position": "60"})
    as_mari.post("/my-list/toggle", data={"video_id": film})
    as_mari.post("/collections/new", data={"title": "Mari's", "owner": "mine"})
    dialog = site.bob.get(f"/profiles/manage?delete={mari}").data.decode()
    assert "Delete Mari?" in dialog and "1 playlist" in dialog
    assert site.bob.post(f"/profiles/{mari}/delete").status_code == 302
    with site.app_context():
        db = get_db()
        assert db.get(Profile, mari) is None
        assert db.scalar(select(WatchProgress.video_id).where(WatchProgress.profile_id == mari)) is None
        assert db.scalar(select(Collection.id).where(Collection.owner_id == mari)) is None
    assert as_mari.get("/").headers["Location"].startswith("/profiles")
    # An account keeps one.
    assert site.bob.post(f"/profiles/{bobs}/delete").status_code == 302
    assert profiles_of(site, "bob") == [(bobs, "bob")]
    assert "Delete profile" not in site.bob.get("/profiles/manage").data.decode()


def test_deleting_an_account_takes_its_profiles(site):
    add_profile(site.bob, "Mari")
    ids = [pid for pid, _n in profiles_of(site, "bob")]
    bob = user(site, "bob").id
    site.alice.post(f"/admin/users/{bob}", data={"action": "disable"})
    assert site.alice.post(f"/admin/users/{bob}/delete", data={"confirm": "bob"}).status_code == 302
    with site.app_context():
        assert get_db().scalar(select(Profile.id).where(Profile.id.in_(ids))) is None


def test_the_account_page_and_admin_note(site):
    add_profile(site.alice, "Mia")
    page = site.alice.get("/account").data.decode()
    assert "Profiles" in page and "Mia" in page and "is an admin account" in page and "Watching here" in page
    assert "Select Profile" in page
    assert "is an admin account" not in site.bob.get("/account").data.decode()


# Pictures


def _photo(tmp_path, size="800x600"):
    """A JPEG with an Exif block saying where it was taken, as a phone's would."""
    plain = tmp_path / "plain.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=blue:size={size}", "-frames:v", "1", str(plain)], check=True)
    data = plain.read_bytes()
    exif = b"Exif\x00\x00GPSLatitude 40.1792 GPSLongitude 44.4991"
    segment = b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif
    return data[:2] + segment + data[2:]


def _dimensions(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout  # fmt: skip
    stream = json.loads(out)["streams"][0]
    return stream["width"], stream["height"]


@needs_ffmpeg
def test_a_picture_is_a_fresh_square_without_the_photos_metadata(site, tmp_path):
    from io import BytesIO

    bobs = profile_id(site, "bob")
    photo = _photo(tmp_path)
    assert b"GPSLatitude" in photo
    sent = site.bob.post(f"/profiles/{bobs}", data={"name": "bob", "picture": (BytesIO(photo), "IMG_0001.jpg")},
                         content_type="multipart/form-data")  # fmt: skip
    assert sent.status_code == 302
    with site.app_context():
        name = get_db().get(Profile, bobs).picture
    stored = Path(site.config["DATA_DIR"]) / "avatars" / name
    assert re.fullmatch(rf"{bobs}-[0-9a-f]{{16}}\.jpg", name)
    assert _dimensions(stored) == (512, 512)
    assert b"GPS" not in stored.read_bytes() and b"Exif" not in stored.read_bytes()
    # Shown on the account's own pages, served to it and to admins, and to nobody else.
    url = f"/profiles/{bobs}/picture/{name}"
    assert url in site.bob.get("/").data.decode()
    assert site.bob.get(url).status_code == 200 and site.alice.get(url).status_code == 200
    signup(site.test_client(), "carol")
    assert new_client(site, "carol").get(url).status_code == 404
    assert site.test_client().get(url).status_code == 404
    assert site.bob.get(f"/profiles/{bobs}/picture/{bobs}-0000000000000000.jpg").status_code == 404
    # A new one replaces it, file and all; Remove takes it away.
    site.bob.post(f"/profiles/{bobs}", data={"name": "bob", "picture": (BytesIO(_photo(tmp_path, "300x900")), "b.png")},
                  content_type="multipart/form-data")  # fmt: skip
    assert not stored.exists()
    site.bob.post(f"/profiles/{bobs}", data={"name": "bob", "remove_picture": "1"})
    with site.app_context():
        assert get_db().get(Profile, bobs).picture is None
    assert list((Path(site.config["DATA_DIR"]) / "avatars").glob("*.jpg")) == []


@needs_ffmpeg
def test_what_isnt_a_picture_is_refused(site):
    from io import BytesIO

    bobs = profile_id(site, "bob")
    for data in (b"not an image at all", b"#EXTM3U\n#EXTINF:1,\nhttp://example.com/x.ts\n", b"\xff\xd8\xff\xe0broken"):
        sent = site.bob.post(f"/profiles/{bobs}", data={"name": "Robert", "picture": (BytesIO(data), "x.jpg")},
                             content_type="multipart/form-data")  # fmt: skip
        assert sent.status_code == 400 and "isn’t a picture Sanjuro can read" in sent.data.decode()
        assert 'value="Robert"' in sent.data.decode()  # what was typed stays
    with site.app_context():
        found = get_db().get(Profile, bobs)
        assert (found.name, found.picture) == ("bob", None)
    big = site.bob.post(f"/profiles/{bobs}", data={"name": "bob", "picture": (BytesIO(b"\xff\xd8\xff" + b"0" * (10 * 1024 * 1024)), "x.jpg")},
                        content_type="multipart/form-data")  # fmt: skip
    assert big.status_code == 400


# The API


def _token(client, name):
    return client.post("/api/v1/session", json={"identifier": email_of(name), "password": PASSWORD}).json


def test_the_api_picks_a_profile_before_anything_else(site):
    client = site.test_client()
    signed = _token(client, "bob")
    assert signed["profile"]["name"] == "bob"  # one profile: on it already
    add_profile(site.bob, "Mari")
    bobs, mari = [pid for pid, _name in profiles_of(site, "bob")]
    signed = _token(client, "bob")
    assert signed["profile"] is None
    headers = {"Authorization": f"Bearer {signed['token']}"}
    blocked = client.get("/api/v1/home", headers=headers)
    assert blocked.status_code == 409 and blocked.json["error"] == "profile_required"
    listed = client.get("/api/v1/profiles", headers=headers).json
    assert [p["name"] for p in listed["profiles"]] == ["bob", "Mari"] and listed["current"] is None
    assert client.put("/api/v1/session/profile", json={"profile": profile_id(site, "alice")}, headers=headers).status_code == 404
    assert client.put("/api/v1/session/profile", json={"profile": "1"}, headers=headers).status_code == 400
    chosen = client.put("/api/v1/session/profile", json={"profile": mari}, headers=headers)
    assert chosen.status_code == 200 and chosen.json["profile"]["name"] == "Mari"
    assert client.get("/api/v1/home", headers=headers).status_code == 200
    assert client.get("/api/v1/profiles", headers=headers).json["current"] == mari
    assert client.get("/api/v1/profiles").status_code == 401
    assert bobs


# Upgrading


# Backups


def test_profiles_go_with_their_accounts_in_a_backup(make_app, tmp_path):
    source = make_app()
    signup(source.test_client(), "alice")
    signup(source.test_client(), "bob")
    grant_to_role(source, "user", "video.view")
    bob = new_client(source, "bob")
    add_profile(bob, "Mari", color="#3b6f72")
    with source.app_context(), write_transaction() as db:
        film = add_video(db, "Ikiru.mp4", "Ikiru").id
        mari = db.scalar(select(Profile.id).where(Profile.name == "Mari"))
        db.add(WatchProgress(profile_id=mari, video_id=film, position_s=42, completed=False, updated_at=db.get(Profile, mari).created_at))
    path = make_backup(source, tmp_path)
    with zipfile.ZipFile(path) as zf:
        users = json.loads(zf.read("users.json"))
        history = json.loads(zf.read("watch_history.json"))
    bobs_entry = next(u for u in users if u["email"] == "bob@example.com")
    assert [p["name"] for p in bobs_entry["profiles"]] == ["bob", "Mari"] and bobs_entry["profiles"][1]["color"] == "#3b6f72"
    assert [(h["email"], h["profile"]) for h in history] == [("bob@example.com", "Mari")]

    target = make_app()
    signup(target.test_client(), "zed")
    with target.app_context(), write_transaction() as db:
        add_video(db, "Ikiru.mp4", "Ikiru")  # the same file, so its history has somewhere to go
    done = restore(target, path)
    assert {t: n for _k, n, t in done["users"]["chips"]} == {"accounts": 2, "profiles": 3}
    assert [n for _p, n in profiles_of(target, "bob")] == ["bob", "Mari"]
    with target.app_context():
        db = get_db()
        mari_here = db.scalar(select(Profile).where(Profile.name == "Mari"))
        assert mari_here.color == "#3b6f72"
        assert db.scalar(select(WatchProgress.position_s).where(WatchProgress.profile_id == mari_here.id)) == 42
        assert db.scalar(select(User.id).where(User.email == "zed@example.com")) is None
    # Again: the same accounts and profiles, none twice.
    restore(target, path)
    assert [n for _p, n in profiles_of(target, "bob")] == ["bob", "Mari"]


def test_history_for_a_missing_profile_goes_to_the_accounts_first(site, tmp_path):
    from .test_backup import edit_backup

    add_profile(site.bob, "Mari")
    with site.app_context(), write_transaction() as db:
        film = site.film
        mari = db.scalar(select(Profile.id).where(Profile.name == "Mari"))
        db.add(WatchProgress(profile_id=mari, video_id=film, position_s=99, completed=False, updated_at=utcnow()))

    def without_mari(name, data):
        if name == "users.json":
            for entry in data:
                entry["profiles"] = [p for p in entry.get("profiles") or [] if p["name"] != "Mari"]
        return data

    path = edit_backup(make_backup(site, tmp_path), tmp_path / "edited.zip", without_mari)
    restore(site, path)
    with site.app_context():
        rows = get_db().execute(select(WatchProgress.profile_id, WatchProgress.position_s)).all()
    assert rows == [(profile_id(site, "bob"), 99)]


# Reads


def test_profile_reads_are_seeks(site):
    with site.app_context():
        db = get_db()
        for sql in (
            "SELECT * FROM profiles WHERE account_id = 1 ORDER BY id",
            "SELECT id FROM profiles WHERE account_id = 1 ORDER BY id LIMIT 2",
            "SELECT min(id) FROM profiles WHERE account_id = 1",
            "SELECT count(*) FROM profiles WHERE account_id = 1",
            "SELECT * FROM profiles WHERE account_id = 1 AND name = 'bob'",
            "SELECT * FROM profiles WHERE account_id IN (1, 2) ORDER BY account_id, id",
            "SELECT owner_id, count(*) FROM collections WHERE owner_id IN (1, 2) AND purpose IS NULL GROUP BY owner_id",
            "SELECT id FROM collections WHERE owner_id IN (1, 2)",
            "UPDATE sessions SET profile_id = 1 WHERE token_hash = 'x'",
            "SELECT s.*, p.* FROM sessions s LEFT JOIN profiles p ON p.id = s.profile_id WHERE s.token_hash = 'x'",
            "SELECT 1 FROM sessions WHERE profile_id = 1",
        ):
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (sql, steps)


def test_a_page_reads_profiles_a_fixed_number_of_times(site):
    """The account menu counts profiles once a page, however many it shows."""
    from sqlalchemy import event

    from sanjuro.db import engine

    def statements(client, url):
        seen = []
        with site.app_context():
            bind = engine()

            def count(_conn, _cursor, statement, *_args):
                if "profiles" in statement:
                    seen.append(statement)

            event.listen(bind, "before_cursor_execute", count)
            try:
                assert client.get(url).status_code == 200
            finally:
                event.remove(bind, "before_cursor_execute", count)
        return len(seen)

    before = {url: statements(site.bob, url) for url in ("/", "/profiles", "/account")}
    for name in ("Mari", "Tigran", "Lilit"):
        add_profile(site.bob, name)
    after = {url: statements(site.bob, url) for url in ("/", "/profiles", "/account")}
    assert after == before


def test_a_tiles_letter_stays_in_the_middle(site):
    # Chromium gives the space after the hidden pencil a row of its own. Centering the rows together, not only what's
    # in them, keeps the letter in the middle.
    css = (Path(site.static_folder) / "css" / "app.css").read_text()
    tile = re.search(r"^\.pf-av \{(.*)\}$", css, re.MULTILINE).group(1)
    assert "place-content: center;" in tile and "place-items: center;" in tile
