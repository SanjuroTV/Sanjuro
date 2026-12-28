"""Plugins (`sanjuro.plugin_host`, `sanjuro.plugin_api`): what their code may import, the database scope SQLite
enforces, installing, turning off and uninstalling, Library → Plugins, the events, page parts and backups they
take part in. The example plugin (`tests/plugins/example`) uses every part of the API."""

import re
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DatabaseError

from sanjuro import migrate, schedule
from sanjuro.db import get_db, write_transaction
from sanjuro.models import Plugin as PluginRow, Setting
from sanjuro.plugin_host import access, checks, emit, lifecycle, problems, registry, state
from sanjuro.plugin_host.context import context
from sanjuro.plugin_host.manifest import Plugin

from .conftest import grant_to_role, new_client, signup

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "sanjuro"
PLUGIN_FOLDERS = [CORE / "plugins", ROOT / "tests" / "plugins", ROOT / "dev" / "plugins"]
PLAN = ROOT / "docs" / "plans" / "2026-12-08-19-25-00-plugins.md"

@pytest.fixture
def site(make_app):
    app = make_app()
    signup(app.test_client(), "alice")  # the first account: an admin
    signup(app.test_client(), "bob")
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    return app


def _install(app, name="example"):
    with app.app_context():
        lifecycle.install(name)


# What their code may import


def _packages():
    """`(folder, its package's full name)` of every plugin here."""
    for folder in PLUGIN_FOLDERS:
        for plugin in sorted(p for p in folder.iterdir() if (p / "__init__.py").exists()):
            yield plugin, ".".join(plugin.relative_to(ROOT).parts)


def test_the_plugins_here_pass_the_checks():
    """What `flask plugins check` says of any plugin (`tests/test_plugin_packages.py` tests the checks)."""
    found = list(_packages())
    assert len(found) == 3
    for folder, package in found:
        assert checks.problems(folder, package, folder.name) == [], package


def test_the_core_never_imports_a_plugin():
    for path in CORE.rglob("*.py"):
        if (CORE / "plugins") in path.parents:
            continue
        for module in checks.imports(path, ".".join(path.relative_to(ROOT).parts[:-1])):
            assert not module.startswith("sanjuro.plugins."), (path, module)


def test_a_plugin_serves_only_the_scripts_it_names(site):
    grant_to_role(site, "user", "library.edit")
    assert site.bob.get("/plugins/example/static/js/example.js").status_code == 404  # not installed
    _install(site)
    page = site.bob.get("/plugins/example/").data.decode()
    address = re.search(r'<script src="(/plugins/example/static/js/example.js\?v=[0-9a-f]{12})" defer></script>', page)[1]
    served = site.bob.get("/plugins/example/static/js/example.js")
    assert served.status_code == 200 and served.mimetype == "text/javascript"
    # Asked for by the hash of its contents, it's kept; otherwise the browser asks each time.
    assert "immutable" in site.bob.get(address).headers["Cache-Control"] and "immutable" not in served.headers["Cache-Control"]
    for other in ("js/hidden.js", "../__init__.py", "js/nothing.js"):
        assert site.bob.get(f"/plugins/example/static/{other}").status_code == 404, other
    site.alice.post("/admin/plugins/example", data={"action": "disable"})
    assert site.bob.get("/plugins/example/static/js/example.js").status_code == 404
    install = site.alice.get("/admin/plugins?install=example").data.decode()
    assert "Runs its own script in its pages (example.js)" not in install  # installed: no dialog
    with site.app_context():
        assert any(i.key == "script:js/example.js" for i in registry.available()["example"].access())


def test_a_plugins_stylesheet_is_on_every_page_while_its_on(site):
    grant_to_role(site, "user", "library.edit")
    sheet = r'href="(/plugins/example/static/css/example.css\?v=[0-9a-f]{12})"'
    assert re.search(sheet, site.bob.get("/library").get_data(as_text=True)) is None
    _install(site)
    page = site.bob.get("/library").get_data(as_text=True)
    address = re.search(sheet, page)[1]
    assert page.index("css/app.css") < page.index(address)  # after the core's, so it can use its classes
    served = site.bob.get(address)
    assert served.mimetype == "text/css" and "immutable" in served.headers["Cache-Control"]
    site.alice.post("/admin/plugins/example", data={"action": "disable"})
    assert re.search(sheet, site.bob.get("/library").get_data(as_text=True)) is None


def test_what_the_plugin_api_covers_is_there(site):
    """The template names, page behavior, classes and colors `docs/plugins.md` promises plugins from outside."""
    covers = (ROOT / "docs" / "plugins.md").read_text().split("## What the plugin API covers", 1)[1]
    part = lambda name: covers.split(f"**{name}:**", 1)[1].split("\n- **", 1)[0].split("\n\n", 1)[0]  # noqa: E731
    named = lambda text: re.findall(r"`([\w-]+)`", text)  # noqa: E731
    static, templates = CORE / "static", CORE / "templates"
    css = (static / "css" / "app.css").read_text()
    scripts = "".join(p.read_text() for p in (static / "js").rglob("*.js"))
    classes, colors, behavior = named(part("Classes")), named(part("Colors")), named(part("Page behavior"))
    assert len(classes) > 30 and len(colors) > 1 and len(behavior) > 5
    assert [c for c in classes if not re.search(rf"\.{c}(?![\w-])", css)] == []
    assert [c for c in colors if f"{c}:" not in css] == []
    camel = lambda b: re.sub(r"-(\w)", lambda m: m[1].upper(), b.removeprefix("data-"))  # noqa: E731
    assert [b for b in behavior if b not in scripts + css and f"dataset.{camel(b)}" not in scripts] == []
    for line in re.findall(r"- `(_\w+\.html)`: (.+)", part("Templates")):
        macros = (templates / line[0]).read_text()
        assert [m for m in named(line[1]) if f"macro {m}(" not in macros] == []
    assert all(f"{{% block {b} %}}" in "".join((templates / t).read_text() for t in ("base.html", "layout.html")) for b in ("title", "main"))
    assert {"local", "duration", "running_time", "episode_code", "public_id"} <= set(site.jinja_env.filters)
    assert {"url_for", "can", "plugin_enabled"} <= set(site.jinja_env.globals)
    links = covers.split("**Pages it can link to**", 1)[1].split("\n- **", 1)[0]
    for endpoint, argument in re.findall(r"`(\w+\.\w+)`(?:\s+\(`(\w+)`)?", links):
        assert {argument} - {""} <= {a for rule in site.url_map.iter_rules(endpoint) for a in rule.arguments}, endpoint


def test_reading_more_columns_asks_again():
    plugin = registry.available()["example"]
    read = next(r for r in plugin.reads if r.columns)
    more = replace(plugin, reads=tuple(replace(r, columns=(*r.columns, "plot")) if r is read else r for r in plugin.reads))
    assert more.access_hash() != plugin.access_hash()


def test_every_scan_a_plugin_makes_is_approved_in_the_plan():
    section = PLAN.read_text().split("## Table scans and approvals", 1)[1]
    for plugin in registry.available().values():
        for scan in plugin.scans:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", scan.approved), (plugin.name, scan.id)
            assert plugin.label in section and scan.table in section, (plugin.name, scan.id)


def test_every_plugin_page_is_in_the_sidebar():
    """A plugin's settings page belongs to its own sidebar item, so it's found in Library's Plugins group, not only
    through the gear on Manage (.cursor/rules/plugin-pages-in-the-sidebar.mdc)."""
    for plugin in registry.available().values():
        if plugin.settings_page:
            places = {endpoint for nav in plugin.nav for endpoint in (nav.endpoint, *nav.views)}
            assert plugin.settings_page in places, (plugin.name, "settings_page isn't in its NavItem")


def test_what_it_uses_is_listed_by_kind():
    uses = registry.available()["example"].access()
    kinds = [item.group for item in uses]
    assert {"data", "background", "pages"} <= set(kinds)
    assert any("a scan finds new or changed videos" in item.text for item in uses)
    # In the dialog's order: data, then background work, then pages.
    order = [k for k, _label in __import__("sanjuro.plugin_host.manifest", fromlist=["GROUPS"]).GROUPS]
    assert kinds == sorted(kinds, key=order.index)


# The database scope


def test_a_plugin_reads_what_it_names_and_nothing_else(site):
    _install(site)
    with site.app_context():
        ctx = context("example")
        with ctx.read() as db:
            db.execute(text("SELECT video_id, text FROM example_notes LIMIT 1")).all()
            db.execute(text("SELECT id, title FROM videos LIMIT 1")).all()
            for refused in (
                "SELECT email FROM users LIMIT 1",
                "SELECT value FROM settings LIMIT 1",
                "SELECT series_id FROM videos LIMIT 1",
                "SELECT position_s FROM watch_progress LIMIT 1",
            ):
                with pytest.raises(DatabaseError):
                    db.execute(text(refused)).all()
                db.rollback()
        with ctx.write() as db, pytest.raises(DatabaseError):
            db.execute(text("UPDATE videos SET title = 'x'"))
        with ctx.write() as db, pytest.raises(DatabaseError):
            db.execute(text("CREATE TABLE mine (id INTEGER)"))
        # The core's scope around it is unchanged.
        assert get_db().execute(text("SELECT count(*) FROM users")).scalar() == 2


def test_a_statement_prepared_in_the_core_is_checked_again_in_a_plugin(site):
    _install(site)
    with site.app_context():
        db = get_db()
        query = text("SELECT email FROM users WHERE id = 1")
        assert db.execute(query).scalar() == "alice@example.com"
        with context("example").scope(), pytest.raises(DatabaseError):
            db.execute(query).scalar()
        db.rollback()
        assert db.execute(query).scalar() == "alice@example.com"


def test_a_plugin_may_be_the_first_to_need_a_public_id(site):
    """The key is read once, by whoever needs it first after a start: a rating posted from a page opened before it, say."""
    from sanjuro import public_ids

    _install(site)
    with site.app_context():
        shown = public_ids.encode("video", 1)
        site.extensions.pop(public_ids._EXTENSION)
        with context("example").scope():
            assert public_ids.decode("video", shown) == 1


def test_migrations_are_confined_to_the_plugins_tables(site):
    with site.app_context():
        plugin = registry.available()["example"]
        engine = get_db().get_bind()
        with access.scope(access.Policy.for_migrations(plugin)), engine.connect() as conn:
            for refused in ("CREATE TABLE elsewhere (id INTEGER)", "DROP TABLE videos", "ALTER TABLE users ADD COLUMN x INTEGER"):
                with pytest.raises(DatabaseError):
                    conn.execute(text(refused))
                conn.rollback()


def test_a_plugin_changes_the_library_only_when_it_says_so(site):
    from sanjuro.plugin_api import AccessDenied, Write, library, subtitles

    plugin = registry.available()["example"]
    assert not plugin.writes
    calls = {
        "details": [
            lambda: library.change_video(None, None, {}, source="x"), lambda: library.change_series(None, None),
            lambda: library.set_spoken_language(None, None, "en"), lambda: library.store_poster(None, None, None), lambda: library.remove_art([]),
        ],
        "subtitles": [lambda: subtitles.add_track(None), lambda: subtitles.remove_track(None)],
    }  # fmt: skip
    with site.app_context():
        for what, asked in calls.items():
            for call in asked:
                with access.scope(access.Policy.for_plugin(plugin)), pytest.raises(AccessDenied, match=what):
                    call()
        told = replace(plugin, writes=(Write("details", "to tidy titles"),))
        with access.scope(access.Policy.for_plugin(told)):
            library.remove_art([])
            with pytest.raises(AccessDenied):
                subtitles.remove_track(None)
        library.remove_art([])  # the core's own
    assert "Changes videos’ and series’ details: to tidy titles" in [i.text for i in told.access()]
    assert told.access_hash() != plugin.access_hash()  # approved again
    assert "can’t" in registry._fault("example", replace(plugin, writes=(Write("users", "no"),)), {}).why


def test_each_plugins_short_list_is_in_its_own_words():
    from sanjuro.plugin_host import manifest, packages

    for plugin in registry.available().values():
        if plugin.name != "example":
            said = packages.check_description(packages.describe(plugin))
            assert {kind for kind, _title, _line in manifest.in_short(said)} == set(plugin.in_short), plugin.name


# Installing, turning off, uninstalling


def _row(page, name):
    """A plugin's row on Manage, with its details."""
    rows = [part for part in page.split('<li class="pl-row')[1:] if f'id="pl-{name}"' in part]
    assert len(rows) == 1, name
    return rows[0].split("\n  </li>")[0]


def test_install_turn_off_and_uninstall(site):
    grant_to_role(site, "user", "library.edit")
    assert site.bob.get("/plugins/example").status_code == 404  # not installed: its pages answer 404
    # Not installed: it's on Browse, not among the installed.
    assert 'id="pl-example"' not in site.alice.get("/admin/plugins").get_data(as_text=True)
    page = site.alice.get("/admin/plugins/browse").get_data(as_text=True)
    assert 'id="plugin-example"' in page and 'data-open-dialog="install-example"' in page and "open data-show" not in page
    # Without script, Install… opens the page with its dialog shown.
    dialog = site.alice.get("/admin/plugins/browse?install=example").get_data(as_text=True)
    assert 'id="install-example"' in dialog and "open data-show" in dialog and "Keeps its own tables" in dialog

    assert site.alice.post("/admin/plugins/example", data={"action": "install"}).status_code == 302
    with site.app_context():
        assert state.enabled("example")
        assert migrate.branch_head(get_db().get_bind(), "example") == "example_0001"
    assert site.bob.get("/plugins/example").status_code == 200
    # Without script, the chevron opens the page with the details open.
    about = _row(site.alice.get("/admin/plugins?about=example").get_data(as_text=True), "example")
    assert 'aria-expanded="true"' in about and 'data-open="true"' in about and "inert" not in about
    assert "By SanjuroTV · Version 1" in about and "Keeps its own tables, and its part of every backup" in about
    assert "Acts when a scan finds new or changed videos" in about
    row = _row(site.alice.get("/admin/plugins").get_data(as_text=True), "example")
    assert 'data-disclosure="about-example"' in row and 'aria-expanded="false"' in row and "inert" in row
    assert 'aria-label="Example settings"' in row and "0 notes" in row and 'href="/plugins/example/"' in row
    assert 'role="switch"' in row and " checked" in row
    # Uninstall is on Manage, not the plugin's settings page.
    assert 'data-open-dialog="uninstall-example"' in row and "Install…" not in row
    assert "Installed " in row and " by you" in row
    assert "uninstall" not in site.alice.get("/plugins/example/settings").get_data(as_text=True).lower()

    site.alice.post("/admin/plugins/example", data={"action": "disable"})
    assert site.bob.get("/plugins/example").status_code == 404
    page = site.alice.get("/admin/plugins").get_data(as_text=True)
    assert "pl-row is-off" in page
    row = _row(page, "example")
    # Off: the gear is shown but can't be used.
    assert 'aria-label="Example settings"' not in row and "disabled aria-label=\"Example settings, once it’s on\"" in row

    site.alice.post("/admin/plugins/example", data={"action": "enable"})
    # Uninstalling needs the box ticked; without script, its dialog opens with the page.
    assert "open data-show" in _uninstall_dialog(site.alice.get("/admin/plugins?uninstall=example").get_data(as_text=True))
    site.alice.post("/admin/plugins/example/uninstall", data={})
    with site.app_context():
        assert state.installed("example")
    site.alice.post("/admin/plugins/example/uninstall", data={"confirm": "1"})
    with site.app_context():
        assert not state.installed("example")
        assert "example_notes" not in {r[0] for r in get_db().execute(text("SELECT name FROM sqlite_master"))}
        assert migrate.branch_head(get_db().get_bind(), "example") is None


def _uninstall_dialog(page):
    return page.split('id="uninstall-example"')[1].split("</dialog>")[0] if 'id="uninstall-example"' in page else ""


def test_the_sample_plugin_saves_what_it_can_and_uninstalls_cleanly(site):
    """`bin/dev`'s sample plugin (dev/plugins/sample): a table, a settings page that refuses a bad value and saves
    the rest, and a file in its folder, all gone when it's uninstalled."""
    assert "Sample" in site.alice.get("/admin/plugins/browse").get_data(as_text=True)
    site.alice.post("/admin/plugins/sample", data={"action": "install"})
    page = site.alice.get("/plugins/sample/settings").get_data(as_text=True)
    assert "No greetings yet" in page

    site.alice.post("/plugins/sample/settings", data={"wave": "1", "greeting": "Hi", "times": "2"})
    answer = site.alice.post("/plugins/sample/settings", data={"greeting": "Yo", "times": "99"}, headers={"X-Autosave": "1"})
    assert answer.json == {"errors": {"times": "A whole number from 1 to 10."}, "fields": {}}
    page = site.alice.get("/plugins/sample/settings").get_data(as_text=True)
    assert 'value="Yo"' in page and 'value="2"' in page
    assert "Greeting 2 is the latest." in site.alice.get("/admin/plugins").get_data(as_text=True)
    with site.app_context():
        texts = get_db().execute(text("SELECT text FROM sample_greetings ORDER BY id")).scalars().all()
        assert texts == ["Hi Hi, waving", "Yo Yo"]
        folder = lifecycle.files("sample")
        assert (folder / "greetings.txt").read_text().splitlines() == texts

    site.alice.post("/admin/plugins/sample/uninstall", data={"confirm": "1"})
    with site.app_context():
        assert not state.installed("sample")
        assert "sample_greetings" not in {r[0] for r in get_db().execute(text("SELECT name FROM sqlite_master"))}
        assert not folder.exists()


def test_background_tasks_save_themselves(site):
    """A window that can't be read is refused; "while nobody's watching" saves anyway."""
    answer = site.alice.post("/admin/plugins/schedule", data={"start": "02:00", "end": "02:00", "idle": "1"}, headers={"X-Autosave": "1"})
    assert answer.status_code == 200 and list(answer.json["errors"]) == ["end"]
    with site.app_context():
        found = schedule.load(get_db())
        assert found.idle and found.window != (found.window[0], found.window[0])
    answer = site.alice.post("/admin/plugins/schedule", data={"start": "01:30", "end": "05:00"}, headers={"X-Autosave": "1"})
    assert answer.json == {"errors": {}, "fields": {}}
    with site.app_context():
        found = schedule.load(get_db())
        assert not found.idle and found.window[0].strftime("%H:%M") == "01:30"
    # Without script, Save posts as before: a redirect, and what was refused as a message.
    done = site.alice.post("/admin/plugins/schedule", data={"start": "x", "end": "05:00"})
    assert done.status_code == 302
    page = site.alice.get(done.headers["Location"]).get_data(as_text=True)
    assert "Give the window’s times" in page and "data-autosave" in page and "<noscript><div class=\"bk-actions\">" in page


def test_dev_plugins_are_found_only_in_dev(make_app, monkeypatch):
    monkeypatch.setattr(registry, "EXTRA", [p for p in registry.EXTRA if p not in registry.DEV])
    registry.reset()
    try:
        make_app()
        assert "sample" not in registry.available()
        make_app(DEV=True)
        assert "sample" in registry.available()
    finally:
        monkeypatch.undo()
        registry.reset()


def test_only_admins_manage_plugins(site):
    grant_to_role(site, "user", "library.edit")
    assert site.bob.get("/admin/plugins").status_code == 403
    assert site.bob.post("/admin/plugins/example", data={"action": "install"}).status_code == 403


def test_the_core_hears_nice_and_its_program():
    from sanjuro.plugin_host.context import _program

    assert _program(["nice", "-n", "19", "/usr/bin/ffmpeg", "-i", "x"]) == "ffmpeg"
    assert _program(["nice", "-n19", "ffmpeg"]) == "ffmpeg"
    assert _program(["nice", "ffmpeg"]) == "ffmpeg"
    assert _program(["/opt/bin/ffmpeg", "-v"]) == "ffmpeg"


def test_a_service_sets_up_again_when_its_plugin_is_turned_back_on(monkeypatch):
    import sanjuro.plugin_host as host

    calls, on = [], [True]
    monkeypatch.setattr(host.state, "refresh", lambda *a: None)
    monkeypatch.setattr(host.state, "enabled", lambda name: on[0])

    class Scope:
        def scope(self):
            from contextlib import nullcontext

            return nullcontext()

    monkeypatch.setattr(host, "context", lambda name: Scope())
    run = host._guarded("x", lambda app: calls.append("step") or 5, 1, lambda app: calls.append("setup"))
    run(None)
    run(None)
    on[0] = False
    assert run(None) == host.OFF_WAIT_S
    on[0] = True
    run(None)
    assert calls == ["setup", "step", "step", "setup", "step"]


def test_a_plugins_pages_cannot_take_a_core_address(site):
    """A route written as `/admin/users` is served under the plugin's name, and that address stays the core's."""
    from flask import Blueprint, Flask

    from sanjuro.plugin_host import _mount_blueprint, _mount_redirects

    rules = {(rule.rule, rule.endpoint) for rule in site.url_map.iter_rules()}
    assert ("/admin/users", "admin.users") in rules
    assert ("/plugins/lookups/settings", "lookups.settings") in rules
    assert ("/plugins/lookups/queue", "lookups.queue") in rules
    assert ("/plugins/lookups/", "lookups.queue_home") in rules

    app = Flask(__name__)
    core = Blueprint("admin", __name__)

    @core.get("/admin/users")
    def users():
        return "core"

    app.register_blueprint(core)
    bp = Blueprint("clash", __name__)

    @bp.get("/admin/users")
    def page():
        return "plugin"

    plugin = Plugin(name="clash", label="Clash", version="1", description="", blueprint=lambda: bp)
    _mount_blueprint(app, plugin)
    taken = Plugin(name="clash", label="Clash", version="1", description="", redirects=(("/admin/users", "clash.page"),))
    with pytest.raises(RuntimeError, match="/admin/users"):
        _mount_redirects(app, taken)
    client = app.test_client()
    assert client.get("/admin/users").data == b"core"
    assert client.get("/plugins/clash/admin/users").data == b"plugin"


def test_plugins_have_a_group_in_librarys_sidebar(site):
    grant_to_role(site, "user", "library.edit")
    _install(site)
    admin = site.alice.get("/library").get_data(as_text=True)
    side = admin[admin.index('class="lib-side"') : admin.index("</nav>", admin.index('class="lib-side"'))]
    groups = re.findall(r'lib-group">([^<]+)', side)
    assert groups[-2:] == ["Plugins", "Server"]
    plugins = side[side.index('lib-group">Plugins') : side.index('lib-group">Server')]
    assert re.findall(r">([^<]+)</a>", plugins) == ["Manage", "Example", "Lookups"]
    # The menu on tablets and phones names the page "Plugins", not "Manage".
    manage = site.alice.get("/admin/plugins").get_data(as_text=True)
    assert 'lib-menu-here">Plugins<' in manage
    # An editor sees the plugin's page, not Manage.
    editor = site.bob.get("/library").get_data(as_text=True)
    assert ">Example</a>" in editor and ">Manage</a>" not in editor
    assert 'href="/plugins/lookups/queue">Lookups</a>' in editor  # its queue page is for editors
    # A plugin that's off leaves the sidebar.
    site.alice.post("/admin/plugins/example", data={"action": "disable"})
    assert ">Example</a>" not in site.alice.get("/library").get_data(as_text=True)


def test_a_plugin_added_later_asks_again_when_a_version_needs_more(site, monkeypatch):
    _install(site)
    with site.app_context():
        monkeypatch.setattr(registry, "bundled", lambda name: False)
        with write_transaction() as db:
            db.get(PluginRow, "example").access_hash = "an older one"
            state.bump(db)
        state.refresh()
        assert state.status("example") == state.REAPPROVE and not state.enabled("example")
        with pytest.raises(lifecycle.PluginError):
            lifecycle.enable("example")
    page = site.alice.get("/admin/plugins").get_data(as_text=True)
    assert "a new version needs more than was approved" in page and "Approve the new Example?" in page
    site.alice.post("/admin/plugins/example", data={"action": "install"})
    with site.app_context():
        assert state.enabled("example")


def test_a_bundled_plugin_is_approved_with_the_release(site):
    _install(site)
    with site.app_context():
        with write_transaction() as db:
            db.get(PluginRow, "example").access_hash = "an older one"
            state.bump(db)
        state.refresh()
        assert state.enabled("example")  # the tests' example counts as bundled


# Events, page parts, problems


def _video(app, title="Ran"):
    from .library_helpers import add_video

    with app.app_context(), write_transaction() as db:
        return add_video(db, f"/m/{title}.mp4", title).id


def test_events_reach_enabled_plugins_in_their_scope(site):
    video_id = _video(site)
    with site.app_context():
        with write_transaction() as db:
            emit(db, "videos.added", video_ids=[video_id])  # not installed: nothing hears it
    _install(site)
    with site.app_context():
        with write_transaction() as db:
            emit(db, "videos.added", video_ids=[video_id])
        with context("example").read() as db:
            assert db.execute(text("SELECT text FROM example_notes")).scalars().all() == ["heard of Ran"]


def test_plugins_add_to_the_watch_page_and_the_video_edit_page(site):
    from sanjuro import public_ids

    from .test_api import _bearer, _token

    video_id = _video(site)
    _install(site)
    with site.app_context():
        with write_transaction() as db:
            emit(db, "videos.added", video_ids=[video_id])
        public = public_ids.encode("video", video_id)
    watch = site.test_client().get(f"/api/v1/videos/{public}", headers=_bearer(_token(site, "alice")))
    assert watch.get_json()["example_note"] == "heard of Ran"
    edit = site.alice.get(f"/library/videos/{public}").get_data(as_text=True)
    assert "Note: heard of Ran" in edit


def test_a_failing_plugin_is_rolled_back_and_shown(site, monkeypatch):
    _install(site)
    plugin = registry.available()["example"]

    def broken(ctx, db, **data):
        db.execute(text("SELECT email FROM users"))

    from dataclasses import replace

    changed = {**registry.available(), "example": replace(plugin, events=(type(plugin.events[0])("videos.added", broken, "to break"),))}
    monkeypatch.setattr(registry, "available", lambda: changed)
    with site.app_context():
        with write_transaction() as db:
            db.add(Setting(key="core_wrote", value="yes"))
            emit(db, "videos.added", video_ids=[1])
        assert get_db().get(Setting, "core_wrote") is not None  # the core's write committed
        problem = problems.last("example")
        assert problem is not None and "didn’t say it uses" in problem.detail
    page = site.alice.get("/admin/plugins").get_data(as_text=True)
    assert "Failed when videos.added" in page


def test_a_change_to_videos_reaches_plugins_before_and_after(site):
    from sanjuro.models import Video
    from sanjuro.plugin_host import changing

    video_id = _video(site, "Ran")
    _install(site)
    with site.app_context():
        with write_transaction() as db:
            video = db.get(Video, video_id)
            with changing(db, [video]):
                video.title = "Ran (1985)"
        with write_transaction() as db:
            with changing(db, [db.get(Video, video_id)], form={"example_note": "typed"}):
                pass
        with context("example").read() as db:
            assert db.execute(text("SELECT text FROM example_notes")).scalars().all() == ["typed"]


def test_form_fields_and_the_overview_come_from_plugins(site):
    from sanjuro.models import Video
    from sanjuro.plugin_host import slot

    video_id = _video(site)
    _install(site)
    with site.test_request_context():
        db = get_db()
        state.refresh(db)
        fields = slot("video_form", video=db.get(Video, video_id), form={"example_note": "kept"})
        assert 'name="example_note" value="kept"' in fields
        assert "Example notes: 0" in slot("library_overview")


def test_a_plugin_runs_only_the_programs_it_names(site):
    import sys as _sys

    from sanjuro.plugin_api import AccessDenied, run_child

    _install(site)
    with site.app_context(), context("example").scope():
        lines = run_child([_sys.executable, "-m", "tests.plugins.example.echo", "hello"], lambda: False, lambda _line: None, cwd=str(ROOT))
        assert lines == ["hello"]
        with pytest.raises(AccessDenied):
            run_child([_sys.executable, "-m", "sanjuro.cli"], lambda: False, lambda _line: None)
        with pytest.raises(AccessDenied):
            run_child(["ls"], lambda: False, lambda _line: None)


def test_unknown_events_and_slots_are_refused(site):
    from sanjuro.plugin_host import slot

    with site.app_context(), pytest.raises(ValueError):
        with write_transaction() as db:
            emit(db, "nothing.happened")
    with site.test_request_context(), pytest.raises(ValueError):
        slot("nowhere")


def test_the_schedule_decides_for_every_worker():
    from datetime import datetime, time

    night = schedule.Schedule(window=(time(23, 0), time(5, 0)), idle=True)
    assert schedule.decide(night, datetime(2026, 1, 1, 0, 30), 0) == "run"
    assert schedule.decide(night, datetime(2026, 1, 1, 12, 0), 0) == "watching"
    assert schedule.decide(night, datetime(2026, 1, 1, 12, 0), schedule.IDLE_AFTER_S) == "run"
    assert schedule.decide(night, datetime(2026, 1, 1, 0, 30), 0, paused=True) == "paused"
    assert schedule.decide(night, datetime(2026, 1, 1, 0, 30), 0, enabled=False) == "off"
    assert schedule.decide(schedule.Schedule(), datetime(2026, 1, 1, 12, 0), 0) == "window"


def test_the_hosts_reads_are_keyed(app):
    """`plugins` by primary key; `profile_prefs` by its key index when a plugin is uninstalled."""
    with app.app_context():
        db = get_db()
        for sql in (
            "SELECT name, state FROM plugins WHERE name IN ('a', 'b')",
            "DELETE FROM profile_prefs WHERE key >= 'example.' AND key < 'example/'",
        ):
            plan = " ".join(row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql)))
            assert "SCAN" not in plan, (sql, plan)


def test_the_plugins_commands(app):
    runner = app.test_cli_runner()
    assert "example\tavailable" in runner.invoke(args=["plugins", "list"]).output
    assert "isn't on" in runner.invoke(args=["plugins", "run", "example"]).output
    assert "no plugin called" in runner.invoke(args=["plugins", "run", "nothing"]).output
    out = runner.invoke(args=["plugins", "install", "example"]).output
    assert "Keeps its own tables" in out and "installed and on" in out
    ran = runner.invoke(args=["plugins", "run", "example"])
    assert ran.exit_code == 0 and "example: done" in ran.output
    assert "example is off" in runner.invoke(args=["plugins", "disable", "example"]).output
    assert runner.invoke(args=["plugins", "uninstall", "example", "--yes"]).exit_code == 0
    with app.app_context():
        assert select(PluginRow) is not None and not state.installed("example")


def test_the_servers_environment_gives_a_setting(site, monkeypatch):
    """`SANJURO_PLUGIN_<NAME>_<KEY>` is read instead of what's saved, which stays for when it's gone."""
    with site.app_context():
        lifecycle.install("example")
        ctx = context("example")
        with ctx.write() as db:
            ctx.settings.set(db, "api-key", "typed")
        monkeypatch.setenv("SANJURO_PLUGIN_EXAMPLE_API_KEY", "given")
        monkeypatch.setenv("SANJURO_PLUGIN_EXAMPLE_OTHER", "")
        with ctx.read() as db:
            assert ctx.settings.many(db, ["api-key", "other", "third"]) == {"api-key": "given"}
            assert ctx.settings.get(db, "api-key") == ctx.settings.given("api-key") == "given"
        monkeypatch.delenv("SANJURO_PLUGIN_EXAMPLE_API_KEY")
        with ctx.read() as db:
            assert ctx.settings.get(db, "api-key") == "typed" and ctx.settings.given("api-key") is None
