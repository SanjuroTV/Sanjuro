"""Setting up a new server (web/welcome.py): a new library or a backup's restore, who can join, and what's shown after."""

import io
import json
import os
import re
import zipfile

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session
from werkzeug.datastructures import FileStorage

from sanjuro import runs, welcome
from sanjuro.auth.accounts import SignupClosed, create_account, create_admin
from sanjuro.backup import jobs
from sanjuro.backup import replace as replacing
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import meta, scanning, watch
from sanjuro.library.scan import FULL_SCAN_AT
from sanjuro.models import BackupRun, MediaFile, Profile, Role, ScanRun, Setting, User, Video, utcnow
from sanjuro.settings import SIGNUP_ENABLED, get_setting, set_setting

from .conftest import PASSWORD, email_of, login, logout, new_client, revoke_from_role, signup
from .library_helpers import add_video
from .test_backup import FILES, make_backup, source  # noqa: F401  (`source` is a fixture)
from .test_plugin_directory import URL, Published, listing
from .test_scan import Probe, put

ZIP = {"content_type": "multipart/form-data"}


@pytest.fixture
def server(make_app, tmp_path):
    """Makes a new server with these files in its media folder (None: no such folder)."""

    def make(*files, **config):
        content = tmp_path / f"content{len(list(tmp_path.glob('content*')))}"
        if files != (None,):
            content.mkdir()
            for name in files:
                put(content, name)
        listed = {"OUTSIDE_TRANSPORT": Published(listing()), "PLUGIN_DIRECTORY": URL}  # it suggests nothing
        app = make_app(
            CONTENT_DIR=str(content), LIBRARY_PROBE=Probe(), LIBRARY_THUMBNAILER=lambda *args: None, JOB_RUNNER="inline", **(listed | config)
        )
        app.content = content
        return app

    return make


def text(response):
    return re.sub(r"\s+", " ", response.data.decode())


def goes(response):
    assert response.status_code == 302, response.status_code
    return response.headers["Location"]


def upload(client, path, name="nas.zip"):
    return client.post("/welcome/restore", data={"file": (io.BytesIO(path.read_bytes()), name)}, **ZIP)


def restored(client, path):
    """Upload and restore, up to where the sign-in is offered."""
    assert goes(upload(client, path)) == "/welcome/restore/review"
    progress = goes(client.post("/welcome/restore/start"))
    assert progress.startswith("/welcome/restoring/")
    assert goes(client.get(progress)) == "/welcome/sign-in"


def count(app, column):
    with app.app_context():
        return get_db().scalar(select(func.count(column)))


def admin(client, name="maya"):
    """Make the first account, and go no further."""
    return client.post("/welcome/account", data={"email": f"{name}@example.com", "name": name, "password": PASSWORD})


def finish_sign_in(client, name):
    return client.post("/welcome/sign-in", data={"identifier": f"{name}@example.com", "password": PASSWORD})


def set_up_new(app, mode="open"):
    client = app.test_client()
    assert goes(admin(client)) == "/welcome/next"
    assert goes(client.get("/welcome/next")) == "/welcome/accounts"
    assert goes(join(client, mode)) == "/welcome/ready"
    return client


def join(client, mode="open"):
    """Say who can join, and pass the plugins, of which there are none to suggest (tests/test_welcome_plugins.py has some)."""
    assert goes(client.post("/welcome/accounts", data={"mode": mode})) == "/welcome/plugins"
    return client.get("/welcome/plugins")


# --- Nothing else until it's done

EVERYTHING = ("/", "/login", "/signup", "/signup/name", "/profiles", "/account", "/search?q=a", "/library", "/admin/backup", "/watch/1", "/media/1", "/nowhere")


def test_nothing_works_before_there_is_an_account(server):
    app = server()
    client = app.test_client()
    for path in EVERYTHING:
        assert goes(client.get(path)) == "/welcome", path
    for path in ("/login", "/signup", "/logout"):
        assert goes(client.post(path, data={"email": "a@example.com", "password": PASSWORD})) == "/welcome", path
    for path in ("/welcome/sign-in", "/welcome/next", "/welcome/accounts", "/welcome/ready", "/welcome/restored"):
        assert goes(client.get(path)) == "/welcome", path
    assert count(app, User.id) == 0
    assert client.get("/static/css/welcome.css").status_code == 200
    page = text(client.get("/welcome"))
    assert "Set up a new library" in page
    assert 'href="/welcome/account"' in page and 'href="/welcome/restore"' in page
    assert "theater-day.jpg" in page and "theater-night.jpg" in page and "<script" not in page


def test_nothing_works_until_the_admin_is_done(server):
    app = server()
    client, stranger = app.test_client(), app.test_client()
    admin(client)
    for path in (*EVERYTHING, "/welcome", "/welcome/account", "/welcome/restore"):
        assert goes(client.get(path)) == "/welcome/next", path
        assert goes(stranger.get(path)) == "/welcome/sign-in", path
    data = {"email": "ben@example.com", "name": "ben", "password": PASSWORD}
    for path in ("/signup", "/welcome/account"):
        assert goes(stranger.post(path, data=data)) == "/welcome/sign-in"
    assert goes(login(stranger, "maya")) == "/welcome/sign-in"
    assert count(app, User.id) == 1
    client.post("/welcome/done")
    assert client.get("/").status_code == 200 and stranger.get("/login").status_code == 200
    assert goes(signup(stranger, "ben")) == "/"
    assert goes(app.test_client().get("/welcome/sign-in")) == "/login"


def test_only_the_welcome_flow_makes_the_first_account(server, monkeypatch):
    """Signing up never makes an admin, even if it could be reached on a server without accounts."""
    app = server()
    client = app.test_client()
    data = {"email": "maya@example.com", "name": "maya", "password": PASSWORD}
    with app.app_context(), pytest.raises(SignupClosed):
        create_account(data["email"], PASSWORD)
    with monkeypatch.context() as patched:
        patched.setattr(welcome, "unfinished", lambda: None)  # as if there were no gate
        assert client.post("/signup", data=data).status_code == 403
    assert count(app, User.id) == 0
    admin(client)
    with app.app_context(), pytest.raises(SignupClosed):
        create_admin("ben@example.com", PASSWORD)
    client.post("/welcome/done")
    signup(app.test_client(), "ben")
    with app.app_context():
        assert [u.role.name for u in get_db().scalars(select(User).order_by(User.id))] == ["admin", "user"]


def test_the_api_waits_too(server):
    app = server()
    client = app.test_client()
    credentials = {"identifier": "maya@example.com", "password": PASSWORD}
    for step in (lambda: None, lambda: admin(client)):
        step()
        assert client.get("/api/v1/server").json["setup"] is True
        for response in (client.get("/api/v1/home"), client.post("/api/v1/session", json=credentials)):
            assert response.status_code == 503 and response.json["error"] == "setup"
    client.post("/welcome/done")
    assert client.get("/api/v1/server").json["setup"] is False
    assert app.test_client().post("/api/v1/session", json=credentials).status_code == 200


def test_a_server_that_is_set_up_reads_nothing_for_it(server, monkeypatch):
    app = server()
    client = set_up_new(app)
    client.post("/welcome/done")
    client.get("/")

    def read(db):
        raise AssertionError("read again")

    monkeypatch.setattr(welcome, "pending", read)
    assert client.get("/").status_code == 200


def test_only_an_admin_can_go_on(server):
    app = server()
    admin(app.test_client())
    with app.app_context():
        with write_transaction() as db:
            set_setting(db, SIGNUP_ENABLED, "true")
        create_account("ben@example.com", PASSWORD, "ben")
    client = app.test_client()
    page = text(client.get("/welcome/sign-in"))
    assert "Finish setting up" in page and "Create account" not in page
    assert "isn’t an admin" in text(finish_sign_in(client, "ben"))
    assert "Invalid email or password" in text(finish_sign_in(client, "nobody"))
    assert goes(client.get("/")) == "/welcome/sign-in"  # nobody was signed in
    assert goes(finish_sign_in(client, "maya")) == "/welcome/next"


def test_the_pages_before_setup_close_once_there_is_an_account(server):
    app = server()
    stranger = app.test_client()
    signup(app.test_client(), "maya")
    for path in ("/welcome", "/welcome/account", "/welcome/account/name", "/welcome/restore", "/welcome/restore/review"):
        assert goes(stranger.get(path)) == "/login"
    for path in ("/welcome/restore", "/welcome/restore/start", "/welcome/restore/unlock", "/welcome/restore/discard"):
        assert goes(stranger.post(path)) == "/login"
    assert stranger.get("/welcome/restoring/1").status_code == 404
    assert "Sign in" in text(stranger.get("/login"))


def test_the_pages_after_setup_are_the_admins(server):
    app = server()
    signup(app.test_client(), "maya")
    signup(app.test_client(), "ben")
    ben, stranger = new_client(app, "ben"), app.test_client()
    for path in ("/welcome/next", "/welcome/accounts", "/welcome/ready", "/welcome/restored"):
        assert ben.get(path).status_code == 403
        assert goes(stranger.get(path)).startswith("/login")
    for path in ("/welcome/accounts", "/welcome/scan", "/welcome/done"):
        assert ben.post(path).status_code == 403
        assert goes(stranger.post(path)).startswith("/login")


# --- A new library


def test_a_new_library(server):
    app = server("Movies/Alien (1979).mp4", "Movies/Heat (1995).mp4")
    client = app.test_client()
    page = text(client.get("/welcome/account"))
    assert "Create the admin account" in page and 'method="post"' in page and page.count("<script") == 1
    assert client.get("/welcome/account/name?email=maya@example.com").json == {"name": "maya", "free": True, "problem": None}
    assert goes(admin(client)) == "/welcome/next"
    page = text(client.get("/welcome/accounts"))
    assert re.search(r'value="open" checked', page) and not re.search(r'value="closed" checked', page)
    assert client.post("/welcome/accounts", data={"mode": "?"}).status_code == 400
    assert count(app, ScanRun.id) == 0
    join(client)
    assert count(app, ScanRun.id) == 1 and count(app, Video.id) == 2
    page = text(client.get("/welcome/ready"))
    assert "You’re all set, maya" in page and "featured picks" in page and "Keep a backup" in page
    # Going back and on again doesn't scan again; nothing is left to show once it's left for Home.
    join(client)
    assert count(app, ScanRun.id) == 1
    assert goes(client.post("/welcome/done")) == "/"
    for path in ("/welcome/next", "/welcome/accounts", "/welcome/ready", "/welcome/restored"):
        assert goes(client.get(path)) == "/"
    assert client.get("/").status_code == 200


@pytest.mark.parametrize(("mode", "stored", "tab"), [("open", "true", True), ("closed", "false", False)])
def test_the_admin_says_who_can_join(server, mode, stored, tab):
    app = server()
    set_up_new(app, mode).post("/welcome/done")
    with app.app_context():
        assert get_setting(get_db(), SIGNUP_ENABLED) == stored
    assert ("Create account" in text(app.test_client().get("/login"))) is tab
    assert (signup(app.test_client(), "ben").status_code == 302) is tab


def test_an_unfinished_setup_goes_on_at_the_next_sign_in(server):
    app = server()
    client = app.test_client()
    admin(client)
    logout(client)
    assert goes(client.get("/")) == "/welcome/sign-in"
    assert goes(finish_sign_in(client, "maya")) == "/welcome/next"
    client.post("/welcome/accounts", data={"mode": "open"})
    client.post("/welcome/done")
    logout(client)
    assert goes(login(client, "maya")) == "/"


def test_the_intro_follows_the_scan(server):
    app = server("Alien (1979).mp4")
    client = app.test_client()
    admin(client)
    with app.app_context():
        runs.claim("scan", "busy", {"trigger": "watch", "counts": {"seen": 3, "added": 1200}})
    join(client)
    assert count(app, ScanRun.id) == 1  # the watcher's goes on
    page = text(client.get("/welcome/ready"))
    assert "Finding your videos" in page and "1,203 files so far" in page
    assert 'data-welcome-live="scanning"' in page and "js/welcome.js" in page and '<noscript><meta http-equiv="refresh"' in page


# --- The media folder


def test_an_empty_media_folder_is_said(server):
    app = server("notes.txt")
    client = set_up_new(app)
    page = text(client.get("/welcome/ready"))
    assert "No videos in your media folder" in page and "What to check" in page and "Go to Home anyway" in page
    put(app.content, "Alien (1979).mp4")
    assert goes(client.post("/welcome/scan")) == "/welcome/ready"
    assert "You’re all set" in text(client.get("/welcome/ready"))


def test_a_missing_media_folder_is_said(server):
    client = set_up_new(server(None))
    assert "Sanjuro can’t find your media folder" in text(client.get("/welcome/ready"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every folder")
def test_a_media_folder_it_cant_read_is_said(server):
    app = server("Alien (1979).mp4")
    app.content.chmod(0)
    try:
        page = text(set_up_new(app).get("/welcome/ready"))
    finally:
        app.content.chmod(0o755)
    assert "Sanjuro can’t open your media folder" in page and "user 1000" in page


def test_a_scan_that_stopped_is_said(server):
    app = server("Alien (1979).mp4")
    client = set_up_new(app)
    with app.app_context(), write_transaction() as db:
        run = db.scalar(select(ScanRun))
        run.state, run.error = "failed", "ffprobe isn’t installed"
    page = text(client.get("/welcome/ready"))
    assert "didn’t finish looking" in page and "ffprobe isn’t installed" in page and "Look again" in page


def test_the_watcher_waits_for_the_setup(server):
    app = server("Alien (1979).mp4")
    with app.app_context():
        assert watch.turn(app)[1] == watch.SETUP_WAIT_S
        assert get_db().scalar(select(ScanRun.id)) is None
        get_db().rollback()
    client = app.test_client()
    admin(client)
    with app.app_context():
        # Background work couldn't load the plugins that are chosen next while it scans.
        assert watch.turn(app)[1] == watch.SETUP_WAIT_S
        assert get_db().scalar(select(ScanRun.id)) is None
        get_db().rollback()
    client.post("/welcome/done")
    with app.app_context():
        watch.turn(app)
        assert get_db().scalar(select(ScanRun.id)) is not None


# --- A backup's restore


def test_restoring_onto_a_new_server(server, source, tmp_path):  # noqa: F811
    app = server(*FILES[:3])
    client = app.test_client()
    page = text(client.get("/welcome/restore"))
    assert "theater-day-band.jpg" in page and "js/backup-upload.js" in page and "<noscript><button" in page
    assert goes(upload(client, make_backup(source, tmp_path))) == "/welcome/restore/review"
    page = text(client.get("/welcome/restore/review"))
    assert "Ready to restore" in page and "nas.zip" in page and "2 accounts" in page and "3 records" in page
    assert "Video files." in page and "featured picks" in page
    progress = goes(client.post("/welcome/restore/start"))
    assert app.test_client().get(progress).status_code == 404  # only the browser that started it
    assert goes(client.get(progress)) == "/welcome/sign-in"
    page = text(client.get("/welcome/sign-in"))
    assert "Your backup is restored" in page and "Create account" not in page
    assert "isn’t an admin" in text(finish_sign_in(client, "bob"))
    with app.app_context():
        jobs_dir = jobs.backups_dir(app)
        assert not list(jobs_dir.iterdir())  # no upload left, and no backup of an empty server
        assert get_db().scalar(select(ScanRun.state)) == "finished"
    assert goes(finish_sign_in(client, "alice")) == "/welcome/next"
    assert goes(client.get("/welcome/next")) == "/welcome/restored"
    page = text(client.get("/welcome/restored"))
    assert "Everything was restored" in page and "Every video in the backup was found" in page
    assert "3 videos · 1 series" in page and "2 accounts · 2 profiles" in page and "featured picks" in page
    assert goes(client.post("/welcome/done")) == "/"
    assert "Ikiru" in text(client.get("/"))
    page = text(client.get("/admin/backup"))
    assert "Last restore" in page and "See how it went" in page


def test_the_recap_says_what_didnt_come_across(server, source, tmp_path):  # noqa: F811
    path = tmp_path / "elsewhere.zip"
    with zipfile.ZipFile(make_backup(source, tmp_path)) as old, zipfile.ZipFile(path, "w") as new:
        for name in old.namelist():
            body = old.read(name)
            if name == "manifest.json":
                manifest = json.loads(body)
                manifest["plugins"]["trailers"] = {"version": "1.0", "state": "enabled"}
                body = json.dumps(manifest).encode()
            new.writestr(name, body)
    app = server(FILES[0])
    client = app.test_client()
    upload(client, path)
    page = text(client.get("/welcome/restore/review"))
    assert "Won’t be restored" in page and "trailers" in page
    restored(client, path)
    finish_sign_in(client, "alice")
    page = text(client.get("/welcome/restored"))
    assert "2 things need a look" in page
    assert "2 videos have no file here" in page and "30 days" in page
    assert "The trailers plugin isn’t on this server" in page
    assert "such as featured picks" in page


def test_the_recaps_advice_names_pages_that_open_after_the_setup(server, source, tmp_path):  # noqa: F811
    app = server(*FILES[:3])
    client = app.test_client()
    restored(client, make_backup(source, tmp_path))
    with app.app_context(), write_transaction() as db:
        run = db.scalar(select(BackupRun))
        run.result = [{**o, "chips": [["skip", 2, "couldn’t be read"]]} if o["name"] == "metadata" else o for o in run.result]
    finish_sign_in(client, "alice")
    page = text(client.get("/welcome/restored"))
    assert "2 couldn’t be read." in page and "After setup, look in <b>Library → Metadata</b>" in page
    assert "<a " not in page  # nothing it could link to answers yet


def test_a_request_in_the_middle_of_a_restore_doesnt_end_the_setup(server, source, tmp_path, monkeypatch):  # noqa: F811
    """The backup's accounts are in place some time before the restore is done, and its page asks how it goes."""
    app = server(*FILES[:3])
    client, other = app.test_client(), app.test_client()
    upload(client, make_backup(source, tmp_path))
    real, stages = replacing._move_files, []

    def meanwhile(*args):
        with Session(engine()) as read:
            assert read.scalar(select(func.count(User.id))) == 2
        stages.append(welcome.unfinished())
        assert other.get("/static/css/welcome.css").status_code == 200
        assert other.get("/login").status_code == 503
        real(*args)

    monkeypatch.setattr(replacing, "_move_files", meanwhile)
    assert goes(client.get(goes(client.post("/welcome/restore/start")))) == "/welcome/sign-in"
    assert stages == ["restore"]
    assert goes(other.get("/login")) == "/welcome/sign-in"
    assert other.get("/api/v1/server").json["setup"] is True
    assert goes(login(other, "bob")) == "/welcome/sign-in"
    finish_sign_in(client, "alice")
    assert "Everything was restored" in text(client.get("/welcome/restored"))


def test_a_restore_that_failed_with_the_accounts_in_place(server, source, tmp_path, monkeypatch):  # noqa: F811
    """The setup goes on: only an admin gets in, and is told; the videos are still matched to their files."""
    def broken(*args):
        raise OSError("the disk is full")

    app = server(*FILES[:3])
    client, other = app.test_client(), app.test_client()
    upload(client, make_backup(source, tmp_path))
    monkeypatch.setattr(replacing, "_move_files", broken)
    assert goes(client.get(goes(client.post("/welcome/restore/start")))) == "/welcome/sign-in"
    assert goes(other.get("/login")) == "/welcome/sign-in"
    page = text(client.get("/welcome/sign-in"))
    assert "The restore didn’t finish" in page and "Your backup is restored" not in page
    assert goes(finish_sign_in(client, "alice")) == "/welcome/next"
    page = text(client.get("/welcome/restored"))
    assert "The restore didn’t finish" in page and "the disk is full" in page and "Everything was restored" not in page
    assert count(app, ScanRun.id) == 1
    assert goes(client.post("/welcome/done")) == "/"
    assert "Ikiru" in text(client.get("/"))


def test_the_recap_says_when_the_media_folder_is_the_problem(server, source, tmp_path):  # noqa: F811
    app = server("notes.txt")
    client = app.test_client()
    restored(client, make_backup(source, tmp_path))
    finish_sign_in(client, "alice")
    page = text(client.get("/welcome/restored"))
    assert "One thing needs a look" in page and "No videos in your media folder" in page and "have no file here" not in page
    for name in FILES[:3]:
        put(app.content, name)
    assert goes(client.post("/welcome/scan")) == "/welcome/restored"
    assert "Everything was restored" in text(client.get("/welcome/restored"))


def test_the_recap_comes_before_whos_watching(server, source, tmp_path):  # noqa: F811
    with source.app_context(), write_transaction() as db:
        alice = db.scalar(select(User.id).where(User.email == "alice@example.com"))
        first = db.scalar(select(Profile).where(Profile.account_id == alice))
        db.add(Profile(account_id=alice, name="Kids", color=first.color, created_at=first.created_at))
    client = server(*FILES[:3]).test_client()
    restored(client, make_backup(source, tmp_path))
    finish_sign_in(client, "alice")
    assert goes(client.get("/welcome/next")) == "/welcome/restored"
    assert client.get("/welcome/restored").status_code == 200
    assert "/profiles" in goes(client.get(goes(client.post("/welcome/done"))))


def test_a_backup_with_a_password(server, source, tmp_path):  # noqa: F811
    client = server().test_client()
    upload(client, make_backup(source, tmp_path, password="s3cret"))
    assert "This backup has a password" in text(client.get("/welcome/restore/review"))
    wrong = client.post("/welcome/restore/unlock", data={"password": "nope"})
    assert wrong.status_code == 400 and "That password isn’t right" in text(wrong)
    assert goes(client.post("/welcome/restore/unlock", data={"password": "s3cret"})) == "/welcome/restore/review"
    page = text(client.get("/welcome/restore/review"))
    assert "Ready to restore" in page and not re.search(r"[> ]0 (tracks|files|entries|users)", page)


def test_a_file_that_isnt_a_backup(server):
    client = server().test_client()
    refused = client.post("/welcome/restore", data={"file": (io.BytesIO(b"nope"), "x.zip")}, **ZIP)
    assert refused.status_code == 400 and "isn’t a Sanjuro backup" in text(refused)
    assert client.post("/welcome/restore", data={}).status_code == 400
    assert client.post("/welcome/restore/start").status_code == 400


def test_an_upload_belongs_to_the_browser_that_sent_it(server, source, tmp_path):  # noqa: F811
    app = server()
    client, other = app.test_client(), app.test_client()
    path = make_backup(source, tmp_path)
    upload(client, path)
    assert "Drop the backup here" in text(other.get("/welcome/restore/review"))
    assert other.post("/welcome/restore/start").status_code == 400
    upload(client, path)  # another takes its place
    with app.app_context():
        assert len(list(jobs.backups_dir(app).iterdir())) == 1
    client.post("/welcome/restore/discard")
    with app.app_context():
        assert not list(jobs.backups_dir(app).iterdir())


def test_a_restore_that_failed_leaves_the_server_new(server, source, tmp_path, monkeypatch):  # noqa: F811
    def broken(*args, **given):
        raise RuntimeError("the disk is full")

    app = server(*FILES)
    client = app.test_client()
    path = make_backup(source, tmp_path)
    upload(client, path)
    with monkeypatch.context() as patched:
        patched.setattr(jobs, "replace", broken)
        progress = goes(client.post("/welcome/restore/start"))
    page = text(client.get(progress))
    assert "The restore didn’t finish" in page and "the disk is full" in page and "Try again" in page
    assert count(app, User.id) == 0 and count(app, ScanRun.id) == 0
    assert goes(client.get("/login")) == "/welcome"
    restored(client, path)


def test_two_people_setting_it_up_at_once(server, source, tmp_path):  # noqa: F811
    """Whoever is first sets it up: the other's restore can't replace their account, nor an account join a restore."""
    app = server()
    client = app.test_client()
    upload(client, make_backup(source, tmp_path))
    with app.app_context():
        (sent,) = jobs.backups_dir(app).iterdir()
        token = jobs.UPLOAD_NAME.match(sent.name).group(1)
        run_id = runs.claim("restore", "busy", {"kind": "restore", "steps": []})
        with pytest.raises(SignupClosed):
            create_admin("maya@example.com", PASSWORD)
        with write_transaction() as db:
            runs.end(db.get(BackupRun, run_id), "failed", "stopped")
    signup(app.test_client(), "maya")
    with app.app_context():
        with pytest.raises(jobs.SetUp):
            jobs.start_restore(app, None, token, fresh=True)
        assert get_db().scalar(select(User.email)) == "maya@example.com"
    assert goes(client.post("/welcome/restore/start")) == "/login"
    assert count(app, User.id) == 1


def test_the_progress_answers_while_everything_waits(server):
    app = server()
    client = app.test_client()
    client.get("/welcome")
    with app.app_context():
        steps = [{"name": "settings", "state": "done", "detail": ""}, {"name": "users", "state": "now", "detail": "3"}]
        run_id = runs.claim("restore", "busy", {"kind": "restore", "steps": steps})
    with client.session_transaction() as kept:
        kept["welcome_run"] = run_id
    where = f"/welcome/restoring/{run_id}"
    page = text(client.get(where))
    assert "Site settings and roles loaded" in page and "Loading users and profiles…" in page
    assert "Restoring…" in page and 'aria-valuenow="50"' in page and 'http-equiv="refresh"' in page
    assert goes(client.get("/")) == where and goes(client.get("/welcome")) == where
    assert app.test_client().get("/welcome").status_code == 503
    assert client.get("/api/v1/home").status_code in (302, 503)


def test_another_restore_leaves_no_recap(server, source, tmp_path):  # noqa: F811
    """A restore of a server in use replaces it as before: a backup of it first, and nothing pending after."""
    app = server(*FILES[:3])
    set_up_new(app)
    path = make_backup(source, tmp_path)
    with app.app_context():
        token, found = jobs.save_upload(app, FileStorage(io.BytesIO(path.read_bytes())), "nas.zip")
        found.close()
        jobs.start_restore(app, None, token)
        assert welcome.pending(get_db()) is None
        assert jobs.safety_backup(app) is not None


def test_empty_pages_say_the_videos_are_still_being_found(server):
    app = server()
    client = set_up_new(app)
    client.post("/welcome/done")
    bearer = app.test_client().post("/api/v1/session", json={"identifier": email_of("maya"), "password": PASSWORD}).get_json()
    headers = {"Authorization": f"Bearer {bearer['token']}"}
    pages = {"/": "Movies", "/movies": "Movies", "/movies/all": "Videos", "/series": "Series", "/series/all": "Series"}

    def check(line, state):
        for path, what in pages.items():
            page = text(client.get(path))
            assert ("show up here as they’re found" in page) == (line is not None), path
            assert line is None or f"{line} <b>{what}</b> show up here" in page, path
        for path in ("home", "movies", "series"):
            assert app.test_client().get(f"/api/v1/{path}", headers=headers).get_json()["finding"] == state, path

    with app.app_context():
        run_id = runs.claim("scan", "busy", {"trigger": "manual", "counts": {}})
    check(None, None)  # a full scan has finished before, so what's empty is empty
    _forget_full_scan(app)
    check("Sanjuro is looking through your media folder.", "looking")
    with app.app_context(), write_transaction() as db:
        video = add_video(db, "Alien (1979).mp4", "Alien")
        db.get(MediaFile, video.file_id).status = "missing"
        meta.set_visible(db, video, False)
    check("Sanjuro is matching videos to the files in your media folder.", "matching")
    with app.app_context(), write_transaction() as db:
        db.get(ScanRun, run_id).folders = 2  # the watcher's, of the folders that changed
    check(None, None)


def _forget_full_scan(app):
    """As on a server whose first full scan hasn't finished, or one just restored, which doesn't keep the setting."""
    assert FULL_SCAN_AT not in replacing.KEPT_SETTINGS
    with app.app_context(), write_transaction() as db:
        db.delete(db.get(Setting, FULL_SCAN_AT))


def test_an_empty_part_of_a_library_is_just_empty(server):
    """With videos and series to show, a genre or a list with none doesn't wait for the scan."""
    app = server()
    client = set_up_new(app)
    client.post("/welcome/done")
    with app.app_context(), write_transaction() as db:
        add_video(db, "Ikiru (1952).mp4", "Ikiru", values={"genre": ["Drama"]})
        add_video(db, "Show/S01E01.mp4", "Pilot", kind="episode", series="Show", season=1, episode=1, values={"genre": ["Drama"]})
        meta.set_visible(db, add_video(db, "Gone.mp4", "Gone", values={"genre": ["Comedy"]}), False)
    with app.app_context():
        runs.claim("scan", "busy", {"trigger": "manual", "counts": {}})
    _forget_full_scan(app)
    for path in ("/movies/genre/Comedy", "/movies/no-genre", "/everything?kind=video", "/series/no-genre"):
        response = client.get(path)
        page = text(response)
        assert response.status_code == 200 and "Nothing here yet." in page and "as they’re found" not in page, path


def test_why_a_page_is_empty_seeks(server):
    app = server()
    with app.app_context(), write_transaction() as db:
        db.add(ScanRun(started_at=utcnow(), state="running", active=1, heartbeat_at=utcnow(), counts={}, errors=""))
    with app.app_context(), Session(engine()) as db:
        asked = []

        def note(_conn, _cursor, sql, params, *_rest):
            if sql.startswith("SELECT"):
                asked.append((sql, params))

        event.listen(engine(), "before_cursor_execute", note)
        try:
            assert scanning.finding(db) == "looking"
        finally:
            event.remove(engine(), "before_cursor_execute", note)
        plans = [row[-1] for sql, params in asked for row in db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + sql, params)]
    assert len(asked) == len(plans) == 3 and all(step.startswith("SEARCH") for step in plans), plans


def test_counting_missing_files_seeks(server):
    """The recap's count reads a bounded part of an index, however large the library."""
    app = server()
    with app.app_context(), Session(engine()) as db:
        some = select(MediaFile.id).where(MediaFile.status == "missing").limit(1001).subquery()
        plan = db.connection().exec_driver_sql(
            "EXPLAIN QUERY PLAN " + str(select(func.count()).select_from(some).compile(engine(), compile_kwargs={"literal_binds": True}))
        ).all()
    assert any(row[-1].startswith("SEARCH media_files USING COVERING INDEX") and "(status=?)" in row[-1] for row in plan), plan


def test_folder_problems(server):
    app = server("a.mp4")
    with app.app_context():
        assert scanning.folder_problem(app) is None
        app.config["CONTENT_DIR"] = str(app.content / "nowhere")
        assert scanning.folder_problem(app) == scanning.MISSING


def _codes(app):
    with app.app_context():
        return {p.code for p in get_db().scalar(select(Role).where(Role.name == "user")).permissions}


def test_people_who_join_a_new_server_can_watch(server):
    """The User role starts with watching and playlists; a server set up earlier keeps what it has."""
    app = server("Alien (1979).mp4")
    alice = set_up_new(app)
    alice.post("/welcome/done")
    ben = app.test_client()
    signup(ben, "ben")
    assert "Alien" in text(ben.get("/"))
    assert "can’t watch anything" not in text(alice.get("/admin/users"))
    codes = {"profile.manage", "video.view", "playlist.edit.own"}
    assert _codes(app) == codes
    revoke_from_role(app, "user", "video.view")
    signup(app.test_client(), "cleo")
    assert _codes(app) == codes - {"video.view"}  # only the first account sets them
