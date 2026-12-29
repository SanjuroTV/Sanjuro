"""Library → Plugins → Manage, the Browse tab, and installing a listed plugin from it. The installs run the plugin's code in
real processes, as a server does."""

import hashlib
import re

import pytest

from sanjuro import runs
from sanjuro.db import get_db, write_transaction
from sanjuro.models import BackupRun, PluginRun, utcnow
from sanjuro.plugin_host import directory, fetching, lifecycle, packages, state

from .conftest import signup
from .test_plugin_directory import URL, Published, entry, listing, version
from .test_plugin_packages import checkout, made, said

FILE = "https://github.com/someone/plugin-parcel/releases/download/v1.0.0/parcel-1.0.0.zip"


class Web(Published):
    """The directory's web server, and GitHub's with the plugin's file."""

    file = b""

    def __call__(self, url, timeout, headers=None):
        if url == FILE:
            self.asked.append((url, headers))
            if isinstance(self.file, Exception):
                raise self.file
            return (200, {}, self.file) if self.file else (404, {}, b"")
        return super().__call__(url, timeout, headers)


@pytest.fixture
def web(make_app, tmp_path):
    path = made(checkout(tmp_path / "checkout"), tmp_path / "out")
    found = Web(b"")
    found.file = path.read_bytes()
    found.sha = hashlib.sha256(found.file).hexdigest()
    found.body = listing(entry(versions=[version(url=FILE, sha256=found.sha, size=len(found.file))]))
    found.app = make_app(OUTSIDE_TRANSPORT=found, PLUGIN_DIRECTORY=URL, JOB_RUNNER="inline")
    found.alice = found.app.test_client()
    signup(found.alice, "alice")
    return found


def page(web, address="/admin/plugins/browse"):
    return web.alice.get(address).get_data(as_text=True)


def names(text):
    return re.findall(r'id="plugin-([a-z0-9_]+)"', text)


def install(web, sha=None):
    return web.alice.post("/admin/plugins/browse/install/parcel", data={"sha256": sha or web.sha}, follow_redirects=True).get_data(as_text=True)


def item(name, label, **given):
    return {"name": name, "label": label, "version": "1.0.0", "before": None, "error": None, **given}


def last(web):
    with web.app.app_context():
        run = get_db().get(PluginRun, 1)
        return run.state, run.step, run.error


def test_opening_it_asks_for_the_list_once(web):
    found = page(web)
    assert "Parcel" in found and "By someone" in found and "Last checked" in found
    page(web)
    assert [url for url, _headers in web.asked] == [URL]


def test_the_ones_here_are_listed_with_the_directorys_by_name(web):
    with web.app.app_context():
        lifecycle.install("second")
    found = page(web)
    labels = [name for name in names(found) if name in ("example", "parcel", "second")]
    assert labels == ["example", "parcel", "second"]
    row = found.split('id="plugin-second"')[1].split("</li>")[0]
    assert "Installed</a>" in row and "By " not in row and "Install…" not in row


def test_not_by_itself_when_thats_turned_off(web):
    assert web.alice.post("/admin/plugins/browse/automatic", data={}, headers={"X-Autosave": "1"}).json == {"errors": {}, "fields": {}}
    found = page(web)
    assert web.asked == [] and "hasn’t asked for the list" in found and "second" in names(found)
    checked = web.alice.post("/admin/plugins/browse/check", follow_redirects=True).get_data(as_text=True)
    assert "Checked for updates." in checked and 'aria-current="page">Browse' in checked
    assert "parcel" in names(page(web))
    web.alice.post("/admin/plugins/browse/automatic", data={"automatic": "1"})
    with web.app.app_context():
        assert directory.automatic(get_db())


def test_without_the_list_it_says_so(web):
    web.fails = OSError("no route")
    found = page(web)
    assert "The list of plugins couldn’t be reached" in found and "Try again" in found
    page(web)
    assert len(web.asked) == 1  # not again at each visit


def test_both_tabs_say_how_things_stand_and_can_check(web):
    installed = "/admin/plugins"
    web.alice.post("/admin/plugins/browse/automatic", data={})  # so it doesn't ask by itself
    first = page(web, installed)
    assert "Not checked for updates yet" in first and "Check now" in first and "Everything is up to date" not in first
    checked = web.alice.post("/admin/plugins/browse/check", data={"back": "installed"}, follow_redirects=True).get_data(as_text=True)
    assert 'aria-current="page">Installed' in checked and "Everything is up to date" in checked and "Last checked: " in checked
    assert "Everything is up to date" in page(web) and "Check now" in page(web)
    web.fails = OSError("no route")
    web.alice.post("/admin/plugins/browse/check")
    for text in (page(web), page(web, installed)):
        assert "Couldn’t check for updates" in text and "couldn’t be reached" in text and "Try again" in text and "Last checked: " in text
        assert "Everything is up to date" not in text


def test_opening_installed_asks_for_the_list(web, monkeypatch):
    with monkeypatch.context() as during:
        during.setattr(directory, "ask_if_old", lambda db: None)
        during.setattr(directory, "asking", lambda: True)
        text = page(web, "/admin/plugins")
        assert "Checking for updates…" in text and 'http-equiv="refresh"' in text
    assert not web.asked
    text = page(web, "/admin/plugins")
    assert len(web.asked) == 1 and "Everything is up to date" in text and 'http-equiv="refresh"' not in text
    page(web, "/admin/plugins")
    assert len(web.asked) == 1  # the copy is new


def test_checking_by_itself_is_set_on_either_tab(web):
    for address, back in (("/admin/plugins", "installed"), ("/admin/plugins/browse", "browse")):
        text = page(web, address)
        assert "Check for updates automatically" in text and f'name="back" value="{back}"' in text
        assert 'name="automatic" value="1" checked' in text
        done = web.alice.post("/admin/plugins/browse/automatic", data={"back": back, "automatic": "1"})
        assert done.headers["Location"].endswith(address)
    web.alice.post("/admin/plugins/browse/automatic", data={"back": "installed"})
    assert 'name="automatic" value="1" checked' not in page(web, "/admin/plugins")


def test_searching_and_pages(web):
    many = [entry(f"p{n:02}", label=f"Plugin {n:02}", description="Even." if n % 2 == 0 else "Odd.") for n in range(60)]
    web.body = listing(*many)
    first = page(web)
    assert len(names(first)) == 24 and "1–24 of" in first and "Previous" not in first
    even = page(web, "/admin/plugins/browse?q=EVEN+someone")
    assert "30 plugins" in even and "1–24 of 30" in even and 'href="/admin/plugins/browse?q=EVEN+someone&amp;page=2"' in even
    second = page(web, "/admin/plugins/browse?q=EVEN+someone&page=2")
    assert names(second) == [f"p{n:02}" for n in range(48, 60, 2)] and "25–30 of 30" in second and "Next" not in second
    assert names(page(web, "/admin/plugins/browse?q=EVEN+someone&page=99")) == names(second)
    none = page(web, "/admin/plugins/browse?q=%3Cb%3Enothing")
    assert "No plugin matches “&lt;b&gt;nothing”" in none


def test_one_for_a_newer_sanjuro_cant_be_installed(web):
    newer = version(plugin=said(api="9.0"))
    web.body = listing(entry(versions=[newer]))
    found = page(web)
    assert "Needs a newer Sanjuro" in found and "install-parcel" not in found
    assert "The list has changed" in install(web, newer["sha256"])


def test_the_dialog_says_whose_it_is_and_what_it_uses(web):
    found = page(web, "/admin/plugins/browse?install=parcel").split('id="install-parcel"')[1].split("</dialog>")[0]
    assert 'tabindex="-1" autofocus>Install Parcel' in found  # the dialog opens at its top, not at its buttons
    assert "open data-show" in found and "Not made by SanjuroTV." in found and "Keeps its own tables" in found and web.sha in found
    web.body = listing(entry(source={"type": "github", "repo": "SanjuroTV/plugin-parcel"}, versions=[version()]))
    web.alice.post("/admin/plugins/browse/check")
    found = page(web).split('id="install-parcel"')[1].split("</dialog>")[0]
    assert "Not made by" not in found and "By <b>SanjuroTV</b>" in found


def test_install_it(web):
    page(web)
    found = install(web)
    # Nothing under these tests can load it into this process, which the page says.
    assert "Parcel is installed" in found and "Restart Sanjuro to load it." in found
    assert last(web) == ("finished", "restart", None)
    with web.app.app_context():
        assert packages.current(web.app.config["PLUGIN_CODE"], "parcel") is not None
        assert state.status("parcel") == state.RELOADING
    row = page(web).split('id="plugin-parcel"')[1].split("</li>")[0]
    assert "Installed</a>" in row
    assert "already installed" in install(web)


@pytest.mark.parametrize(
    "file, why",
    [(OSError("cut"), "didn’t answer"), (b"", "answered 404"), (b"another file", "isn’t the one the list names")],
)
def test_a_download_that_goes_wrong_changes_nothing(web, file, why):
    page(web)
    web.file = file
    found = install(web)
    assert "Parcel wasn’t installed" in found and why in found and "Nothing was changed" in found
    assert last(web)[0] == "failed"
    with web.app.app_context():
        assert not state.installed("parcel") and packages.here(web.app.config["PLUGIN_CODE"]) == {}


def test_a_file_that_uses_more_than_was_shown_isnt_installed(web):
    keys = [{"key": "none", "group": "data", "text": "Nothing"}]
    shown = said(access=keys, access_hash=packages.hash_of(["none"]))
    web.body = listing(entry(versions=[version(url=FILE, sha256=web.sha, size=len(web.file), plugin=shown)]))
    page(web)
    assert "isn’t what the list says" in install(web)
    with web.app.app_context():
        assert not state.installed("parcel")


def test_what_was_shown_is_whats_installed(web):
    page(web)
    assert "The list has changed" in install(web, "b" * 64)
    assert "The list has changed" in web.alice.post("/admin/plugins/browse/install/nothing", follow_redirects=True).get_data(as_text=True)
    assert FILE not in [url for url, _headers in web.asked]


def test_one_whose_code_is_gone_is_downloaded_again(web):
    page(web)
    install(web)
    with web.app.app_context():
        packages.remove(web.app.config["PLUGIN_CODE"], "parcel")
        assert state.status("parcel") == state.MISSING
    assert "Download Parcel again…" in page(web, "/admin/plugins")
    assert "Download again…" in page(web)
    assert "Parcel is installed" in install(web)


def test_one_at_a_time_and_not_during_a_restore(web):
    page(web)
    with web.app.app_context():
        run_id = runs.claim("plugin", fetching.BUSY, {"items": [item("other", "Other")], "step": "install"})
        with pytest.raises(runs.Busy, match="plugin is being installed"):
            runs.claim("restore", "", {"kind": "restore"})
    assert "Another plugin is being installed" in install(web)
    manage = page(web, "/admin/plugins")
    assert "Installing Other 1.0.0" in manage and 'http-equiv="refresh"' in manage
    with web.app.app_context():
        with write_transaction() as db:
            runs.end(db.get(PluginRun, run_id), "finished")
            db.add(BackupRun(kind="restore", state="running", active=1, started_at=utcnow(), heartbeat_at=utcnow()))
        with pytest.raises(runs.Busy, match="being restored"):
            fetching.start({"parcel": web.sha})


def test_the_page_follows_the_server_loading_it(web):
    with web.app.app_context():
        with write_transaction() as db:
            db.add(PluginRun(items=[item("parcel", "Parcel")], state="finished", step="load", finished_at=utcnow()))
            db.add(PluginRun(items=[item("example", "Example")], state="finished", step="load", finished_at=utcnow()))
        lifecycle.install("example")
    page(web)
    install(web)  # run 3
    with web.app.app_context(), write_transaction() as db:
        db.get(PluginRun, 3).step = "load"
    loading = page(web, "/admin/plugins?run=3")
    assert 'aria-current="step"><i aria-hidden="true"></i>Load it' in loading and 'http-equiv="refresh"' in loading
    with web.app.app_context(), write_transaction() as db:
        db.get(PluginRun, 3).finished_at = utcnow().replace(year=2020)
    slow = page(web, "/admin/plugins?run=3")
    assert "hasn’t loaded it yet" in slow and 'http-equiv="refresh"' not in slow
    assert "Example is installed and on" in page(web, "/admin/plugins?run=2")
    assert "Installing" not in page(web, "/admin/plugins?run=99")


def test_nothing_installed(web):
    found = page(web, "/admin/plugins")
    assert "Nothing is installed" in found and 'href="/admin/plugins/browse">Browse plugins' in found


def test_only_admins(web):
    bob = web.app.test_client()
    signup(bob, "bob")
    assert bob.get("/admin/plugins/browse").status_code in (302, 403)
    for path in ("check", "automatic", "install/parcel"):
        assert bob.post(f"/admin/plugins/browse/{path}").status_code in (302, 403)
    assert web.asked == []
