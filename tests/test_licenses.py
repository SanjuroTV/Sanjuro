"""Licenses: what's installed is all listed, under licenses we've looked at, and About's pages say so."""

import re
from dataclasses import replace

import pytest

from sanjuro import licenses
from sanjuro.plugin_api import Component, Plugin
from sanjuro.plugin_host import lifecycle, registry

from .conftest import new_client, signup
from .test_api import _bearer, _token

PAGES = ("/about", "/about/license", "/about/core-licenses", "/about/plugin-licenses")


@pytest.fixture
def bob(app):
    """Someone who isn't an admin, and may not even watch."""
    signup(app.test_client(), "alice")
    signup(app.test_client(), "bob")
    return new_client(app, "bob")


def test_everything_installed_is_listed_under_a_license_we_know():
    """Fails for a new dependency until its license has been read and added (`licenses.KNOWN`). CI checks what the
    Docker image installs too (`python -m sanjuro.licenses`)."""
    assert licenses.problems() == []


def test_the_check_catches_what_it_should(monkeypatch):
    known = {k: v for k, v in licenses.KNOWN.items() if k != "ISC"}
    monkeypatch.setattr(licenses, "KNOWN", known)
    assert any("dnspython is under ISC" in line for line in licenses.problems())
    monkeypatch.undo()
    monkeypatch.setattr(licenses, "INSTALLERS", licenses.INSTALLERS - {"pip", "sanjuro"})
    assert "sanjuro is installed, but on no list" in licenses.problems()


def test_a_package_without_its_license_s_text_is_caught(tmp_path, monkeypatch):
    monkeypatch.setattr(licenses, "STORED", tmp_path)
    assert licenses.problems() == ["Sanjuro: ordered-set came without its license's text, and none is stored"]


def test_the_core_s_list_is_the_core_s():
    names = {item.name for item in licenses.core()}
    assert {"Flask", "SQLAlchemy", "Werkzeug", "Python", "FFmpeg", "Figtree", "Schibsted Grotesk"} <= names
    assert not names & {"pytest", "ruff", "pip", "sanjuro"}
    flask = next(item for item in licenses.core() if item.name == "Flask")
    assert flask.version and flask.family == "bsd" and "Redistribution and use" in flask.read()
    assert "Apache License" in licenses.own_text() and licenses.version() != "dev"


@pytest.mark.parametrize("name, family", [
    ("Apache-2.0 OR BSD-2-Clause", "apache"), ("BSD-3-Clause AND 0BSD AND MIT", "bsd"),
    ("BSD, Public Domain", "bsd"), ("LGPL-3.0-or-later", "gpl"), ("Something-1.0", "other"),
])  # fmt: skip
def test_a_license_s_group(name, family):
    assert licenses.Software("x", "1", name).family == family


def test_every_plugin_here_says_its_license():
    for name, plugin in registry.available().items():
        assert plugin.license == "Apache-2.0", name
        for item in plugin.components:
            assert item.name and item.what and item.license, (name, item)
            assert item.package or (item.url and (item.license_url or item.text)), (name, item)


def test_debian_s_ffmpeg_brings_its_version_and_license(tmp_path, monkeypatch):
    (tmp_path / "doc" / "ffmpeg").mkdir(parents=True)
    (tmp_path / "common-licenses").mkdir()
    (tmp_path / "doc" / "ffmpeg" / "copyright").write_text(
        "License: GPL-2+\n in `/usr/share/common-licenses/GPL-2'.\nLicense: LGPL-2.1+\n /usr/share/common-licenses/LGPL-2.1. Again: /usr/share/common-licenses/GPL-2"
    )
    for name in ("GPL-2", "LGPL-2.1", "GPL-3"):
        (tmp_path / "common-licenses" / name).write_text(f"The text of {name}")
    (tmp_path / "status").write_text(
        "Package: fdisk\nVersion: 2.41-5\n\nPackage: ffmpeg\nStatus: install ok installed\nVersion: 7:7.1.3-0+deb13u1\n\n"
    )
    licenses.core.cache_clear()
    monkeypatch.setattr(licenses, "DEBIAN", tmp_path)
    monkeypatch.setattr(licenses, "DPKG", tmp_path / "status")
    try:
        ffmpeg = next(item for item in licenses.core() if item.name == "FFmpeg")
    finally:
        licenses.core.cache_clear()
    text = ffmpeg.read()
    assert ffmpeg.version == "7.1.3" and "GPL-2+" in text and text.count("The text of GPL-2") == 1
    assert "The text of LGPL-2.1" in text and "The text of GPL-3" not in text  # only those it names


def test_licenses_are_not_access():
    """A new version that only changes them isn't approved again."""
    plugin = registry.available()["example"]
    changed = replace(plugin, license="MIT", components=(Component("Thing", "Does things", "MIT"),))
    assert changed.access_hash() == plugin.access_hash()


def test_about_is_for_everyone_signed_in(app, bob):
    for path in PAGES:
        assert bob.get(path).status_code == 200, path
        assert app.test_client().get(path).status_code == 302, path
    home = bob.get("/account").data.decode()
    assert home.index("About Sanjuro") < home.index("Sign out")
    page = bob.get("/about").data.decode()
    assert f"Version <b>{licenses.version()}</b>" in page and "© 2026 Akop Karapetyan" in page
    assert 'href="https://github.com/SanjuroTV"' in page
    assert page.index("Sanjuro’s license") < page.index("Core licenses") < page.index("Plugin licenses")


def test_core_licenses_show_one_group_at_a_time(bob):
    page = bob.get("/about/core-licenses").data.decode()
    assert "<b>Flask</b>" in page and "<b>guessit</b>" in page
    page = bob.get("/about/core-licenses?show=gpl").data.decode()
    assert "<b>guessit</b>" in page and "<b>Flask</b>" not in page
    assert "<b>Flask</b>" in bob.get("/about/core-licenses?show=nonsense").data.decode()


def test_plugins_say_what_they_use_once_installed(app, bob, monkeypatch):
    uses = replace(registry.available()["example"], components=(Component("Word list", "Finds words", "MIT", "https://example.com", about="From the word people.", text="Its license"),))
    monkeypatch.setitem(registry.available(), "example", uses)
    page = bob.get("/about/plugin-licenses").data.decode()
    assert "Word list" not in page
    with app.app_context():
        lifecycle.install("example")
    page = bob.get("/about/plugin-licenses").data.decode()
    assert "Word list" in page and "From the word people." in page


def test_a_plugin_without_licenses_is_left_out_but_an_admin_sees_so(app, bob, monkeypatch):
    silent = replace(registry.available()["example"], license="", components=())
    monkeypatch.setitem(registry.available(), "example", silent)
    alice = new_client(app, "alice")
    dialog = alice.get("/admin/plugins/browse?install=example").data.decode()
    assert "It doesn’t say what its license is." in dialog
    with app.app_context():
        lifecycle.install("example")
    assert "Example" not in bob.get("/about/plugin-licenses").data.decode()
    assert "Doesn’t say what its license is" in alice.get("/admin/plugins").data.decode()


def test_a_license_is_fetched_when_its_row_is_opened(app, bob, monkeypatch):
    from sanjuro.web.browse import about

    page = bob.get("/about/core-licenses").data.decode()
    address = "/about/license-text/core/flask"
    assert f'href="{address}"' in page and "Redistribution and use" not in page
    text = bob.get(address)
    assert text.mimetype == "text/plain" and b"Redistribution and use" in text.data
    row = {"X-Fragment": "1"}
    assert b"<p>Redistribution and use" in bob.get(address, headers=row).data
    assert b"Elia Robyn Lake" in bob.get("/about/license-text/core/ordered-set", headers=row).data  # stored by us
    monkeypatch.setattr(about, "LONGEST", 100)
    assert f'<a href="{address}">Read the full license and notices'.encode() in bob.get(address, headers=row).data
    for wrong in ("core/nothing", "nobody/flask", "core", "example/word-list"):  # Example isn't installed
        assert bob.get(f"/about/license-text/{wrong}").status_code == 404, wrong
    assert app.test_client().get(address).status_code == 302


def test_the_same_name_on_two_lists_has_two_licenses(app, bob, monkeypatch):
    monkeypatch.setitem(registry.available(), "example", replace(
        registry.available()["example"], components=(Component("Flask", "Another Flask", "MIT", "https://example.com", text="Its own license"),)
    ))  # fmt: skip
    licenses._plugin_uses.cache_clear()
    with app.app_context():
        lifecycle.install("example")
    try:
        assert bob.get("/about/license-text/example/flask").data == b"Its own license"
        assert b"Redistribution and use" in bob.get("/about/license-text/core/flask").data
    finally:
        licenses._plugin_uses.cache_clear()


def test_paragraphs_join_wrapped_lines_only():
    from sanjuro.web.browse.about import paragraphs

    text = "Copyright 2010 One\nCopyright 2011 Two\n\n  * Keep this\n    notice.\n  * And this.\n\n----------\nPlain\ntext."
    assert paragraphs(text) == ["Copyright 2010 One", "Copyright 2011 Two", "* Keep this notice.", "* And this.", "Plain text."]


def test_the_api_has_the_same(app, bob, tmp_path, monkeypatch):
    (tmp_path / "LICENSE").write_text("Its own license, in full")
    monkeypatch.setitem(registry.available(), "example", replace(
        registry.available()["example"], components=(Component("Word list", "Finds words", "MIT", "https://example.com", text="Its license"),)
    ))  # fmt: skip
    with app.app_context():
        lifecycle.install("example")
    monkeypatch.setattr(Plugin, "root", property(lambda plugin: tmp_path))
    token = _bearer(_token(app, "bob"))
    get = lambda path: app.test_client().get(f"/api/v1{path}", headers=token)  # noqa: E731
    assert get("/about").json == {"name": "Sanjuro", "version": licenses.version(), "license": "Apache-2.0"}
    assert re.search(r"Version 2\.0, January 2004", get("/about/license").json["text"])
    core = get("/about/core-licenses").json
    assert sum(f["count"] for f in core["families"]) == len(core["software"])
    (example,) = get("/about/plugin-licenses").json["plugins"]
    assert example["name"] == "example" and [item["name"] for item in example["uses"]] == ["Word list"]
    assert "Redistribution and use" in get("/about/license-text/core/flask").json["text"]
    assert get("/about/license-text/example").json["text"] == "Its own license, in full"
    assert get("/about/license-text/core/nothing").status_code == 404
    for path in (*PAGES, "/about/license-text/core/flask"):
        assert app.test_client().get(f"/api/v1{path}").status_code == 401, path


def test_the_lists_are_plain_reads_of_memory(app, bob):
    """The license pages add no statements of their own to a page's."""
    from sqlalchemy import event

    from sanjuro.db import engine

    seen = []
    with app.app_context():
        event.listen(engine(), "before_cursor_execute", lambda *a: seen.append(a[2]))
    bob.get("/about")
    plain = len(seen)
    seen.clear()
    bob.get("/about/core-licenses")
    bob.get("/about/plugin-licenses")
    assert len(seen) == 2 * plain
