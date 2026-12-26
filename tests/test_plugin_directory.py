"""The server's copy of the plugin directory: reading a list, asking for it, and when it asks by itself."""

import json
import urllib.error
import urllib.request
from datetime import timedelta

import pytest

from sanjuro import outside
from sanjuro.db import get_db, write_transaction
from sanjuro.models import Plugin as PluginRow, utcnow
from sanjuro.plugin_host import directory, packages, state

from .test_plugin_packages import said

URL = "https://plugins.example/v1/index.json"


def version(number="1.0.0", *, name="parcel", **given):
    return {
        "url": f"https://github.com/someone/plugin-parcel/releases/download/v{number}/{name}-{number}.zip",
        "sha256": "a" * 64, "size": 1234, "released": "2026-12-20T08:00:00Z", "notes": "First.\n\n- One thing",
        "plugin": said(name=name, version=number), **given,
    }  # fmt: skip


def entry(name="parcel", **given):
    return {
        "name": name, "label": name.capitalize(), "description": "Comes in a file.", "license": "MIT",
        "source": {"type": "github", "repo": "someone/plugin-parcel"}, "versions": [version(name=name)], **given,
    }  # fmt: skip


def listing(*plugins, **given):
    return json.dumps({"format": 1, "plugins": list(plugins), "suggested": [], **given}).encode()


class Published:
    """The directory's web server."""

    def __init__(self, body):
        self.body, self.asked, self.fails = body, [], None

    def __call__(self, url, timeout, headers=None):
        self.asked.append((url, headers))
        if isinstance(self.fails, Exception):
            raise self.fails
        if self.fails:
            return self.fails, {}, b"no"
        etag = f'"{hash(self.body)}"'
        if (headers or {}).get("If-None-Match") == etag:
            return 304, {}, b""
        return 200, {"etag": etag}, self.body


@pytest.fixture
def web(app):
    found = Published(listing(entry()))
    app.config.update(OUTSIDE_TRANSPORT=found, PLUGIN_DIRECTORY=URL)
    with app.app_context():
        yield found


def later(monkeypatch, **by):
    now = utcnow() + timedelta(**by)
    monkeypatch.setattr(directory, "utcnow", lambda: now)


def test_a_list_is_read():
    found = directory.read(
        listing(
            entry("zebra", label="Zebra", source={"type": "github", "repo": "SanjuroTV/plugin-zebra"}),
            entry(versions=[version("1.9"), version("1.10.0"), version("2.0.0", plugin=said(version="2.0.0", api="2.0", access="new"))]),
            suggested=[{"name": "zebra", "ticked": True}, {"name": "parcel"}, {"name": "gone", "ticked": True}],
            something_new=1,
        )
    )
    assert found.left_out == ()
    assert list(found.plugins) == ["parcel", "zebra"]
    assert found.suggested == (("zebra", True), ("parcel", False))
    parcel, zebra = found.plugins.values()
    assert (parcel.publisher, parcel.ours, zebra.ours) == ("someone", False, True)
    # The newest is for a plugin API this server doesn't have; its plugin.json may have what this one can't read.
    assert [r.version for r in parcel.releases] == ["2.0.0", "1.10.0", "1.9"]
    assert "It needs plugin API 2.0" in parcel.releases[0].why
    assert parcel.usable.version == "1.10.0"


@pytest.mark.parametrize(
    "given",
    [
        {"name": "../up"},
        {"label": None},
        {"label": "two\nlines"},
        {"homepage": "javascript:alert(1)"},
        {"source": {"type": "github", "repo": "someone"}},
        {"source": None},
        {"versions": None},
    ],
)
def test_a_plugin_that_cant_be_read_is_left_out_alone(given):
    found = directory.read(listing(entry("good"), {**entry(), **given}, "nonsense"))
    assert list(found.plugins) == ["good"] and len(found.left_out) == 2


@pytest.mark.parametrize(
    "given",
    [
        {"url": "http://github.com/x.zip"},
        {"sha256": "a"},
        {"size": packages.MAX_BYTES + 1},
        {"size": True},
        {"released": "yesterday"},
        {"notes": "\x1b[31m"},
        {"plugin": said(name="other")},
        {"plugin": said(access_hash="0")},
        {"plugin": said(version="../1")},
    ],
)
def test_a_version_that_cant_be_read_is_left_out_alone(given):
    found = directory.read(listing(entry(versions=[version("1.1.0") | given, version()])))
    assert [r.version for r in found.plugins["parcel"].releases] == ["1.0.0"] and len(found.left_out) == 1


@pytest.mark.parametrize("body", [b"", b"<html>", b"[]", b"{}", listing(format=2), b" " * (directory.MAX_BYTES + 1), b"[" * 100_000])
def test_a_list_that_cant_be_read(body):
    with pytest.raises(directory.Unreadable):
        directory.read(body)


def test_its_kept_and_asked_for_only_when_it_changed(web, monkeypatch):
    assert directory.copy() is None and directory.wait_s() == 0
    assert directory.refresh() == ""
    first = directory.copy()
    assert list(first.directory.plugins) == ["parcel"]
    assert web.asked == [(URL, None)]  # and nothing about this server
    later(monkeypatch, hours=5)
    assert directory.refresh() == ""
    assert web.asked[-1][1]["If-None-Match"]
    again = directory.copy()
    assert again.directory is first.directory and again.checked - first.checked >= timedelta(hours=4)
    web.body = listing(entry(), entry("second"))
    directory.refresh()
    assert list(directory.copy().directory.plugins) == ["parcel", "second"]


@pytest.mark.parametrize("fails", [OSError("no route"), 500, 404])
def test_the_copy_stays_when_it_cant_be_had(web, fails, monkeypatch):
    directory.refresh()
    checked = directory.copy().checked
    web.fails = fails
    later(monkeypatch, days=2)
    assert directory.refresh() == directory.problem() != ""
    assert directory.copy().checked == checked
    assert 0 < directory.wait_s() <= 3600
    web.fails = None
    assert directory.refresh() == directory.problem() == ""


def test_a_list_that_cant_be_read_doesnt_replace_the_copy(web):
    directory.refresh()
    web.body = b"<html>Sign in to the hotel's network"
    assert "can’t be read" in directory.refresh()
    assert list(directory.copy().directory.plugins) == ["parcel"]


def test_a_damaged_copy_is_had_again_whole(web, app):
    directory.refresh()
    directory._files()[0].write_bytes(b"{")
    assert directory.copy() is None
    directory.refresh()
    assert web.asked[-1] == (URL, None) and directory.copy() is not None


def test_a_copy_from_another_address_isnt_used(web, app):
    directory.refresh()
    app.config["PLUGIN_DIRECTORY"] = "https://other.example/index.json"
    assert directory.copy() is None and directory.wait_s() == 0
    app.config["PLUGIN_DIRECTORY"] = "http://other.example/index.json"
    assert "https" in directory.refresh() and len(web.asked) == 1


def test_the_server_asks_by_itself_only_with_a_plugin_from_outside(web, app, monkeypatch):
    directory.step(app)
    assert web.asked == []
    with write_transaction() as db:
        db.add(PluginRow(name="parcel", version="1.0.0", state="enabled", label="Parcel", installed_at=utcnow()))
        state.bump(db)
    directory.step(app)
    assert len(web.asked) == 1
    directory.step(app)
    assert len(web.asked) == 1
    later(monkeypatch, hours=25)
    with write_transaction() as db:
        directory.set_automatic(db, False)
    get_db().rollback()
    directory.step(app)
    assert len(web.asked) == 1
    with write_transaction() as db:
        directory.set_automatic(db, True)
    get_db().rollback()
    directory.step(app)
    assert len(web.asked) == 2


def test_browse_command(web, cli, tmp_path):
    out = cli.invoke(args=["plugins", "browse"])
    assert "parcel\t1.0.0\tParcel\tby someone\n" in out.output and len(web.asked) == 1
    cli.invoke(args=["plugins", "browse"])
    assert len(web.asked) == 1
    web.fails = 500
    out = cli.invoke(args=["plugins", "browse", "--refresh"])
    assert "answered 500" in out.output and "Plugins: 1." in out.output and out.exit_code == 0
    assert "only when an admin does" in cli.invoke(args=["plugins", "browse", "--automatic", "off"]).output
    assert len(web.asked) == 2
    path = tmp_path / "index.json"
    path.write_bytes(listing(entry()))
    assert cli.invoke(args=["plugins", "check-directory", str(path)]).exit_code == 0
    path.write_bytes(listing(entry(versions=[version(size=0)])))
    assert cli.invoke(args=["plugins", "check-directory", str(path)]).exit_code == 1


def test_an_https_address_isnt_followed_to_one_without_it():
    asked = urllib.request.Request("https://plugins.example/a")
    follow = outside._StaysSecure().redirect_request
    assert follow(asked, None, 302, "", {}, "https://other.example/b").full_url == "https://other.example/b"
    with pytest.raises(urllib.error.URLError):
        follow(asked, None, 302, "", {}, "http://plugins.example/a")
