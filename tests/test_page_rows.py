"""Page rows: Home, Movies and Series arranged by library editors; library collections on no page; the
personal Collections page; and Manage → Library collections."""

import re

import pytest
from sqlalchemy import select

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import collection_store, pages, paging, rules
from sanjuro.models import Collection, FieldValue, Profile, User, utcnow

from .conftest import grant_to_role, new_client, signup
from .library_helpers import add_video
from .test_backup import make_backup, restore


@pytest.fixture
def site(make_app):
    app = make_app()
    signup(app.test_client(), "alice")  # first account: admin, a library editor
    signup(app.test_client(), "bob")
    signup(app.test_client(), "carol")
    for code in ("video.view", "playlist.edit.own"):
        grant_to_role(app, "user", code)
    app.alice, app.bob, app.carol = (new_client(app, name) for name in ("alice", "bob", "carol"))
    _APP.append(app)
    with app.app_context(), write_transaction() as db:
        app.films = {}
        for i, (title, genre) in enumerate((("Ikiru", "Drama"), ("Rio Bravo", "Western"), ("Alien", "Horror"), ("Ran", "Drama"))):
            app.films[title] = add_video(db, f"{title}.mp4", title, year=1950 + i, values={"genre": [genre]}).id
        app.episode = add_video(db, "Wire/S01E01.mp4", "The Target", kind="episode", series="The Wire", season=1, episode=1)
        app.series_id = app.episode.series_id
    return app


_APP = []


def ref(kind, number):
    """A public id; it needs the app's key, so this uses the test's app."""
    with _APP[-1].app_context():
        return public_ids.encode(kind, number)


def library_collection(db, title, *items, smart=None, owner_id=None, visibility=None):
    """A library collection (visible unless told otherwise), or with `owner_id` a personal one (private)."""
    if visibility is None:
        visibility = "public" if owner_id is None else "private"
    now = utcnow()
    found = Collection(
        id=public_ids.new_id(db, "collection"), title=title, sort_title=title, description="", owner_id=owner_id,
        visibility=visibility, rules=smart, created_at=now, updated_at=now,
    )  # fmt: skip
    db.add(found)
    db.flush()
    for kind, target in items:
        collection_store.append_entry(db, found.id, **{f"{kind}_id": target}, added_by=None)
    return found


def save_rows(client, page, keys, off=()):
    response = client.post(f"/arrange/{page}", data={"row": list(keys), "shown": [k for k in keys if k not in off], "action": "save"})
    assert response.status_code == 302, response.data
    return response


def shelf_titles(body):
    """The rows a person sees; an empty My List row waits on the page, hidden."""
    return re.findall(r'<section class="shelf"(?![^>]*\bhidden\b)[^>]*>\s*<h2 id="[^"]+"[^>]*>(?:<a href="[^"]*">)?([^<]+?)\s*<', body)


# The migration


# Arranging pages


def test_arranging_movies_mixes_genres_and_collections(site):
    with site.app_context(), write_transaction() as db:
        picks = library_collection(db, "Staff picks", ("video", site.films["Ran"]), ("video", site.films["Alien"]))
        values = {v.value: v.id for v in db.scalars(select(FieldValue).where(FieldValue.value.in_(["Drama", "Western", "Horror"])))}
    assert site.alice.post(f"/library/collections/{ref('collection', picks.id)}/place", data={"page": "movies", "on": "1"}).status_code == 302
    default = site.bob.get("/movies").data.decode()
    assert shelf_titles(default)[:2] == ["Staff picks", "Recently added"]  # a newly placed row goes first

    western, drama = f"g:{values['Western']}", f"g:{values['Drama']}"
    save_rows(site.alice, "movies", [western, "b:recent", f"c:{ref('collection', picks.id)}", drama, "b:other_genres"], off=[drama])
    page = site.bob.get("/movies").data.decode()
    titles = shelf_titles(page)
    assert titles[:3] == ["Western", "Recently added", "Staff picks"]
    assert "Drama" not in titles  # off this page, and not among the other genres either
    assert titles[3:] == ["Horror"]  # every other genre
    # The lazily loaded genre rows skip placed genres too.
    more = site.bob.get("/movies/shelves", query_string={"after": paging.encode_cursor([99, 0])})
    assert more.status_code == 200 and "Western" not in more.data.decode() and "Drama" not in more.data.decode()

    arrange = site.alice.get("/arrange/movies").data.decode().split('class="arrange-list"', 1)[1]
    assert arrange.index("Western") < arrange.index("Recently added") < arrange.index("Staff picks")
    assert 'value="g:' in arrange and "Every other genre" in arrange


def test_arrange_works_without_javascript(site):
    keys = ["b:recent", "b:other_genres"]
    moved = site.alice.post("/arrange/movies", data={"row": keys, "shown": keys, "action": "down:b:recent"}).data.decode()
    assert moved.index("Every other genre") < moved.index("Recently added") and "Not saved yet" in moved
    with site.app_context():
        drama = get_db().scalar(select(FieldValue.id).where(FieldValue.value == "Drama"))
    added = site.alice.post(
        "/arrange/movies", data={"row": keys, "shown": keys, "pos-b:recent": "2", "pos-b:other_genres": "1", "action": "add", "add": f"g:{drama}"}
    ).data.decode()
    assert added.index("Every other genre") < added.index("Recently added") < added.index(">Drama<")
    site.alice.post("/arrange/movies", data={"row": keys, "shown": keys, "pos-b:recent": "2", "pos-b:other_genres": "1", "action": "save"})
    with site.app_context():
        assert [r.label for r in pages.rows_of(get_db(), "movies")] == ["Every other genre", "Recently added", "Everything else"]  # not arranged: last
    assert site.alice.get("/arrange/nowhere").status_code == 404
    assert site.bob.post("/arrange/movies", data={"row": keys, "action": "save"}).status_code == 403


def test_home_rows_follow_the_arrangement(site):
    with site.app_context(), write_transaction() as db:
        picks = library_collection(db, "Staff picks", ("video", site.films["Ran"]))
    site.bob.post(f"/watch/{ref('video', site.films['Ikiru'])}/progress", data={"position": "60"})
    save_rows(site.alice, "home", ["b:series", f"c:{ref('collection', picks.id)}", "b:continue", "b:movies", "b:watch_later"], off=["b:movies"])
    titles = shelf_titles(site.bob.get("/").data.decode())
    assert titles == ["Series", "Staff picks", "Continue watching"]


# Library collections on no page


def test_there_is_no_hidden_setting(site):
    with site.app_context(), write_transaction() as db:
        loose = library_collection(db, "Loose", ("video", site.films["Ran"]))
    cid = ref("collection", loose.id)
    assert site.alice.post(f"/library/collections/{cid}/hidden", data={"hidden": "1"}).status_code == 404
    for url in ("/library/collections", f"/c/{cid}/edit", "/collections/new?owner=library"):
        assert 'name="hidden"' not in site.alice.get(url).data.decode(), url


def test_a_hidden_library_collection_is_for_editors_only(site):
    with site.app_context(), write_transaction() as db:
        loose = library_collection(db, "Loose", ("video", site.films["Ran"]), visibility="private")
        video = ref("video", site.films["Ran"])
    cid = ref("collection", loose.id)
    assert site.bob.get(f"/c/{cid}").status_code == 404
    assert site.bob.get(f"/movies/collection/{cid}/more", query_string={"after": "e30"}).status_code == 404
    assert f"/c/{cid}" not in site.bob.get(f"/watch/{video}?in=collection:{cid}").data.decode()
    for url in ("/", "/movies", "/series", "/collections", "/search?q=loose"):
        assert "Loose" not in site.bob.get(url).data.decode(), url
    assert site.alice.get(f"/c/{cid}").status_code == 200
    assert "Hidden · on no page" in site.alice.get("/library/collections").data.decode()
    assert "Hidden</span> · on no page" in site.alice.get(f"/c/{cid}").data.decode()
    # Its rows wait until it's visible: Manage's pills are locked.
    assert site.alice.post(f"/library/collections/{cid}/place", data={"page": "movies", "on": "1"}).status_code == 409
    assert site.alice.post(f"/library/collections/{cid}/visibility", data={"visible": "1"}).status_code == 302
    assert site.bob.get(f"/c/{cid}").status_code == 200


def test_a_visible_library_collection_on_no_page_is_found_but_not_shown(site):
    """A movie series: in search and by its link, playing in its order, but a row nowhere."""
    with site.app_context(), write_transaction() as db:
        saga = library_collection(db, "Saga", ("video", site.films["Ran"]), ("video", site.films["Ikiru"]))
        first = ref("video", site.films["Ran"])
    cid = ref("collection", saga.id)
    assert site.bob.get(f"/c/{cid}").status_code == 200
    assert f"/c/{cid}" in site.bob.get("/search?q=saga").data.decode()
    watch = site.bob.get(f"/watch/{first}?in=collection:{cid}").data.decode()
    assert "Up next" in watch and "Ikiru" in watch
    for url in ("/", "/movies", "/series"):
        assert "Saga" not in shelf_titles(site.bob.get(url).data.decode()), url
    assert "On no page · found in search and by its link" in site.alice.get("/library/collections").data.decode()
    assert "Visible</span> · On no page" in site.alice.get(f"/c/{cid}").data.decode()


def test_hiding_keeps_the_rows_and_showing_brings_them_back(site):
    with site.app_context(), write_transaction() as db:
        picks = library_collection(db, "Picks", ("video", site.films["Ran"]))
        pages.place(db, picks, "home", True)
        pages.place(db, picks, "movies", True)
    cid = ref("collection", picks.id)
    before = [r.label for r in _rows(site, "movies")]
    assert "Picks" in shelf_titles(site.bob.get("/movies").data.decode())

    assert site.alice.post(f"/library/collections/{cid}/visibility", data={"visible": "0"}).status_code == 302
    with site.app_context():
        assert pages.placements(get_db(), [picks.id])[picks.id] == {"home", "movies"}
    for client in (site.bob, site.alice):  # a page shows what viewers see, editors too
        for url in ("/", "/movies"):
            assert "Picks" not in shelf_titles(client.get(url).data.decode()), url
    assert site.bob.get(f"/c/{cid}").status_code == 404
    manage = site.alice.get("/library/collections").data.decode()
    assert "Hidden · comes back on Home, Movies" in manage
    row = manage.split(">Picks</b>", 1)[1].split("</tr>", 1)[0]
    assert 'aria-pressed="true"' not in row and row.count("disabled") == 3

    # Arrange lists it in place, locked; saving without its box (disabled, so not posted) keeps it.
    arrange = site.alice.get("/arrange/movies").data.decode()
    assert "Hidden · keeps this place" in arrange
    assert re.search(rf'value="c:{cid}"[^>]*disabled', arrange)
    keys = re.findall(r'name="row" value="([^"]+)"', arrange)
    assert keys.index(f"c:{cid}") == before.index("Picks")
    moved = [f"c:{cid}"] + [k for k in keys if k != f"c:{cid}"]
    save_rows(site.alice, "movies", moved, off=[f"c:{cid}"])
    # Add a row doesn't offer it, and posting it anyway adds nothing.
    with site.app_context(), write_transaction() as db:
        other = library_collection(db, "Other", ("video", site.films["Alien"]), visibility="private")
    other_id = ref("collection", other.id)
    assert f"c:{other_id}" not in site.alice.get("/arrange/movies").data.decode()  # Add a row skips it
    site.alice.post("/arrange/movies", data={"row": moved, "shown": moved[1:], "action": "add", "add": f"c:{other_id}"})
    with site.app_context():
        assert pages.placements(get_db(), [other.id])[other.id] == set()

    assert site.alice.post(f"/library/collections/{cid}/visibility", data={"visible": "1"}).status_code == 302
    with site.app_context():
        assert pages.placements(get_db(), [picks.id])[picks.id] == {"home", "movies"}
        assert [r.label for r in _rows(site, "movies")][0] == "Picks"  # where Arrange left it
    assert "Picks" in shelf_titles(site.bob.get("/movies").data.decode())
    assert "Picks" in shelf_titles(site.bob.get("/").data.decode())


def _rows(site, page):
    with site.app_context():
        return pages.rows_of(get_db(), page)


def test_manage_toggles_placement_and_refuses_what_cant_be_a_row(site):
    with site.app_context(), write_transaction() as db:
        smart = library_collection(db, "Smart", smart=rules.validate(db, {"match": [], "sort": "title"}))
        bobs = library_collection(db, "Bob's", owner_id=db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com")))
    smart_id, bobs_id = ref("collection", smart.id), ref("collection", bobs.id)

    def place(cid, page, on="1"):
        return site.alice.post(f"/library/collections/{cid}/place", data={"page": page, "on": on})

    assert place(smart_id, "home").status_code == 302
    assert place(smart_id, "series").status_code == 400  # smart collections list videos
    assert place(bobs_id, "home").status_code == 404  # personal collections aren't rows
    assert place(smart_id, "nowhere").status_code == 400
    with site.app_context():
        assert pages.placements(get_db(), [smart.id])[smart.id] == {"home"}
    assert place(smart_id, "home", "0").status_code == 302
    with site.app_context():
        assert pages.placements(get_db(), [smart.id])[smart.id] == set()
    manage = site.alice.get("/library").data.decode()
    assert 'href="/library/collections"' in manage


def test_the_collection_form_sets_visibility_and_points_to_rows(site):
    """Where a library collection is a row is set in Library → Rows; the form and the editor say where and link there."""
    created = site.alice.post(
        "/collections/new", data={"title": "Weekend", "owner": "library", "places_sent": "1", "place": ["home", "series"]}
    )
    assert created.status_code == 302
    public = re.search(r"/c/([A-Za-z0-9_-]+)", created.headers["Location"]).group(1)
    with site.app_context():
        collection = get_db().get(Collection, public_ids.decode("collection", public))
        assert pages.placements(get_db(), [collection.id])[collection.id] == set()  # the form doesn't place it
        assert collection.visibility == "public"  # new library collections start visible
    assert "add it in Library → Rows" in site.alice.get(f"/c/{public}").data.decode()
    new = site.alice.get("/collections/new?owner=library").data.decode()
    assert re.search(r'value="public" checked', new) and "Library editors only" in new
    assert "Show as a row on" not in new and "once it’s made, add it in <b>Library → Rows</b>" in new
    # A hand-ordered collection's settings live in the editor: the form sends it there.
    moved = site.alice.get(f"/c/{public}/edit?from=movies")
    assert moved.status_code == 302 and moved.headers["Location"].endswith(f"/c/{public}?edit=1&from=movies")


def test_the_editor_sets_visibility_and_keeps_rows(site):
    with site.app_context(), write_transaction() as db:
        picks = library_collection(db, "Picks", ("video", site.films["Ran"]))
        pages.place(db, picks, "home", True)
        bob = db.scalar(select(Profile.id).join(User, User.id == Profile.account_id).where(User.email == "bob@example.com"))
        bobs = library_collection(db, "Bob's", ("video", site.films["Ran"]), owner_id=bob)
    cid, bobs_id = ref("collection", picks.id), ref("collection", bobs.id)

    def placed():
        return pages.placements(get_db(), [picks.id])[picks.id]

    editor = site.alice.get(f"/c/{cid}?edit=1").data.decode()
    assert "Visible to" in editor and "Library editors only" in editor and "Show as a row on" not in editor
    assert "On Home · <a href=\"/library/collections\">Change in Rows</a>" in editor
    page = site.alice.get(f"/c/{cid}").data.decode()
    assert ">Settings<" not in page and "Visible</span> · Shown on Home" in page

    # Hiding and showing it again leaves its rows where they were; places posted by an old page are ignored.
    site.alice.post(f"/c/{cid}/save", data={"title": "Picks", "visibility": "private", "places_sent": "1", "place": ["movies"]})
    with site.app_context():
        assert placed() == {"home"} and get_db().get(Collection, picks.id).visibility == "private"
    assert "its rows keep their places" in site.alice.get(f"/c/{cid}?edit=1").data.decode()
    site.alice.post(f"/c/{cid}/save", data={"title": "Picks", "visibility": "public"})
    with site.app_context():
        assert placed() == {"home"} and get_db().get(Collection, picks.id).visibility == "public"

    mine = site.bob.get(f"/c/{bobs_id}?edit=1").data.decode()
    assert "Visible to" in mine and "Only me" in mine and "Change in Rows" not in mine
    site.bob.post(f"/c/{bobs_id}/save", data={"title": "Bob's", "visibility": "public", "places_sent": "1", "place": ["home"]})
    with site.app_context():
        assert get_db().get(Collection, bobs.id).visibility == "public"
        assert pages.placements(get_db(), [bobs.id])[bobs.id] == set()  # personal collections aren't rows


def test_a_hidden_smart_collection_keeps_its_rows(site):
    with site.app_context(), write_transaction() as db:
        smart = library_collection(db, "Smart", smart=rules.validate(db, {"match": [], "sort": "title"}), visibility="private")
        pages.append(db, "home", collection_id=smart.id)
    cid = ref("collection", smart.id)
    form = site.alice.get(f"/c/{cid}/edit").data.decode()
    assert "Rows: on Home" in form and "Change in Rows" in form
    site.alice.post(f"/c/{cid}/edit", data={"title": "Smart", "visibility": "private", "sort": "title"})
    with site.app_context():
        assert pages.placements(get_db(), [smart.id])[smart.id] == {"home"}


def test_collections_page_is_personal(site):
    with site.app_context(), write_transaction() as db:
        users = {name: pid for name, pid in db.execute(select(Profile.name, Profile.id))}
        library_collection(db, "Staff picks", ("video", site.films["Ran"]))
        older = library_collection(db, "Zebra", *[("video", i) for i in site.films.values()], owner_id=users["bob"], visibility="public")
        newer = library_collection(db, "Apple", ("series", site.series_id), owner_id=users["bob"])
        older.updated_at = newer.updated_at.replace(year=2000)
        library_collection(db, "Carols public", ("video", site.films["Alien"]), owner_id=users["carol"], visibility="public")
        library_collection(db, "Carols private", owner_id=users["carol"])
    site.bob.post("/collections/watch-later", data={"video_id": ref("video", site.films["Ikiru"])})
    page = site.bob.get("/collections").data.decode()
    assert "Staff picks" not in page and "Carols private" not in page
    assert 'id="later-title"' not in page  # My List has its own page now
    assert page.index("Your playlists") < page.index("Public playlists from others")
    mine = page.split("Your playlists", 1)[1].split("Public playlists from others", 1)[0]
    assert mine.index("Apple") < mine.index("Zebra")  # recently changed first
    assert "cover-mosaic" in mine and "Playlist · 4 items" in mine  # four films: a four-picture cover
    assert ">Watch later<" not in mine and ">My List<" not in mine
    by_title = site.bob.get("/collections?sort=title").data.decode().split("Your playlists", 1)[1]
    assert by_title.index("Apple") < by_title.index("Zebra")
    others = page.split("Public playlists from others", 1)[1]
    assert "Carols public" in others and "carol · Playlist · 1 item" in others and "Zebra" not in others
    assert "Zebra" in site.carol.get("/collections").data.decode().split("Public playlists from others", 1)[1]
    assert site.bob.get("/collections?tab=library").headers["Location"].endswith("/collections")
    assert site.alice.get("/collections?tab=library").headers["Location"].endswith("/library/collections")


# Backup & restore


def test_backup_carries_placement_and_genre_rows(site, make_app, tmp_path):
    with site.app_context():
        with write_transaction() as db:
            shown = library_collection(db, "Shown", ("video", site.films["Ran"]))
            library_collection(db, "Put away", ("video", site.films["Ikiru"]))
            pages.place(db, shown, "home", True)
            pages.place(db, shown, "movies", True)
            waiting = library_collection(db, "Waiting", ("video", site.films["Ran"]))
            pages.place(db, waiting, "home", True)
            waiting.visibility = "private"  # hidden, its Home row kept
            western = db.scalar(select(FieldValue.id).where(FieldValue.value == "Western"))
            pages.append(db, "movies", value_id=western)
        path = make_backup(site, tmp_path)
    other = make_app()
    signup(other.test_client(), "alice")
    with other.app_context(), write_transaction() as db:
        for title, genre in (("Ikiru", "Drama"), ("Rio Bravo", "Western"), ("Ran", "Drama")):
            add_video(db, f"{title}.mp4", title, values={"genre": [genre]})
    restored = restore(other, path)
    assert {text: n for _kind, n, text in restored["library_collections"]["chips"]}["shelves"] == 3
    with other.app_context():
        db = get_db()
        found = {c.title: c for c in db.scalars(select(Collection).where(Collection.owner_id.is_(None)))}
        assert pages.placements(db, [found["Put away"].id])[found["Put away"].id] == set()
        assert pages.placements(db, [found["Shown"].id])[found["Shown"].id] == {"home", "movies"}
        assert pages.placements(db, [found["Waiting"].id])[found["Waiting"].id] == {"home"}
        assert {t: found[t].visibility for t in ("Shown", "Put away", "Waiting")} == {
            "Shown": "public", "Put away": "public", "Waiting": "private",
        }  # fmt: skip
        assert "Western" in [r.label for r in pages.rows_of(db, "movies") if r.kind == "genre"]
    again = restore(other, path)  # restoring twice changes nothing
    with other.app_context():
        assert len(pages.rows_of(get_db(), "movies")) == len([r for r in pages.rows_of(get_db(), "movies")])
        assert sum(1 for r in pages.rows_of(get_db(), "movies") if r.kind == "genre") == 1
    assert again["library_collections"]["chips"] == restored["library_collections"]["chips"]


def test_old_shelves_pin_to_home(site, make_app, tmp_path):
    """Shelves written before page rows have `on_home`; restoring makes that a Home row."""
    from .test_backup import edit_backup

    with site.app_context(), write_transaction() as db:
        library_collection(db, "Old pin", ("video", site.films["Ran"]))
        library_collection(db, "Old loose", ("video", site.films["Ran"]))

    def old_style(name, data):
        if name == "pages.json":
            return None
        if name == "library_collections.json":
            for entry in data:
                entry.pop("places", None)
                entry.pop("hidden", None)
                entry.pop("visible", None)  # nor visibility of their own: visible while on a page
                entry["visibility"] = "private"
                if entry["title"] == "Old pin":
                    entry.update(on_home=True, home_position=0)
        return data

    old = edit_backup(make_backup(site, tmp_path), tmp_path / "old.zip", old_style)
    other = make_app()
    signup(other.test_client(), "alice")
    with other.app_context(), write_transaction() as db:
        add_video(db, "Ran.mp4", "Ran")
    restore(other, old)
    with other.app_context():
        db = get_db()
        pin = db.scalar(select(Collection).where(Collection.title == "Old pin"))
        assert pages.placements(db, [pin.id])[pin.id] == {"home"} and pin.visibility == "public"
        assert db.scalar(select(Collection.visibility).where(Collection.title == "Old loose")) == "private"


def test_a_rows_edit_link_opens_the_editor(site):
    with site.app_context(), write_transaction() as db:
        picks = library_collection(db, "Picks", ("video", site.films["Ran"]))
        smart = library_collection(db, "Smart picks", smart=rules.validate(db, {"match": [], "sort": "title"}))
        for collection in (picks, smart):
            pages.place(db, collection, "movies", True)
    page = site.alice.get("/movies").data.decode()
    hand = re.search(r'>Picks</a>\s*<span class="row-tools">.*?<a href="([^"]+)"', page, re.S).group(1).replace("&amp;", "&")
    rules_link = re.search(r'>Smart picks</a>\s*<span class="row-tools">.*?<a href="([^"]+)"', page, re.S).group(1).replace("&amp;", "&")
    assert "edit=1" in hand and "from=movies" in hand
    assert rules_link.endswith("/edit?from=movies")
    assert "Editing" in site.alice.get(hand).data.decode()
    assert "Smart rules" in site.alice.get(rules_link).data.decode()
    assert "row-tools" not in site.bob.get("/movies").data.decode()
