"""The Library area: one back office with a sidebar that shows each person their part of it
(docs/plans/2026-12-03-12-10-36-ui-cleanup.md)."""

import re
import sys
from dataclasses import replace
from types import ModuleType

import pytest
from flask import Blueprint, render_template_string

from sanjuro.plugin_api import NavItem, Plugin
from sanjuro.plugin_api.web import superuser_required
from sanjuro.plugin_host import access, lifecycle, registry

from .conftest import grant_to_user, new_client, signup
from .plugins import example

SETTINGS = """{% extends "layout.html" %}{% from "_macros.html" import page_tabs %}
{% block main %}<main class="adm"><h1>Hearing</h1>
{{ page_tabs([(url_for("hearing.queue"), "Queue", false), (url_for("hearing.settings"), "Settings", true)], "Hearing") }}</main>{% endblock %}"""


def _pages():
    bp = Blueprint("hearing", __name__)
    bp.add_url_rule("/settings", endpoint="settings", view_func=superuser_required(access.core_api(lambda: render_template_string(SETTINGS))))
    return bp


# A plugin for those who scan, with a queue and settings.
HEARING = Plugin(
    name="hearing", label="Hearing", version="1", description="", package="tests.plugins", license="Apache-2.0", api="1.0",
    queues=(replace(example.QUEUE, label="Hearing", who="scan", walks=()),), settings_page="hearing.settings", blueprint=_pages,
    nav=(NavItem("hearing", "Hearing", "hearing.queue", "scan", ("hearing.settings",)),),
)  # fmt: skip


@pytest.fixture
def hearing(monkeypatch):
    module = ModuleType("tests.plugins.hearing")
    module.PLUGIN = HEARING
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(registry, "EXTRA", [*registry.EXTRA, module.__name__])
    registry.reset()
    yield
    monkeypatch.undo()
    registry.reset()


@pytest.fixture
def site(hearing, make_app):
    app = make_app()
    with app.app_context():
        lifecycle.install("hearing")
    for name in ("alice", "bob", "carol"):  # alice, the first, is the admin
        signup(app.test_client(), name)
    grant_to_user(app, "bob", "library.scan")
    grant_to_user(app, "carol", "library.edit")
    app.alice, app.bob, app.carol = (new_client(app, name) for name in ("alice", "bob", "carol"))
    return app


def sidebar(page):
    found = re.search(r'<nav class="lib-side".*?</nav>', page, re.S)
    return found.group(0) if found else None


def links(nav):
    return re.findall(r'<a href="[^"]+"[^>]*>([^<]+)</a>', nav)


def current(nav):
    return re.findall(r'aria-current="page">([^<]+)<', nav)


def test_each_person_sees_their_part(site):
    admin = links(sidebar(site.alice.get("/library").data.decode()))
    assert admin[:2] == ["Overview", "Needs review"] and {"Users", "Backup &amp; restore", "Fields", "Rows"} <= set(admin) and "Genres" not in admin

    scanner = sidebar(site.bob.get("/library").data.decode())
    assert links(scanner) == ["Overview", "Hearing"] and "Organize" not in scanner and "Server" not in scanner

    editor = links(sidebar(site.carol.get("/library").data.decode()))
    assert "Metadata" in editor and "Rows" in editor and "Hearing" not in editor
    assert not {"Users", "Backup &amp; restore"} & set(editor)


def test_pages_mark_their_item(site):
    for path, item in (
        ("/library", "Overview"),
        ("/library/metadata", "Metadata"),
        ("/library/collections", "Rows"),
        ("/arrange/movies", "Rows"),
        ("/library/fields", "Fields"),
        ("/admin/users", "Users"),
        ("/plugins/hearing/settings", "Hearing"),
        ("/plugins/lookups/settings", "Lookups"),
        ("/library/genres", "Fields"),
    ):
        page = site.alice.get(path)
        assert page.status_code == 200, path
        assert current(sidebar(page.data.decode())) == [item], path


def test_browse_pages_have_no_sidebar(site):
    for path in ("/", "/movies", "/collections", "/account"):
        assert sidebar(site.alice.get(path).data.decode()) is None, path


def test_the_menu_puts_wide_pages_last_on_phones(site):
    """At 1020 px and below the sidebar is a menu; on phones its tablet-and-up pages come last."""
    page = site.alice.get("/library").data.decode()
    phone = re.search(r'<nav class="lib-menu-list lib-menu-phone".*?</nav>', page, re.S).group(0)
    first, _, last = phone.partition("Best on a larger screen")
    assert links(last) == ["Metadata", "Rows", "Fields", "Import rules"]
    assert "Metadata" not in links(first) and {"Overview", "Hearing", "Users", "Backup &amp; restore"} <= set(links(first))
    tablet = re.search(r'<nav class="lib-menu-list lib-menu-tablet".*?</nav>', page, re.S).group(0)
    assert links(tablet) == links(sidebar(page)) and "Best on a larger screen" not in tablet


def test_settings_sit_beside_their_queue(site):
    """Admins switch between a queue and its settings with tabs; a scanner sees the queue alone."""
    queue = site.alice.get("/plugins/hearing/queue").data.decode()
    assert 'href="/plugins/hearing/settings">Settings</a>' in queue
    assert 'href="/plugins/hearing/settings">Settings</a>' not in site.bob.get("/plugins/hearing/queue").data.decode()
    assert 'href="/plugins/lookups/queue">Queue</a>' in site.alice.get("/plugins/lookups/settings").data.decode()
    # Genres are Library's, for library editors: the Genre field's values, a page under Fields (no tabs).
    fields = site.carol.get("/library/fields").data.decode()
    assert 'href="/library/genres">Values</a>' in fields and "page-tabs" not in fields
    genres = site.carol.get("/library/genres").data.decode()
    main = genres[genres.index('<div class="lib-body">'):]
    assert re.search(r'class="md-crumbs"><a href="/library/fields">Fields</a></p>', main)
    assert "<h1>Genres</h1>" in main and "page-tabs" not in main
    assert site.bob.get("/library/genres").status_code == 403  # a scanner, not an editor
    assert site.alice.get("/admin/genres?open=x").headers["Location"].endswith("/library/genres?open=x")


def test_a_pages_title_is_its_sidebar_item(site):
    """Whatever tab is open, a Library page's title names the sidebar item it's under, and no page has a back
    arrow: the sidebar (or its menu) is the way around. Pages under another (a user, a rule) say so in breadcrumbs."""
    for path in (
        "/library", "/library/metadata", "/library/review", "/plugins/lookups/queue", "/plugins/lookups/settings",
        "/plugins/hearing/queue", "/plugins/hearing/settings", "/library/unplayable", "/arrange/home",
        "/arrange/movies", "/arrange/series", "/library/collections", "/library/fields",
        "/library/rules", "/admin/users", "/admin/signup", "/admin/roles", "/admin/backup",
    ):
        page = site.alice.get(path).data.decode()
        main = page[page.index('<div class="lib-body">'):]
        title = re.search(r"<h1>([^<]+)</h1>", main).group(1)
        assert [title.replace("&amp;", "&")] == [c.replace("&amp;", "&") for c in current(sidebar(page))], path
        assert 'class="back"' not in main and "md-crumbs" not in main.split("<h1>", 1)[0], path
