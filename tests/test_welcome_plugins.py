"""Setting up a new library: the plugins the directory suggests, what they can do, installing them, and the first scan, which waits
for that. The installs run the plugin's code in real processes, as a server does."""

import json
import re

import pytest
from sqlalchemy import select

from sanjuro.db import get_db, write_transaction
from sanjuro.library import watch
from sanjuro.models import PluginRun, ScanRun, utcnow
from sanjuro.plugin_host import directory, fetching, lifecycle, manifest, packages, reload, state
from sanjuro.settings import get_setting

from .test_plugin_directory import URL, entry, listing, version
from .test_plugin_packages import checkout, made, said
from .test_plugin_updates import Web
from .test_welcome import admin, count, goes, server, text  # noqa: F401  (`server` is a fixture)

OURS = {"type": "github", "repo": "SanjuroTV/plugin-parcel"}


def uses(**given):
    """A plugin.json that reads what people watch and goes online."""
    items = [
        {"key": "tables", "group": "data", "text": "Keeps its own tables"},
        {"key": "read:watch_progress", "group": "data", "text": "Reads the library’s watch progress: to count"},
        {"key": "host:post.example", "group": "outside", "text": "Calls post.example: to send things"},
    ]
    return said(access=items, access_hash=packages.hash_of(i["key"] for i in items), in_short={"online": "Sends things."}) | given


@pytest.fixture
def web(tmp_path):
    """The directory, suggesting Parcel (ticked), whose file is there, and Crate, whose isn't."""
    found = Web()
    found.release = found.release(made(checkout(tmp_path / "parcel"), tmp_path))
    found.crate = version(name="crate", url="https://github.com/SanjuroTV/plugin-crate/releases/download/v1.0.0/crate-1.0.0.zip", plugin=uses(name="crate", label="Crate"))
    found.plugins = [entry(source=OURS, versions=[found.release]), entry("crate", source=OURS, versions=[found.crate])]
    found.suggest = lambda *names, plugins=None: setattr(
        found, "body", listing(*(plugins or found.plugins), suggested=[{"name": n, "ticked": n == "parcel"} for n in names])
    )
    found.suggest("crate", "parcel")
    found.config = {"OUTSIDE_TRANSPORT": found, "PLUGIN_DIRECTORY": URL}
    return found


def begun(app):
    """Up to the plugins."""
    client = app.test_client()
    admin(client)
    client.get("/welcome/accounts")
    assert goes(client.post("/welcome/accounts", data={"mode": "open"})) == "/welcome/plugins"
    return client


def picked(web, *names):
    return {"plugin": [f"{n}:{(web.release if n == 'parcel' else web.crate)['sha256']}" for n in names]}


def scans(app):
    return count(app, ScanRun.id)


@pytest.fixture
def loaded(monkeypatch):
    """As if the server could load plugins by itself, and has once `loaded.append(True)`."""
    found = []
    monkeypatch.setattr(fetching.reload, "reload", lambda: True)
    monkeypatch.setattr(reload, "everywhere", lambda versions: bool(found) and versions == {"parcel": "1.0.0"})
    return found


def test_what_the_directory_suggests_is_offered(server, web):  # noqa: F811
    client = begun(server(**web.config))
    assert [url for url, _headers in web.asked] == [URL]  # as soon as there's an account
    page = text(client.get("/welcome/plugins"))
    assert "Add some features?" in page and "Skip for now" in page
    # In its order, ticked as it says.
    assert re.findall(r'name="plugin" value="(\w+)"( checked)?', page) == [("crate", ""), ("parcel", " checked")]
    assert goes(client.get("/")) == "/welcome/next"


def test_what_the_ticked_ones_can_do_is_shown_before_installing(server, web):  # noqa: F811
    client = begun(server(**web.config))
    page = text(client.get("/welcome/plugins/approve?plugin=crate&plugin=parcel"))
    assert "Before you install" in page and "these two plugins" in page and "Approve and install 2" in page
    crate = page.split('id="can-crate"')[1].split("</section>")[0]
    short, everything = crate.split("Everything it uses")
    assert "<b>Goes online</b><span>Sends things.</span>" in short
    # It has no line of its own for this, and can't leave it out.
    assert "<b>Reads what people watch</b><span>Reads the library’s watch progress: to count</span>" in short
    assert "Keeps its own tables" not in short and "Keeps its own tables" in everything and "Calls post.example" in everything
    # Back keeps what was ticked.
    back = re.search(r'href="(/welcome/plugins\?[^"]+)">Back', page)[1].replace("&amp;", "&")
    assert page.count('name="plugin"') == 2 and text(client.get(back)).count(" checked") == 2
    one = text(client.get("/welcome/plugins/approve?plugin=parcel"))
    assert "It keeps to its own data and pages." in one and "What this plugin can do" in one and "Approve and install</button>" in one


def test_installing_one_then_looking_for_videos(server, web, loaded):  # noqa: F811
    app = server("Alien (1979).mp4", **web.config)
    client = begun(app)
    client.get("/welcome/plugins/approve?plugin=parcel")
    assert goes(client.post("/welcome/plugins/install", data=picked(web, "parcel"))) == "/welcome/plugins"
    with app.app_context():
        state.refresh()
        assert state.recorded("parcel").version == "1.0.0" and get_db().get(PluginRun, 1).state == "finished"
    # Installed, and not loaded by every process yet: a scan would hold that up.
    page = text(client.get("/welcome/plugins"))
    assert "Installing Parcel…" in page and 'http-equiv="refresh"' in page and "Parcel downloaded" in page and "Parcel installed" in page and "Activating Parcel…" in page
    assert goes(client.get("/welcome/ready")) == "/welcome/plugins" and goes(client.get("/welcome/next")) == "/welcome/plugins"
    with app.app_context():
        assert watch.turn(app)[1] == watch.SETUP_WAIT_S
    assert scans(app) == 0
    loaded.append(True)
    assert goes(client.get("/welcome/plugins")) == "/welcome/ready"
    assert scans(app) == 1
    ready = text(client.get("/welcome/ready"))
    assert "You’re all set" in ready and "Add more features" in ready
    # Over: its pages lead on.
    assert goes(client.get("/welcome/plugins/approve?plugin=crate")) == "/welcome/ready"
    assert goes(client.post("/welcome/plugins/install", data=picked(web, "crate"))) == "/welcome/ready"


def test_the_setup_goes_on_when_loading_takes_too_long(server, web, loaded):  # noqa: F811
    app = server(**web.config)
    client = begun(app)
    client.post("/welcome/plugins/install", data=picked(web, "parcel"))
    with app.app_context(), write_transaction() as db:
        db.get(PluginRun, 1).finished_at = utcnow() - 2 * reload_wait()
    assert goes(client.get("/welcome/plugins")) == "/welcome/ready"


def reload_wait():
    from sanjuro.web.welcome import LOADING_FOR

    return LOADING_FOR


def test_one_that_fails_doesnt_stop_the_other_or_the_setup(server, web, loaded):  # noqa: F811
    app = server(**web.config)
    client = begun(app)
    loaded.append(True)
    client.post("/welcome/plugins/install", data=picked(web, "crate", "parcel"))
    page = text(client.get("/welcome/plugins"))
    assert "Crate wasn’t installed" in page and "Crate couldn’t be downloaded" in page
    assert "<b>Parcel</b> is installed and on." in page and "Continue without it" in page
    assert scans(app) == 0
    # Trying again is about that one alone.
    again = re.search(r'href="(/welcome/plugins/approve[^"]+)"', page)[1]
    assert "Approve and install</button>" in text(client.get(again)) and "Crate" in text(client.get(again))
    assert goes(client.post("/welcome/plugins/skip")) == "/welcome/ready"
    assert scans(app) == 1


def test_where_nothing_can_load_them_it_says_to_restart(server, web):  # noqa: F811
    client = begun(server(**web.config))
    client.post("/welcome/plugins/install", data=picked(web, "parcel"))
    page = text(client.get("/welcome/plugins"))
    assert "Restart Sanjuro to load it." in page and "wasn’t" not in page
    assert goes(client.post("/welcome/plugins/skip")) == "/welcome/ready"


def test_only_what_was_shown_is_installed(server, web):  # noqa: F811
    app = server(**web.config)
    client = begun(app)
    for sent in ("parcel:" + "b" * 64, "parcel", "example:" + "b" * 64):
        response = client.post("/welcome/plugins/install", data={"plugin": sent})
        assert response.status_code == 409 or goes(response) == "/welcome/plugins", sent
    page = client.post("/welcome/plugins/install", data={"plugin": "parcel:" + "b" * 64})
    assert "The list of plugins has changed" in text(page) and web.release["sha256"] in text(page)
    assert count(app, PluginRun.id) == 0


@pytest.mark.parametrize("leave", [lambda c: c.post("/welcome/plugins/skip"), lambda c: c.get("/welcome/plugins/approve")])
def test_going_on_without_any(server, web, leave):  # noqa: F811
    app = server("Alien (1979).mp4", **web.config)
    client = begun(app)
    assert goes(leave(client)) == "/welcome/ready"
    assert scans(app) == 1 and count(app, PluginRun.id) == 0


def test_which_are_offered(server, web):  # noqa: F811
    """Not another publisher's, one this server can't use, one it has, or more than six."""
    theirs = entry("theirs", versions=[version(name="theirs")])
    newer = entry("newer", source=OURS, versions=[version(name="newer", plugin=said(name="newer", api="9.0"))])
    here = entry("example", source=OURS, versions=[version(name="example")])
    many = [entry(f"more{n}", source=OURS, versions=[version(name=f"more{n}")]) for n in range(8)]
    plugins = [*web.plugins, theirs, newer, here, *many]
    web.suggest("theirs", "newer", "example", "parcel", *[f"more{n}" for n in range(8)], plugins=plugins)
    app = server(**web.config)
    with app.app_context():
        lifecycle.install("example")
        assert directory.refresh() == ""
        assert [p.name for p, _on in fetching.suggested(directory.copy())] == ["parcel", *[f"more{n}" for n in range(5)]]


def test_without_the_list_it_says_so(server, web):  # noqa: F811
    web.fails = OSError("no internet")
    app = server(**web.config)
    client = begun(app)
    page = text(client.get("/welcome/plugins"))
    assert "Can’t get the list of plugins" in page and "couldn’t be reached. Is this server connected" in page and "Continue without plugins" in page
    assert scans(app) == 0
    web.fails, web.body = None, b"nonsense"
    client.post("/welcome/plugins/ask")
    assert "can’t be read" in text(client.get("/welcome/plugins")) and "connected to" not in text(client.get("/welcome/plugins"))
    web.suggest("parcel")
    assert goes(client.post("/welcome/plugins/ask")) == "/welcome/plugins"
    assert "Add some features?" in text(client.get("/welcome/plugins"))


def test_while_the_list_is_on_its_way(server, web, monkeypatch):  # noqa: F811
    client = begun_without_list(server(**web.config), monkeypatch)
    page = text(client.get("/welcome/plugins"))
    assert "Getting the list of plugins" in page and 'http-equiv="refresh"' in page and "Skip for now" in page


def begun_without_list(app, monkeypatch):
    monkeypatch.setattr(directory, "ask_if_old", lambda db: None)
    monkeypatch.setattr(directory, "asking", lambda: True)
    return begun(app)


def test_only_the_admin_and_only_during_the_setup(server, web):  # noqa: F811
    app = server(**web.config)
    client = begun(app)
    assert goes(app.test_client().post("/welcome/plugins/install", data=picked(web, "parcel"))).startswith("/login")
    client.post("/welcome/done")
    for path in ("/welcome/plugins", "/welcome/plugins/approve?plugin=parcel"):
        assert goes(client.get(path)) == "/"
    assert goes(client.post("/welcome/plugins/install", data=picked(web, "parcel"))) == "/"
    assert count(app, PluginRun.id) == 0


def test_every_process_has_to_have_loaded_it(app, monkeypatch):
    with app.app_context():
        lifecycle.install("example")
        mine = reload._loaded()
        some = {"example": mine["example"]}
        assert reload.everywhere(some) and not reload.everywhere({"example": "0.1"}) and not reload.everywhere({"parcel": "1.0.0"})
        monkeypatch.setattr(reload.channel, "ask", lambda name: {**mine, "example": "0"})
        assert not reload.everywhere(some)

        def gone(name):
            raise reload.channel.NotRunning

        monkeypatch.setattr(reload.channel, "ask", gone)
        assert not reload.everywhere(some)


def test_the_setup_is_remembered_without_the_rest(server, web):  # noqa: F811
    app = server(**web.config)
    begun(app).post("/welcome/plugins/skip")
    with app.app_context():
        assert json.loads(get_setting(get_db(), "welcome")) == {"kind": "new", "settled": True}
        assert get_db().scalar(select(PluginRun.id)) is None


def test_each_kind_is_known_by_its_access():
    keys = ["host:a.example", "write:details", "write:subtitles", "read:watch_progress:profile_id", "read:users:name", "media", "program:ffmpeg", "tables", "read:videos"]
    found = manifest.in_short({"access": [{"key": k, "group": "data", "text": k} for k in keys]})
    assert [kind for kind, _title, _line in found] == [kind for kind, *_rest in manifest.IN_SHORT]
