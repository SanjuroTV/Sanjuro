"""Choosing the videos' folder on a server with a helper that mounts drives (web/videos_folder.py, helper.py), against a stand-in for it."""

import json
import re
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import pytest

from sanjuro import channel, helper, welcome
from sanjuro.auth.accounts import create_account
from sanjuro.db import engine, write_transaction
from sanjuro.library import scanning, watch
from sanjuro.models import User, utcnow
from sanjuro.web import library_nav, videos_folder
from sqlalchemy.orm import Session

from .conftest import PASSWORD, login
from .helper_stand_in import MOVIES, SHARED, UNREADABLE, StandIn, serve
from .test_backup import make_backup, source  # noqa: F401  (`source` is a fixture)
from .test_scan import put
from .test_welcome import admin, finish_sign_in, goes, join, server, text, upload  # noqa: F401  (`server` is a fixture)

PLACE = MOVIES["id"]


@pytest.fixture
def helped(server, monkeypatch):  # noqa: F811
    """`helped(*drives, files=(...), mounted=(...))`: a new server with a helper. Gives `(app, the stand-in)`."""

    def make(*drives, files=("A Film (2001).mp4",), **more):
        app = server(*files, HELPER="/nowhere")
        there = StandIn(*drives, content=app.content, **more)

        def ask(question, *, within=None, **given):
            answer = json.loads(json.dumps(there.ask(question, **given)))
            if not answer.pop("ok"):
                raise helper.Problem(answer["why"])
            return answer

        monkeypatch.setattr(helper, "ask", ask)
        return app, there

    return make


def choose(client, place=PLACE, folder="Films"):
    return client.post("/videos-folder/in", data={"place": place, "use": folder})


def set_up(app, client=None):
    if client is None:
        client = app.test_client()
        admin(client)
    client.post("/videos-folder/mount", data={"place": PLACE, "read_only": "1"})
    choose(client)
    join(client)
    client.post("/welcome/done")
    return client


# --- Welcome -------------------------------------------------------------------------------------------------------


def test_the_setup_goes_no_further_without_a_folder(helped):
    app, there = helped(MOVIES)
    client = app.test_client()
    assert "say where your videos are" in text(client.get("/welcome"))
    assert goes(admin(client)) == "/welcome/next"
    for path in ("/welcome/next", "/welcome/accounts", "/welcome/plugins"):
        assert goes(client.get(path)) == "/videos-folder", path
    assert goes(client.post("/welcome/done")) == "/videos-folder"
    page = text(client.get("/videos-folder"))
    assert "Not mounted yet" in page and "USB drive, 4 TB" in page and "On the Raspberry Pi" in page and "9.8 GB free" in page and ">Mounted<" not in page

    page = text(client.get(f"/videos-folder/mount?place={PLACE}"))
    assert "Mount Movies?" in page and "/media/Movies" in page and re.search(r'name="read_only" value="1" checked', page)
    assert goes(client.post("/videos-folder/mount", data={"place": PLACE, "read_only": "1"})) == "/videos-folder/in?place=drive:0f0e-0d0c"
    assert there.asked[-1] == ("mount", {"place": PLACE, "read_only": True})
    page = text(client.get(f"/videos-folder/in?place={PLACE}"))
    assert "Which folder on Movies?" in page and "All of Movies" in page and 'aria-label="Open Series"' in page
    page = text(client.get(f"/videos-folder/in?place={PLACE}&folder=Series"))
    assert "/media/Movies/Series" in page and "All of Series" in page and "Drama" in page

    assert goes(choose(client)) == "/welcome/next"
    assert there.chosen[:2] == (PLACE, "Films")
    assert goes(client.get("/welcome/next")) == "/welcome/accounts"
    assert goes(join(client)) == "/welcome/ready"
    page = text(client.get("/welcome/ready"))
    assert "You’re all set" in page and "Your time zone is" in page


def test_unchecked_it_is_not_read_only(helped):
    app, there = helped(MOVIES)
    client = app.test_client()
    admin(client)
    client.post("/videos-folder/mount", data={"place": PLACE})
    assert there.asked[-1] == ("mount", {"place": PLACE, "read_only": False})


def test_nothing_is_shown_before_the_admin_account_or_to_anyone_else(helped):
    app, there = helped(MOVIES)
    stranger = app.test_client()
    paths = ("/videos-folder", f"/videos-folder/mount?place={PLACE}", f"/videos-folder/in?place={PLACE}", "/library/videos-folder", "/welcome/time-zone")
    for path in paths:
        assert goes(stranger.get(path)) == "/welcome", path
    set_up(app)
    before = len(there.asked)
    for path in paths:
        assert stranger.get(path).status_code in (302, 401, 403), path
    for path in ("/videos-folder/mount", "/videos-folder/in", "/library/videos-folder/read-only"):
        assert stranger.post(path, data={"place": PLACE, "use": ""}).status_code in (302, 401, 403), path
    assert len(there.asked) == before


def test_without_a_helper_none_of_it_exists(server):  # noqa: F811
    app = server("A Film (2001).mp4")
    client = app.test_client()
    admin(client)
    assert goes(client.get("/welcome/next")) == "/welcome/accounts"
    join(client)
    assert "time zone" not in text(client.get("/welcome/ready"))
    client.post("/welcome/done")
    for path in ("/videos-folder", "/videos-folder/in", "/library/videos-folder"):
        assert client.get(path).status_code == 404, path
    page = text(client.get("/library"))
    assert "Videos folder" not in page and "vf-notice" not in page


@pytest.mark.parametrize("drives, mounted, says", [
    ((), (), "Connect the drive with your videos"),
    ((UNREADABLE,), (), "Sanjuro can’t read this drive"),
    ((UNREADABLE, MOVIES), (SHARED,), "/mnt/shared, on another computer"),
])  # fmt: skip
def test_what_the_first_page_shows(helped, drives, mounted, says):
    app, _there = helped(*drives, mounted=mounted)
    client = app.test_client()
    admin(client)
    page = text(client.get("/videos-folder"))
    assert says in page and "data-welcome-live=" in page


def test_the_page_changes_when_something_is_connected(helped):
    app, there = helped()
    client = app.test_client()
    admin(client)
    live = lambda: re.search(r'data-welcome-live="(\w+)"', text(client.get("/videos-folder")))[1]  # noqa: E731
    first = live()
    assert live() == first
    there.waiting.append(dict(MOVIES))
    assert live() != first


@pytest.mark.parametrize("why, says", [
    ("damaged", "Movies can’t be mounted"), ("busy", "Movies is being used"), ("slow", "took too long"), ("failed", "That didn’t work"), ("away", "doesn’t answer"),
])  # fmt: skip
def test_a_drive_that_is_not_mounted_says_why(helped, why, says):
    app, there = helped(MOVIES)
    client = app.test_client()
    admin(client)
    there.fails["mount"] = why
    response = client.post("/videos-folder/mount", data={"place": PLACE, "read_only": "1"})
    assert response.status_code == 409 and says in text(response)


def test_a_helper_that_fails_before_the_drive_is_known(helped):
    app, there = helped(MOVIES)
    client = app.test_client()
    admin(client)
    there.fails["places"] = "failed"
    for path in ("/videos-folder", f"/videos-folder/mount?place={PLACE}", f"/videos-folder/in?place={PLACE}"):
        response = client.get(path)
        assert response.status_code == 409 and "That didn’t work" in text(response), path


@pytest.mark.parametrize("more, says, form", [
    ({"only_read": True, "format": "ntfs"}, "a Windows computer", False), ({"only_read": True, "format": "hfsplus"}, "formatted for a Mac", False),
    ({"theirs": True}, "a line in /etc/fstab already", False), ({"unclean": True}, "wasn’t unmounted cleanly", True),
])  # fmt: skip
def test_what_is_known_about_a_drive_is_said_first(helped, more, says, form):
    app, _there = helped({**MOVIES, **more})
    client = app.test_client()
    admin(client)
    page = text(client.get(f"/videos-folder/mount?place={PLACE}"))
    assert says in page and ('name="read_only"' in page) is form


def test_a_closed_folder_and_a_drive_that_is_pulled_out(helped):
    app, there = helped(MOVIES)
    client = app.test_client()
    admin(client)
    client.post("/videos-folder/mount", data={"place": PLACE, "read_only": "1"})
    there.closed.add("Films")
    assert "isn’t allowed to open it" in text(client.get(f"/videos-folder/in?place={PLACE}"))
    response = choose(client)
    assert response.status_code == 409 and "/media/Movies/Films" in text(response) and "Sanjuro can’t open this folder" in text(response)
    there.mounted = []
    for response in (client.get(f"/videos-folder/in?place={PLACE}"), choose(client)):
        assert response.status_code == 404 and "The drive was unplugged" in text(response) and 'data-welcome-live="gone"' in text(response)
    there.power = "low"
    assert "doesn’t get enough power" in text(choose(client))
    assert there.chosen is None and goes(client.get("/welcome/next")) == "/videos-folder"


def test_the_card(helped):
    app, there = helped()
    client = app.test_client()
    admin(client)
    page = text(client.get("/videos-folder/in?place=card"))
    assert "Which folder on the memory card?" in page and "/srv/videos" in page and "All of" not in page
    assert goes(choose(client, "card", "srv/videos")) == "/welcome/next"
    assert there.chosen[2]["at"] == "/srv/videos"


# --- Scans ---------------------------------------------------------------------------------------------------------


def test_no_scan_starts_until_a_folder_is_chosen(helped, monkeypatch):
    app, there = helped(MOVIES)
    client = app.test_client()
    admin(client)
    with app.app_context():
        assert watch.turn(app)[0] == "waiting for the setup" and scanning.last_run() is None
        with Session(engine()) as read:
            assert not welcome.may_scan(read)
    set_up(app, client)
    with app.app_context():
        assert scanning.last_run().trigger == "manual"
        there.fails["places"] = "away"  # a helper that doesn't answer doesn't stop a server that's set up
        app.extensions.pop(helper.CHOSEN)
        with Session(engine()) as read:
            assert welcome.may_scan(read)


def test_a_restore_waits_for_the_folder_too(helped, source, tmp_path):  # noqa: F811
    app, there = helped(MOVIES, files=())
    client = app.test_client()
    upload(client, make_backup(source, tmp_path))
    progress = goes(client.post("/welcome/restore/start"))
    assert goes(client.get(progress)) == "/welcome/sign-in"
    with app.app_context():
        assert scanning.last_run() is None
    finish_sign_in(client, "alice")
    assert goes(client.get("/welcome/next")) == "/videos-folder" and goes(client.get("/welcome/restored")) == "/videos-folder"
    put(app.content, "Films/One (2001).mp4")
    client.post("/videos-folder/mount", data={"place": PLACE, "read_only": "1"})
    client.set_cookie("tz", "Europe%2FParis")
    assert goes(choose(client)) == "/welcome/restored"
    page = text(client.get("/welcome/restored"))
    assert "Your time zone is <b>Paris</b>" in page and 'href="/welcome/time-zone"' in page
    assert goes(client.post("/welcome/time-zone", data={"zone": "Asia/Tokyo"})) == "/welcome/next"
    assert "<b>Tokyo</b>" in text(client.get("/welcome/restored"))
    with app.app_context():
        assert scanning.last_run() is not None


def test_an_unplugged_drive_is_named_and_nothing_goes_missing(helped):
    app, there = helped(MOVIES)
    set_up(app)
    there.unplug()
    with app.app_context():
        with pytest.raises(scanning.NoFolder, match="The drive with your videos isn’t connected"):
            scanning.start(app, None)
        there.plug()
        assert scanning.start(app, None)


# --- Later ---------------------------------------------------------------------------------------------------------


def test_library_has_the_folder_and_the_read_only_switch(helped):
    app, there = helped(MOVIES)
    client = set_up(app)
    page = text(client.get("/library/videos-folder"))
    assert "/media/Movies/Films" in page and "On Movies, a USB drive, 4 TB, 1.2 TB free" in page
    assert re.search(r'name="read_only" value="1" checked', page) and 'href="/library/videos-folder"' in text(client.get("/library"))
    client.post("/library/videos-folder/read-only", data={"place": PLACE})
    page = text(client.get("/library/videos-folder"))
    assert "The drive can be written to now." in page and "over SSH" in page and there.mounted[0]["read_only"] is False
    there.fails["mount"] = "busy"
    client.post("/library/videos-folder/read-only", data={"place": PLACE, "read_only": "1"})
    assert "still using the drive" in text(client.get("/library/videos-folder"))


def test_another_folder_is_scanned_at_once(helped):
    app, there = helped(MOVIES)
    client = set_up(app)
    page = text(client.get(f"/videos-folder/in?place={PLACE}"))
    assert "leave the library" in page and "kept for 30 days" in page
    with app.app_context():
        before = scanning.last_run().id
    assert goes(choose(client, folder="Series/Drama")) == "/library/videos-folder"
    with app.app_context():
        assert scanning.last_run().id > before


def test_overview_and_the_video_say_that_the_drive_is_away(helped):
    app, there = helped(MOVIES, UNREADABLE)
    client = set_up(app)
    with app.app_context():
        from sanjuro.models import Video
        from sanjuro.public_ids import encode

        with Session(engine()) as read:
            film = encode("video", read.query(Video).one().id)
    before = len(there.asked)
    session = client.post("/api/v1/session", json={"identifier": "maya@example.com", "password": PASSWORD}).json["token"]
    unavailable = lambda: app.test_client().get(f"/api/v1/videos/{film}", headers={"Authorization": f"Bearer {session}"}).json["unavailable"]  # noqa: E731
    assert unavailable() is None
    assert "data-player" in text(client.get(f"/watch/{film}")) and len(there.asked) == before  # nothing's asked while the file is there
    assert "vf-notice" not in text(client.get("/library"))
    there.unplug()
    there.power = "low"
    page = text(client.get("/library"))
    assert "The drive with your videos isn’t connected." in page and "The Raspberry Pi doesn’t get enough power." in page
    page = text(client.get(f"/watch/{film}"))
    assert "The drive with this video isn’t connected" in page and "data-player" not in page
    assert unavailable() == "drive"
    page = text(client.get("/library/videos-folder"))
    assert "Movies isn’t connected" in page and "500 GB" not in page  # another drive isn't taken for it
    there.fails["places"] = "away"
    for path in ("/library", "/library/videos-folder", f"/watch/{film}"):
        assert client.get(path).status_code == 200, path


def test_open_pages_hear_when_the_drive_is_back(helped):
    app, there = helped(MOVIES, UNREADABLE)
    client = set_up(app)
    session = client.post("/api/v1/session", json={"identifier": "maya@example.com", "password": PASSWORD}).json["token"]
    api = lambda: app.test_client().get(f"/api/v1/videos/{film}/away", headers={"Authorization": f"Bearer {session}"}).json  # noqa: E731
    film = re.search(r'/watch/([^"?]+)', text(client.get("/movies"))).group(1)
    page = text(client.get(f"/watch/{film}"))
    assert f'data-away-url="/watch/{film}/away"' in page and "data-vp-away hidden" in page and "js/away.js" not in page
    before = len(there.asked)
    assert client.get(f"/watch/{film}/away").status_code == 204 and len(there.asked) == before
    there.unplug()
    assert api() == {"away": "drive"}
    answer = client.get(f"/watch/{film}/away")
    assert answer.status_code == 200 and "The drive with this video isn’t connected" in text(answer) and "<html" not in text(answer)
    page = text(client.get(f"/watch/{film}"))
    assert f'data-away="/watch/{film}/away"' in page and "js/away.js" in page
    assert 'data-away="/library/videos-folder/away"' in text(client.get("/library"))
    assert client.get("/library/videos-folder/away").status_code == 200
    there.plug()
    assert api() == {"away": None}
    assert client.get(f"/watch/{film}/away").status_code == 204 and client.get("/library/videos-folder/away").status_code == 204
    there.unplug()
    there.fails["places"] = "away"  # not knowing isn't the same as back
    assert client.get("/library/videos-folder/away").status_code == 200
    assert "isn’t there right now" in text(client.get(f"/watch/{film}/away"))
    stranger = app.test_client()
    for path in (f"/watch/{film}/away", f"/api/v1/videos/{film}/away", "/library/videos-folder/away"):
        assert stranger.get(path).status_code in (302, 401, 403), path


def test_without_a_helper_a_video_whose_file_went_away_says_so(server):  # noqa: F811
    app = server("A Film (2001).mp4")
    client = app.test_client()
    admin(client)
    join(client)
    client.post("/welcome/done")
    film = re.search(r'/watch/([^"?]+)', text(client.get("/movies"))).group(1)
    assert client.get(f"/watch/{film}/away").status_code == 204
    next(app.content.rglob("*.mp4")).unlink()
    answer = client.get(f"/watch/{film}/away")
    assert answer.status_code == 200 and "This video’s file isn’t there right now" in text(answer) and "It plays again once it’s back." in text(answer)


def test_a_backup_is_suggested_after_a_month(helped):
    app, there = helped(MOVIES)
    client = set_up(app)
    assert "no backup from the last month" not in text(client.get("/library"))
    with app.app_context(), write_transaction() as db:
        db.query(User).one().created_at = utcnow() - timedelta(days=40)
    # It goes by the server's age, so an admin who's new here is told too.
    with app.app_context():
        create_account("ben@example.com", PASSWORD, "ben")
    assert app.test_cli_runner().invoke(args=["users", "set-role", "ben", "admin"]).exit_code == 0
    client = app.test_client()
    login(client, "ben")
    page = text(client.get("/library"))
    assert "There’s no backup from the last month." in page and "cards wear out" in page


# --- The time zone ---------------------------------------------------------------------------------------------------


def test_the_browsers_zone_is_used_when_nobody_set_one(helped, monkeypatch):
    changed = []
    monkeypatch.setattr(helper, "_zone_changed", lambda: changed.append(1))
    app, there = helped(MOVIES)
    client = app.test_client()
    client.set_cookie("tz", "Europe%2FParis")  # as js/welcome.js does
    admin(client)
    client.post("/videos-folder/mount", data={"place": PLACE, "read_only": "1"})
    choose(client)
    assert there.zone_name == "Europe/Paris" and changed
    join(client)
    assert "Your time zone is <b>Paris</b>" in text(client.get("/welcome/ready"))
    page = text(client.get("/welcome/time-zone"))
    assert '<option value="Europe/Paris" selected>Paris</option>' in page and ">Los Angeles</option>" in page
    assert goes(client.post("/welcome/time-zone", data={"zone": "Asia/Tokyo"})) == "/welcome/next" and there.zone_name == "Asia/Tokyo"
    assert client.post("/welcome/time-zone", data={"zone": "Mars"}).status_code == 400
    # One that was set, in Imager say, stays.
    choose(client)
    assert there.zone_name == "Asia/Tokyo"


def test_background_work_goes_by_the_new_zone(app, monkeypatch):
    done = []
    monkeypatch.setattr(time, "tzset", lambda: done.append("tzset"))
    monkeypatch.setattr("sanjuro.background.wake_all", lambda: done.append("woken"))
    monkeypatch.delenv("TZ", raising=False)
    with app.app_context():
        channel.tell("zone")
    assert done == ["tzset", "woken"]


# --- The socket -------------------------------------------------------------------------------------------------------


def test_asking_over_the_socket(make_app):
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path = str(Path(folder) / "s")
        app = make_app(HELPER=path)
        with app.app_context():
            with pytest.raises(helper.Problem, match="away"):
                helper.places()
            assert helper.glance() is None and helper.folder_chosen() is None
            there = StandIn(MOVIES)
            listening = serve(path, there)
            try:
                assert helper.places()["not_mounted"][0]["name"] == "Movies"
                assert helper.folder_chosen() is False
                with pytest.raises(helper.Problem, match="gone"):
                    helper.ask("folders", place="drive:nothing", folder="")
            finally:
                listening.shutdown()
                listening.server_close()


@pytest.mark.parametrize("size, shown", [(4 * 10**12, "4 TB"), (1000204886016, "1 TB"), (983 * 10**9, "983 GB"), (98 * 10**8, "9.8 GB"), (999.9 * 10**9, "1 TB"), (0, "0 MB")])
def test_sizes_as_they_are_sold(size, shown):
    assert videos_folder.room(size) == shown


def test_the_menu_item_is_first_under_server(app):
    with app.app_context():
        assert "videos-folder" not in [i.key for i in library_nav._groups()[-1][1]]
        app.config["HELPER"] = "/nowhere"
        assert library_nav._groups()[-1][1][0].key == "videos-folder"
