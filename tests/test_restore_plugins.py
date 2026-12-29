"""Restoring a backup that has plugins this server doesn't: what the review says, downloading them for the restore, and what's
left when that goes wrong. Each is tried in a real process, then loaded into this one, as the web server does."""

import hashlib
import json
import sys
import zipfile

import pytest
from sqlalchemy import text
from werkzeug.datastructures import FileStorage

from sanjuro.backup import jobs
from sanjuro.backup.export import write_backup
from sanjuro.db import get_db
from sanjuro.models import Base, BackupRun
from sanjuro.plugin_host import directory, lifecycle, packages, registry, restoring, state, trial

from .conftest import new_client, signup
from .test_backup import make_backup, source, target  # noqa: F401  (fixtures)
from .test_plugin_directory import URL, entry, listing, version
from .test_plugin_packages import checkout
from .test_plugin_updates import Web
from .test_welcome import finish_sign_in, goes, server, text as text_of, upload  # noqa: F401

THINGS = b'[{"id": 7}, {"id": 9}]'
# Its part of a backup: each thing's id.
PART = """, backup=__import__("sanjuro.plugin_api", fromlist=["x"]).BackupSection(
    version=1, what="things", export=lambda ctx, db, out: {},
    replace=lambda ctx, db, section: (db.add_all(Thing(id=t["id"]) for t in section.json("things.json", [])), {"things": 2})[1])"""


def _packed(folder):
    """Parcel 1.1.0's file, as pack writes it."""
    code = checkout(folder / "parcel", "1.1.0", more=PART)
    packages.write(code, trial.run("look", "parcel", folder=code)["plugin"], folder)


@pytest.fixture
def web(made_once):
    """The directory, with Parcel 1.1.0 on it. This process forgets Parcel afterwards."""
    found = Web()
    found.path = made_once("parcel-packed", _packed) / "parcel-1.1.0.zip"
    found.said = packages.read(found.path)[0]
    found.release = found.release(found.path)
    found.body = listing(entry(versions=[found.release]))
    found.config = {"OUTSIDE_TRANSPORT": found, "PLUGIN_DIRECTORY": URL}
    yield found
    registry.unload("parcel")
    for name in [n for n in sys.modules if n.partition(".")[0] == "sanjuro_parcel"]:
        del sys.modules[name]
    if "parcel_things" in Base.metadata.tables:
        Base.metadata.remove(Base.metadata.tables["parcel_things"])


def with_parcel(path, **given):
    """The backup, as if made where Parcel 1.0.0 was installed and on."""
    files = {"plugins/parcel/things.json": {"bytes": len(THINGS), "sha256": hashlib.sha256(THINGS).hexdigest()}}
    out = path.with_name(f"with-{path.name}")
    with zipfile.ZipFile(path) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            body = old.read(name)
            if name == "manifest.json":
                manifest = json.loads(body)
                manifest["plugins"]["parcel"] = {
                    "label": "Parcel", "repo": "someone/plugin-parcel", "version": "1.0.0", "schema": "parcel_0001", "state": "enabled",
                    "section": {"version": 1, "files": files, "counts": {"things": 2}}, **given,
                }  # fmt: skip
                body = json.dumps(manifest).encode()
            new.writestr(name, body)
        new.writestr("plugins/parcel/things.json", THINGS)
    return out


def ticked(web):
    return {"plugin": f"parcel:{web.release['sha256']}"}


def things(app):
    with app.app_context():
        return get_db().execute(text("SELECT id FROM parcel_things ORDER BY id")).scalars().all()


# A new server


def test_a_new_server_downloads_them_and_has_their_data(server, source, web, tmp_path, monkeypatch):  # noqa: F811
    reloads = []
    app = server(**web.config)
    monkeypatch.setattr(restoring.reload, "reload", lambda: reloads.append(jobs.running_id()) or True)
    client = app.test_client()
    upload(client, with_parcel(make_backup(source, tmp_path)))
    page = text_of(client.get("/welcome/restore/review"))
    assert "Plugins to download" in page and "By someone · 1.1.0" in page and "Keeps its own tables" in page
    assert "Not all of these are made by SanjuroTV" in page and "Won’t be restored" not in page
    progress = goes(client.post("/welcome/restore/start", data=ticked(web)))
    assert goes(client.get(progress)) == "/welcome/sign-in"
    with app.app_context():
        state.refresh()
        row = state.recorded("parcel")
        assert (row.version, row.state, row.access_hash) == ("1.1.0", "enabled", web.said["access_hash"])
        # Its pages were never set up in this process: off here, until the server has loaded it.
        assert state.status("parcel") == state.RELOADING
        assert packages.current(app.config["PLUGIN_CODE"], "parcel") is not None
        run = get_db().get(BackupRun, 1)
        assert run.state == "finished" and run.steps[0]["name"] == jobs.DOWNLOAD and run.steps[0]["state"] == "done"
        assert "plugin:parcel" in [o["name"] for o in run.result]
    assert things(app) == [7, 9]
    assert reloads == [None]  # once, when the restore was over
    finish_sign_in(client, "alice")
    assert "isn’t on this server" not in text_of(client.get("/welcome/restored"))
    # A new process has it, on.
    assert trial.run("look", "parcel", config=app.config)["plugin"]["version"] == "1.1.0"


def test_one_thats_unticked_is_left_out(server, source, web, tmp_path):  # noqa: F811
    app = server(**web.config)
    client = app.test_client()
    upload(client, with_parcel(make_backup(source, tmp_path)))
    client.get("/welcome/restore/review")
    client.get(goes(client.post("/welcome/restore/start")))
    finish_sign_in(client, "alice")
    assert "The parcel plugin isn’t on this server" in text_of(client.get("/welcome/restored"))
    assert [url for url, _headers in web.asked] == [URL]


def test_without_the_list_it_says_whats_left_out_and_tries_again(server, source, web, tmp_path):  # noqa: F811
    app = server(**web.config)
    client, web.fails = app.test_client(), OSError("no route")
    upload(client, with_parcel(make_backup(source, tmp_path)))
    page = text_of(client.get("/welcome/restore/review"))
    assert "Won’t be restored" in page and "couldn’t be reached" in page and "Parcel" in page and "Try again" in page
    web.fails = None
    assert goes(client.post("/welcome/restore/plugins")) == "/welcome/restore/review"
    assert "Plugins to download" in text_of(client.get("/welcome/restore/review"))


def test_a_download_that_fails_changes_nothing_and_keeps_the_backup(server, source, web, tmp_path):  # noqa: F811
    app = server(**web.config)
    client = app.test_client()
    upload(client, with_parcel(make_backup(source, tmp_path)))
    client.get("/welcome/restore/review")
    web.files.clear()
    page = text_of(client.get(goes(client.post("/welcome/restore/start", data=ticked(web)))))
    assert "The restore didn’t finish" in page and "Parcel couldn’t be downloaded" in page and 'href="/welcome/restore/review"' in page
    assert "Ready to restore" in text_of(client.get("/welcome/restore/review"))
    assert client.get("/welcome").status_code == 200  # still a new server
    client.get(goes(client.post("/welcome/restore/start")))  # without it
    finish_sign_in(client, "alice")


def test_what_was_shown_is_whats_downloaded(server, source, web, tmp_path):  # noqa: F811
    client = server(**web.config).test_client()
    upload(client, with_parcel(make_backup(source, tmp_path)))
    client.get("/welcome/restore/review")
    for wrong in ("parcel:" + "b" * 64, "other:" + web.release["sha256"], "parcel"):
        answer = client.post("/welcome/restore/start", data={"plugin": wrong})
        assert answer.status_code == 409 and "has changed since this page was opened" in text_of(answer)


# A server that's in use


def test_a_restore_that_fails_takes_them_away_again(source, target, web, tmp_path, monkeypatch):  # noqa: F811
    target.config.update(web.config, JOB_RUNNER="inline")
    alice = new_client(target, "alice")
    with target.app_context():
        directory.refresh()
        path = with_parcel(make_backup(source, tmp_path))
        with open(path, "rb") as file:
            token, found = jobs.save_upload(target, FileStorage(file), "x.zip")
            found.close()
    page = text_of(alice.get(f"/admin/backup/restore/{token}"))
    assert "Plugins this server doesn’t have" in page and "By someone · 1.1.0" in page and "What it uses" in page

    def breaks(*args, **kwargs):
        assert registry.available()["parcel"].version == "1.1.0"
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(jobs, "replace", breaks)
    alice.post(f"/admin/backup/restore/{token}", data={"confirm": "replace", **ticked(web)})
    with target.app_context():
        assert "the disk is full" in jobs.last_restore().error
        assert "parcel" not in registry.available() and packages.here(target.config["PLUGIN_CODE"]) == {}
        assert not state.installed("parcel")


def test_a_failed_download_can_be_tried_again_from_its_page(source, target, web, tmp_path):  # noqa: F811
    target.config.update(web.config, JOB_RUNNER="inline")
    alice = new_client(target, "alice")
    with target.app_context():
        directory.refresh()
    path = with_parcel(make_backup(source, tmp_path))
    with open(path, "rb") as file:
        where = goes(alice.post("/admin/backup/upload", data={"file": (file, "nas.zip")}, content_type="multipart/form-data"))
    web.files.clear()
    page = text_of(alice.get(goes(alice.post(where, data={"confirm": "replace", "name": "nas.zip", **ticked(web)}))))
    assert "Parcel couldn’t be downloaded" in page and f'href="{where.split("?")[0]}">Try again' in page
    assert alice.get(where).status_code == 200


# Which can be had


@pytest.mark.parametrize(
    "backup, listed, why",
    [
        ({}, {}, ""),
        ({"repo": None}, {}, ""),
        ({"version": "1"}, {}, ""),
        ({"repo": "else/where"}, {}, "another plugin with its name, by someone"),
        ({"version": "1.0.1"}, {}, "The backup has version 1.0.1, and the newest to download is 1.0.0."),
        ({}, {"name": "other", "versions": [version(name="other")]}, "isn’t on the list"),
        ({}, {"versions": []}, "no version to download"),
        ({}, {"blocked": [{"versions": ["1.0.0"], "why": "No."}]}, "no version to download"),
    ],
)
def test_which_can_be_had(app, backup, listed, why):
    found = directory.read(listing({**entry(), **listed}))
    with app.app_context():
        (one,) = restoring.missing({"parcel": {"version": "1.0.0", "repo": "someone/plugin-parcel", "label": "My\nparcel", **backup}}, directory.Copy(found, None))
    assert why in one.why and bool(one.why) == bool(why) and (one.release is None) == bool(why)
    assert "\n" not in one.label


def test_a_backup_says_whose_plugins_it_has(web, make_app, tmp_path, monkeypatch):
    app = make_app(**web.config)
    signup(app.test_client(), "alice")
    monkeypatch.setattr(registry, "installed_here", lambda name: name == "example")
    web.body = listing(entry("example", source={"type": "github", "repo": "SanjuroTV/plugin-example"}))
    with app.app_context():
        directory.refresh()
        lifecycle.install("example")
        lifecycle.install("second")
        write_backup(tmp_path / "b.zip", data_dir=app.config["DATA_DIR"], source="x")
    with zipfile.ZipFile(tmp_path / "b.zip") as z:
        said = json.loads(z.read("manifest.json"))["plugins"]
    assert (said["example"]["label"], said["example"]["repo"]) == ("Example", "SanjuroTV/plugin-example")
    assert "repo" not in said["second"]
