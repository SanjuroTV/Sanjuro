"""Updating plugins from the directory: what there is to update, one at a time and together, versions the directory blocked,
and its notices. The installs run the plugin's code in real processes, as a server does."""

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from sanjuro import public_ids
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.models import PluginRun, utcnow
from sanjuro.plugin_host import directory, fetching, installer, lifecycle, notes, packages, registry, state

from .conftest import build_app, login, signup
from .test_browse_plugins import item
from .test_plugin_directory import URL, Published, entry, listing, version
from .test_plugin_packages import checkout, made, said


class Web(Published):
    """The directory's web server, and the plugins' files by address."""

    def __init__(self):
        super().__init__(b"")
        self.files = {}

    def __call__(self, url, timeout, headers=None):
        if url in self.files:
            self.asked.append((url, headers))
            return 200, {}, self.files[url]
        return super().__call__(url, timeout, headers)

    def release(self, path, notes="Faster.", **given):
        body = path.read_bytes()
        found = version(json.loads(packages.zipfile.ZipFile(path).read("plugin.json"))["version"], notes=notes, sha256=hashlib.sha256(body).hexdigest(), size=len(body), plugin=packages.read(path)[0])
        self.files[found["url"]] = body
        return found | given

    def lists(self, *releases, **given):
        self.body = listing(entry(versions=list(releases), **given))
        with self.app.app_context():
            assert directory.refresh() == ""


def _with_parcel(folder):
    """A server's database and plugins' code, after alice signed up and Parcel 1.0.0 was really installed."""
    app = build_app(folder / "app", {})
    signup(app.test_client(), "alice")
    with app.app_context():
        installer.install(made(checkout(folder / "one"), folder))
        engine().dispose()
    with closing(sqlite3.connect(Path(app.config["DATA_DIR"]) / "test.db")) as conn:
        conn.execute("VACUUM INTO ?", (str(folder / "test.db"),))
    shutil.copytree(app.config["PLUGIN_CODE"], folder / "plugin-code", symlinks=True)


def _put_in(app, folder):
    """That database and code in a server that's already up, as an install leaves them: this process hasn't Parcel's code."""
    data = Path(app.config["DATA_DIR"])
    with app.app_context():
        engine().dispose()
        for name in ("test.db-wal", "test.db-shm"):
            (data / name).unlink(missing_ok=True)
        shutil.copyfile(folder / "test.db", data / "test.db")
        shutil.copytree(folder / "plugin-code", app.config["PLUGIN_CODE"], symlinks=True)
        app.extensions.pop(public_ids._EXTENSION, None)  # the key is the database's
        state.stale()
        state.refresh_if_stale()


@pytest.fixture
def web(make_app, made_once, tmp_path):
    """Parcel 1.0.0 is installed, and 1.1.0 can be made."""
    installed = made_once("parcel-installed", _with_parcel)
    found = Web()
    found.app = make_app(OUTSIDE_TRANSPORT=found, PLUGIN_DIRECTORY=URL, JOB_RUNNER="inline")
    found.alice = found.app.test_client()
    _put_in(found.app, installed)
    assert login(found.alice, "alice").status_code == 302
    found.newer = made(checkout(tmp_path / "two", "1.1.0", second='op.add_column("parcel_things", sa.Column("size", sa.Integer))'), tmp_path, version="1.1.0")
    return found


def page(web, address="/admin/plugins"):
    return web.alice.get(address).get_data(as_text=True)


def update(web, *releases, **given):
    data = {"plugin": ["parcel"] * len(releases), "sha256": [r["sha256"] for r in releases], **given}
    return web.alice.post("/admin/plugins/updates", data=data, follow_redirects=True).get_data(as_text=True)


def recorded(web):
    with web.app.app_context():
        state.refresh()
        return state.recorded("parcel")


@pytest.fixture
def loaded(web, monkeypatch):
    """As if this process had loaded Parcel (`example` stands in for its code)."""
    plugin = registry.available()["example"]
    monkeypatch.setitem(registry.available(), "parcel", plugin)
    monkeypatch.setattr(registry, "installed_here", lambda name: name == "parcel")
    monkeypatch.setattr(type(plugin), "access_hash", lambda self: said()["access_hash"])
    with web.app.app_context(), write_transaction() as db:
        db.get(state.PluginRow, "parcel").version = plugin.version
        state.bump(db)
    return plugin.version


# One


def test_a_newer_version_is_offered_and_installed(web):
    release = web.release(web.newer, "## New\n\n- **Faster** by half\n* <b>Smaller</b>\n\nThanks!")
    web.lists(release, web.release(web.newer) | {"plugin": said()})
    found = page(web)
    assert "1 update is available" in found and "Update all…" not in found
    row = found.split('class="pl-list pl-newer"')[1].split("</ul>")[0]
    assert "pl-badge" in row and "<b>1.1.0</b>" in row and "Needs new permissions" not in row
    assert 'aria-hidden="true">1</span><span class="sr-only"> (1 update)' in found
    dialog = found.split('id="update-parcel"')[1].split("</dialog>")[0]
    assert "Update Parcel to 1.1.0?" in dialog and "Version 1.0.0 is installed. 1.1.0 is from " in dialog
    assert "<li>Faster by half</li><li>&lt;b&gt;Smaller&lt;/b&gt;</li>" in dialog and "<p>Thanks!</p>" in dialog
    assert "It will also" not in dialog and "Approve" not in dialog
    assert "open data-show" in page(web, "/admin/plugins?update=parcel").split('id="update-parcel"')[1][:200]
    browse = page(web, "/admin/plugins/browse").split('id="plugin-parcel"')[1].split("</li>")[0]
    # Browse says so, and leaves updating to Installed.
    assert "Update available" in browse and "Installed</a>" in browse and "Update…" not in browse
    assert "(1 update)" in page(web, "/admin/plugins/browse")
    overview = page(web, "/library")
    assert "<b>Parcel</b> 1.1.0 is available." in overview

    done = update(web, release)
    assert "Parcel is updated" in done and "Restart Sanjuro to load it." in done and "Everything is up to date" in done and "pl-badge" not in done
    row = recorded(web)
    assert (row.version, row.state, row.problem) == ("1.1.0", "enabled", None)
    assert "Plugins</h3>" not in page(web, "/library")
    with web.app.app_context():
        assert get_db().get(PluginRun, 1).items == [item("parcel", "Parcel", version="1.1.0", before="1.0.0")]


def test_one_thats_off_stays_off(web):
    with web.app.app_context(), write_transaction() as db:
        db.get(state.PluginRow, "parcel").state = "disabled"
        state.bump(db)
    release = web.release(web.newer)
    web.lists(release)
    update(web, release)
    assert (recorded(web).version, recorded(web).state) == ("1.1.0", "disabled")


@pytest.mark.parametrize("number", ["1.0.0", "1.0", "0.9.0"])
def test_nothing_older_or_the_same(web, number):
    web.lists(version(number))
    assert "Everything is up to date" in page(web) and "tab-count" not in page(web)
    with web.app.app_context():
        assert fetching.updates() == []


def test_what_it_newly_uses_is_shown_and_approved(web, tmp_path):
    checkout(tmp_path / "three", "1.2.0", more=', programs=("ffmpeg",)')
    # As pack writes it.
    real = installer.trial.run("look", "parcel", folder=packages.Path(tmp_path / "three"))["plugin"]
    path = packages.write(tmp_path / "three", real, tmp_path)
    release = web.release(path)
    web.lists(release)
    assert "<b>Needs new permissions</b>" in page(web)
    dialog = page(web).split('id="update-parcel"')[1].split("</dialog>")[0]
    assert "It will also" in dialog and "ffmpeg" in dialog and "Approve and update" in dialog
    assert "Keeps its own tables" not in dialog  # approved before
    assert "What there is to update has changed" in update(web, release)
    assert recorded(web).version == "1.0.0"
    assert "Parcel is updated" in update(web, release, approved="1")
    assert recorded(web).access_hash == real["access_hash"]


def test_what_was_shown_is_whats_installed(web):
    release = web.release(web.newer)
    web.lists(release)
    changed = "What there is to update has changed"
    assert changed in update(web, release | {"sha256": "b" * 64})
    assert changed in update(web)
    assert changed in web.alice.post("/admin/plugins/updates", data={"plugin": "nothing", "sha256": "a"}, follow_redirects=True).get_data(as_text=True)
    assert recorded(web).version == "1.0.0"


def test_one_whose_migrations_fail_stays_at_the_version_before(web, tmp_path):
    bad = made(checkout(tmp_path / "bad", "1.1.0", second='op.execute("DROP TABLE users")'), tmp_path / "bad", version="1.1.0")
    release = web.release(bad)
    web.lists(release)
    found = update(web, release)
    assert "Parcel wasn’t updated" in found and "nothing was changed" in found and "/admin/plugins?update=parcel" in found
    assert (recorded(web).version, recorded(web).problem) == ("1.0.0", None)


# Several


def test_one_that_fails_doesnt_stop_the_others(web, monkeypatch):
    loads = []
    monkeypatch.setattr(fetching.reload, "reload", lambda: loads.append(1) or True)
    good = web.release(web.newer)
    web.lists(good)
    with web.app.app_context():
        run_id = fetching.runs.claim("plugin", "", {"items": [item("gone", "Gone", before="0.1"), item("parcel", "Parcel", version="1.1.0", before="1.0.0")], "step": "download"})
        files = [{"url": URL + "x", "sha256": "a" * 64, "size": 5, "access_hash": "x"}, {"url": good["url"], "sha256": good["sha256"], "size": good["size"], "access_hash": good["plugin"]["access_hash"]}]
        fetching.runs.launch("plugin", run_id, files=files, user_id=None)
        run = get_db().get(PluginRun, run_id)
        assert run.state == "finished" and "Gone couldn’t be downloaded" in run.items[0]["error"] and run.items[1]["error"] is None
    assert loads == [1] and recorded(web).version == "1.1.0"
    found = page(web, f"/admin/plugins?run={run_id}")
    assert "Downloading and verifying…" in found and "Updating…" in found and "Loading…" in found and "Gone couldn’t be downloaded" in found


def test_update_all_takes_those_that_need_no_approval(web, monkeypatch):
    release = directory.Release("https://x.example/a.zip", "c" * 64, 5, utcnow(), "", said(version="2.0.0"), "")
    found = [fetching.Update(n, n.upper(), "1.0.0", release, more) for n, more in (("aa", ()), ("bb", ()), ("cc", (("programs", "Runs ffmpeg"),)))]
    monkeypatch.setattr(fetching, "updates", lambda: found)
    text = page(web, "/admin/plugins?update=all")
    assert "3 updates are available" in text and "Update 2…" in text
    dialog = text.split('id="update-all"')[1].split("</dialog>")[0]
    assert "Update 2 plugins?" in dialog and "Not CC: it needs more than was approved" in dialog and dialog.count('name="plugin"') == 2
    monkeypatch.setattr(fetching, "updates", lambda: found[:2])
    assert "Update all…" in page(web)
    assert "<b>AA</b> 2.0.0 and <b>BB</b> 2.0.0 are available." in page(web, "/library")


def test_those_with_an_update_come_first(web, monkeypatch):
    with web.app.app_context():
        lifecycle.install("example")
        lifecycle.install("second")
    release = directory.Release("https://x.example/a.zip", "c" * 64, 5, utcnow(), "", said(version="2.0.0"), "")
    monkeypatch.setattr(fetching, "updates", lambda: [fetching.Update("second", "Second", "1.0.0", release, ())])
    text = page(web)
    newer, others = text.split('class="pl-list pl-newer"')[1].split('id="pl-installed-h"')
    assert 'id="pl-second"' in newer and 'id="pl-example"' not in newer
    assert 'id="pl-example"' in others and 'id="pl-second"' not in others
    # Parcel's code isn't loaded in these tests, so not every one of the others is up to date.
    assert ">Other plugins</h2>" in others


def test_how_several_went(web):
    done = utcnow()
    with web.app.app_context():
        lifecycle.install("example")
        lifecycle.install("second")
        with write_transaction() as db:
            both = [item("example", "Example"), item("second", "Second")]
            db.add(PluginRun(items=both, state="running", active=1, step="install", started_at=done, heartbeat_at=done))
    text = page(web)
    assert "Installing 2 plugins" in text and "Installing…" in text
    with web.app.app_context(), write_transaction() as db:
        run = db.get(PluginRun, 1)
        run.active, run.state, run.finished_at, run.step = None, "finished", done, "load"
    assert "2 plugins are installed and on" in page(web, "/admin/plugins?run=1")


# Blocked, and notices


def test_a_blocked_version_isnt_offered_or_installed(web):
    release = web.release(web.newer)
    web.lists(release, version("1.0.5"), blocked=[{"versions": ["1.1.0"], "why": "It loses notes."}])
    with web.app.app_context():
        assert [u.version for u in fetching.updates()] == ["1.0.5"]
        with pytest.raises(lifecycle.PluginError, match="it was blocked. It loses notes."):
            installer.install(web.newer)
    assert recorded(web).version == "1.0.0"


def test_an_installed_version_thats_blocked_is_off_until_it_isnt(web, loaded):
    with web.app.app_context():
        state.refresh()
        assert state.status("parcel") == state.ENABLED
        before = state.refresh().version
        web.lists(version(), blocked=[{"versions": [f"<={loaded}"], "why": "It loses notes."}])
        assert state.refresh().version != before  # every process reads it again
        assert state.status("parcel") == state.BLOCKED and not state.enabled("parcel")
        assert recorded(web).state == "enabled"
        with pytest.raises(lifecycle.PluginError, match="blocked. It loses notes."):
            lifecycle.enable("parcel")
    assert "By someone · Version" in page(web).split('id="pl-parcel"')[1].split("</li>")[0]  # whose it is, from the list
    with web.app.app_context():
        again = state.refresh().version
        directory.refresh()
        assert state.refresh().version == again
    row = page(web).split('id="pl-parcel"')[1].split("</li>")[0]
    assert f"Off: version {loaded} was blocked. It loses notes." in row and "What it made is kept." in row
    assert "is off.</b>" in page(web, "/library")
    with web.app.app_context():
        web.lists(version())
        assert state.status("parcel") == state.ENABLED


def test_notices_are_shown_beside_the_versions_they_are_about(web):
    web.lists(version("1.1.0"), notices=[{"versions": ["<1.1.0"], "text": "1.1.0 fixes <long> notes."}, {"versions": ["1.1.0"], "text": "New here."}])
    installed = page(web).split('id="pl-parcel"')[1].split("</li>")[0]
    assert "1.1.0 fixes &lt;long&gt; notes." in installed and "New here." not in installed
    offered = page(web, "/admin/plugins/browse").split('id="plugin-parcel"')[1].split("</li>")[0]
    assert "New here." in offered and "fixes" not in offered


def test_ranges():
    listed = directory.read(listing(entry(blocked=[{"versions": [">=1.0.0,<1.3", "2"], "why": "No."}], versions=[version("1.2.9"), version("1.3.0")]))).plugins["parcel"]
    assert [r.version for r in listed.releases] == ["1.3.0"]
    assert [bool(listed.blocked_why(v)) for v in ("0.9", "1.0", "1.2.9", "1.3.0", "2.0.0", "2.0.1")] == [False, True, True, False, True, False]


@pytest.mark.parametrize("bad", [{"versions": ["~1.0"], "why": "x"}, {"versions": [], "why": "x"}, {"versions": "1.0", "why": "x"}, {"versions": ["1.0"]}, "x"])
def test_one_block_that_cant_be_read_is_left_out_alone(bad):
    found = directory.read(listing(entry(blocked=[bad, {"versions": ["3.0"], "why": "No."}])))
    assert found.plugins["parcel"].blocked_why("3.0.0") == "No." and len(found.left_out) == 1


def test_notes():
    text = "### A\n\n- one\n- **two**\nB\n\n* three"
    assert notes.parts(text, "") == [("text", "A"), ("list", ["one", "two"]), ("text", "B"), ("list", ["three"])]
    assert notes.plain(text, "") == "A\n- one\n- two\nB\n- three"
    assert notes.parts("", "") == []


REPOSITORY = "https://github.com/someone/plugin-parcel"
FILE = f"{REPOSITORY}/releases/download/v1.1.0/parcel-1.1.0.zip"
FULL = f"{REPOSITORY}/compare/v1.0.0...v1.1.0"
GENERATED = f"""<!-- Release notes generated -->
## What's Changed
* Made faster by half by @maya in {REPOSITORY}/pull/2
* Smaller, by a lot by @some-bot[bot] in {REPOSITORY}/pull/3

## New Contributors
* @maya made their first contribution in {REPOSITORY}/pull/2


**Full Changelog**: {FULL}"""


def test_what_github_adds_to_notes_is_left_out():
    assert notes.parts(GENERATED, FILE) == [("list", ["Made faster by half", "Smaller, by a lot"])]
    assert notes.parts(f"**Full Changelog**: {REPOSITORY}/commits/v1.0.0", FILE) == []
    # What someone wrote themselves stays.
    assert notes.parts("Thanks!\n\n## New Contributors\n* @maya\n\n## Fixes\n* Sorted by @ and name", FILE) == [
        ("text", "Thanks!"), ("text", "New Contributors"), ("list", ["@maya"]), ("text", "Fixes"), ("list", ["Sorted by @ and name"]),
    ]  # fmt: skip


def test_the_full_changelog_is_in_the_plugins_repository():
    assert notes.changelog(GENERATED, FILE) == FULL
    assert notes.changelog(f"**Full Changelog**: {REPOSITORY}/commits/v1.0.0", FILE) == f"{REPOSITORY}/commits/v1.0.0"
    for other in ("https://github.com/other/plugin-parcel/compare/a...b", "javascript:alert(1)", f"{REPOSITORY}-x/compare/a...b", f"{REPOSITORY}/compare/../../../x"):
        line = f"Full changelog: {other}"
        assert notes.changelog(line, FILE) == "" and notes.parts(line, FILE) == [("text", line)]
    assert notes.changelog("Faster.", FILE) == notes.changelog(GENERATED, "https://files.example/parcel.zip") == ""


def test_the_dialog_links_to_the_full_changelog(web, monkeypatch):
    release = directory.Release(FILE, "c" * 64, 5, utcnow(), GENERATED, said(version="1.1.0"), "")
    monkeypatch.setattr(fetching, "updates", lambda: [fetching.Update("parcel", "Parcel", "1.0.0", release, ())])
    dialog = page(web).split('id="update-parcel"')[1].split("</dialog>")[0]
    assert "<ul><li>Made faster by half</li><li>Smaller, by a lot</li></ul>" in dialog and "@maya" not in dialog
    assert f'<a href="{FULL}" target="_blank" rel="noopener noreferrer">Full changelog</a>' in dialog and dialog.count(FULL) == 1


# The command


def test_the_command(web):
    cli = web.app.test_cli_runner()
    assert "no list of plugins yet" in cli.invoke(args=["plugins", "update"]).output
    release = web.release(web.newer)
    web.lists(release)
    assert "no plugin named other" in cli.invoke(args=["plugins", "update", "other"]).output.lower()
    asked = cli.invoke(args=["plugins", "update", "parcel"], input="n\n")
    assert "Faster." in asked.output and recorded(web).version == "1.0.0"
    done = cli.invoke(args=["plugins", "update"])
    assert done.exit_code == 0 and "Parcel is updated to 1.1.0." in done.output, done.output
    assert "nothing to update" in cli.invoke(args=["plugins", "update"]).output
    web.lists(version("1.2.0"), blocked=[{"versions": ["1.1.0"], "why": "No."}])
    assert "1.1.0 is installed, and blocked: No." in cli.invoke(args=["plugins", "browse"]).output


def test_the_command_says_only_what_changed(web, monkeypatch):
    web.lists(version())
    release = directory.Release(FILE, "c" * 64, 5, utcnow(), GENERATED, said(version="1.1.0"), "")
    monkeypatch.setattr(fetching, "updates", lambda: [fetching.Update("parcel", "Parcel", "1.0.0", release, ())])
    asked = web.app.test_cli_runner().invoke(args=["plugins", "update", "parcel"], input="n\n").output
    assert f"1.1.0:\n- Made faster by half\n- Smaller, by a lot\nFull changelog: {FULL}\n" in asked, asked
    assert "@maya" not in asked and "New Contributors" not in asked
