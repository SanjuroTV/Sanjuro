"""What the core does with the titles a plugin picks, and with its buttons under a title, with the tests' example plugin: its row
on Home (`rows`), its shelf on a title's page (`shelves`), who sees what in the Movies and Series carousels (`provides["featured"]`,
`provides["not_wanted"]`), its part of the row under a title (the `watch_bar` and `series_bar` slots), what it adds to those
pages' data, and what it says it makes again after a restore."""

from dataclasses import replace

import pytest

from sanjuro import plugin_host
from sanjuro.db import get_db, write_transaction
from sanjuro.library import featured, pages
from sanjuro.library.thumbs import thumb_path
from sanjuro.models import Video
from sanjuro.plugin_api import Action, Event, Row, Shelf, Slot
from sanjuro.plugin_host import lifecycle, problems, registry

from .conftest import PASSWORD, grant_to_role, new_client, profile_id, signup
from .library_helpers import add_video
from .test_library_web import ref

FILMS = ("Ikiru", "Ran", "Rashomon", "Alien", "Heat", "Yojimbo")


@pytest.fixture
def site(make_app, monkeypatch):
    """A small library, with the example plugin on. `site.says` is what it answers: `row`, `shelf`, `featured`, `refused`."""
    app = make_app()
    for name in ("alice", "bob"):  # alice, the first, is the admin
        signup(app.test_client(), name)
    grant_to_role(app, "user", "video.view")
    grant_to_role(app, "user", "playlist.edit.own")
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    with app.app_context(), write_transaction() as db:
        app.films = {}
        for n, title in enumerate(FILMS):
            video = add_video(db, f"{title}.mp4", title, year=1950 + n)
            video.description = f"{title}, described."
            app.films[title] = video.id
        app.episode = add_video(db, "Wire/1.mp4", "The Target", kind="episode", series="The Wire", season=1, episode=1)
        db.flush()
        app.series_id, app.episode_id = app.episode.series_id, app.episode.id
    for video_id in app.films.values():  # what a header needs, beside the description
        still = thumb_path(app.config["DATA_DIR"], video_id)
        still.parent.mkdir(parents=True, exist_ok=True)
        still.write_bytes(b"still")
    app.says = says = {"row": [], "shelf": [], "featured": None, "refused": set()}

    def offered(ctx, db, profile_id, page):
        if isinstance(says["featured"], Exception):
            raise says["featured"]
        return says["featured"]

    here = registry.available()["example"]
    bar = lambda ctx, db, **page: {"count": 7}  # noqa: E731
    monkeypatch.setitem(registry.available(), "example", replace(
        here,
        rows=(Row("home", "picks", "Picks", "What it picked", lambda ctx, db, profile_id: says["row"], after="watch_later"),),
        shelves=tuple(Shelf(page, "alike", "Alike", lambda ctx, db, subject, profile_id: says["shelf"], "") for page in ("watch", "series")),
        slots=(Slot("watch_bar", "example/_overview.html", bar, ""), Slot("series_bar", "example/_overview.html", bar, "")),
        page_data={"watch": lambda ctx, db, video: {"stars": 4}, "series": lambda ctx, db, series: {"stars": 5}},
        provides={"featured": offered, "not_wanted": lambda ctx, db, profile_id, kind, ids: {i for i in ids if (kind, i) in says["refused"]}},
        backup=replace(here.backup, remade="notes"),
    ))  # fmt: skip
    with app.app_context():
        lifecycle.install("example")
    return app


def page(client, address):
    return client.get(address).get_data(as_text=True)


def api(app, address):
    token = app.test_client().post("/api/v1/session", json={"identifier": "bob@example.com", "password": PASSWORD}).json["token"]
    return app.test_client().get(f"/api/v1{address}", headers={"Authorization": f"Bearer {token}"}).json


def test_its_row_on_home(site):
    site.says["row"] = [
        {"title": "Picks", "anchor": None, "items": [("video", site.films["Ran"]), ("series", site.series_id)]},
        {"title": "Because of", "anchor": ("video", site.films["Ikiru"]), "items": [("video", site.films["Alien"])]},
        {"title": "Nothing here", "anchor": None, "items": []},
    ]
    with site.app_context():
        assert pages.builtins("home") == ("continue", "watch_later", "picks", "movies", "series", "videos")
        assert [r.builtin for r in pages.rows_of(get_db(), "home")][:3] == ["continue", "watch_later", "picks"]
    home = page(site.bob, "/")
    assert "Picks" in home and "Because of" in home and ">Ikiru</a></h2>" in home and "Nothing here" not in home
    found = [s for s in api(site, "/home")["sections"] if s["kind"] == "picks"]
    assert [(s["plugin"], s["title"], len(s["entries"])) for s in found] == [("example", "Picks", 2), ("example", "Because of", 1)]
    arrange = page(site.alice, "/arrange/home")
    assert "Picks" in arrange and "What it picked" in arrange
    with site.app_context():
        lifecycle.disable("example")
    assert "Because of" not in page(site.bob, "/")


def test_its_shelf_on_a_titles_page(site):
    site.says["shelf"] = [("video", site.films["Ran"]), ("series", site.series_id), ("video", site.films["Heat"])]
    with site.app_context(), write_transaction() as db:
        db.get(Video, site.films["Heat"]).visible = False
    ikiru, wire = ref(site, "video", site.films["Ikiru"]), ref(site, "series", site.series_id)
    for address in (f"/watch/{ikiru}", f"/series/{wire}"):
        shelf = page(site.bob, address).split('id="shelf-example-alike"', 1)[1]
        assert ">Ran<" in shelf and "Heat" not in shelf, address
    (found,) = api(site, f"/videos/{ikiru}")["shelves"]
    assert (found["plugin"], found["key"], found["title"]) == ("example", "alike", "Alike")
    assert [e["kind"] for e in found["entries"]] == ["video", "series"]
    # Never on an episode's page; and none without items.
    assert "shelf-example-alike" not in page(site.bob, f"/watch/{ref(site, 'video', site.episode_id)}")
    site.says["shelf"] = []
    assert "shelf-example-alike" not in page(site.bob, f"/watch/{ikiru}") and api(site, f"/videos/{ikiru}")["shelves"] == []


def test_the_row_under_a_title(site):
    """What plugins put there, My List, Save to playlist and ⋯; facts and the description in a box below."""
    found = page(site.bob, f"/watch/{ref(site, 'video', site.films['Ikiru'])}")
    bar = found[found.index('class="watch-actions watch-bar"'):found.index('class="about"')]
    assert bar.index("Example notes: 7") < bar.index("data-my-list") < bar.index('class="wb-save"') < bar.index("wb-more")
    assert 'class="wb-phone"' in bar  # Save to playlist inside ⋯, for phones
    assert "Edit details" not in bar  # Bob isn't a library editor
    assert found.index("<h1>") < found.index("watch-bar") < found.index('class="about"')
    found = page(site.alice, f"/watch/{ref(site, 'video', site.episode_id)}")
    menu = found[found.index("wb-more"):]
    assert "Edit details" in menu and "Use this frame for the series" in menu and "Library" in menu
    wire = ref(site, "series", site.series_id)
    assert "Example notes: 7" in page(site.bob, f"/series/{wire}")
    assert api(site, f"/videos/{ref(site, 'video', site.episode_id)}")["plugins"]["example"] == {"stars": 4}
    assert api(site, f"/series/{wire}")["plugins"]["example"] == {"stars": 5}
    with site.app_context():
        lifecycle.disable("example")
    assert "Example notes" not in page(site.bob, f"/series/{wire}") and api(site, f"/series/{wire}")["plugins"] == {}


def test_the_more_menu_draws_dividers_only_between_shown_items(site):
    ikiru = ref(site, "video", site.films["Ikiru"])
    # Above "Library": only Save to playlist, which shows on phones alone. So a line on phones, none on desktops.
    assert 'class="wb-head wb-after-phone"' in page(site.alice, f"/watch/{ikiru}")
    # Resumed: Start over is above it at every width.
    site.alice.post(f"/watch/{ikiru}/progress", data={"position": "60"})
    assert 'class="wb-head wb-after"' in page(site.alice, f"/watch/{ikiru}")
    # Someone who isn't a library editor: no Library heading at all, and with only the phone's Save to playlist in it, no ⋯ on
    # larger screens.
    found = page(site.bob, f"/watch/{ref(site, 'video', site.films['Ran'])}")
    assert "wb-head" not in found and "wb-more wb-phone-only" in found


def carousel(app, name="bob", kind="movies"):
    with app.app_context():
        return featured.for_viewer(get_db(), kind, profile_id(app, name), limit=20)


def test_its_offer_leads_the_carousel(site):
    plain = carousel(site)
    ran, heat = site.films["Ran"], site.films["Heat"]
    with site.app_context(), write_transaction() as db:
        db.get(Video, heat).description = ""  # it can't make a header
    site.says["featured"] = [heat, ran, plain[0]]
    assert carousel(site)[:2] == [ran, plain[0]] and sorted(carousel(site)) == sorted(plain)
    site.says["featured"] = []  # it has nothing for them
    assert carousel(site) == plain
    site.bob.post(f"/watch/{ref(site, 'video', ran)}/progress", data={"position": "60"})
    site.says["featured"] = [ran]
    assert ran not in carousel(site)  # started


def test_the_first_plugin_that_offers_wins(site, monkeypatch):
    with site.app_context():
        lifecycle.install("second")
    other = registry.available()["second"]  # after the example, by name
    monkeypatch.setitem(registry.available(), "second", replace(other, provides={"featured": lambda ctx, db, profile_id, page: [1, 2]}))

    def answer(example):
        site.says["featured"] = example
        with site.app_context():
            return plugin_host.featured(get_db(), profile_id(site, "bob"), "movies")

    assert answer(None) == [1, 2]  # it offers nothing: the next one is asked
    assert answer([]) == []  # it has nothing for them: nobody else is asked
    assert answer([3]) == [3]


def test_a_failing_offer_leaves_the_day_s_picks(site):
    plain = carousel(site)
    site.says["featured"] = RuntimeError("no")
    assert carousel(site) == plain and site.bob.get("/movies").status_code == 200
    assert problems.last("example") is not None
    problems.clear("example")


def test_what_someone_doesnt_want_leaves_the_carousels(site):
    heat = site.films["Heat"]
    assert heat in carousel(site) and site.series_id in carousel(site, kind="series")
    site.says["refused"] = {("video", heat), ("series", site.series_id)}
    assert heat not in carousel(site) and site.series_id not in carousel(site, kind="series")


def test_what_it_makes_again_is_named(site):
    assert "featured picks, notes" in page(site.alice, "/admin/backup")


def test_a_command_tells_plugins_too(site, monkeypatch):
    """A command is a process of its own, which hasn't read yet which plugins are on."""
    heard = []
    here = registry.available()["example"]
    monkeypatch.setitem(registry.available(), "example", replace(here, events=(Event("featured.built", lambda ctx, db, **data: heard.append(data), ""),)))
    with site.app_context():
        lifecycle.install("example")  # what it uses now, approved
    site.extensions.pop("sanjuro.plugins")
    assert site.test_cli_runner().invoke(args=["featured", "refresh"]).exit_code == 0
    assert [set(data) for data in heard] == [{"movie_ids", "series_ids"}]


def test_its_links_and_buttons_sit_in_core_pages(site, monkeypatch):
    """`Plugin.actions`: a series' ⋯ menu (and where its description would be), the Metadata list's menu, and Fix up."""
    here = registry.available()["example"]
    monkeypatch.setitem(registry.available(), "example", replace(here, actions=(
        Action("series", "Annotate this series…", "example.page", fills=("description",)),
        Action("metadata_bulk", "Annotate the ticked ones", "example.page"),
        Action("fix_up", "Notes to finish", "example.page", description="Notes that stop halfway."),
    )))  # fmt: skip
    with site.app_context():
        lifecycle.install("example")
    series = f"/series/{ref(site, 'series', site.series_id)}"
    shown = page(site.alice, series)
    assert "Annotate this series…" in shown and ">Annotate this series</a> to fill it in" in shown
    assert "Annotate this series" not in page(site.bob, series)  # not an editor
    assert "Annotate the ticked ones" in page(site.alice, "/library/metadata")
    assert "Notes that stop halfway." in page(site.alice, "/library")
    with site.app_context():
        lifecycle.disable("example")
    assert "Annotate this series" not in page(site.alice, series)
