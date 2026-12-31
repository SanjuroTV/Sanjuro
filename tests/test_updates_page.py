"""Library → Updates, Overview's notice, and looking for a new release by itself (`sanjuro/web/admin/updates.py`, `sanjuro/update_checks.py`)."""

import json
import re
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

from sanjuro import activity, helper, outside, update_checks, updating
from sanjuro.db import get_db, write_transaction
from sanjuro.models import BackupRun, utcnow
from sanjuro.plugin_host import lifecycle, packages

from .conftest import new_client, signup

HERE = f"{updating.sys.version_info.major}.{updating.sys.version_info.minor}"
RELEASE = {
    "version": "0.3.0", "file": {"name": "sanjuro-0.3.0.zip", "size": 1, "sha256": "a" * 64}, "python": [HERE], "launcher": 1, "plugin_api": "1.4",
    "notes": "## New\n- **Updates** in Library <now>\n  goes on\n- Another\n\nThanks",
}  # fmt: skip


@pytest.fixture
def site(make_app, monkeypatch):
    """A server that runs release 0.2.0, whose admin is alice."""
    app = make_app(JOB_RUNNER="inline")
    signup(app.test_client(), "alice")
    signup(app.test_client(), "bob")
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    app.folder = Path(app.config["DATA_DIR"]) / "app"
    app.folder.mkdir()
    app.asked = []
    for name, value in {"SANJURO_INSTALLED": "0.2.0", "SANJURO_LAUNCHER": "1"}.items():
        monkeypatch.setenv(name, value)
    for name in ("SANJURO_IMAGE", "SANJURO_IMAGE_BUILT", "SANJURO_LAUNCHER_PACKAGE"):
        monkeypatch.delenv(name, raising=False)
    app.newest = RELEASE
    monkeypatch.setattr(updating, "TAKES", 0)

    def get(url, _timeout):
        app.asked.append(url)
        if app.newest is None:
            raise OSError("no route")
        return 200, {}, json.dumps(app.newest).encode()

    monkeypatch.setattr(outside, "get", get)
    monkeypatch.setattr(activity, "_playing", {})
    return app


def check(site):
    return site.alice.post("/admin/updates/check", follow_redirects=True).text


def page(site, address="/admin/updates"):
    answer = site.alice.get(address)
    assert answer.status_code == 200
    return answer.text


def progress(site, state, version="0.3.0", **more):
    said = {"version": version, "state": state, "step": "", "detail": "", "why": "", "at": int(time.time()), **more}
    (site.folder / "state.json").write_text(json.dumps({"current": "0.2.0", "update": said}))


def test_only_admins(site):
    assert site.bob.get("/admin/updates").status_code in (403, 404)
    for address in ("check", "automatic", "install"):
        assert site.bob.post(f"/admin/updates/{address}").status_code in (403, 404)
    assert not site.asked


def test_a_new_version_is_said_and_can_be_asked_for(site, monkeypatch):
    assert "Not checked for updates yet" in page(site) and "is available" not in page(site, "/library")
    text = check(site)
    assert "Sanjuro 0.3.0 is available" in text and "You have 0.2.0." in text and "Last checked: Today" in text
    # What's new, safe and with its bold words.
    assert "<li><b>Updates</b> in Library &lt;now&gt; goes on</li><li>Another</li>" in text and "<p>Thanks</p>" in text and "**" not in text
    assert "Update to Sanjuro 0.3.0?" in text and "Nobody is watching right now." in text and "won’t work with" not in text
    # On Overview and in the menu, for admins alone.
    overview = page(site, "/library")
    assert "Sanjuro 0.3.0 is available" in overview and 'aria-label="1 update"' in overview
    assert "0.3.0" not in site.bob.get("/").text

    asked = []
    monkeypatch.setattr(updating, "install", asked.append)
    form = {"version": "0.3.0", "sha256": "a" * 64}
    assert "another version by now" in site.alice.post("/admin/updates/install", data={**form, "sha256": "b" * 64}, follow_redirects=True).text and not asked
    assert site.alice.post("/admin/updates/install", data=form).location == "/admin/updates" and asked == [RELEASE]
    monkeypatch.setattr(updating, "install", lambda _said: (_ for _ in ()).throw(updating.CantUpdate("An update is already under way.")))
    assert "already under way" in site.alice.post("/admin/updates/install", data=form, follow_redirects=True).text


def test_who_is_watching(site):
    check(site)
    with site.app_context():
        activity.touch(1)
        assert "1 person is" in page(site)
        activity.touch(2)
        activity.touch(2)
        assert "2 people are" in page(site)
        activity._playing[1] -= activity.WATCHING_S + 1
        assert "1 person is" in page(site)


def test_a_plugin_that_won_t_work_is_named(site):
    with site.app_context():
        lifecycle.install("example")
        label = lifecycle.registry.available()["example"].label
    site.newest = {**RELEASE, "plugin_api": "2.0"}
    assert f"<b>{label} won’t work with 0.3.0.</b>" in check(site)


def test_what_s_in_the_way(site, monkeypatch):
    called = []
    monkeypatch.setattr(updating, "install", called.append)

    def blocked(why):
        text = page(site, "/admin/updates?install=1")
        assert why in text and "disabled" in text and "Update to Sanjuro" not in text
        site.alice.post("/admin/updates/install", data={"version": site.newest["version"], "sha256": "a" * 64})
        assert not called

    for more in ({"launcher": 2}, {"python": ["3.99"]}):
        site.newest = {**RELEASE, **more}
        check(site)
        blocked("needs a newer Docker image")
    site.newest = RELEASE
    check(site)
    monkeypatch.setattr(updating, "TAKES", 1 << 60)
    blocked("There isn’t enough room.")
    monkeypatch.setattr(updating, "TAKES", 0)
    with site.app_context(), write_transaction() as db:
        db.add(BackupRun(kind="backup", state="running", active=1, steps=[], started_at=utcnow(), heartbeat_at=utcnow()))
    blocked("A backup is being made.")


@pytest.mark.parametrize("change", [lifecycle.install, lifecycle.uninstall])
def test_a_plugin_that_changes_without_a_run_is_in_the_way(site, monkeypatch, change):
    """As its own page and `flask plugins install` do it."""
    check(site)
    called, seen, real = [], [], lifecycle.state.refresh
    monkeypatch.setattr(updating, "install", called.append)
    with site.app_context():
        if change is lifecycle.uninstall:
            lifecycle.install("example")

        def look(*args, **more):
            if not seen:
                seen.append("")  # a page refreshes them too
                seen[0] = page(site)
                site.alice.post("/admin/updates/install", data={"version": "0.3.0", "sha256": "a" * 64})
            return real(*args, **more)

        monkeypatch.setattr(lifecycle.state, "refresh", look)
        change("example")
    assert "A plugin is being installed or uninstalled." in seen[0] and "Update to Sanjuro" not in seen[0] and not called
    assert "Update to Sanjuro" in page(site)


def test_the_code_of_a_plugin_that_s_being_put_in_place_is_in_the_way(site):
    code = site.config["PLUGIN_CODE"]
    with site.app_context():
        with packages.lock(code):
            assert packages.is_changing(code) and updating.busy()
        assert not packages.is_changing(code) and not updating.busy()


def test_while_it_goes(site):
    check(site)
    progress(site, "running", step="packages", detail="17 of 34")
    text = page(site)
    assert "Updating to Sanjuro 0.3.0" in text and "Sanjuro downloaded" in text and "Downloading requirements…" in text and "17 of 34" in text
    assert "width: 50%" in text and "updating.js" in text and "Update…" not in text
    # A step this version doesn't know, from a newer launcher.
    progress(site, "running", step="tidying", detail="1 of 2")
    text = page(site)
    assert "width: 96%" in text and "Making sure that it works…" in text


def test_the_page_brings_the_steps_for_while_sanjuro_is_away(site):
    check(site)
    assert "<template" not in page(site)
    progress(site, "running", step="downloading")
    now, switching, confirming = re.split(r'<template data-while="(?:switching|confirming)">', page(site))
    assert "Downloading Sanjuro…" in now and "You can leave this page." in now
    assert "Switching to the new version…" in switching and "Sanjuro is away for a minute" in switching
    assert "Switched" in confirming and "Making sure that it works…" in confirming


def test_requirements_that_haven_t_changed(site):
    check(site)
    for version, asks in (("0.2.0", "one==1"), ("0.3.0", "one==1")):
        (site.folder / version / "code").mkdir(parents=True)
        (site.folder / version / "code" / "requirements.txt").write_text(asks)
    progress(site, "running", step="trying")
    assert "Requirements haven’t changed" in page(site)
    (site.folder / "0.3.0" / "code" / "requirements.txt").write_text("one==2")
    text = page(site)
    assert "Requirements downloaded" in text and "haven’t changed" not in text


def test_how_it_ended(site, monkeypatch):
    check(site)
    progress(site, "failed", why="internet")
    text = page(site)
    assert "Sanjuro wasn’t updated." in text and "Nothing was changed." in text and "Try again…" in text
    assert "is available" in page(site, "/library")  # it had nothing to do with the version
    progress(site, "failed", why="start")
    text = page(site)
    assert "The update to 0.3.0 didn’t work." in text and "went back to the version it had" in text and "Try again…" in text
    # That version isn't announced any more, but the next one is.
    assert "is available" not in page(site, "/library") and "1 update" not in text
    site.newest = {**RELEASE, "version": "0.3.1"}
    text = check(site)
    assert "didn’t work" not in text and "Sanjuro 0.3.1 is available" in page(site, "/library")

    monkeypatch.setenv("SANJURO_INSTALLED", "0.3.0")
    site.newest = RELEASE
    check(site)
    progress(site, "done")
    text = page(site)
    assert "Sanjuro is updated to 0.3.0" in text and "Everything is as you left it." in text and "What’s new in 0.3.0" in text
    progress(site, "done", at=int(time.time()) - 2 * 24 * 3600)
    assert "Sanjuro is up to date" in page(site)
    site.newest = {**RELEASE, "version": "0.2.0"}
    assert "Version 0.3.0 was withdrawn" in check(site)


def test_when_the_list_can_t_be_had(site):
    check(site)
    site.newest = None
    text = check(site)
    assert "couldn’t be reached" in text and "Sanjuro 0.3.0 is available" in text and "Last checked: Today" in text


def test_an_answer_that_can_t_be_saved(site, monkeypatch):
    def full(_name, _what):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(updating, "_write", full)
    assert "Is the disk full?" in check(site)


def test_the_docker_image(site, monkeypatch):
    monkeypatch.setenv("SANJURO_IMAGE", "1.1")
    monkeypatch.setenv("SANJURO_IMAGE_BUILT", (date.today() - timedelta(days=21)).isoformat())
    text = page(site)
    assert "1.1, 3 weeks old" in text and "docker compose pull" not in text
    monkeypatch.setenv("SANJURO_IMAGE_BUILT", (date.today() - timedelta(days=215)).isoformat())
    assert "The Docker image is 7 months old." in page(site)
    monkeypatch.setenv("SANJURO_IMAGE_BUILT", "someday")
    assert "<dd>1.1</dd>" in page(site)


def test_a_server_without_docker(site, monkeypatch):
    assert "<dt>Launcher</dt>" not in page(site) and "<code>.env</code>" in page(site, "/library")
    monkeypatch.setenv("SANJURO_LAUNCHER_PACKAGE", "1.2")
    text = page(site)
    assert "<dt>Launcher</dt><dd>1.2</dd>" in text and "Docker" not in text
    text = page(site, "/library")
    assert "<code>/etc/default/sanjuro</code>" in text and "<code>.env</code>" not in text

    site.newest = {**RELEASE, "launcher": 2}
    text = check(site)
    assert "needs a newer launcher" in text and "Connect to the server over SSH" in text and "sudo apt full-upgrade" in text and "Docker" not in text
    assert "then restart it" in text  # the old launcher runs until then
    site.config["HELPER"] = "/nowhere"
    monkeypatch.setattr(helper, "glance", lambda: {"computer": "Raspberry Pi"})
    assert "Connect to the Raspberry Pi over SSH" in page(site)
    for said in (None, {}):  # it doesn't answer, or it's an older one
        monkeypatch.setattr(helper, "glance", lambda said=said: said)
        assert "Connect to the server over SSH" in page(site)
    # `apt` doesn't bring another Python.
    site.newest = {**RELEASE, "launcher": 2, "python": ["3.99"]}
    text = check(site)
    assert "needs a newer system" in text and "Make a backup" in text and "sudo apt" not in text and "disabled" in text

    assert updating.why("launcher") == "This version needs a newer launcher. Nothing was changed."
    assert "Docker" not in updating.why("release")
    monkeypatch.delenv("SANJURO_LAUNCHER_PACKAGE")
    assert "Docker" in updating.why("launcher") and "Docker" in updating.why("release")


def test_a_build_of_ones_own(site, monkeypatch):
    monkeypatch.delenv("SANJURO_INSTALLED")
    text = page(site)
    assert "This is a build of its own" in text and "Check now" not in text and "Check for updates automatically" not in text
    check(site)
    with site.app_context():
        update_checks.step(site)
    assert not site.asked


def test_it_asks_once_a_day_unless_that_s_off(site, monkeypatch):
    with site.app_context():
        assert update_checks.step(site) == update_checks.AGAIN_S and len(site.asked) == 1
        update_checks.step(site)
        assert len(site.asked) == 1
        now = time.time()
        monkeypatch.setattr(update_checks.time, "time", lambda: now + update_checks.EVERY_S + 1)
        site.newest = None
        update_checks.step(site)
        assert len(site.asked) == 2
        update_checks.step(site)  # it failed: again in an hour, not at once
        assert len(site.asked) == 2 and updating.asked()["problem"]
    site.alice.post("/admin/updates/automatic", data={})
    monkeypatch.setattr(update_checks.time, "time", lambda: now + 9 * update_checks.EVERY_S)
    with site.app_context():
        assert not update_checks.automatic(get_db())
        update_checks.step(site)
        assert len(site.asked) == 2
    site.alice.post("/admin/updates/automatic", data={"automatic": "1"})
    with site.app_context():
        update_checks.step(site)
        assert len(site.asked) == 3


def test_a_restore_keeps_the_switch():
    from sanjuro.backup.replace import KEPT_SETTINGS

    assert updating.AUTOMATIC in KEPT_SETTINGS
