import re
from pathlib import Path

import pytest
from sqlalchemy import event, func, select, text

from sanjuro import public_ids
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import collection_store, lists, meta, pages
from sanjuro.library.paging import page_sql
from sanjuro.models import Collection, Field, CollectionItem, ImportRule, LibraryStats, ScanRun, Series, Video, WatchProgress, utcnow

from .conftest import grant_to_role, new_client, profile_id, set_pref, signup
from .library_helpers import add_video
from .test_scan import Probe, put, run_scan

FILES = {
    "Ikiru (1952).mp4": b"ikiru" * 1000,
    "Seven Samurai (1954).mp4": b"samurai" * 1000,
    "Kurosawa/Rashomon (1950).mp4": b"rashomon" * 1000,
    "Wire/Season 1/S01E01.mp4": b"e1" * 1000,
    "Wire/Season 1/S01E02.mp4": b"e2" * 1000,
    "Wire/Season 2/S02E01.mp4": b"e3" * 1000,
    "broken.avi": b"broken",
}


@pytest.fixture
def library(make_app, tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    for rel, data in FILES.items():
        put(content, rel, data)
    put(content, "Wire/Season 1/S01E01.en.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    app = make_app(CONTENT_DIR=str(content))
    with app.app_context():
        run_scan(content, probe=Probe())
        with write_transaction() as db:
            by_title = {v.title: v for v in db.scalars(select(Video))}
            meta.apply_changes(db, by_title["Ikiru"], {"genre": ["Drama"], "director": "Akira Kurosawa"})
            meta.apply_changes(db, by_title["Seven Samurai"], {"genre": ["Drama", "Action"], "director": "Akira Kurosawa"})
            meta.apply_changes(db, by_title["Rashomon"], {"genre": ["Drama"], "director": "Akira Kurosawa"})
    signup(app.test_client(), "alice")  # first account: admin
    signup(app.test_client(), "bob")
    signup(app.test_client(), "carol")
    for code in ("video.view", "playlist.edit.own"):
        grant_to_role(app, "user", code)
    app.alice, app.bob, app.carol = (new_client(app, name) for name in ("alice", "bob", "carol"))
    return app


class Ref(int):
    """An internal id that prints as its public id.

    It works as-is in database calls, and becomes the public id in f-string URLs
    and form posts, which only accept public ids.
    """

    def __new__(cls, number, public):
        ref = super().__new__(cls, number)
        ref.public = public
        return ref

    def __str__(self):
        return self.public

    def __format__(self, spec):
        return format(self.public, spec)

    def __repr__(self):
        return f"Ref({int(self)}, {self.public!r})"


def ref(app, kind, number):
    with app.app_context():
        return Ref(number, public_ids.encode(kind, number))


def ids(app):
    with app.app_context():
        return {v.title: ref(app, "video", v.id) for v in get_db().scalars(select(Video))}


def wire(app):
    with app.app_context():
        return ref(app, "series", get_db().scalar(select(Series.id).where(Series.title == "Wire")))


# Access policy


def test_browsing_needs_login_and_video_view(library):
    anon = library.test_client()
    grant_to_role(library, "anonymous", "video.view")
    video_id = ids(library)["Ikiru"]
    for url in ("/", "/movies", "/search?q=x", "/series", f"/watch/{video_id}", f"/media/{video_id}", "/collections"):
        response = anon.get(url)
        assert response.status_code == 302 and "/login" in response.headers["Location"], url


def test_users_without_video_view_see_a_note_and_get_403(library):
    signup(library.test_client(), "dave")
    from .conftest import revoke_from_role

    revoke_from_role(library, "user", "video.view")
    dave = new_client(library, "dave")
    assert b"No library access yet" in dave.get("/").data
    assert dave.get("/movies").status_code == 403
    assert dave.get("/movies/more").status_code == 403
    assert dave.get("/movies/shelves").status_code == 403
    assert dave.get("/series/more").status_code == 403
    assert dave.get(f"/media/{ids(library)['Ikiru']}").status_code == 403
    assert dave.get("/account").status_code == 200


def test_admin_pages_need_library_edit(library):
    for url in ("/library", "/library/metadata", "/library/review", "/library/fields", "/library/rules", "/admin/backup", "/library/unplayable"):
        assert library.bob.get(url).status_code == 403, url
        assert library.alice.get(url).status_code == 200, url


def test_hidden_videos_are_404_except_for_editors(library):
    video_id = ids(library)["Ikiru"]
    with library.app_context(), write_transaction() as db:
        meta.set_visible(db, db.get(Video, video_id), False)
    assert library.bob.get(f"/watch/{video_id}").status_code == 404
    page = library.alice.get(f"/watch/{video_id}")
    assert page.status_code == 200 and b"missing" in page.data
    assert library.alice.get(f"/media/{video_id}").status_code == 404


# Pages


def test_pages_render(library):
    v = ids(library)
    series_id = wire(library)
    for url in (
        "/",
        "/browse/genre/Drama?order=title",
        "/everything?order=oldest",
        "/movies",
        "/movies/all",
        "/movies/all?order=title",
        "/series",
        "/series/all",
        f"/series/{series_id}",
        f"/series/{series_id}?season=2",
        "/search?q=samurai",
        "/everything?kind=movie",
        "/everything?kind=video",
        "/search/browse",
        "/collections",
        "/collections/new",
        f"/watch/{v['Ikiru']}",
        "/account",
    ):
        response = library.bob.get(url)
        assert response.status_code == 200, url
    drama = library.bob.get("/browse/genre/Drama?order=title").data.decode()
    assert drama.index("Ikiru") < drama.index("Rashomon") < drama.index("Seven Samurai")
    assert b"Seven Samurai" in library.bob.get("/search?q=samurai").data
    assert b"Ikiru" not in library.bob.get("/search?q=samurai").data
    seasons = library.bob.get(f"/series/{series_id}").data.decode()
    assert "Season 2" in seasons and "Episode 1" in seasons
    series_index = library.bob.get("/series").data.decode()
    # Posters by default: a series without one gets one made from its first episode's still.
    assert 'class="thumb poster"' in series_index and "made-poster" in series_index and "/thumb/" in series_index
    movies = library.bob.get("/movies").data.decode()
    assert set(re.findall(r'class="feature-title">([^<]+)', movies)) == {"Seven Samurai", "Ikiru", "Rashomon"}
    assert "Wire" not in movies
    assert movies.count("data-slide") == 3 and movies.count("data-crumb") == 3
    assert "All movies" not in movies
    assert "Recently added" in movies and 'href="/movies/all?order=added"' in movies
    assert movies.index('href="/movies/genre/Drama?order=added"') < movies.index('href="/movies/genre/Action?order=added"')
    assert "1954 · Action, Drama" in movies and "1952 · Drama" in movies
    assert "movies.js" in movies
    moved = library.bob.get("/movies?order=title")
    assert moved.status_code == 302 and moved.location.endswith("/movies/all?order=title")
    by_title = library.bob.get("/movies/all?order=title").data.decode()
    assert "data-feature" not in by_title and "movie-shelf" not in by_title
    assert "All movies" in by_title and 'aria-label="Back to Movies"' in by_title
    assert "Save as smart collection" not in by_title
    assert "Save as smart collection" not in library.bob.get("/movies/genre/Drama").data.decode()
    assert by_title.index("Ikiru") < by_title.index("Rashomon") < by_title.index("Seven Samurai")
    home = library.bob.get("/").data.decode()
    assert 'href="/movies"' in home and home.index("Seven Samurai") < home.index("Wire")
    for url in ("/browse", "/browse/genre", "/browse/kind", "/browse/kind/movie", "/browse/kind/episode"):
        assert library.bob.get(url).status_code == 404, url


def test_back_arrow_returns_to_the_shelf_that_opened_the_page(library):
    v = ids(library)
    show = wire(library)
    with library.app_context():
        episode = ref(library, "video", get_db().scalar(select(Video.id).where(Video.series_id == show)))
    cid = make_collection(library.alice, title="Shelf Films", owner="library", place="movies")
    with library.app_context(), write_transaction() as db:
        collection_store.append_entry(db, cid, video_id=v["Ikiru"], added_by=None)
        collection_store.append_entry(db, cid, series_id=show, added_by=None)

    assert f'href="/c/{cid}?from=movies"' in library.bob.get("/movies").data.decode()
    opened = library.bob.get(f"/c/{cid}", query_string={"from": "movies"}).data.decode()
    assert 'aria-label="Back to Movies"' in opened and 'href="/movies"' in opened
    assert f'href="/series/{show}?from=c{cid}.movies"' in opened
    show_page = library.bob.get(f"/series/{show}", query_string={"from": f"c{cid}.movies"}).data.decode()
    assert 'aria-label="Back to Shelf Films"' in show_page and f'href="/c/{cid}?from=movies"' in show_page

    plain = library.bob.get(f"/c/{cid}").data.decode()
    assert 'aria-label="Back to Collections"' in plain and 'href="/collections?tab=library"' in plain
    assert 'aria-label="Back to Movies"' not in plain
    junk = library.bob.get(f"/c/{cid}", query_string={"from": "https://evil.test"}).data.decode()
    assert 'aria-label="Back to Collections"' in junk

    home = library.bob.get("/").data.decode()
    assert f'href="/series/{show}?from=home"' in home
    assert 'aria-label="Back to Home"' in library.bob.get(f"/series/{show}", query_string={"from": "home"}).data.decode()

    added = library.bob.get("/series/all", query_string={"order": "added"}).data.decode()
    assert "?from=all.added" in added
    assert 'href="/series/all?order=added"' in library.bob.get(f"/series/{show}", query_string={"from": "all.added"}).data.decode()
    assert 'aria-label="Back to Series"' in library.bob.get(f"/series/{show}", query_string={"from": "c999999"}).data.decode()

    played = library.bob.get(f"/watch/{v['Ikiru']}", query_string={"in": f"collection:{cid}"}).data.decode()
    assert f"/c/{cid}?from=w{v['Ikiru']}" in played
    landed = library.bob.get(f"/c/{cid}", query_string={"from": f"w{v['Ikiru']}", "in": f"collection:{cid}"}).data.decode()
    assert f'href="/watch/{v["Ikiru"]}?in=collection:{cid}"' in landed or f'href="/watch/{v["Ikiru"]}?in=collection%3A{cid}"' in landed
    series_link = library.bob.get(f"/watch/{episode}", query_string={"in": f"series:{show}"}).data.decode()
    assert f"from=w{episode}" in series_link
    returned = library.bob.get(f"/series/{show}", query_string={"from": f"w{episode}", "in": f"series:{show}"}).data.decode()
    assert f'href="/watch/{episode}?in=series:{show}"' in returned or f'href="/watch/{episode}?in=series%3A{show}"' in returned

    saved = library.alice.post(f"/c/{cid}/save", data={"title": "Shelf Films", "description": "", "from": "movies"})
    assert saved.status_code == 302 and "from=movies" in saved.headers["Location"]


def test_admin_pages_render(library):
    v = ids(library)
    for url in (
        "/library",
        "/library/metadata",
        "/library/metadata?folder=Wire/",
        f"/library/metadata?series={wire(library)}",
        "/library/review",
        "/library/metadata?f=genre:Drama&q=iki",
        "/library/fields",
        "/library/rules",
        "/library/rules/new",
        "/admin/backup",
        "/library/unplayable",
        f"/library/videos/{v['Ikiru']}",
    ):
        assert library.alice.get(url).status_code == 200, url
    assert b"broken.avi" in library.alice.get("/library/unplayable").data
    assert library.alice.get("/library/manage?scope=nonsense").status_code == 404
    # Needs review was a view of Metadata; it's a page of its own again.
    assert library.alice.get("/library/metadata?view=review").headers["Location"].endswith("/library/review")


# Watching


def test_movies_page_loads_six_more_on_scroll(library):
    with library.app_context(), write_transaction() as db:
        for name in ("Adventure", "Animation", "Biography", "Crime", "Documentary", "Family", "Fantasy", "History"):
            add_video(db, f"{name}.mp4", f"Late {name}", year=1930, values={"genre": [name]})
        for i in range(8):
            add_video(db, f"c{i}.mp4", f"Comedy {i}", year=1940 + i, values={"genre": ["Comedy"]})
    page = library.bob.get("/movies").data.decode()
    # The carousel up top features random movies; these checks are about the shelves below it.
    shelves = re.sub(r'<section class="feature".*?</section>', "", page, flags=re.S)
    assert shelves != page
    assert "Comedy 7" in shelves and "Comedy 0" not in shelves
    # Most used first; genres used as often, the newest on the list first, so Adventure comes late.
    assert "Late Adventure" not in shelves and "data-shelf-more" in shelves
    row = re.search(r'genre=Comedy" data-cursor="([^"]+)"', page)
    assert row
    more = library.bob.get("/movies/more", query_string={"order": "added", "genre": "Comedy", "after": row.group(1)})
    assert more.status_code == 200
    body = more.data.decode()
    assert "Comedy 1" in body and "Comedy 0" in body and "Comedy 7" not in body
    assert "X-Next-Cursor" not in more.headers
    shelf = re.search(r'data-shelf-more[^>]*data-cursor="([^"]+)"', page)
    nxt = library.bob.get("/movies/shelves", query_string={"after": shelf.group(1), "start": 7})
    assert nxt.status_code == 200 and "Late Adventure" in nxt.data.decode() and "Comedy" not in nxt.data.decode()
    assert "X-Next-Cursor" not in nxt.headers
    assert library.bob.get("/movies/more").status_code == 404
    assert library.bob.get("/movies/shelves?after=nope").status_code == 404


def _episode_list(page):
    start = page.index("data-episodes")
    return page[start:page.index("</ol>", start)]


def test_series_pages_list_six_and_continue(library):
    with library.app_context(), write_transaction() as db:
        for i in range(7):
            add_video(db, f"s{i}.mp4", f"Ep {i}", kind="episode", series=f"Show {i:02}", season=1, episode=1)
        long = add_video(db, "long0.mp4", "Long 0", kind="episode", series="Long Show", season=1, episode=1)
        for episode in range(1, 27):
            add_video(db, f"long{episode}.mp4", f"Long {episode}", kind="episode", series="Long Show", season=1, episode=episode + 1)
        show = add_video(db, "many0.mp4", "Many 0", kind="episode", series="Many Seasons", season=1, episode=1)
        for season in range(1, 8):
            add_video(db, f"many{season}.mp4", f"Many {season}", kind="episode", series="Many Seasons", season=season + 1, episode=1)
        long_id, show_id = ref(library, "series", long.series_id), ref(library, "series", show.series_id)
    page = library.bob.get("/series").data.decode()
    assert page.count("data-slide") == 5 and page.count("data-crumb") == 5 and page.count('aria-selected="true"') == 1
    assert '<h2 id="series-shelf-1"><a href="/series/all?order=added">Recently added</a></h2>' in page
    added = library.bob.get("/series/all?order=added").data.decode()
    titled = library.bob.get("/series/all").data.decode()
    assert added.index("Many Seasons") < added.index("Long Show")
    assert titled.index("Long Show") < titled.index("Many Seasons")
    assert '<p class="count">10 series</p>' in titled
    assert 'option value="added" selected' in added and "Title Z to A" in added
    reverse = library.bob.get("/series/all?order=title_desc").data.decode()
    assert 'option value="title_desc" selected' in reverse
    assert reverse.index("Show 06") < reverse.index("Long Show")
    row = re.search(r'data-more="(/series/more)" data-cursor="([^"]+)"', page)
    assert row
    more = library.bob.get("/series/more", query_string={"after": row.group(2)})
    assert more.status_code == 200
    body = more.data.decode()
    assert "Show 00" in body and "Many Seasons" not in body
    assert "X-Next-Cursor" not in more.headers
    assert library.bob.get("/series/more").status_code == 404

    # A season's episodes, 25 at a time on the right; the rest load from `data-more`.
    long_page = library.bob.get(f"/series/{long_id}").data.decode()
    assert "Long 24" in long_page and "Long 25" not in long_page and "data-season-menu" not in long_page
    episode = re.search(rf'data-more="(/series/{long_id}/more\?season=1)" data-cursor="([^"]+)"', long_page)
    assert episode
    rest = library.bob.get(f"/series/{long_id}/more", query_string={"season": 1, "after": episode.group(2)})
    assert rest.status_code == 200 and "Long 26" in rest.data.decode() and "Long 24" not in rest.data.decode()
    assert "X-Next-Cursor" not in rest.headers
    assert library.bob.get(f"/series/{long_id}/more", query_string={"season": 1}).status_code == 404
    assert library.bob.get(f"/series/{long_id}/more", query_string={"season": 1, "after": "nope"}).status_code == 404

    # One season at a time, picked from a menu of links; a fragment request is just the list.
    show_page = library.bob.get(f"/series/{show_id}").data.decode()
    listed = _episode_list(show_page)
    assert "data-season-menu" in show_page and "Many 0" in listed and "Many 7" not in listed
    assert f'href="/series/{show_id}?season=8" data-season="8"' in show_page
    eighth = library.bob.get(f"/series/{show_id}", query_string={"season": 8}).data.decode()
    assert "Many 7" in _episode_list(eighth) and "Many 0" not in _episode_list(eighth)
    assert '<span data-season-label>Season 8</span>' in eighth
    fragment = library.bob.get(f"/series/{show_id}", query_string={"season": 2}, headers={"X-Fragment": "1"})
    assert fragment.status_code == 200 and "Many 1" in fragment.data.decode() and "<html" not in fragment.data.decode()
    assert library.bob.get(f"/series/{show_id}", query_string={"season": 9}).status_code == 404
    assert library.bob.get(f"/series/{show_id}", query_string={"season": "x"}).status_code == 404
    assert library.bob.get(f"/series/{show_id}/more").status_code == 404


def _hero(page):
    start = page.index('class="series-hero"')
    return page[start:page.index("</a>", start)]


def test_series_page_plays_from_where_they_are(library):
    series_id = wire(library)
    with library.app_context():
        rows = get_db().execute(
            select(Video.id, Video.season_no, Video.episode_no).where(Video.series_id == series_id)
        ).all()
    episodes = {(row.season_no, row.episode_no): ref(library, "video", row.id) for row in rows}
    first, second, third = episodes[(1, 1)], episodes[(1, 2)], episodes[(2, 1)]

    # Not started: the first episode.
    hero = _hero(library.bob.get(f"/series/{series_id}").data.decode())
    assert "Start watching · S01E01" in hero and f'href="/watch/{first}?in=series:{series_id}"' in hero
    library.bob.post(f"/watch/{ids(library)['Ikiru']}/progress", data={"position": "30"})
    assert "Start watching" in _hero(library.bob.get(f"/series/{series_id}").data.decode())

    library.bob.post(f"/watch/{first}/progress", data={"position": "40"})
    library.bob.post(f"/watch/{second}/progress", data={"position": "492"})
    page = library.bob.get(f"/series/{series_id}").data.decode()
    hero = _hero(page)
    assert "Resume · S01E02" in hero and "Episode 2" in hero and "8:12 of 1:30:00" in hero
    assert f'href="/watch/{second}?in=series:{series_id}"' in hero and "--watched: 9.1%" in hero
    # The picture is Play: no second Play button under the title. Start over is in ⋯.
    assert 'class="wb-play"' not in page and f"/watch/{second}?in=series:{series_id}&amp;from=start" in page
    assert "Start watching" in _hero(library.carol.get(f"/series/{series_id}").data.decode())

    # Finished: the next one, in its own season, which the list shows.
    library.bob.post(f"/watch/{second}/progress", data={"position": "5000"})
    page = library.bob.get(f"/series/{series_id}").data.decode()
    hero = _hero(page)
    assert "Up next · S02E01" in hero and f'href="/watch/{third}?in=series:{series_id}"' in hero and "8:12" not in hero
    assert "&amp;from=start" not in page
    assert '<span data-season-label>Season 2</span>' in page
    assert f'href="/watch/{third}?in=series:{series_id}" aria-current="true"' in page
    # The first season's list shows this person's progress: the first started, the second finished.
    season_one = library.bob.get(f"/series/{series_id}", query_string={"season": 1}).data.decode()
    assert season_one.count("--watched: 0.7%") == 1 and season_one.count('class="seen-mark"') == 1

    # Finished the last one: back to the first.
    library.bob.post(f"/watch/{third}/progress", data={"position": "5000"})
    hero = _hero(library.bob.get(f"/series/{series_id}").data.decode())
    assert "Watch again · S01E01" in hero and f'href="/watch/{first}?in=series:{series_id}"' in hero


def test_a_started_series_cards_picture_goes_straight_to_playing(library):
    series_id = wire(library)
    with library.app_context():
        first = ref(library, "video", get_db().scalar(
            select(Video.id).where(Video.series_id == series_id).order_by(Video.season_no, Video.episode_no)
        ))
    page = library.bob.get("/series/all").data.decode()
    assert f'href="/series/{series_id}?from=all"' in page and f"/series/{series_id}/play" not in page
    library.bob.post(f"/watch/{first}/progress", data={"position": "40"})
    page = library.bob.get("/series/all").data.decode()
    assert f'<a class="thumb-link" href="/series/{series_id}/play"' in page
    # Its title and the line under it still open the series page.
    assert f'<a class="card-title" href="/series/{series_id}?from=all"' in page
    assert f'<a class="card-sub series-sub" href="/series/{series_id}?from=all"' in page
    assert f"page=/series/{series_id}?from%3Dall" in page or f"page=%2Fseries%2F{series_id}%3Ffrom%3Dall" in page
    played = library.bob.get(f"/series/{series_id}/play")
    assert played.status_code == 302 and played.location.endswith(f"/watch/{first}?in=series:{series_id}")
    # Someone else hasn't started it.
    assert f"/series/{series_id}/play" not in library.carol.get("/series/all").data.decode()
    assert library.carol.get(f"/series/{series_id}/play").location.endswith(f"/series/{series_id}")

    menu = library.bob.get("/collections/actions", query_string={"series": str(series_id), "started": 1, "page": f"/series/{series_id}?from=all"})
    assert f'<a href="/series/{series_id}?from=all">Episodes &amp; info</a>' in menu.data.decode()
    tricked = library.bob.get("/collections/actions", query_string={"series": str(series_id), "started": 1, "page": "https://evil.test/"})
    assert f'<a href="/series/{series_id}">Episodes &amp; info</a>' in tricked.data.decode()
    assert "Episodes &amp; info" not in library.bob.get("/collections/actions", query_string={"series": str(series_id)}).data.decode()


def test_series_page_shows_its_facts_and_running_time(library):
    series_id = wire(library)
    page = library.bob.get(f"/series/{series_id}").data.decode()
    assert '<p class="meta"><span>2 seasons</span><span>3 episodes</span><span>4 h 30 m</span></p>' in page
    with library.app_context(), write_transaction() as db:
        first = db.scalar(select(Video).where(Video.series_id == series_id).order_by(Video.season_no, Video.episode_no))
        meta.apply_changes(db, first, {"genre": ["Drama"], "director": ["Somebody"], "year": 2002})
        last = db.scalar(select(Video).where(Video.series_id == series_id).order_by(Video.season_no.desc(), Video.episode_no.desc()))
        meta.apply_changes(db, last, {"year": 2004})
    page = library.bob.get(f"/series/{series_id}").data.decode()
    assert "<span>2002–2004</span>" in page and "<dt>Genre</dt>" in page and "Somebody" not in page
    # Editors are offered a lookup for an empty description, and the series' tools in ⋯.
    assert "No description yet" not in page and "Edit series" not in page
    editor = library.alice.get(f"/series/{series_id}").data.decode()
    assert "No description yet" in editor and "Edit series" in editor and "Look up this series…" in editor
    with library.app_context(), write_transaction() as db:
        db.get(Series, series_id).description = "A city, its police and its dealers."
    assert "A city, its police and its dealers." in library.bob.get(f"/series/{series_id}").data.decode()


def test_a_season_heading_opens_its_episodes_in_a_grid(library):
    series_id = wire(library)
    with library.app_context():
        rows = get_db().execute(
            select(Video.id, Video.season_no, Video.episode_no).where(Video.series_id == series_id)
        ).all()
    episodes = {(row.season_no, row.episode_no): ref(library, "video", row.id) for row in rows}
    page = library.bob.get(f"/series/{series_id}").data.decode()
    assert 'aria-label="Back to Series"' in page
    # The page picks seasons itself now; the season pages stay for links to them.

    library.bob.post(f"/watch/{episodes[(1, 1)]}/progress", data={"position": "100"})
    season = library.bob.get(f"/series/{series_id}/season/1")
    assert season.status_code == 200
    body = season.data.decode()
    assert "<title>Wire · Season 1 · Sanjuro</title>" in body
    assert "Season 1" in body and '<p class="count">2 episodes</p>' in body
    assert 'aria-label="Back to Wire"' in body and 'class="grid"' in body and "shelf-row" not in body
    assert body.index("S01E01") < body.index("S01E02") and "S02E01" not in body
    assert f'/watch/{episodes[(1, 1)]}?in=series:{series_id}' in body
    assert "--watched: 1.9%" in body
    assert "Sort" not in body

    other = library.bob.get(f"/series/{series_id}/season/2").data.decode()
    assert "S02E01" in other and "S01E01" not in other and '<p class="count">1 episode</p>' in other
    assert library.bob.get(f"/series/{series_id}/season/9").status_code == 404


def test_series_shelves_follow_recently_added_with_library_collections(library):
    with library.app_context(), write_transaction() as db:
        older = add_video(db, "older.mp4", "Older ep", kind="episode", series="Older Show", season=1, episode=1)
        newer = add_video(db, "newer.mp4", "Newer ep", kind="episode", series="Newer Show", season=1, episode=1)
        hidden = add_video(db, "hidden.mp4", "Hidden ep", kind="episode", series="Hidden Show", season=1, episode=1)
        db.get(Series, hidden.series_id).listed = False
        older_id, newer_id, hidden_id = (ref(library, "series", x.series_id) for x in (older, newer, hidden))
        video_id = ref(library, "video", db.scalar(select(Video.id).where(Video.title == "Ikiru")))
    science = make_collection(library.alice, title="Science", owner="library")
    alpha = make_collection(library.alice, title="Alpha", owner="library")
    movies_only = make_collection(library.alice, title="Just movies", owner="library")
    personal = make_collection(library.bob, title="Personal shows")
    smart = make_collection(library.alice, title="Smart shows", owner="library")
    secret = make_collection(library.alice, title="Secret", owner="library")
    with library.app_context(), write_transaction() as db:
        collection_store.append_entry(db, science, series_id=newer_id, added_by=None)
        collection_store.append_entry(db, science, series_id=older_id, added_by=None)
        collection_store.append_entry(db, alpha, series_id=older_id, added_by=None)
        collection_store.append_entry(db, movies_only, video_id=video_id, added_by=None)
        collection_store.append_entry(db, personal, series_id=newer_id, added_by=None)
        collection_store.append_entry(db, smart, series_id=older_id, added_by=None)
        collection_store.append_entry(db, secret, series_id=hidden_id, added_by=None)
        db.get(Collection, smart).rules = {"match": [], "sort": "title"}
    for cid in (science, alpha, movies_only, secret):
        assert place(library.alice, cid, "series").status_code == 302
    assert place(library.alice, personal, "series").status_code == 404  # personal collections aren't rows
    assert place(library.alice, smart, "series").status_code == 400  # smart ones list videos, not series
    assert place(library.bob, science, "series").status_code == 403
    arrange(library.alice, "series", ["b:recent", f"c:{alpha}", f"c:{science}", f"c:{movies_only}", f"c:{secret}"], off=[f"c:{secret}"])
    page = library.bob.get("/series").data.decode()
    assert page.index("Recently added") < page.index(f'href="/c/{alpha}?from=series"') < page.index(f'href="/c/{science}?from=series"')
    for absent in ("Just movies", "Personal shows", "Smart shows", "Secret", "Hidden Show"):
        assert absent not in page, absent
    science_cards = page.split(f'href="/c/{science}?from=series"', 1)[1]
    assert science_cards.index("Newer Show") < science_cards.index("Older Show")
    assert f"collection={science}" not in science_cards.split("<h2", 1)[0]
    alice = library.alice.get("/series").data.decode()
    alice_row = alice.split(f'href="/c/{science}?from=series"', 1)[1].split("<h2", 1)[0]
    assert f"collection={science}" in alice_row
    assert library.bob.get(f"/series/collection/{personal}/more", query_string={"after": "e30"}).status_code == 404


def test_movie_shelves_follow_recently_added_with_library_collections(library):
    v = ids(library)
    show = wire(library)
    alpha = make_collection(library.alice, title="Alpha Films", owner="library")
    fafnir = make_collection(library.alice, title="Fafnir", owner="library")
    personal = make_collection(library.bob, title="Personal movies")
    shows = make_collection(library.alice, title="Only shows", owner="library")
    smart = make_collection(library.alice, title="Smart movies", owner="library")
    with library.app_context(), write_transaction() as db:
        collection_store.append_entry(db, alpha, video_id=v["Ikiru"], added_by=None)
        collection_store.append_entry(db, fafnir, video_id=v["Seven Samurai"], added_by=None)
        collection_store.append_entry(db, fafnir, video_id=v["Rashomon"], added_by=None)
        for i in range(5):
            extra = add_video(db, f"fafnir-{i}.mp4", f"Fafnir {i}", year=1960)
            collection_store.append_entry(db, fafnir, video_id=extra.id, added_by=None)
        collection_store.append_entry(db, personal, video_id=v["Ikiru"], added_by=None)
        collection_store.append_entry(db, shows, series_id=show, added_by=None)
        collection_store.append_entry(db, smart, video_id=v["Ikiru"], added_by=None)
        db.get(Collection, smart).rules = {"match": [], "sort": "title"}
    for cid in (fafnir, alpha, shows):
        assert place(library.alice, cid, "movies").status_code == 302
    arrange(library.alice, "movies", ["b:recent", f"c:{alpha}", f"c:{fafnir}", f"c:{shows}", "b:other_genres"])
    page = library.bob.get("/movies").data.decode()
    assert (
        page.index("Recently added")
        < page.index(f'href="/c/{alpha}?from=movies"')
        < page.index(f'href="/c/{fafnir}?from=movies"')
        < page.index('href="/movies/genre/')
    )
    for absent in ("Personal movies", "Only shows", "Smart movies", "Library collection"):
        assert absent not in page, absent
    editor = library.alice.get("/movies").data.decode()
    assert 'class="row-tools"><a href=' in editor and "lib-tag" not in editor  # editors see Edit, no badge
    fafnir_cards = page.split(f'href="/c/{fafnir}?from=movies"', 1)[1]
    assert fafnir_cards.index("Seven Samurai") < fafnir_cards.index("Rashomon")
    assert f"collection={fafnir}" not in fafnir_cards.split("<h2", 1)[0]
    alice = library.alice.get("/movies").data.decode()
    row = alice.split(f'href="/c/{fafnir}?from=movies"', 1)[1].split("<h2", 1)[0]
    assert f"collection={fafnir}" in row
    more = re.search(rf'data-more="(/movies/collection/{fafnir}/more)" data-cursor="([^"]+)"', row)
    assert more
    rest = library.alice.get(more.group(1), query_string={"after": more.group(2)})
    assert rest.status_code == 200 and f"collection={fafnir}" in rest.data.decode()
    assert library.bob.get(f"/movies/collection/{personal}/more", query_string={"after": "e30"}).status_code == 404


def test_posters_skip_smart_collection_rows(library):
    """With posters on, a hand-ordered collection's row on Movies shows posters; a smart one's, stills, on the page
    and in its next six."""
    v = ids(library)
    hand = make_collection(library.alice, title="Hand Films", owner="library")
    smart = make_collection(library.alice, title="Smart Films", owner="library")
    with library.app_context(), write_transaction() as db:
        collection_store.append_entry(db, hand, video_id=v["Ikiru"], added_by=None)
        db.get(Collection, smart).rules = {"match": [{"field": "kind", "op": "is", "value": "movie"}], "sort": "title"}
        for i in range(8):
            add_video(db, f"smart-{i}.mp4", f"Smart Movie {i}", year=1960)
    for cid in (hand, smart):
        assert place(library.alice, cid, "movies").status_code == 302
    arrange(library.alice, "movies", ["b:recent", f"c:{hand}", f"c:{smart}"])
    library.alice.post("/preferences", data={"key": "core.posters", "value": "1"}, headers={"X-Fragment": "1"})
    page = library.alice.get("/movies").data.decode()
    hand_row = page.split(f'href="/c/{hand}?from=movies"', 1)[1].split("<h2", 1)[0]
    smart_row = page.split(f'href="/c/{smart}?from=movies"', 1)[1].split("<h2", 1)[0]
    assert "thumb poster" in hand_row
    assert "Smart Movie" in smart_row and "thumb poster" not in smart_row
    more = re.search(rf'data-more="(/movies/collection/{smart}/more)" data-cursor="([^"]+)"', smart_row)
    assert more
    rest = library.alice.get(more.group(1), query_string={"after": more.group(2)}).data.decode()
    assert "Smart Movie" in rest and "thumb poster" not in rest


def test_catalog_pages_continue_on_scroll(library):
    from sanjuro.library.paging import PAGE_SIZE
    from urllib.parse import unquote

    with library.app_context(), write_transaction() as db:
        for i in range(PAGE_SIZE):
            add_video(db, f"extra-movie-{i}.mp4", f"Extra Movie {i:02d}", year=2000)
            add_video(
                db,
                f"extra-show-{i}.mp4",
                f"Extra Episode {i:02d}",
                kind="episode",
                series=f"Extra Show {i:02d}",
                season=1,
                episode=1,
            )
    movies = library.bob.get("/movies/all?order=title").data.decode()
    assert "pager.js" in movies and "data-auto-page" in movies and "data-page-grid" in movies
    assert "Extra Movie 00" in movies
    movie_next = re.search(r'href="([^"]+)" data-next', movies)
    assert movie_next
    movie_more = library.bob.get(unquote(movie_next.group(1).replace("&amp;", "&")), headers={"X-Fragment": "1"})
    assert movie_more.status_code == 200
    movie_body = movie_more.data.decode()
    assert movie_body.strip().startswith("<li") and "<html" not in movie_body
    assert "Extra Movie 00" not in movie_body
    assert "X-Next-Cursor" not in movie_more.headers
    assert library.bob.get("/movies/all?order=title", headers={"X-Fragment": "1"}).status_code == 404
    assert "pager.js" not in library.bob.get("/movies/genre/Drama").data.decode()

    # Browse and the other video lists continue on scroll too, keeping their kind and order.
    browse = library.bob.get("/everything?kind=movie&order=title").data.decode()
    assert "pager.js" in browse and "data-page-grid" in browse and "Extra Movie 00" in browse
    browse_next = re.search(r'href="([^"]+)" data-next', browse)
    assert browse_next and "kind=movie" in browse_next.group(1)
    browse_more = library.bob.get(unquote(browse_next.group(1).replace("&amp;", "&")), headers={"X-Fragment": "1"})
    assert browse_more.status_code == 200
    browse_body = browse_more.data.decode()
    assert browse_body.strip().startswith("<li") and "<html" not in browse_body
    assert "Extra Movie 00" not in browse_body and "Extra Episode" not in browse_body
    assert library.bob.get("/everything", headers={"X-Fragment": "1"}).status_code == 404

    series = library.bob.get("/series/all").data.decode()
    assert "All series" in series and "pager.js" in series and "data-page-grid" in series
    assert 'aria-label="Back to Series"' in series
    series_next = re.search(r'href="([^"]+)" data-next', series)
    assert series_next
    series_more = library.bob.get(unquote(series_next.group(1).replace("&amp;", "&")), headers={"X-Fragment": "1"})
    assert series_more.status_code == 200
    series_body = series_more.data.decode()
    assert series_body.strip().startswith("<li") and "Extra Show 00" not in series_body
    assert library.bob.get("/series/all", headers={"X-Fragment": "1"}).status_code == 404
    home = library.bob.get("/").data.decode()
    assert 'href="/series/all"' not in home and 'href="/movies/all"' not in home
    assert 'id="movies-title"><a href="/movies"' in home
    assert 'id="series-title"><a href="/series"' in home


def test_movie_genre_lists_movies_only(library):
    v = ids(library)
    series_id = wire(library)
    with library.app_context(), write_transaction() as db:
        episode = db.scalar(select(Video).where(Video.series_id == series_id, Video.season_no == 1, Video.episode_no == 1))
        meta.apply_changes(db, episode, {"genre": ["Drama"]})
        episode_id = ref(library, "video", episode.id)
    page = library.bob.get("/movies/genre/Drama").data.decode()
    assert f"/watch/{v['Seven Samurai']}" in page and f"/watch/{v['Ikiru']}" in page
    assert f"/watch/{episode_id}" not in page and '<p class="count">3 movies</p>' in page
    browse = library.bob.get("/browse/genre/Drama").data.decode()
    assert f"/watch/{episode_id}" in browse and '<p class="count">4 videos</p>' in browse
    assert library.bob.get("/movies/genre/Nope").status_code == 404
    # A movie opened from a genre plays on its own: no playlist after it.
    assert f'href="/watch/{v["Ikiru"]}"' in page and "?in=movies" not in page


def test_watch_context_and_up_next(library):
    v = ids(library)
    series_id = wire(library)
    with library.app_context():
        db = get_db()
        e1, e2, e3 = [ref(library, "video", x.id) for x in db.scalars(select(Video).where(Video.series_id == series_id).order_by(Video.season_no, Video.episode_no))]
    page = library.bob.get(f"/watch/{e1}").data.decode()
    assert "Up next" in page and f"/watch/{e2}?in=series:{series_id}" in page
    assert f'data-next-url="/watch/{e2}?in=series:{series_id}"' in page
    last = library.bob.get(f"/watch/{e3}?in=series:{series_id}").data.decode()
    assert "This is the last one" in last

    # Movies play on their own wherever they're opened from, including old links that named a movie list.
    for param in ("", "?in=movies", "?in=movies:Drama&order=title", "?in=field:genre:Drama&order=title", "?in=all", "?in=bogus"):
        solo = library.bob.get(f"/watch/{v['Ikiru']}{param}").data.decode()
        assert "Up next" not in solo and "data-next-url" not in solo and 'class="watch solo' in solo, param
    for path in ("/movies", "/movies/all", "/movies/genre/Drama", "/browse/genre/Drama", "/everything", "/"):
        body = library.bob.get(path).data.decode()
        assert f'href="/watch/{v["Ikiru"]}"' in body and "?in=movies" not in body and "?in=field" not in body, path


def _up_next_more(page):
    found = re.search(r'data-up-next data-more="([^"]+)" data-cursor="([^"]+)"', page)
    return (found.group(1).replace("&amp;", "&"), found.group(2)) if found else None


def test_up_next_pages_on_as_it_scrolls(library):
    """Up next opens with ten; the rest come 25 at a time from the list's cursor, numbered on, across seasons."""
    with library.app_context(), write_transaction() as db:
        first = add_video(db, "long/s1e1.mp4", "Long 1x1", kind="episode", series="Long", season=1, episode=1)
        for n in range(2, 31):
            add_video(db, f"long/s1e{n}.mp4", f"Long 1x{n}", kind="episode", series="Long", season=1, episode=n)
        for n in range(1, 11):
            add_video(db, f"long/s2e{n}.mp4", f"Long 2x{n}", kind="episode", series="Long", season=2, episode=n)
        series_id = ref(library, "series", first.series_id)
        first_id = ref(library, "video", first.id)
    page = library.bob.get(f"/watch/{first_id}").data.decode()
    assert "Long 1x11" in page and "Long 1x12" not in page
    more_url, cursor = _up_next_more(page)
    assert more_url == f"/watch/{first_id}/up-next?in=series:{series_id}"
    rest = library.bob.get(f"{more_url}&after={cursor}")
    body = rest.data.decode()
    assert rest.status_code == 200 and "<html" not in body
    assert "Long 1x12" in body and "Long 2x6" in body and "Long 2x7" not in body and "Long 1x11" not in body
    assert '<span class="pos">11</span>' in body and 'href="/watch/' in body and f"in=series:{series_id}" in body
    last = library.bob.get(f"{more_url}&after={rest.headers['X-Next-Cursor']}")
    assert "Long 2x7" in last.data.decode() and "Long 2x10" in last.data.decode() and "X-Next-Cursor" not in last.headers
    assert '<span class="pos">36</span>' in last.data.decode()
    # Near the end there's nothing more to load.
    with library.app_context():
        near_end = ref(library, "video", get_db().scalar(select(Video.id).where(Video.title == "Long 2x1")))
    assert _up_next_more(library.bob.get(f"/watch/{near_end}").data.decode()) is None
    for bad in ("", "nope", "WzEsMl0", "WyJ4IiwxXQ"):  # missing, not a cursor, not in the series ([1,2]), a string id
        assert library.bob.get(f"/watch/{first_id}/up-next", query_string={"in": f"series:{series_id}", "after": bad}).status_code == 404, bad


def test_up_next_pages_on_in_a_hand_ordered_collection(library):
    """A collection's series entry plays its episodes, then the entries after it; paging carries on through both."""
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        episodes = [add_video(db, f"mix/e{n}.mp4", f"Mix ep {n}", kind="episode", series="Mixed", season=1, episode=n) for n in range(1, 16)]
        series_id = episodes[0].series_id
    cid = make_collection(library.bob, title="Mix")
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Ikiru"]})
    with library.app_context(), write_transaction() as db:
        collection_store.append_entry(db, int(cid), series_id=series_id, added_by=None)
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Rashomon"]})
    page = library.bob.get(f"/watch/{v['Ikiru']}?in=collection:{cid}").data.decode()
    assert "Mix ep 10" in page and "Mix ep 11" not in page
    more_url, cursor = _up_next_more(page)
    body = library.bob.get(f"{more_url}&after={cursor}").data.decode()
    assert "Mix ep 11" in body and "Mix ep 15" in body and "Rashomon" in body and "Mix ep 10" not in body
    assert f"in=collection:{cid}" in body


def test_up_next_pages_read_their_cards_in_bulk(library):
    with library.app_context(), write_transaction() as db:
        first = add_video(db, "bulk/e1.mp4", "Bulk ep 1", kind="episode", series="Bulk", season=1, episode=1)
        for n in range(2, 14):
            add_video(db, f"bulk/e{n}.mp4", f"Bulk ep {n}", kind="episode", series="Bulk", season=1, episode=n)
        first_id = ref(library, "video", first.id)
    more_url, cursor = _up_next_more(library.bob.get(f"/watch/{first_id}").data.decode())
    url = f"{more_url}&after={cursor}"
    before = statements(library, library.bob, url)
    with library.app_context(), write_transaction() as db:
        for n in range(14, 30):
            add_video(db, f"bulk/e{n}.mp4", f"Bulk ep {n}", kind="episode", series="Bulk", season=1, episode=n)
    assert statements(library, library.bob, url) == before


def test_subtitles_are_served_as_vtt(library):
    """The scan imported the .srt beside the episode; playback serves that copy and never reads the library's."""
    series_id = wire(library)
    with library.app_context():
        e1 = ref(library, "video", get_db().scalar(select(Video.id).where(Video.series_id == series_id, Video.episode_no == 1, Video.season_no == 1)))
    assert f"/subtitles/{e1}/en.vtt" in library.bob.get(f"/watch/{e1}").data.decode()
    (Path(library.config["CONTENT_DIR"]) / "Wire/Season 1/S01E01.en.srt").unlink()  # kept: playback never needed it
    response = library.bob.get(f"/subtitles/{e1}/en.vtt")
    assert response.mimetype == "text/vtt"
    assert response.data.startswith(b"WEBVTT") and b"00:00:01.000 --> 00:00:02.000" in response.data
    assert 'label="English" srclang="en"' in library.bob.get(f"/watch/{e1}").data.decode()
    for name in ("0.vtt", "side/fr.srt.vtt", "side/../side/en.srt.vtt", "../../test.db"):
        assert library.bob.get(f"/subtitles/{e1}/{name}").status_code == 404, name


def test_extracted_subtitles_follow_the_files_own(library):
    """A text track a scan pulled out of the file is listed after the files beside it, and served as is."""
    from sanjuro.library import subtitles

    series_id = wire(library)
    with library.app_context():
        db = get_db()
        episode = db.scalar(select(Video).where(Video.series_id == series_id, Video.episode_no == 1, Video.season_no == 1))
        with write_transaction() as writing:
            subtitles.add_track(
                writing, library.config["DATA_DIR"], episode.file.fingerprint, "spa",
                "WEBVTT\n\n00:01.000 --> 00:02.000\nHola\n", generated=False, origin="0",
            )
        e1 = ref(library, "video", episode.id)
    page = library.bob.get(f"/watch/{e1}").data.decode()
    assert 'label="English" srclang="en"' in page and 'label="Spanish" srclang="es"' in page
    assert page.index('label="English"') < page.index('label="Spanish"')
    assert 'data-vp="subs" data-track="1"' in page and 'data-vp="cc"' in page
    assert b"Hola" in library.bob.get(f"/subtitles/{e1}/es.vtt").data
    movie = library.bob.get(f"/watch/{ids(library)['Ikiru']}").data.decode()
    assert 'data-vp="cc"' not in movie and 'data-panel="subs"' not in movie  # nothing to show, no CC

    # What comes on is the server's pick from the profile's preferences: the default language's track, from the
    # device's languages until one is set; the player and the browser's own controls (no JavaScript) both use it.
    def start(**headers):
        page = library.bob.get(f"/watch/{e1}", headers=headers).data.decode()
        return page.split('data-start-subtitle="', 1)[1].split('"', 1)[0], page.split("<noscript>", 1)[1], page

    picked, native, page = start()
    assert picked == "" and " default>" not in native  # no Accept-Language: nothing in "my device's language"
    picked, native, page = start(**{"Accept-Language": "es-MX,es;q=0.9,en;q=0.5"})
    assert picked == "es.vtt" and 'srclang="es" default>' in native and 'srclang="en" default>' not in native
    bobs = profile_id(library, "bob")
    set_pref(library, bobs, "core.subtitle_language", "en")
    picked, native, page = start(**{"Accept-Language": "es"})
    assert picked == "en.vtt" and 'data-default-subtitle="en.vtt"' in page
    assert "<small>Default</small>" in page and "Your default is in" in page and 'href="/preferences"' in page
    # Nothing in the default language: none comes on, and the others stay in the panel for this video.
    set_pref(library, bobs, "core.subtitle_language", "de")
    picked, native, page = start()
    assert picked == "" and " default>" not in native and 'data-vp="subs" data-track="1"' in page
    # Subtitles off (CC on the watch page): none, whatever the language.
    set_pref(library, bobs, "core.subtitle_language", "en")
    set_pref(library, bobs, "core.subtitles", False)
    picked, native, page = start()
    assert picked == "" and 'data-default-subtitle="en.vtt"' in page


def test_two_chapters_mark_the_scrubber_and_one_does_not(library):
    v = ids(library)
    plain = library.bob.get(f"/watch/{v['Rashomon']}").data.decode()
    assert "data-chapters" not in plain and 'data-panel="chapters"' not in plain

    def set_chapters(chapters):
        with library.app_context(), write_transaction() as db:
            video = db.scalar(select(Video).where(Video.title == "Ikiru"))
            video.file.probe = {**(video.file.probe or {}), "chapters": chapters}

    set_chapters([{"start": 0, "title": "Opening"}, {"start": 1350, "title": 'The "office"'}])
    page = library.bob.get(f"/watch/{v['Ikiru']}").data.decode()
    assert 'data-chapters="' in page and 'data-panel="chapters"' in page
    assert "Opening" in page and "The &#34;office&#34;" in page
    # player.js cuts the bar at each start, by the length the page knows until the video loads.
    assert 'data-length="5400' in page and 'class="vp-track"' in page
    # What dragging the bar works through: the range input, and the seek preview's frame over the picture.
    assert "data-vp-seek" in page and "data-vp-cover" in page and "data-vp-scrub" in page
    assert 'data-vp="chapter" data-start="0.0"' in page and 'data-vp="chapter" data-start="1350.0"' in page
    assert ">0:00<" in page and ">22:30<" in page

    set_chapters([{"start": 0, "title": "Only"}])
    solo = library.bob.get(f"/watch/{v['Ikiru']}").data.decode()
    assert "data-chapters" not in solo and 'data-panel="chapters"' not in solo


def test_the_player_knows_previous_next_and_autoplay(library):
    series_id = wire(library)
    with library.app_context():
        episodes = [
            ref(library, "video", i)
            for i in get_db().scalars(select(Video.id).where(Video.series_id == series_id).order_by(Video.season_no, Video.episode_no))
        ]
    first, second, third = episodes
    page = library.bob.get(f"/watch/{second}").data.decode()
    # The playing element has no file address until its tab is visible. Without JavaScript, the browser's
    # own controls play the copy in noscript, which does have the address.
    # Without `controls`: our controls replace the browser's everywhere, iPhones included, and iOS shows its own
    # through ours if the video loads with them. The page turns them on if player.js never takes over.
    assert "<video class=\"player\" id=\"player\" autoplay" in page and "player.js" in page
    assert 'root.classList.contains("ready")) video.controls = true' in page
    player = page.split('<video class="player" id="player"', 1)[1].split(">", 1)[0]
    assert 'data-src="/media/' in player and " src=" not in player
    noscript = page.split("<noscript>", 1)[1].split("</noscript>", 1)[0]
    assert '<video class="player" controls' in noscript and ' src="/media/' in noscript
    assert "visibilityState" in page and "data:video/mp4;base64," in page
    assert f'data-prev-url="/watch/{first}?in=series:{series_id}"' in page
    assert f'href="/watch/{third}?in=series:{series_id}" data-vp-next-link' in page and "Next episode" in page
    assert 'data-autoplay="1"' in page and 'data-vp="next"' in page
    opening = library.bob.get(f"/watch/{first}").data.decode()
    assert "data-prev-url" not in opening and 'data-vp="prev"' in opening  # Previous still goes back to the start
    last = library.bob.get(f"/watch/{third}").data.decode()
    assert "data-vp-upnext" not in last and 'data-vp="next"' not in last
    solo = library.bob.get(f"/watch/{ids(library)['Ikiru']}").data.decode()
    assert "data-prev-url" not in solo and "data-vp-upnext" not in solo
    assert 'data-vp="pip"' in solo and "Picture in picture" in solo

    # Autoplay next is the profile's, saved from the player's menu through the one route for preferences (JSON).
    off = library.bob.post("/preferences", data={"key": "core.autoplay_next", "value": "0"}, headers={"X-Fragment": "1"})
    assert off.json == {"values": {"core.autoplay_next": False}, "errors": {}}
    assert 'data-autoplay="0"' in library.bob.get(f"/watch/{second}").data.decode()
    assert 'data-autoplay="1"' in library.carol.get(f"/watch/{second}").data.decode()
    # The switch beside Up next: a form that works without the script, back to the video.
    switch = library.bob.get(f"/watch/{second}").data.decode().split("data-autoplay-form", 1)[1].split("</form>", 1)[0]
    assert 'name="key" value="core.autoplay_next"' in switch and 'name="value" value="1"' in switch
    assert 'class="pl-auto" role="switch" aria-checked="false"' in switch
    back = library.bob.post("/preferences", data={"key": "core.autoplay_next", "value": "1", "next": f"/watch/{second}"})
    assert back.status_code == 302 and back.headers["Location"].endswith(f"/watch/{second}")
    # A `next` that would leave the site goes to Preferences instead.
    away = library.bob.post("/preferences", data={"key": "core.autoplay_next", "value": "1", "next": "/\\evil.example"})
    assert away.status_code == 302 and away.headers["Location"] == "/preferences"
    assert 'class="pl-auto on"' in library.bob.get(f"/watch/{second}").data.decode()
    assert "Autoplay" not in library.bob.get("/account").data.decode()  # not a setting on the Account page any more
    assert "data-autoplay-form" not in last  # nothing next, no switch


def test_previous_in_a_collection_mirrors_up_next(library):
    """In a hand-ordered collection: the entry before; inside a series entry, the episode before, and a series
    entry before this one gives its last episode."""
    v = ids(library)
    series_id = wire(library)
    cid = make_collection(library.bob, title="Mix")
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Ikiru"]})
    with library.app_context(), write_transaction() as db:
        collection_store.append_entry(db, int(cid), series_id=int(series_id), added_by=None)
        episodes = list(db.scalars(select(Video.id).where(Video.series_id == series_id).order_by(Video.season_no, Video.episode_no)))
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Rashomon"]})
    context = f"?in=collection:{cid}"

    def previous(video_id):
        page = library.bob.get(f"/watch/{video_id}{context}").data.decode()
        found = re.search(r'data-prev-url="/watch/([^"?]+)', page)
        return found.group(1) if found else None

    assert previous(v["Ikiru"]) is None
    assert previous(ref(library, "video", episodes[0])) == str(v["Ikiru"])
    assert previous(ref(library, "video", episodes[1])) == str(ref(library, "video", episodes[0]))
    assert previous(v["Rashomon"]) == str(ref(library, "video", episodes[-1]))


def test_progress_and_continue_watching(library):
    v = ids(library)
    assert library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "120"}).status_code == 204
    assert library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "-1"}).status_code == 400
    watch = library.bob.get(f"/watch/{v['Ikiru']}")
    assert b'data-start="120.0"' in watch.data
    assert watch.headers["Cache-Control"] == "no-store"  # Back fetches the newest position
    page = library.bob.get("/").data
    assert b"Continue watching" in page and b"shelf-row" in page and b"data-more" not in page
    assert b"Continue watching" not in library.carol.get("/").data
    # With posters on, Continue watching still shows stills; a list of movies alone shows posters.
    library.bob.post("/preferences", data={"key": "core.posters", "value": "1"}, headers={"X-Fragment": "1"})
    block = library.bob.get("/").data.decode().split('id="continue-title"', 1)[1].split("</section>", 1)[0]
    assert "Ikiru" in block and "thumb poster" not in block and "made-poster" not in block
    movies = library.bob.get("/movies/all").data.decode()
    assert 'class="thumb poster"' in movies and 'title="Ikiru">Ikiru</a>' in movies  # the full title as its tooltip
    assert 'title="Ikiru"' not in block  # stills keep one line, no tooltip
    library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "5500"})
    with library.app_context():
        assert get_db().get(WatchProgress, (profile_id(library, "bob"), v["Ikiru"])).completed
    assert b"Continue watching" not in library.bob.get("/").data


def test_continue_watching_stops_at_20_and_points_to_history(library, monkeypatch):
    from sanjuro.web.pages import home

    monkeypatch.setattr(home, "CONTINUE_CAP", 3)  # the same rule as 20, with fewer videos
    v = ids(library)
    series_id = wire(library)
    with library.app_context(), write_transaction() as db:
        extra = add_video(db, "late.mp4", "Late Watch", year=1999)
        extra.duration_s = 600
        extra_id = ref(library, "video", extra.id)
    for video_id in (v["Rashomon"], v["Seven Samurai"], v["Ikiru"]):
        assert library.bob.post(f"/watch/{video_id}/progress", data={"position": "30"}).status_code == 204
    block = library.bob.get("/").data.decode().split('id="continue-title"', 1)[1].split("</section>", 1)[0]
    assert 'class="shelf-row"' in block and "data-more" not in block and 'href="/history"' in block
    assert "See all in Watch history" not in block  # exactly three: no more to see
    assert library.bob.get("/continue/more").status_code == 404  # the row no longer loads more

    library.bob.post(f"/watch/{extra_id}/progress", data={"position": "30", "in": f"series:{series_id}"})
    block = library.bob.get("/").data.decode().split('id="continue-title"', 1)[1].split("</section>", 1)[0]
    assert block.index("Late Watch") < block.index("Ikiru") and "Rashomon" not in block
    assert "--watched: 5.0%" in block and "See all in Watch history" in block
    assert f'href="/watch/{extra_id}?in=series:{series_id}"' in block  # reopens where it was started
    assert f"/collections/actions?next=/?&amp;video={extra_id}&amp;history=1" in block or "history=1" in block

    with library.app_context(), write_transaction() as db:
        db.get(Video, extra_id).visible = False
    hidden = library.bob.get("/").data.decode().split('id="continue-title"', 1)[1].split("</section>", 1)[0]
    assert "Late Watch" not in hidden and "Rashomon" in hidden


def test_media_supports_range_requests(library):
    v = ids(library)
    whole = library.bob.get(f"/media/{v['Ikiru']}")
    assert whole.status_code == 200 and whole.data == FILES["Ikiru (1952).mp4"]
    part = library.bob.get(f"/media/{v['Ikiru']}", headers={"Range": "bytes=10-19"})
    assert part.status_code == 206
    assert part.data == FILES["Ikiru (1952).mp4"][10:20]
    assert part.headers["Content-Range"] == f"bytes 10-19/{len(FILES['Ikiru (1952).mp4'])}"
    assert library.bob.get("/media/9999").status_code == 404


def test_an_open_media_range_ends_after_one_slice(library, monkeypatch):
    """An open range, the rest of the file, gets one slice; then the player asks for the next."""
    from sanjuro.web.browse import media as media_mod

    monkeypatch.setattr(media_mod, "MEDIA_SLICE", 1000)
    body = FILES["Ikiru (1952).mp4"]
    url = f"/media/{ids(library)['Ikiru']}"
    first = library.bob.get(url, headers={"Range": "bytes=0-"})
    assert first.status_code == 206 and first.data == body[:1000]
    assert first.headers["Content-Range"] == f"bytes 0-999/{len(body)}"
    second = library.bob.get(url, headers={"Range": "bytes=1000-"})
    assert second.status_code == 206 and second.data == body[1000:2000]
    assert second.headers["Content-Range"] == f"bytes 1000-1999/{len(body)}"
    tail = library.bob.get(url, headers={"Range": f"bytes={len(body) - 50}-"})
    assert tail.status_code == 206 and tail.data == body[-50:]
    assert tail.headers["Content-Range"] == f"bytes {len(body) - 50}-{len(body) - 1}/{len(body)}"
    # A range with an end is sent whole, however long: Apple's players (Safari, AVPlayer) ask for exact ranges
    # and fail on a shorter answer. So is a suffix.
    long = library.bob.get(url, headers={"Range": "bytes=0-4999"})
    assert long.status_code == 206 and long.data == body[:5000]
    assert long.headers["Content-Range"] == f"bytes 0-4999/{len(body)}"
    suffix = library.bob.get(url, headers={"Range": "bytes=-5000"})
    assert suffix.status_code == 206 and suffix.data == body[-5000:]


def test_a_late_range_seeks_instead_of_reading_the_file(library, monkeypatch):
    """Gunicorn's file wrapper can't seek. A range near the end still has to start there: reading the
    preceding bytes is the pause before playback when the index sits at the end of the file."""
    body = FILES["Ikiru (1952).mp4"]
    opened = {}

    class Counting:
        def __init__(self, file):
            self.file = file
            self.read_bytes = 0
            self.seeks = []

        def read(self, n=-1):
            data = self.file.read(n)
            self.read_bytes += len(data)
            return data

        def seek(self, offset, whence=0):
            self.seeks.append(offset)
            return self.file.seek(offset, whence)

        def tell(self):
            return self.file.tell()

        def close(self):
            self.file.close()

    real_open = open

    def tracking_open(path, mode="r", *args, **kwargs):
        file = real_open(path, mode, *args, **kwargs)
        if "b" in mode and str(path).endswith("Ikiru (1952).mp4"):
            counted = Counting(file)
            opened["file"] = counted
            return counted
        return file

    # `send_file` calls the builtin `open`. Putting one on its module is what that call finds.
    import werkzeug.utils

    monkeypatch.setattr(werkzeug.utils, "open", tracking_open, raising=False)

    class ForwardOnly:
        """Gunicorn's wrapper: read forward from wherever the file is, with no seek."""

        def __init__(self, file, buffer_size=8192):
            self.file = file
            self.buffer_size = buffer_size

        def close(self):
            self.file.close()

        def __iter__(self):
            return self

        def __next__(self):
            data = self.file.read(self.buffer_size)
            if data:
                return data
            raise StopIteration

    start = len(body) - 50
    response = library.bob.get(
        f"/media/{ids(library)['Ikiru']}",
        headers={"Range": f"bytes={start}-{len(body) - 1}"},
        environ_overrides={"wsgi.file_wrapper": ForwardOnly},
    )
    assert response.status_code == 206 and response.data == body[start:]
    assert opened["file"].seeks == [start]
    assert opened["file"].read_bytes == len(body) - start


def test_thumbnails_fall_back_to_a_placeholder(library):
    response = library.bob.get(f"/thumb/{ids(library)['Ikiru']}")
    assert response.status_code == 200 and response.mimetype == "image/svg+xml"


# Collections


def place(client, collection_id, page, on=True):
    return client.post(f"/library/collections/{collection_id}/place", data={"page": page, "on": "1" if on else "0"})


def arrange(client, page, keys, off=()):
    """Save a page's rows in this order. Keys are `b:<builtin>`, `c:<collection>` or `g:<value id>`."""
    keys = [str(key) for key in keys]
    response = client.post(f"/arrange/{page}", data={"row": keys, "shown": [k for k in keys if k not in off], "action": "save"})
    assert response.status_code == 302, response.data


def make_collection(client, place=None, **form):
    """A new collection; `place` puts a library collection on that page, as Library → Rows does."""
    response = client.post("/collections/new", data={"title": "Mine", "owner": "mine", **form})
    assert response.status_code == 302, response.data
    public = re.search(r"/c/([A-Za-z0-9_-]+)", response.headers["Location"]).group(1)
    if place:
        placed = client.post(f"/library/collections/{public}/place", data={"page": place, "on": "1"})
        assert placed.status_code == 302, placed.data
    with client.application.app_context():
        return Ref(public_ids.decode("collection", public), public)


def test_hand_ordered_collection(library):
    v = ids(library)
    cid = make_collection(library.bob, title="Favourites")
    for title in ("Rashomon", "Ikiru", "Seven Samurai"):
        assert library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v[title]}).status_code == 302
    library.bob.post("/collections/add", data={"collection_id": cid, "action": "add", "video_id": v["Ikiru"]})
    library.bob.post(f"/c/{cid}/items", data={"action": "up", "video_id": v["Ikiru"]})
    library.bob.post(f"/c/{cid}/items", data={"action": "down", "video_id": v["Rashomon"]})
    library.bob.post(f"/c/{cid}/items", data={"action": "remove", "video_id": v["Seven Samurai"]})
    page = library.bob.get(f"/c/{cid}").data.decode()
    assert page.index("Ikiru") < page.index("Rashomon") and "Seven Samurai" not in page
    watch = library.bob.get(f"/watch/{v['Ikiru']}?in=collection:{cid}").data.decode()
    assert f"/watch/{v['Rashomon']}?in=collection:{cid}" in watch


def _item_ids(library, collection_id):
    with library.app_context():
        rows = get_db().scalars(
            select(CollectionItem)
            .where(CollectionItem.collection_id == collection_id)
            .order_by(CollectionItem.position, CollectionItem.id)
        )
        return [(row.id, row.position) for row in rows]


def test_collection_page_edits_in_place(library):
    v = ids(library)
    cid = make_collection(library.bob, title="Favourites", description="Keep these")
    for title in ("Rashomon", "Ikiru", "Seven Samurai"):
        library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v[title]})
    page = library.bob.get(f"/c/{cid}").data.decode()
    assert '<ul class="grid" data-page-grid>' in page and "↑" not in page
    assert "Keep these" in page and "By bob" not in page
    assert page.index(">Rashomon<") < page.index(">Ikiru<")
    edit = library.bob.get(f"/c/{cid}?edit=1")
    assert edit.status_code == 200
    body = edit.data.decode()
    assert "Editing" in body and 'aria-label="Title"' in body and 'class="grid editing"' in body
    assert "To front" in body and "Delete playlist" in body and f'href="/c/{cid}/edit"' not in body
    assert library.carol.get(f"/c/{cid}?edit=1").status_code == 404
    assert library.carol.post(f"/c/{cid}/save", data={"title": "Stolen"}).status_code == 404

    library_id = make_collection(library.alice, title="Staff picks", owner="library", place="home")
    seen = library.bob.get(f"/c/{library_id}?edit=1").data.decode()
    assert "Editing" not in seen and "Staff picks" in seen and ">Library</span>" not in seen
    assert library.bob.post(f"/c/{library_id}/save", data={"title": "Nope"}).status_code == 404

    item_ids = [item_id for item_id, _position in _item_ids(library, cid)]
    rejected = library.bob.post(f"/c/{cid}/save", data={"title": "  ", "description": "Changed", "item": item_ids})
    assert rejected.status_code == 400 and b"Give it a title." in rejected.data
    with library.app_context():
        assert get_db().get(Collection, cid).title == "Favourites"
        assert get_db().get(Collection, cid).description == "Keep these"


def test_saving_reorders_removes_and_sends_tiles_to_the_ends(library):
    cid = make_collection(library.bob, title="Long", description="Before")
    with library.app_context(), write_transaction() as db:
        for i in range(49):
            video = add_video(db, f"pile/{i}.mp4", f"Pile {i:02}")
            collection_store.append_entry(db, cid, video_id=video.id, added_by=None)
        collection = db.get(Collection, cid)
        rules, visibility, owner_id = collection.rules, collection.visibility, collection.owner_id
    rows = _item_ids(library, cid)
    assert len(rows) == 49
    page = library.bob.get(f"/c/{cid}?edit=1").data.decode()
    assert "Pile 00" in page and "Pile 47" in page and "Pile 48" not in page
    item_ids = [item_id for item_id, _position in rows]
    removed, to_back, to_front = item_ids[2], item_ids[0], item_ids[47]
    stay = [item_id for item_id in item_ids[:48] if item_id not in (removed, to_back, to_front)]
    stay[0], stay[1] = stay[1], stay[0]
    saved = library.bob.post(
        f"/c/{cid}/save",
        data={
            "title": "Longer",
            "description": "After",
            "item": [to_front, *stay, to_back],
            "remove": str(removed),
            "front": str(to_front),
            "back": str(to_back),
        },
    )
    assert saved.status_code == 302 and saved.headers["Location"].endswith(f"/c/{cid}")
    with library.app_context():
        db = get_db()
        collection = db.get(Collection, cid)
        assert collection.title == "Longer" and collection.description == "After"
        assert collection.rules == rules and collection.visibility == visibility and collection.owner_id == owner_id
        ordered = db.scalars(
            select(CollectionItem)
            .where(CollectionItem.collection_id == cid)
            .order_by(CollectionItem.position, CollectionItem.id)
        ).all()
    ids_in_order = [row.id for row in ordered]
    assert removed not in ids_in_order
    assert ids_in_order[0] == to_front and ids_in_order[-1] == to_back
    assert ids_in_order.index(stay[0]) < ids_in_order.index(stay[1])
    assert ids_in_order.index(item_ids[48]) < ids_in_order.index(to_back)


def test_equal_positions_are_renumbered_before_a_reorder(library):
    v = ids(library)
    cid = make_collection(library.bob, title="Tied")
    for title in ("Rashomon", "Ikiru", "Seven Samurai"):
        library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v[title]})
    with library.app_context(), write_transaction() as db:
        rows = db.scalars(
            select(CollectionItem).where(CollectionItem.collection_id == cid).order_by(CollectionItem.id)
        ).all()
        rows[0].position = 5
        rows[1].position = 5
        rows[2].position = 6
        order = [rows[2].id, rows[0].id, rows[1].id]
    assert library.bob.post(f"/c/{cid}/save", data={"title": "Tied", "description": "", "item": order}).status_code == 302
    positions = _item_ids(library, cid)
    assert [item_id for item_id, _position in positions] == order
    assert len({position for _item_id, position in positions}) == 3


def test_smart_collections_keep_the_old_edit_form(library):
    form = {
        "smart": "1",
        "c0_field": "genre",
        "c0_op": "is",
        "c0_value": "Drama",
        "c1_field": "year",
        "c1_value": "1950-1952",
        "sort": "oldest",
    }
    cid = make_collection(library.bob, title="Early drama", **form)
    page = library.bob.get(f"/c/{cid}").data.decode()
    assert f'href="/c/{cid}/edit"' in page and "edit=1" not in page and '<p class="count">2 videos</p>' in page
    plain = library.bob.get(f"/c/{cid}?edit=1").data.decode()
    assert "Editing" not in plain and '<ul class="grid" data-page-grid>' in plain
    assert library.bob.post(f"/c/{cid}/save", data={"title": "Changed"}).status_code == 404
    with library.app_context():
        rules = get_db().get(Collection, cid).rules
    kept = library.bob.post(
        f"/c/{cid}/edit",
        data={
            "title": "Early drama",
            "description": "",
            "visibility": "private",
            "c0_field": "genre",
            "c0_op": "is",
            "c0_value": "Drama",
            "c1_field": "year",
            "c1_value": "1950-1952",
            "sort": "oldest",
        },
    )
    assert kept.status_code == 302
    with library.app_context():
        assert get_db().get(Collection, cid).rules == rules

    hand = make_collection(library.bob, title="Plain")
    library.bob.post(
        f"/c/{hand}/edit",
        data={
            "title": "Plain",
            "description": "",
            "visibility": "private",
            "smart": "1",
            "c0_field": "genre",
            "c0_op": "is",
            "c0_value": "Drama",
            "sort": "newest",
        },
    )
    with library.app_context():
        assert get_db().get(Collection, hand).rules is None


def test_pick_restores_the_last_collection_side(library):
    video = ids(library)["Ikiru"]
    personal = library.alice.get(f"/collections/pick?video={video}")
    assert b'aria-current="page">Playlists</a>' in personal.data
    assert b">Mine</a>" not in personal.data
    library_side = library.alice.get(f"/collections/pick?video={video}&side=library")
    assert b'aria-current="page">Shelves</a>' in library_side.data
    restored = library.alice.get(f"/collections/pick?video={video}")
    assert b'aria-current="page">Shelves</a>' in restored.data
    back = library.alice.get(f"/collections/pick?video={video}&side=personal")
    assert b'aria-current="page">Playlists</a>' in back.data
    library.bob.set_cookie("collection_side", "library", path="/collections/pick")
    bob = library.bob.get(f"/collections/pick?video={video}")
    assert b"picker-sides" not in bob.data
    assert library.bob.get(f"/collections/pick?video={video}&side=library").status_code == 403


def test_pick_tabs_follow_their_own_links(library):
    """The Personal/Library tabs and the dialog's refresh URL carry public ids, and work when followed."""
    video = ids(library)["Ikiru"]
    page = library.alice.get(f"/collections/pick?video={video}", headers={"X-Fragment": "1"}).data.decode()
    links = re.findall(r'href="(/collections/pick\?[^"]+)"', page) + re.findall(r'data-url="([^"]+)"', page)
    assert len(links) == 3
    for link in links:
        link = link.replace("&amp;", "&")
        assert f"video={video}" in link, link
        assert library.alice.get(link, headers={"X-Fragment": "1"}).status_code == 200, link
    series = wire(library)
    page = library.alice.get(f"/collections/pick?series={series}", headers={"X-Fragment": "1"}).data.decode()
    assert f"series={series}" in page and library.alice.get(f"/collections/pick?series={series}&side=library").status_code == 200


def test_pick_creates_adds_and_rejects_a_duplicate(library):
    v = ids(library)
    page = library.bob.get(f"/collections/pick?video={v['Ikiru']}")
    assert b"Add to playlist" in page.data and b"Ikiru" in page.data and b">Shelves</a>" not in page.data
    assert b'data-collection-menu' in library.bob.get("/movies/all").data
    assert b">Shelves</a>" in library.alice.get(f"/collections/pick?video={v['Ikiru']}").data
    created = library.bob.post("/collections/pick", data={"video": v["Ikiru"], "side": "mine", "q": "Weekend"})
    assert created.status_code == 302
    public = re.search(r"/c/([A-Za-z0-9_-]+)", created.headers["Location"]).group(1)
    with library.app_context():
        cid = Ref(public_ids.decode("collection", public), public)
    again = library.bob.get(f"/collections/pick?video={v['Ikiru']}&q=Week")
    assert b"Weekend" in again.data and b"Already added" in again.data and b"disabled" in again.data
    duplicate = library.bob.post(
        "/collections/pick",
        data={"video": v["Ikiru"], "side": "mine", "collection_id": cid},
        headers={"X-Fragment": "1"},
    )
    assert duplicate.status_code == 409 and duplicate.json["error"] == "Already in Weekend."
    with library.app_context():
        db = get_db()
        assert db.scalar(select(func.count()).select_from(CollectionItem).where(CollectionItem.collection_id == cid)) == 1
        updated = db.get(Collection, cid).updated_at
    library.bob.post(
        "/collections/pick",
        data={"video": v["Ikiru"], "side": "mine", "q": "Weekend"},
        headers={"X-Fragment": "1"},
    )
    with library.app_context():
        assert get_db().get(Collection, cid).updated_at == updated

    assert library.bob.post("/collections/pick", data={"video": v["Rashomon"], "side": "library", "q": "Staff picks"}).status_code == 403
    made = library.alice.post("/collections/pick", data={"video": v["Rashomon"], "side": "library", "q": "Staff picks"})
    assert made.status_code == 302
    with library.app_context():
        library_id = public_ids.decode("collection", re.search(r"/c/([A-Za-z0-9_-]+)", made.headers["Location"]).group(1))
        assert get_db().get(Collection, library_id).owner_id is None


def test_a_series_entry_plays_its_episodes(library):
    v = ids(library)
    show = wire(library)
    with library.app_context():
        db = get_db()
        first, second, third = [
            ref(library, "video", video.id)
            for video in db.scalars(select(Video).where(Video.series_id == show).order_by(Video.season_no, Video.episode_no))
        ]
    cid = make_collection(library.bob, title="Queue")
    added = library.bob.post("/collections/pick", data={"series": show, "side": "mine", "q": "Queue"})
    assert added.status_code == 302, added.data
    assert added.headers["Location"].endswith(f"/c/{cid}")
    library.bob.post("/collections/pick", data={"video": v["Ikiru"], "side": "mine", "collection_id": cid})
    page = library.bob.get(f"/c/{cid}").data.decode()
    assert "Wire" in page and f'href="/series/{show}?from=c{cid}"' in page
    assert f"/watch/{first}?in=collection:{cid}" not in page
    watching = library.bob.get(f"/watch/{first}?in=collection:{cid}").data.decode()
    assert watching.index(f"/watch/{second}?in=collection:{cid}") < watching.index(f"/watch/{third}?in=collection:{cid}")
    assert watching.index(f"/watch/{third}?in=collection:{cid}") < watching.index(f"/watch/{v['Ikiru']}?in=collection:{cid}")
    # The episode's own row is the one playback follows, so the series is not resumed.
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": first})
    direct = library.bob.get(f"/watch/{first}?in=collection:{cid}").data.decode()
    assert "This is the last one" in direct
    assert f"/watch/{second}?in=collection:{cid}" not in direct


def test_cards_hide_the_collection_menu_without_permission(library):
    from .conftest import revoke_from_role

    revoke_from_role(library, "user", "playlist.edit.own")
    try:
        assert b"data-collection-menu" not in library.carol.get("/movies/all").data
        assert library.carol.get(f"/collections/pick?video={ids(library)['Ikiru']}").status_code == 403
    finally:
        grant_to_role(library, "user", "playlist.edit.own")


def test_private_collections_are_404_to_others(library):
    v = ids(library)
    cid = make_collection(library.bob)
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Ikiru"]})
    assert library.carol.get(f"/c/{cid}").status_code == 404
    assert library.carol.post(f"/c/{cid}/items", data={"action": "remove", "video_id": v["Ikiru"]}).status_code == 404
    assert library.carol.post(f"/c/{cid}/delete").status_code == 404
    assert "Up next" not in library.carol.get(f"/watch/{v['Ikiru']}?in=collection:{cid}").data.decode()
    assert library.alice.get(f"/c/{cid}").status_code == 200  # superuser holds playlist.edit.any

    # The editor's settings panel makes it public, after it was made: hand-ordered collections have no other form.
    library.bob.post(f"/c/{cid}/save", data={"title": "Mine", "visibility": "public"})
    assert library.carol.get(f"/c/{cid}").status_code == 200
    assert library.carol.post(f"/c/{cid}/items", data={"action": "remove", "video_id": v["Ikiru"]}).status_code == 404
    assert library.carol.get(f"/c/{cid}/edit").status_code == 404

    assert library.bob.post(f"/c/{cid}/delete").status_code == 302
    assert library.bob.get(f"/c/{cid}").status_code == 404


def test_library_collections_need_library_edit(library):
    response = library.bob.post("/collections/new", data={"title": "Lib", "owner": "library"})
    assert response.status_code == 400
    cid = make_collection(library.alice, title="Staff picks", owner="library", place="home")
    with library.app_context(), write_transaction() as db:
        collection_store.append_entry(db, cid, video_id=ids(library)["Ikiru"], added_by=None)
    assert library.bob.get(f"/c/{cid}").status_code == 200
    assert library.bob.get(f"/c/{cid}/edit").status_code == 404
    assert b"Staff picks" in library.bob.get("/").data
    for url in ("/library/collections", "/arrange/home"):
        assert library.bob.get(url).status_code == 403, url
    assert library.bob.post(f"/library/collections/{cid}/place", data={"page": "home", "on": "0"}).status_code == 403


def test_smart_collection_updates_live(library):
    v = ids(library)
    form = {"smart": "1", "c0_field": "genre", "c0_op": "is", "c0_value": "Drama", "c1_field": "year", "c1_value": "1950-1952", "sort": "oldest"}
    cid = make_collection(library.bob, title="Early drama", **form)
    page = library.bob.get(f"/c/{cid}").data.decode()
    assert page.index("Rashomon") < page.index("Ikiru") and "Seven Samurai" not in page
    with library.app_context(), write_transaction() as db:
        meta.apply_changes(db, db.get(Video, v["Seven Samurai"]), {"year": 1951})
    assert "Seven Samurai" in library.bob.get(f"/c/{cid}").data.decode()

    bad = library.bob.post("/collections/new", data={"title": "Bad", "owner": "mine", "smart": "1", "c0_field": "year", "c0_value": "soon"})
    assert bad.status_code == 400 and b"year needs" in bad.data


def test_save_search_as_playlist_and_smart(library):
    cid = make_collection(library.bob, title="Samurai", copy_q="samurai", copy_order="title")
    with library.app_context():
        assert get_db().scalar(select(CollectionItem.video_id).where(CollectionItem.collection_id == cid)) == ids(library)["Seven Samurai"]
    page = library.bob.get("/search?q=samurai").data.decode()
    assert "Save as playlist" in page and "Save as smart collection" not in page  # search has its own matching now
    # Its cards can be ticked, so it has Select in its head, as the other card pages do (⋮ no longer offers it).
    assert "data-select-start" in page and 'data-select="v:' in page
    prefilled = library.bob.get("/collections/new?rules=" + '{"match":[{"field":"genre","op":"has","value":"Drama"}],"sort":"title"}')
    assert b'value="Drama"' in prefilled.data


# Administration


def test_bulk_edit(library):
    v = ids(library)
    films = [v["Ikiru"], v["Rashomon"]]
    response = library.alice.post("/library/manage", data={"video_id": films, "action": "field_add", "field": "genre", "value": "Jidaigeki; Sci-Fi"})
    assert response.status_code == 302
    library.alice.post("/library/manage", data={"video_id": films, "action": "set", "column": "year", "value": "1960"})
    library.alice.post("/library/manage", data={"video_id": [v["Ikiru"]], "action": "field_remove", "field": "genre", "value": "science fiction"})
    with library.app_context():
        db = get_db()
        values = meta.values_of(db, films)
        assert values[v["Ikiru"]]["genre"] == ["Drama", "Jidaigeki"]
        assert values[v["Rashomon"]]["genre"] == ["Drama", "Jidaigeki", "Science Fiction"]
        assert db.get(Video, v["Rashomon"]).year == 1960
    refused = library.alice.post("/library/manage", data={"video_id": films, "action": "field_add", "field": "genre", "value": "Samurai"})
    assert "Not a genre: “Samurai”" in library.alice.get(refused.headers["Location"], follow_redirects=True).data.decode()
    assert library.bob.post("/library/manage", data={"video_id": films, "action": "set", "column": "year", "value": "1"}).status_code == 403


def test_video_edit_form(library):
    v = ids(library)
    form = {"title": "Ikiru!", "kind": "movie", "year": "1952", "series": "", "season_no": "", "episode_no": "", "description": "To live", "field_genre": ["Drama", "Crime"], "field_director": "Akira Kurosawa", "field_cast": "Takashi Shimura"}
    page = library.alice.get(f"/library/videos/{v['Ikiru']}").data.decode()
    # Genres are chips, most used first: Drama (three films), then Action (one), then the rest.
    chips = re.findall(r'name="field_genre" value="([^"]+)"( checked)?', page)
    assert chips[:2] == [("Drama", " checked"), ("Action", "")] and len(chips) == 32
    assert library.alice.post(f"/library/videos/{v['Ikiru']}", data=form).status_code == 302
    with library.app_context(), write_transaction() as db:
        db.add(Field(key="studio", label="Studio", multi=False, browsable=True, position=9))
    bad = library.alice.post(f"/library/videos/{v['Ikiru']}", data={**form, "field_studio": "A; B"})
    assert bad.status_code == 400 and b"holds one value" in bad.data
    with library.app_context():
        db = get_db()
        assert db.get(Video, v["Ikiru"]).title == "Ikiru!"
        assert meta.values_of(db, [v["Ikiru"]])[v["Ikiru"]]["cast"] == ["Takashi Shimura"]
        assert meta.values_of(db, [v["Ikiru"]])[v["Ikiru"]]["genre"] == ["Crime", "Drama"]
    bad = library.alice.post(f"/library/videos/{v['Ikiru']}", data={**form, "field_genre": ["Drama", "Samurai"]})
    assert bad.status_code == 400 and "Not a genre: “Samurai”" in bad.data.decode()
    assert 'name="field_genre" value="Drama" checked' in bad.data.decode()


def test_review_hint_sets_value_and_makes_a_rule(library, tmp_path):
    from sanjuro.library import review

    v = ids(library)
    with library.app_context():
        db = get_db()
        group = review.find(db, "folder", name="Kurosawa", folder="Kurosawa/")
        assert [g.id for g in review.groups_of(db, [v["Rashomon"]])[v["Rashomon"]]] == [group.id]
    page = library.alice.get("/library/review").data.decode()
    assert "<h3>“Kurosawa”</h3>" in page and f"/library/review/{group.id}/decide" in page
    response = library.alice.post(
        f"/library/review/{group.id}/decide", data={"action": "apply", "choice": "field:director", "make_rule": "1"}
    )
    assert response.status_code == 302
    with library.app_context():
        db = get_db()
        rashomon = db.get(Video, v["Rashomon"])
        assert review.groups_of(db, [rashomon.id]) == {} and review.find(db, "folder", name="Kurosawa", folder="Kurosawa/") is None
        # Director holds several values, so the hint adds to it.
        assert meta.values_of(db, [rashomon.id])[rashomon.id]["director"] == ["Akira Kurosawa", "Kurosawa"]
        rule = db.scalar(select(ImportRule))
        assert (rule.glob, rule.prefix, rule.sets) == ("Kurosawa/**", "Kurosawa/", {"director": ["Kurosawa"]})


def test_fields_admin(library):
    assert library.alice.post("/library/fields", data={"key": "studio", "label": "Studio", "browsable": "1"}).status_code == 302
    assert library.alice.post("/library/fields", data={"key": "year", "label": "Year"}).status_code == 400
    assert library.alice.post("/library/fields", data={"key": "Bad Key", "label": "X"}).status_code == 400
    for reserved in ("art_still", "text", "path", "series"):
        assert library.alice.post("/library/fields", data={"key": reserved, "label": "X"}).status_code == 400
    with library.app_context():
        studio = meta.field_by_key(get_db(), "studio")
        kind = meta.field_by_key(get_db(), "kind")
    assert library.alice.post(f"/library/fields/{studio.id}", data={"label": "Studios"}).status_code == 302
    assert b"0 videos" in library.alice.get(f"/library/fields/{studio.id}/delete").data
    library.alice.post(f"/library/fields/{studio.id}/delete")
    library.alice.post(f"/library/fields/{kind.id}/delete")
    with library.app_context():
        assert meta.field_by_key(get_db(), "studio") is None
        assert meta.field_by_key(get_db(), "kind") is not None


def test_built_in_fields_can_be_renamed_not_deleted(library):
    library.alice.post("/library/fields", data={"key": "studio", "label": "Studio", "browsable": "1"})
    with library.app_context():
        ids = {f.key: f.id for f in meta.all_fields(get_db())}
    page = library.alice.get("/library/fields").data.decode()
    assert [key for key, number in ids.items() if f"/library/fields/{number}/delete" in page] == ["studio"]
    url = f"/library/fields/{ids['director']}"
    library.alice.post(url, data={"label": "Filmmaker", "browsable": "1"})
    for response in (library.alice.get(f"{url}/delete"), library.alice.post(f"{url}/delete")):
        assert response.status_code == 302 and response.headers["Location"].endswith("/library/fields")
    assert "Filmmaker is built in and can" in library.alice.get("/library/fields").data.decode()
    with library.app_context():
        assert meta.field_by_key(get_db(), "director").label == "Filmmaker"


def test_fields_order(library):
    def fields():
        with library.app_context():
            return [(f.key, f.id) for f in meta.all_fields(get_db())]

    library.alice.post("/library/fields", data={"key": "studio", "label": "Studio"})
    ids = dict(fields())
    assert [key for key, _ in fields()] == ["kind", "genre", "director", "cast", "writer", "country", "rated", "studio"]  # new fields go last
    wanted = ["kind", "director", "studio", "genre", "cast", "writer", "country", "rated"]
    assert library.alice.post("/library/fields/order", data={"id": [ids[k] for k in wanted]}).status_code == 204
    assert [key for key, _ in fields()] == wanted
    with library.app_context():
        assert [f.position for f in meta.all_fields(get_db())] == list(range(8))
    # Not exactly the fields there are (one added or deleted since the page loaded): nothing changes.
    assert library.alice.post("/library/fields/order", data={"id": [ids[k] for k in wanted[:-1]]}).status_code == 409
    assert library.alice.post("/library/fields/order", data={"id": [ids[k] for k in wanted] + [99999]}).status_code == 409
    assert library.alice.post("/library/fields/order", data={"id": ["x"]}).status_code == 400
    assert library.bob.post("/library/fields/order", data={"id": [ids[k] for k in reversed(wanted)]}).status_code == 403
    assert [key for key, _ in fields()] == wanted


def test_add_field_dialog_reopens_with_errors(library):
    page = library.alice.get("/library/fields").data.decode()
    assert 'id="add-field"' in page and "data-show" not in page
    assert "data-show" in library.alice.get("/library/fields?add=1").data.decode()
    response = library.alice.post("/library/fields", data={"key": "Bad Key", "label": "X"})
    assert response.status_code == 400 and "data-show" in response.data.decode()


def test_video_tables_show_the_first_fields_by_position(library):
    def headings(url):
        page = library.alice.get(url).data.decode()
        table = page[page.index("<thead>") : page.index("</thead>")]
        return re.findall(r"<th[^>]*>([^<]+)</th>", table)

    with library.app_context():
        db = get_db()
        genre, director = meta.field_by_key(db, "genre"), meta.field_by_key(db, "director")
        series = f"/series/{ref(library, 'series', db.scalar(select(Series.id).where(Series.title == 'Wire')))}/edit"
    assert headings("/library/metadata")[:4] == ["Title", "Year", "Genre", "Director"]
    assert "Director" in headings(series)
    library.alice.post(f"/library/fields/{director.id}", data={"label": "Director"})  # not browsable any more
    assert headings("/library/metadata")[:4] == ["Title", "Year", "Genre", "Cast"]
    assert "Director" not in headings(series) and "Cast" in headings(series)
    with library.app_context():
        order = [f.key for f in meta.all_fields(get_db())]
        ids = {f.key: f.id for f in meta.all_fields(get_db())}
    order.remove("writer")
    order.insert(order.index("cast"), "writer")
    library.alice.post("/library/fields/order", data={"id": [ids[k] for k in order]})  # Writer above Cast
    library.alice.post(f"/library/fields/{genre.id}", data={"label": "Genre"})  # not browsable any more
    with library.app_context():
        with write_transaction() as db:
            ikiru = db.scalar(select(Video).where(Video.title == "Ikiru"))
            meta.apply_changes(db, ikiru, {"writer": ["Hideo Oguni"]})
    assert headings("/library/metadata")[:4] == ["Title", "Year", "Writer", "Cast"]
    assert "Hideo Oguni" in library.alice.get("/library/metadata").data.decode()


def test_import_rule_apply_to_existing(library):
    response = library.alice.post("/library/rules/new", data={"glob": "Wire/**", "field_genre": "Crime", "priority": "0"})
    assert response.status_code == 302
    preview = library.alice.get(response.headers["Location"])
    assert preview.data.count(b"Crime") == 3
    digest = re.search(rb'name="digest" value="([0-9a-f]+)"', preview.data).group(1).decode()
    assert library.alice.post(response.headers["Location"], data={"digest": "stale"}).status_code == 302
    library.alice.post(response.headers["Location"], data={"digest": digest})
    with library.app_context():
        assert meta.find_value(get_db(), meta.field_by_key(get_db(), "genre").id, "Crime").video_count == 3
    assert library.alice.post("/library/rules/new", data={"glob": "**/x", "field_genre": "Y"}).status_code == 400


def test_the_menu_follows_the_list(library):
    v = ids(library)
    movies = library.bob.get("/movies/all").data.decode()
    assert "data-my-list" in movies and "data-collection-menu" in movies
    assert "continue=1" not in movies and "Remove from" not in movies and "To front" not in movies
    plain = library.bob.get(f"/collections/actions?video={v['Ikiru']}")
    assert b"Add to playlist" in plain.data and b"Mark watched" not in plain.data and b"Remove from" not in plain.data
    fragment = library.bob.get(f"/collections/actions?video={v['Ikiru']}", headers={"X-Fragment": "1"})
    assert fragment.data.strip().startswith(b"<ul") and b"<html" not in fragment.data
    assert library.bob.get("/collections/actions").status_code == 400

    cid = make_collection(library.bob, title="Favourites")
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Ikiru"]})
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Rashomon"]})
    page = library.bob.get(f"/c/{cid}").data.decode()
    assert f"collection={cid}" in page and "To front" not in page
    actions = library.bob.get(f"/collections/actions?video={v['Ikiru']}&collection={cid}").data.decode()
    assert "Remove from Favourites" in actions and "To front" not in actions and 'method="post"' in actions
    removed = library.bob.post(f"/c/{cid}/items", data={"action": "remove", "video_id": v["Ikiru"], "next": f"/c/{cid}"})
    assert removed.status_code == 302 and removed.headers["Location"].endswith(f"/c/{cid}")
    assert "Ikiru" not in library.bob.get(f"/c/{cid}").data.decode()
    edit = library.bob.get(f"/c/{cid}?edit=1").data.decode()
    assert "To front" in edit and "To back" in edit

    smart = make_collection(
        library.bob,
        title="Early drama",
        smart="1",
        c0_field="genre",
        c0_op="is",
        c0_value="Drama",
        sort="oldest",
    )
    assert "Remove from" not in library.bob.get(f"/c/{smart}").data.decode()

    library.bob.post(f"/watch/{v['Seven Samurai']}/progress", data={"position": "30"})
    home = library.bob.get("/").data.decode()
    block = home.split('id="continue-title"', 1)[1].split("<h2", 1)[0]
    assert "continue=1" not in block and f"video={v['Seven Samurai']}" in block and "/collections/actions?" in block
    menu = library.bob.get(f"/collections/actions?video={v['Seven Samurai']}")
    assert b"Add to playlist" in menu.data and b"Mark watched" not in menu.data


def my_list_order(app, username):
    """`(kind, id)` of each entry in this person's My List, in list order."""
    with app.app_context():
        db = get_db()
        later = collection_store.watch_later_id(db, profile_id(app, username))
        rows = db.execute(
            select(CollectionItem.video_id, CollectionItem.series_id)
            .where(CollectionItem.collection_id == later)
            .order_by(CollectionItem.position, CollectionItem.id)
        )
        return [("video", v) if v else ("series", s) for v, s in rows]


def test_my_list_saves_videos_and_series_newest_first(library):
    v = ids(library)
    series_id = wire(library)
    library.bob.post(f"/watch/{v['Seven Samurai']}/progress", data={"position": "30"})
    saved = library.bob.post("/my-list/toggle", data={"video_id": v["Ikiru"], "next": "/"})
    assert saved.status_code == 302 and saved.headers["Location"] == "/"
    # The old address still works, for pages from before.
    library.bob.post("/collections/watch-later", data={"video_id": v["Rashomon"]})
    library.bob.post("/my-list/toggle", data={"series_id": series_id})
    assert my_list_order(library, "bob") == [("series", series_id), ("video", v["Rashomon"]), ("video", v["Ikiru"])]
    with library.app_context():
        owner = profile_id(library, "bob")
        rows = get_db().scalars(select(Collection).where(Collection.owner_id == owner, Collection.purpose == "watch_later")).all()
        assert len(rows) == 1 and rows[0].title == "My List"

    home = library.bob.get("/").data.decode()
    assert '>My List</a>' in home.split("</nav>", 1)[0]
    assert home.index('id="continue-title"') < home.index('id="later-title"') < home.index('id="movies-title"')
    shelf = home.split('id="later-title"', 1)[1].split('id="movies-title"', 1)[0]
    assert shelf.index("Wire") < shelf.index("Rashomon") < shelf.index("Ikiru") and 'aria-pressed="true"' in shelf
    assert f'data-series="{series_id}"' in shelf

    page = library.bob.get("/my-list").data.decode()
    grid = page.split('data-my-list-row', 1)[1]
    assert grid.index("Wire") < grid.index("Rashomon") < grid.index("Ikiru") and 'aria-current="page">My List' in page
    movies = library.bob.get("/my-list?show=movies").data.decode().split('data-my-list-row', 1)[1]
    assert "Rashomon" in movies and "Ikiru" in movies and "Wire" not in movies
    shows = library.bob.get("/my-list?show=series").data.decode().split('data-my-list-row', 1)[1]
    assert "Wire" in shows and "Rashomon" not in shows
    assert "Watch later" not in library.bob.get("/collections").data.decode()

    off = library.bob.post("/my-list/toggle", data={"series_id": series_id}, headers={"X-Fragment": "1"})
    assert off.status_code == 200 and off.json == {"message": "Removed “Wire” from My List.", "saved": False, "series_id": str(series_id)}
    off = library.bob.post("/my-list/toggle", data={"video_id": v["Ikiru"]}, headers={"X-Fragment": "1"})
    assert off.json == {"message": "Removed “Ikiru” from My List.", "saved": False, "video_id": str(v["Ikiru"])}
    library.bob.post("/my-list/toggle", data={"video_id": v["Rashomon"]})
    # The emptied row stays on Home, hidden, so a + on the page can fill it again.
    empty_row = library.bob.get("/").data.decode().split("data-my-list-section", 1)[1].split(">", 1)[0]
    assert empty_row.strip() == "hidden"

    # Saving from any page hands back the card for that page's My List rows, and which tabs take it.
    on = library.bob.post("/my-list/toggle", data={"series_id": series_id}, headers={"X-Fragment": "1"})
    assert on.json["saved"] and on.json["kind"] == "series"
    assert on.json["card"].startswith(f'<li class="card" data-entry="series:{series_id}"') and 'aria-pressed="true"' in on.json["card"]
    on = library.bob.post("/my-list/toggle", data={"video_id": v["Ikiru"]}, headers={"X-Fragment": "1"})
    assert on.json["kind"] == "video" and f'data-entry="video:{v["Ikiru"]}"' in on.json["card"]
    page = library.bob.get("/my-list").data.decode()
    assert "data-my-list-row" in page and 'data-show="all"' in page
    # Its cards' ⋮ say they're in My List, so it can offer Remove; so do Home's My List row and a saved card.
    assert "my_list=1" in page and "my_list=1" in on.json["card"]
    home = library.bob.get("/").data.decode()
    assert "my_list=1" in home.split("data-my-list-row", 1)[1].split("</ul>", 1)[0]
    # + takes things out of My List, so ⋮ doesn't offer Remove there.
    with library.app_context():
        later = ref(library, "collection", collection_store.watch_later_id(get_db(), profile_id(library, "bob")))
    actions = library.bob.get(f"/collections/actions?video={v['Ikiru']}&collection={later}&my_list=1").data.decode()
    # My List takes things out with its own toggle (as the + does), not with a collection's Remove.
    assert f'action="/c/{later}/items"' not in actions and "Remove from My List" in actions and "Add to playlist" in actions
    for target in ({"series_id": series_id}, {"video_id": v["Ikiru"]}):
        library.bob.post("/my-list/toggle", data=target)
    assert "Nothing saved yet" in library.bob.get("/my-list").data.decode()
    assert library.bob.post("/my-list/toggle", data={}).status_code == 400
    assert library.bob.post("/my-list/toggle", data={"video_id": v["Ikiru"], "series_id": series_id}).status_code == 400
    with library.app_context():
        assert get_db().scalar(select(func.count()).select_from(Collection).where(Collection.purpose == "watch_later")) == 1
    assert library.carol.post("/my-list/toggle", data={"video_id": v["Ikiru"]}).status_code == 302
    # A viewer who can't make collections gets no My List at all.
    from .conftest import revoke_from_role

    revoke_from_role(library, "user", "playlist.edit.own")
    try:
        assert b"data-my-list" not in library.carol.get("/movies/all").data
        assert b"My List" not in library.carol.get("/").data
        assert library.carol.post("/my-list/toggle", data={"video_id": v["Ikiru"]}).status_code == 403
        assert library.carol.get("/my-list").status_code == 403
    finally:
        grant_to_role(library, "user", "playlist.edit.own")


def test_an_episode_asks_whether_to_save_it_or_its_series(library):
    v = ids(library)
    series_id = wire(library)
    with library.app_context():
        episode = ref(library, "video", get_db().scalar(select(Video.id).where(Video.series_id == int(series_id)).order_by(Video.season_no, Video.episode_no)))
    page = library.bob.get(f"/series/{series_id}").data.decode()
    assert f'data-series="{series_id}"' in page and "my-list-wide" in page and "summary data-on" not in page

    library.bob.post("/my-list/toggle", data={"series_id": series_id})
    page = library.bob.get(f"/series/{series_id}").data.decode()
    wide = page.split('class="my-list-wide"', 1)[1]
    assert wide.startswith(' aria-pressed="true"') and "<span>My List</span>" in wide.split("</button>", 1)[0]

    watch = library.bob.get(f"/watch/{episode}").data.decode()
    menu = watch.split("data-my-list-menu", 1)[1].split("</details>", 1)[0]
    assert "<summary data-on>" in menu and menu.index("<span>Wire</span>") < menu.index("<span>This episode</span>")
    movie = library.bob.get(f"/watch/{v['Ikiru']}").data.decode()
    assert "data-my-list-menu" not in movie and "my-list-wide" in movie
    library.bob.post("/my-list/toggle", data={"video_id": episode})
    assert my_list_order(library, "bob") == [("video", episode), ("series", series_id)]
    listed = library.bob.get("/my-list").data.decode().split('data-my-list-row', 1)[1]
    assert listed.index(f'data-video="{episode}"') < listed.index(f'href="/series/{series_id}')


def test_my_list_edits_like_a_collection_but_keeps_its_name(library):
    v = ids(library)
    for title in ("Ikiru", "Rashomon", "Seven Samurai"):
        library.bob.post("/my-list/toggle", data={"video_id": v[title]})
    with library.app_context():
        later = collection_store.watch_later_id(get_db(), profile_id(library, "bob"))
        items = dict(get_db().execute(select(CollectionItem.video_id, CollectionItem.id).where(CollectionItem.collection_id == later)).all())
    cid = ref(library, "collection", later)
    opened = library.bob.get(f"/c/{cid}")
    assert opened.status_code == 302 and opened.headers["Location"].endswith("/my-list")
    assert library.bob.get(f"/c/{cid}/edit").headers["Location"].endswith(f"/c/{cid}?edit=1")
    edit = library.bob.get(f"/c/{cid}?edit=1").data.decode()
    assert "<h1>My List</h1>" in edit and 'name="title"' not in edit and "Delete playlist" not in edit
    # Drag Ikiru to the top; the name can't change.
    order = [items[v["Ikiru"]], items[v["Seven Samurai"]], items[v["Rashomon"]]]
    saved = library.bob.post(f"/c/{cid}/save", data={"title": "Renamed", "item": order})
    assert saved.status_code == 302 and saved.headers["Location"].endswith("/my-list")
    assert my_list_order(library, "bob") == [("video", v["Ikiru"]), ("video", v["Seven Samurai"]), ("video", v["Rashomon"])]
    # A new save goes first; the arranged order stays below it.
    series_id = wire(library)
    library.bob.post("/my-list/toggle", data={"series_id": series_id})
    assert my_list_order(library, "bob") == [("series", series_id), ("video", v["Ikiru"]), ("video", v["Seven Samurai"]), ("video", v["Rashomon"])]
    page = library.bob.get("/my-list").data.decode()
    assert "Renamed" not in page and "<h1>My List</h1>" in page
    watch = library.bob.get(f"/watch/{v['Ikiru']}?in=collection:{cid}").data.decode()
    assert "Remove from My List" not in watch and 'class="my-list-wide" aria-pressed="true"' in watch


def test_there_is_no_mark_watched(library):
    """Videos count as watched by playing them to the end; nothing offers to mark one by hand."""
    v = ids(library)
    assert library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "40"}).status_code == 204
    page = library.bob.get(f"/watch/{v['Ikiru']}").data.decode()
    assert "Mark watched" not in page and "/watched" not in page and 'data-start="40.0"' in page
    home = library.bob.get("/").data.decode()
    assert "Mark watched" not in home and "continue=1" not in home
    menu = library.bob.get(f"/collections/actions?video={v['Ikiru']}&continue=1").data.decode()
    assert "Mark watched" not in menu
    assert library.bob.post(f"/watch/{v['Ikiru']}/watched").status_code == 404


# Query plans for the web layer's own queries.


def test_manage_shows_counts_and_scan_history(library):
    with library.app_context():
        db = get_db()
        playable = db.scalar(select(LibraryStats.visible_videos))
        review = db.scalar(select(LibraryStats.review_videos))
        listed = db.scalar(select(func.count()).select_from(Series).where(Series.listed.is_(True)))
    page = library.alice.get("/library").data.decode()
    assert f'<span class="adm-v">{playable}</span><span class="adm-k">Playable videos' in page
    assert f'<span class="adm-v">{listed}</span><span class="adm-k">Series' in page
    assert f'<span class="adm-tc">{review} video' in page
    assert "Missing files" in page and 'id="scan"' in page
    # History isn't read with the page: it loads when opened (or with ?history=1, without JavaScript).
    assert 'href="/library?history=1" data-scan-history-toggle' in page and ">History</a>" in page and "<table>" not in page

    with library.app_context(), write_transaction() as db:
        for added in range(1, 10):
            now = utcnow()
            db.add(ScanRun(started_at=now, finished_at=now, state="finished", counts={"added": added, "seen": 3}, errors=""))
    for scan in (
        library.alice.get("/library/scan/history", headers={"X-Fragment": "1"}).data.decode(),
        library.alice.get("/library?history=1").data.decode(),
    ):
        rows = re.findall(r'<td class="num">#(\d+)</td>', scan)
        assert rows == [str(n) for n in range(10, 2, -1)]  # the newest eight, newest first
    page = library.alice.get("/library").data.decode()
    assert "Finished " in page and ">Scan now</button>" in page
    # Runs from before scans recorded their new videos have no link to them.
    assert "new video" not in page


def statements(app, client, url):
    """How many SQL statements one GET runs."""
    seen = []
    with app.app_context():
        target = engine()

    def count(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    event.listen(target, "before_cursor_execute", count)
    try:
        assert client.get(url).status_code == 200, url
    finally:
        event.remove(target, "before_cursor_execute", count)
    return len(seen)


def _scroll_page(client, url, listing):
    """The fragment a list's Next link brings on scroll, from its second row on, after checking that
    the page marks its grid for pager.js and that a scroll request needs a cursor."""
    from sanjuro.library.paging import fetch_page

    with client.application.app_context():
        cursor = fetch_page(get_db(), listing, limit=1).next_cursor
    assert cursor, url
    joiner = "&" if "?" in url else "?"
    assert "data-page-grid" in client.get(f"{url}{joiner}after={cursor}").data.decode(), url
    assert client.get(url, headers={"X-Fragment": "1"}).status_code == 404, url
    more = client.get(f"{url}{joiner}after={cursor}", headers={"X-Fragment": "1"})
    assert more.status_code == 200, url
    body = more.data.decode()
    assert "<html" not in body and "data-page-grid" not in body, url
    return body


def test_collections_and_my_list_continue_on_scroll(library):
    from sanjuro.library.paging import PAGE_SIZE

    bob = profile_id(library, "bob")
    with library.app_context(), write_transaction() as db:
        films = Collection(title="Long", sort_title="Long", description="", owner_id=bob, visibility="private")
        smart = Collection(title="Smart", sort_title="Smart", description="", owner_id=bob, visibility="private", rules={"match": [], "sort": "title"})
        db.add_all([films, smart])
        db.flush()
        added = [add_video(db, f"many-{i}.mp4", f"Many {i:02d}", year=1990) for i in range(PAGE_SIZE + 2)]
        db.flush()
        for video in added:
            collection_store.append_entry(db, films.id, video_id=video.id, added_by=None)
        films_id, smart_id = films.id, smart.id
    cid = ref(library, "collection", films_id)

    # The collection page: its cards, then the last two on scroll.
    page = library.bob.get(f"/c/{cid}").data.decode()
    assert "pager.js" in page and "data-next" in page and ">Many 00<" in page and ">Many 48<" not in page
    body = _scroll_page(library.bob, f"/c/{cid}", lists.collection_entries(films_id))
    assert body.strip().startswith("<li") and ">Many 00<" not in body and ">Many 48<" in body

    # The editor: its tiles too, so one can be dragged past where a page used to end.
    edit = library.bob.get(f"/c/{cid}?edit=1").data.decode()
    assert "data-edit-grid data-page-grid" in edit and "pager.js" in edit
    next_link = re.search(r'href="([^"]+)" data-next', edit).group(1).replace("&amp;", "&")
    assert "edit=1" in next_link
    tiles = library.bob.get(next_link, headers={"X-Fragment": "1"})
    assert tiles.status_code == 200 and "X-Next-Cursor" not in tiles.headers
    assert tiles.data.decode().count('name="item"') == 2
    # Saving every loaded tile, the last first, moves it to the front across the old page boundary.
    with library.app_context():
        item_ids = [row[0] for row in get_db().execute(text(
            "SELECT id FROM collection_items WHERE collection_id = :c ORDER BY position, id"), {"c": films_id})]
    order = [item_ids[-1], *item_ids[:-1]]
    assert library.bob.post(f"/c/{cid}/save", data={"title": "Long", "description": "", "item": order}).status_code == 302
    with library.app_context():
        now = [row[0] for row in get_db().execute(text(
            "SELECT id FROM collection_items WHERE collection_id = :c ORDER BY position, id"), {"c": films_id})]
    assert now == order

    # A smart collection's videos.
    smart_ref = ref(library, "collection", smart_id)
    with library.app_context():
        smart_listing = rules_listing(smart_id)
    body = _scroll_page(library.bob, f"/c/{smart_ref}", smart_listing)
    assert body.strip().startswith("<li")

    # Your collections.
    with library.app_context(), write_transaction() as db:
        for i in range(2):
            db.add(Collection(title=f"Extra {i}", sort_title=f"Extra {i}", description="", owner_id=bob, visibility="private"))
    body = _scroll_page(library.bob, "/collections?sort=title", lists.personal_collections(bob, "title"))
    assert body.strip().startswith("<li") and "Public collections" not in body

    # My List.
    for video in added[:3]:
        library.bob.post("/my-list/toggle", data={"video_id": ref(library, "video", video.id)})
    with library.app_context():
        mine = collection_store.watch_later_id(get_db(), bob)
    body = _scroll_page(library.bob, "/my-list", lists.my_list_entries(mine))
    assert body.count('<li class="card') == 2 and "My List</h1>" not in body


def rules_listing(collection_id):
    from sanjuro.library import rules

    db = get_db()
    return rules.compile_rules(db, db.get(Collection, collection_id).rules).listing()


def test_admin_lists_continue_on_scroll(library):
    from sanjuro.models import MediaFile

    with library.app_context(), write_transaction() as db:
        for title in ("Lib A", "Lib B"):
            db.add(Collection(title=title, sort_title=title, description="", owner_id=None, visibility="public"))
        for path in ("bad-a.avi", "bad-b.avi"):
            db.add(MediaFile(path=path, size=1, mtime=0.0, fingerprint=path, status="unplayable", probe={}))
        for title in ("Found A", "Found B"):
            add_video(db, f"{title}.mp4", title, values={"cast": [title]})
        cast = meta.field_by_key(db, "cast").id
    from sanjuro.web.manage.values import field_values

    for url, listing, row in (
        ("/library/collections", lists.collections_of(None), "<tr"),
        ("/library/unplayable", lists.unplayable(), "<tr"),
        (f"/library/fields/{cast}/values", field_values(cast), "<tr"),
    ):
        page = library.alice.get(url).data.decode()
        assert "data-page-grid" in page, url
        body = _scroll_page(library.alice, url, listing)
        assert body.strip().startswith(row) and "<h1" not in body, url


@pytest.mark.parametrize("with_plugins", [False, True], ids=["core", "every plugin on"])
def test_pages_read_their_cards_in_bulk(library, with_plugins):
    """More cards in the same rows must not mean more statements: no per-card reads, with or without plugins."""
    if with_plugins:
        from sanjuro.plugin_host import lifecycle, registry

        with library.app_context():
            for name in registry.available():
                lifecycle.install(name)
    series_id = wire(library)
    for title in ("Ikiru", "Rashomon"):
        library.bob.post(f"/watch/{ids(library)[title]}/progress", data={"position": "60"})
    urls = ["/", "/movies", "/movies/all", "/movies/no-genre", "/series", "/series/genre/Drama", "/series/no-genre", f"/series/{series_id}", "/search?q=e", "/search?q=dee", "/collections", "/my-list", "/history", "/everything", "/everything?kind=video", "/c/1"]
    # Bob's My List starts with a movie, an episode and a series, so each kind is already read.
    with library.app_context():
        first_episode = get_db().scalar(select(Video.id).where(Video.series_id == int(series_id)).limit(1))
    for target in ({"series_id": series_id}, {"video_id": ref(library, "video", first_episode)}, {"video_id": ids(library)["Ikiru"]}):
        library.bob.post("/my-list/toggle", data=target)
    with library.app_context(), write_transaction() as db:
        mine = Collection(title="Bulk", sort_title="Bulk", description="", owner_id=None, visibility="public")
        db.add(mine)
        bobs = Collection(title="Bob's", sort_title="Bob's", description="", owner_id=profile_id(library, "bob"), visibility="private")
        carols = Collection(title="Carol's", sort_title="Carol's", description="", owner_id=profile_id(library, "carol"), visibility="public")
        db.add_all([bobs, carols])
        db.flush()
        for video_id in list(ids(library).values())[:2]:
            for target in (mine, bobs, carols):
                collection_store.append_entry(db, target.id, video_id=video_id, added_by=None)
        for page in ("home", "movies"):
            pages.place(db, mine, page, True)
        # A set with a video in it, and a video in none: Browse → Videos shows the Sets strip, cards say "In …".
        clips = Collection(title="Clips", sort_title="Clips", description="", owner_id=None, visibility="public", is_set=True)
        db.add(clips)
        db.flush()
        clip0 = add_video(db, "clip0.mp4", "Clip 0e", kind="video").id
        collection_store.append_entry(db, clips.id, video_id=clip0, added_by=None)
        # Unwatched, so the set card's cover tiles still read a video Continue watching didn't (clip0 is watched below).
        collection_store.append_entry(db, clips.id, video_id=add_video(db, "clipb.mp4", "Clip Be", kind="video").id, added_by=None)
        add_video(db, "loose0.mp4", "Loose 0e", kind="video")
        add_video(db, "bare0.mp4", "Bare 0e")  # no genre: Movies' Everything else
        # A series with a genre: Series' Drama row and page (the others have none: Everything else).
        add_video(db, "drama0.mp4", "Drama 0e", kind="episode", series="Drama Show 0", season=1, episode=1, values={"genre": ["Drama"]})
        # A series and a set, each with its first finished: Continue watching offers the next of each.
        show = [add_video(db, f"show{n}.mp4", f"Show {n}e", kind="episode", series="Bulk Show", season=1, episode=n).id for n in (1, 2)]
        pairs = Collection(title="Pairs", sort_title="Pairs", description="", owner_id=None, visibility="public", is_set=True)
        db.add(pairs)
        db.flush()
        for n in (1, 2):
            collection_store.append_entry(db, pairs.id, video_id=add_video(db, f"pair{n}.mp4", f"Pair {n}e", kind="video").id, added_by=None)
        show.append(db.scalar(select(Video.id).where(Video.title == "Pair 1e")))
        # Search finds one field's value; after, more values in more fields.
        meta.apply_changes(db, db.get(Video, int(ids(library)["Ikiru"])), {"cast": ["Dee Before"]})
    urls[-1] = f"/c/{ref(library, 'collection', mine.id)}"
    # A set's page with its resume card.
    urls.append(f"/c/{ref(library, 'collection', clips.id)}")
    library.bob.post(f"/watch/{ref(library, 'video', clip0)}/progress", data={"position": "60"})
    for video_id in (show[0], show[2]):
        library.bob.post(f"/watch/{ref(library, 'video', video_id)}/progress", data={"position": "590"})
    assert "Resume" in library.bob.get(urls[-1]).data.decode().split('class="sh-kicker">', 1)[1][:20]
    library.bob.get("/")  # Home lists Bob for recommendations on his first visit: a write that happens once
    before = {url: statements(library, library.bob, url) for url in urls}

    with library.app_context(), write_transaction() as db:
        added = [
            add_video(db, f"bulk{i}.mp4", f"Bulk Drama {i}e", year=1960 + i, values={"genre": ["Drama"], "director": [f"Dee {i}"], "cast": [f"Dee {i}"]})
            for i in range(5)
        ]
        for n in range(3):
            add_video(db, f"Wire/Season 1/x{n}.mp4", f"Extra {n}e", kind="episode", series="Wire", season=1, episode=20 + n)
        db.flush()
        for video in added[:2]:
            for target in (mine.id, bobs.id, carols.id):
                collection_store.append_entry(db, target, video_id=video.id, added_by=None)
        for n in (1, 2):
            collection_store.append_entry(db, clips.id, video_id=add_video(db, f"clip{n}.mp4", f"Clip {n}e", kind="video").id, added_by=None)
            add_video(db, f"loose{n}.mp4", f"Loose {n}e", kind="video")
            add_video(db, f"bare{n}.mp4", f"Bare {n}e")
            add_video(db, f"drama{n}.mp4", f"Drama {n}e", kind="episode", series=f"Drama Show {n}", season=1, episode=1, values={"genre": ["Drama"]})
        sets_two = Collection(title="Clips 2", sort_title="Clips 2", description="", owner_id=None, visibility="public", is_set=True)
        db.add(sets_two)
        db.flush()
        collection_store.append_entry(db, sets_two.id, video_id=add_video(db, "clip3.mp4", "Clip 3e", kind="video").id, added_by=None)
        bobs_list = collection_store.watch_later_id(db, profile_id(library, "bob"))
        collection_store.prepend_entry(db, bobs_list, video_id=added[2].id, added_by=None)
        extra = db.scalar(select(Video.id).where(Video.title == "Extra 0e"))
        collection_store.prepend_entry(db, bobs_list, video_id=extra, added_by=None)
        added_ids = [ref(library, "video", video.id) for video in added]
        # Another series and a set, each with its first finished below: two more next ones on Continue watching.
        finished = [
            add_video(db, f"later{n}.mp4", f"Later {n}e", kind="episode", series="Later Show", season=1, episode=n).id for n in (1, 2)
        ][:1]
        sets_three = Collection(title="Clips 3", sort_title="Clips 3", description="", owner_id=None, visibility="public", is_set=True)
        db.add(sets_three)
        db.flush()
        for n in (4, 5):
            collection_store.append_entry(db, sets_three.id, video_id=add_video(db, f"clip{n}.mp4", f"Clip {n}e", kind="video").id, added_by=None)
        finished.append(db.scalar(select(Video.id).where(Video.title == "Clip 4e")))
    for video_id in finished:
        library.bob.post(f"/watch/{ref(library, 'video', video_id)}/progress", data={"position": "590"})
    for video_id in added_ids[:3]:
        library.bob.post(f"/watch/{video_id}/progress", data={"position": "60"})
    with library.app_context(), write_transaction() as db:
        db.add(WatchProgress(profile_id=profile_id(library, "bob"), video_id=added_ids[3], position_s=0, completed=True, updated_at=utcnow()))

    after = {url: statements(library, library.bob, url) for url in urls}
    assert after == before
    shown = library.bob.get("/").data.decode()
    assert shown.count(">Next episode<") == 2 and shown.count(">Next in set<") == 2


def test_library_editors_arrange_rows_from_the_page(library):
    """Library editors find Arrange rows on the page it arranges (in its head, beside Select), and Library in the
    account menu."""
    for path, page in (("/", "home"), ("/movies", "movies"), ("/series", "series")):
        html = library.alice.get(path).data.decode()
        assert f'class="arrange-open" href="/arrange/{page}"' in html, path
        assert '<span>Library</span>' in html, path
        head = html[html.index('<div class="list-head">'):]
        head = head[: head.index("</div>")]
        assert "<h1>" in head and "data-select-start" in head and "arrange-open" in head, path
    collections = library.alice.get("/collections").data.decode()
    assert "/arrange/" not in collections
    plain = library.bob.get("/").data.decode()
    assert "/arrange/" not in plain and "<span>Library</span>" not in plain


def test_phone_tab_bar_marks_the_section(library):
    """The bar along the bottom of a phone has the top bar's sections and Home, the current one marked."""
    home = library.bob.get("/").data.decode()
    tabs = home[home.index('<nav class="tabbar"'):]
    tabs = tabs[: tabs.index("</nav>")]
    assert [label for label in ("Home", "Movies", "Series", "My List", "More") if f"<span>{label}</span>" in tabs] == [
        "Home", "Movies", "Series", "My List", "More"]
    # More opens a sheet with Playlists and Videos; on Playlists it's the current tab.
    assert ">Playlists</a>" in tabs and ">Videos</a>" in tabs and "is-current" not in tabs
    playlists = library.bob.get("/collections").data.decode()
    assert '<summary class="is-current">' in playlists[playlists.index('<nav class="tabbar"'):]
    assert tabs.count('aria-current="page"') == 1 and 'href="/" aria-current="page"' in tabs
    series = library.bob.get("/series").data.decode()
    assert 'href="/series" aria-current="page"' in series[series.index('<nav class="tabbar"'):]
    assert "data-search-open" in home and "data-search-close" in home


def test_featured_headers_make_a_wide_still_on_first_view(library, monkeypatch):
    from sanjuro.library import probe

    calls = []

    def fake_thumbnail(source, destination, duration_s=None, width=480, box=None, dar=None):
        calls.append((width, box))
        destination.write_bytes(b"wide still")
        return True

    monkeypatch.setattr(probe, "make_thumbnail", fake_thumbnail)
    video_id = ids(library)["Ikiru"]
    # The scan found black bars on Ikiru's file: the wide still is cropped like the card still.
    with library.app_context(), write_transaction() as db:
        video = db.get(Video, int(video_id))
        video.file.probe = {**(video.file.probe or {}), "bars": [0.0, 0.12, 1.0, 0.76]}
    assert "size=wide" in library.bob.get("/movies").data.decode()
    first = library.bob.get(f"/thumb/{video_id}?size=wide")
    assert first.status_code == 200 and first.data == b"wide still" and calls == [(1280, (0.0, 0.12, 1.0, 0.76))]
    again = library.bob.get(f"/thumb/{video_id}?size=wide")
    assert again.data == b"wide still" and len(calls) == 1  # made once, then served from disk
    with library.app_context():
        wide_dir = Path(library.config["DATA_DIR"]) / "thumbs" / "wide"
    assert [p.name for p in wide_dir.iterdir()] == [f"{int(video_id)}.jpg"]  # stored by internal id  # no partial files left behind

    monkeypatch.setattr(probe, "make_thumbnail", lambda *args, **kwargs: False)
    other = ids(library)["Rashomon"]
    fallback = library.bob.get(f"/thumb/{other}?size=wide")
    assert fallback.status_code == 200 and fallback.data == library.bob.get(f"/thumb/{other}").data
    assert library.bob.get(f"/thumb/{other}?size=huge").data == library.bob.get(f"/thumb/{other}").data


def test_theater_view_is_remembered(library):
    """The player's button (and T) sets the cookie in the page; the server only reads it."""
    video_id = ids(library)["Ikiru"]
    page = library.bob.get(f"/watch/{video_id}").data.decode()
    assert 'class="watch solo"' in page and 'data-vp="theater" aria-pressed="false"' in page
    assert "data-watch-view" not in page  # no Theater view button under the video
    library.bob.set_cookie("watch_view", "theater")
    page = library.bob.get(f"/watch/{video_id}").data.decode()
    assert 'class="watch solo theater"' in page and 'data-vp="theater" aria-pressed="true"' in page
    library.bob.delete_cookie("watch_view")
    assert 'class="watch solo"' in library.bob.get(f"/watch/{video_id}").data.decode()


def test_web_query_plans(library):
    from sanjuro.library import review

    with library.app_context(), write_transaction() as db:
        # A few review groups, as a library has: SQLite reads a table of one row rather than its index.
        for video_id in ids(library).values():
            for kind in ("changed", "restored"):
                review.flag(db, db.get(Video, video_id), kind)
    with library.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        listings = {
            "unplayable": lists.unplayable(),
        }
        # Previous (`paging.before`) and a series' last episode (`paging.last`): the same indexes read backwards.
        from sanjuro.library.paging import listing_sql

        backwards = {
            "previous episode": listing_sql(lists.series_episodes(1), comparison=("<", [1, 2, 3]), ascending=False, limit=1),
            "previous entry": listing_sql(lists.collection_entries(1), comparison=("<", [3, 4]), ascending=False, limit=8),
            "last episode": listing_sql(lists.series_episodes(1), comparison=None, ascending=False, limit=1),
        }
        for label, (sql, params) in backwards.items():
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql), params)]
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)
        for label, listing in listings.items():
            sql, params = page_sql(listing)
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql), params)]
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)
        others = {
            "seasons": ("SELECT DISTINCT season_no FROM videos WHERE series_id = 1 AND visible = 1 ORDER BY season_no", {}),
            "season episode count": (
                "SELECT count(*) FROM videos WHERE series_id = 1 AND visible = 1 AND season_no = 1",
                {},
            ),
            "listed series count": ("SELECT count(*) FROM series WHERE listed = 1", {}),
            "move neighbour": page_sql(lists.collection_entries(1), before=[3, 4], limit=8),
            "membership video": ("SELECT id FROM collection_items WHERE collection_id = 1 AND video_id = 1", {}),
            "membership series": ("SELECT id FROM collection_items WHERE collection_id = 1 AND series_id = 1", {}),
            "exact collection title": (
                "SELECT id FROM collections WHERE owner_id = 1 AND (rules IS NULL OR rules = 'null') "
                "AND sort_title = 'Weekend' ORDER BY id LIMIT 1",
                {},
            ),
            "exact library title": (
                "SELECT id FROM collections WHERE owner_id IS NULL AND (rules IS NULL OR rules = 'null') "
                "AND sort_title = 'Weekend' ORDER BY id LIMIT 1",
                {},
            ),
            "next position": ("SELECT max(position) FROM collection_items WHERE collection_id = 1", {}),
            "first position": ("SELECT min(position) FROM collection_items WHERE collection_id = 1", {}),
            "review total": ("SELECT review_videos FROM library_stats WHERE id = 1", {}),
            # Needs review's page (`library.review`): a section, largest first, and the next page; its size, capped;
            # a group by its key; a video's groups and a group's videos.
            "review section": (
                "SELECT * FROM review_groups WHERE kind = 'folder' AND videos > 0 ORDER BY videos DESC, id DESC LIMIT 11",
                {},
            ),
            "review section, next": (
                "SELECT * FROM review_groups WHERE kind = 'folder' AND videos > 0 AND (videos, id) < (5, 9) "
                "ORDER BY videos DESC, id DESC LIMIT 11",
                {},
            ),
            "review section size": (
                "SELECT count(*) FROM (SELECT 1 FROM review_groups WHERE kind = 'folder' AND videos > 0 LIMIT 100)",
                {},
            ),
            "review group by key": (
                "SELECT id FROM review_groups WHERE kind = 'folder' AND name = 'Kurosawa' AND folder = 'Kurosawa/'",
                {},
            ),
            "a video's groups": ("SELECT group_id FROM review_items WHERE video_id = 1", {}),
            "a group's videos": ("SELECT video_id FROM review_items WHERE group_id = 1 ORDER BY video_id", {}),
            "series card thumb": (
                "SELECT id FROM videos WHERE series_id = 1 AND visible = 1 ORDER BY season_no, episode_no, id LIMIT 1",
                {},
            ),
            "last scan": ("SELECT max(id) FROM scan_runs", {}),
            "watch later": (
                "SELECT id FROM collections WHERE owner_id = 1 AND purpose = 'watch_later'",
                {},
            ),
            "watch later members": (
                "SELECT video_id FROM collection_items WHERE collection_id = 1 AND video_id IN (1, 2)",
                {},
            ),
            # `collection_store.saved_in`: My List's videos and series for one card list, in one statement.
            "my list members": (
                "SELECT video_id, NULL FROM collection_items WHERE collection_id = 1 AND video_id IN (1, 2) "
                "UNION ALL SELECT NULL, series_id FROM collection_items WHERE collection_id = 1 AND series_id IN (1, 2)",
                {},
            ),
            "active scan": ("SELECT id FROM scan_runs WHERE active = 1", {}),
            # The search box's Browse counts: the kind field's values, by their unique key.
            "kind counts": (
                "SELECT value, video_count FROM field_values WHERE field_id = 1 AND value IN ('movie', 'episode', 'video')",
                {},
            ),
            "scan run": ("SELECT stop_requested FROM scan_runs WHERE id = 1", {}),
            "card progress": (
                "SELECT video_id, position_s, completed, times_finished FROM watch_progress WHERE profile_id = 1 AND video_id IN (1, 2, 3)",
                {},
            ),
            "card genres": (
                "SELECT vv.video_id, fv.value FROM video_values vv CROSS JOIN field_values fv ON fv.id = vv.value_id "
                "WHERE vv.video_id IN (1, 2, 3) AND fv.field_id = 1",
                {},
            ),
            "series thumbs": (
                "SELECT (SELECT id FROM videos WHERE series_id = 1 AND visible = 1 ORDER BY season_no, episode_no, id LIMIT 1), "
                "(SELECT id FROM videos WHERE series_id = 2 AND visible = 1 ORDER BY season_no, episode_no, id LIMIT 1)",
                {},
            ),
            # A series page: its first and last episodes (`lists.series_ends`), and the series this card list's
            # person has started (`cards.started_series`).
            "first episode": (
                "SELECT id, year FROM videos WHERE series_id = 1 AND visible = 1 ORDER BY season_no, episode_no, id LIMIT 1",
                {},
            ),
            "last episode": (
                "SELECT id, year FROM videos WHERE series_id = 1 AND visible = 1 "
                "ORDER BY season_no DESC, episode_no DESC, id DESC LIMIT 1",
                {},
            ),
            "started series": (
                "SELECT series_id, times_finished FROM series_resume_points WHERE profile_id = 1 AND series_id IN (1, 2, 3)",
                {},
            ),
            "values by name": ("SELECT id FROM field_values WHERE field_id = 1 AND value IN ('Drama', 'Action')", {}),
            "a page's rows": ("SELECT * FROM page_rows WHERE page = 'movies' ORDER BY position, id", {}),
            "first row of a page": ("SELECT min(position) FROM page_rows WHERE page = 'movies'", {}),
            "placements": ("SELECT collection_id, page FROM page_rows WHERE collection_id IN (1, 2)", {}),
            "one placement": ("SELECT id FROM page_rows WHERE collection_id = 1 AND page = 'home'", {}),
            "a genre's row": ("SELECT id FROM page_rows WHERE value_id = 1 AND page = 'movies'", {}),
            "collection covers": (
                "SELECT * FROM (SELECT collection_id, video_id, series_id FROM collection_items WHERE collection_id = 1 ORDER BY position, id LIMIT 8) "
                "UNION ALL SELECT * FROM (SELECT collection_id, video_id, series_id FROM collection_items WHERE collection_id = 2 ORDER BY position, id LIMIT 8)",
                {},
            ),
            "collection counts": (
                "SELECT (SELECT count(*) FROM collection_items WHERE collection_id = 1), (SELECT count(*) FROM collection_items WHERE collection_id = 2)",
                {},
            ),
            "playable total": ("SELECT visible_videos FROM library_stats WHERE id = 1", {}),
            "movie total": (
                "SELECT field_values.video_count FROM field_values JOIN fields ON fields.id = field_values.field_id "
                "WHERE fields.key = 'kind' AND field_values.value = 'movie'",
                {},
            ),
            "listed series totals": ("SELECT count(*), coalesce(sum(visible_episodes), 0) FROM series INDEXED BY ix_series_added WHERE listed = 1", {}),
            "files by status": ("SELECT count(*) FROM media_files WHERE status = 'missing'", {}),
        }
        for label, (sql, params) in others.items():
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql), params)]
            # "SCAN CONSTANT ROW" is the one result row of a SELECT without FROM; it reads no table.
            # The covers' "SCAN (subquery-N)" reads each co-routine's own result: at most 8 rows
            # from one collection's index range, not a table. A review section's size reads its capped range so.
            scans = [
                s
                for s in steps
                if (
                    s.startswith("SCAN")
                    and s != "SCAN CONSTANT ROW"
                    and not (label in ("collection covers", "review section size") and s.startswith("SCAN (subquery-"))
                )
                or "TEMP B-TREE" in s
            ]
            assert not scans, (label, steps)


def test_top_bar_marks_the_current_section(library):
    with library.app_context():
        db = get_db()
        movie = db.scalar(select(Video).where(Video.title == "Ikiru"))
        episode = db.scalar(select(Video).where(Video.series_id.is_not(None)))
        series_id = episode.series_id
        movie_ref = public_ids.encode("video", movie.id)
        episode_ref = public_ids.encode("video", episode.id)
        series_ref = public_ids.encode("series", series_id)

    def current(path):
        page = library.alice.get(path)
        assert page.status_code == 200, path
        nav = re.search(r'<nav class="nav".*?</nav>', page.get_data(as_text=True), re.S).group(0)
        return re.findall(r'aria-current="page">([^<]+)<', nav)

    assert current("/movies") == ["Movies"]
    assert current("/movies/all") == ["Movies"]
    assert current("/series") == ["Series"]
    assert current(f"/series/{series_ref}") == ["Series"]
    assert current("/collections") == [] and 'data-label="More" class="is-current"' in library.alice.get("/collections").data.decode()
    assert current("/library") == []  # Library is in the account menu
    assert current("/admin/users") == []
    assert current(f"/watch/{movie_ref}") == ["Movies"]
    assert current(f"/watch/{episode_ref}") == ["Series"]
    assert current("/") == []
    assert current("/search?q=ikiru") == []


# Watch history


def _set_watched(app, username, video_id, when, *, position=60.0, completed=False, context=None):
    with app.app_context(), write_transaction() as db:
        db.merge(WatchProgress(profile_id=profile_id(app, username), video_id=int(video_id), position_s=position,
                               completed=completed, updated_at=when, context=context))


def test_history_lists_what_you_watched_by_day(library):
    from datetime import datetime

    v = ids(library)
    cid = make_collection(library.bob, title="Mix")
    library.bob.post(f"/c/{cid}/items", data={"action": "add", "video_id": v["Ikiru"]})
    # 2026-11-26 03:00 UTC is still the 25th in Los Angeles.
    _set_watched(library, "bob", v["Rashomon"], datetime(2026, 11, 26, 3, 0), position=1500, completed=True)
    _set_watched(library, "bob", v["Ikiru"], datetime(2026, 11, 26, 9, 30), context=f"collection:{cid}")
    _set_watched(library, "bob", v["Seven Samurai"], datetime(2026, 11, 26, 10, 0))
    page = library.bob.get("/history").data.decode()
    assert page.index("Seven Samurai") < page.index("Ikiru") < page.index("Rashomon")
    assert page.count('class="hist-day"') == 1  # all the 26th in UTC
    assert "in Mix" in page and f'href="/watch/{v["Ikiru"]}?in=collection:{cid}"' in page
    assert "Watched ·" in page and "Stopped at 1:00" in page and "data-auto-page" not in page
    library.bob.set_cookie("tz", "America%2FLos_Angeles")  # as site.js writes it
    local = library.bob.get("/history").data.decode()
    assert local.count('class="hist-day"') == 2 and 'data-day="2026-11-25"' in local
    assert "7:00 PM" in local  # Rashomon, 03:00 UTC
    library.bob.set_cookie("tz", "Not/AZone")
    assert library.bob.get("/history").status_code == 200  # an unknown zone shows UTC
    library.bob.delete_cookie("tz")

    assert "Rashomon" not in library.bob.get("/history?show=progress").data.decode()
    done = library.bob.get("/history?show=done").data.decode()
    assert "Rashomon" in done and "Ikiru" not in done
    assert "Seven Samurai" not in library.carol.get("/history").data.decode()  # only yours
    assert "Nothing here yet" in library.carol.get("/history").data.decode()
    # Cards, like the other lists: Remove from history is in each card's ⋮, and Select is in the head.
    assert 'class="card"' in page and "history=log" in page and "data-select-start" in page
    menu = library.bob.get(f"/collections/actions?video={v['Ikiru']}&history=log").data.decode()
    assert ">Remove from history<" in menu and 'action="/history/remove"' in menu


def test_home_greets_by_the_viewers_clock(library, monkeypatch):
    from datetime import datetime

    from sanjuro.web.browse.home import greeting

    with library.test_request_context():
        assert [greeting(datetime(2026, 12, 3, h)) for h in (4, 5, 11, 12, 16, 17, 23)] == [
            "Good evening", "Good morning", "Good morning", "Good afternoon", "Good afternoon", "Good evening", "Good evening",
        ]
    # Without a zone from the browser (its first page), the server's.
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    with library.test_request_context():
        from sanjuro.web.times import viewer_zone

        assert str(viewer_zone()) == "Asia/Tokyo"
    with library.test_request_context(headers={"Cookie": "tz=Europe%2FParis"}):
        assert str(viewer_zone()) == "Europe/Paris"
    head = library.bob.get("/").data.decode()
    head = head[head.index('<div class="list-head">'):]
    assert re.search(r"<h1>Good (morning|afternoon|evening), bob</h1>", head[: head.index("</div>")])


def test_history_pages_keep_a_day_together(library, monkeypatch):
    from datetime import datetime

    from sanjuro.web.browse import history

    monkeypatch.setattr(history, "PAGE", 2)
    v = ids(library)
    for minute, title in enumerate(("Rashomon", "Ikiru", "Seven Samurai")):
        _set_watched(library, "bob", v[title], datetime(2026, 11, 26, 9, minute))
    first = library.bob.get("/history").data.decode()
    assert "data-auto-page" in first and "data-page-days" in first and "Rashomon" not in first
    cursor = re.search(r'href="/history\?after=([^"&]+)" data-next', first).group(1)
    more = library.bob.get(f"/history?after={cursor}", headers={"X-Fragment": "1"})
    body = more.data.decode()
    assert "<html" not in body and "Rashomon" in body and "X-Next-Cursor" not in more.headers
    # The same day as the last one shown: pager.js puts these rows into that day's list.
    assert re.findall(r'data-day="([^"]+)"', body) == re.findall(r'data-day="([^"]+)"', first)[-1:]


def test_remove_and_clear_forget_progress(library):
    v = ids(library)
    for title in ("Ikiru", "Rashomon"):
        library.bob.post(f"/watch/{v[title]}/progress", data={"position": "30"})
    menu = library.bob.get(f"/collections/actions?video={v['Ikiru']}&history=1").data.decode()
    assert ">Remove from Continue watching<" in menu and 'action="/history/remove"' in menu
    assert "Continue watching" not in library.bob.get(f"/collections/actions?video={v['Ikiru']}").data.decode()
    gone = library.bob.post("/history/remove", data={"video_id": v["Ikiru"]}, headers={"X-Fragment": "1"})
    assert gone.json == {"message": "Removed from your history.", "effect": "remove"}
    assert "Ikiru" not in library.bob.get("/history").data.decode()
    assert 'data-start="0"' in library.bob.get(f"/watch/{v['Ikiru']}").data.decode()  # starts from the beginning
    assert library.bob.post("/history/remove", data={"video_id": "no"}).status_code == 400  # too short to be an id; four letters can be one
    library.carol.post(f"/watch/{v['Rashomon']}/progress", data={"position": "30"})
    cleared = library.bob.post("/history/clear")
    assert cleared.status_code == 302 and cleared.headers["Location"].endswith("/history")
    assert "Nothing here yet" in library.bob.get("/history").data.decode()
    assert "Rashomon" in library.carol.get("/history").data.decode()  # only theirs


def test_paused_history_records_nothing(library):
    v = ids(library)
    set_pref(library, profile_id(library, "bob"), "core.history_paused", True)
    assert library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "30"}).status_code == 204
    with library.app_context():
        assert get_db().get(WatchProgress, (profile_id(library, "bob"), v["Ikiru"])) is None


def test_progress_keeps_where_it_was_opened(library):
    v = ids(library)
    series_id = wire(library)
    cid = make_collection(library.bob, title="Mine")
    library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "30", "in": f"collection:{cid}"})
    library.bob.post(f"/watch/{v['Rashomon']}/progress", data={"position": "30", "in": "collection:nope"})
    carols = make_collection(library.carol, title="Carol's")  # private: Bob can't see it
    library.bob.post(f"/watch/{v['Seven Samurai']}/progress", data={"position": "30", "in": f"collection:{carols}"})
    with library.app_context():
        db = get_db()
        bob = profile_id(library, "bob")
        assert db.get(WatchProgress, (bob, v["Ikiru"])).context == f"collection:{cid}"
        assert db.get(WatchProgress, (bob, v["Rashomon"])).context is None
        assert db.get(WatchProgress, (bob, v["Seven Samurai"])).context is None
    library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "40"})
    with library.app_context():
        assert get_db().get(WatchProgress, (profile_id(library, "bob"), v["Ikiru"])).context is None  # the latest viewing's
    assert series_id


def test_the_account_menu(library):
    page = library.bob.get("/").data.decode()
    menu = page.split("data-account-menu", 1)[1].split("</details>", 1)[0]
    assert 'href="/history"' in menu and ">Watch history<" in menu
    assert 'href="/account"' in menu and "Account settings" in menu and 'action="/logout"' in menu
    assert "<h1" in library.bob.get("/account").data.decode() and "Account settings</h1>" in library.bob.get("/account").data.decode()


# Browse, Videos and the search box


def test_browse_by_kind(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        clip = add_video(db, "Other/clip.mp4", "A Clip", kind="video", year=2001)
        clip_id = ref(library, "video", clip.id)
    every = library.bob.get("/everything").data.decode()
    assert "<h1>Browse</h1>" in every and "A Clip" in every and "Ikiru" in every and 'aria-current="page">Everything<' in every
    movies = library.bob.get("/everything?kind=movie").data.decode()
    assert "Ikiru" in movies and "A Clip" not in movies and 'aria-current="page">Movies<' in movies
    assert 'name="kind" value="movie"' in movies  # the sort keeps the kind
    clips = library.bob.get("/everything?kind=video").data.decode()
    assert "A Clip" in clips and "Ikiru" not in clips and "1 video" in clips
    assert "Ikiru" in library.bob.get("/everything?kind=nope").data.decode()  # unknown: everything
    # A search with no words browses.
    empty = library.bob.get("/search?q=")
    assert empty.status_code == 302 and empty.headers["Location"].endswith("/everything")
    # Home: a Videos row, last, linking to Browse's Videos.
    home = library.bob.get("/").data.decode()
    row = home.split('id="videos-title"', 1)[1].split("</section>", 1)[0]
    assert 'href="/everything?kind=video"' in row and f"/watch/{clip_id}" in row and "Ikiru" not in row
    assert home.index('id="series-title"') < home.index('id="videos-title"')
    assert "more-links" not in home  # no Everything or Collections links at the bottom
    # The search box's Browse, from the kind counters.
    offer = library.bob.get("/search/browse").data.decode()
    assert "<html" not in offer and "/everything?kind=movie" in offer and "/everything?kind=video" in offer
    assert re.search(r"<b>Videos</b><small>1 video</small>", offer) and re.search(r"<b>Everything</b><small>\d+ videos</small>", offer)
    assert 'data-browse-url="/search/browse"' in home
    assert v


def test_no_videos_no_videos_row(library):
    assert 'id="videos-title"' not in library.bob.get("/").data.decode()
    assert "/everything?kind=video" not in library.bob.get("/search/browse").data.decode()


# Search


def _index(app):
    """`{(kind, name)}`, with a field value's kind as its field's key (`field:genre`)."""
    with app.app_context():
        db = get_db()
        keys = {f"field:{f.id}": f"field:{f.key}" for f in db.scalars(select(Field))}
        return {(keys.get(kind, kind), name) for kind, name in db.execute(text("SELECT kind, name FROM search_index"))}


def test_the_search_index_follows_the_library(library):
    """Triggers keep it in step: new, renamed, hidden and deleted videos; listed series; collections, never My
    List; every field's values but kind's while some visible video has them."""
    v = ids(library)
    index = _index(library)
    assert ("movie", "Ikiru") in index and ("series", "Wire") in index and ("field:genre", "Drama") in index
    assert ("field:director", "Akira Kurosawa") in index and not any(kind == "field:kind" for kind, _name in index)
    with library.app_context(), write_transaction() as db:
        db.get(Video, v["Ikiru"]).title = "Ikiru (To Live)"
        db.get(Video, v["Rashomon"]).visible = False
    index = _index(library)
    assert ("movie", "Ikiru (To Live)") in index and ("movie", "Ikiru") not in index
    assert ("movie", "Rashomon") not in index
    cid = make_collection(library.bob, title="Samurai Nights")
    library.bob.post("/my-list/toggle", data={"video_id": v["Ikiru"]})
    index = _index(library)
    mine = f"collection:p{profile_id(library, 'bob')}"  # private: its kind names whose it is
    assert (mine, "Samurai Nights") in index and not any(name in ("My List", "Watch later") for _kind, name in index)
    with library.app_context(), write_transaction() as db:
        db.get(Collection, int(cid)).title = "Ronin"
    assert (mine, "Ronin") in _index(library) and (mine, "Samurai Nights") not in _index(library)
    with library.app_context(), write_transaction() as db:
        db.get(Collection, int(cid)).visibility = "public"
    assert ("collection", "Ronin") in _index(library) and (mine, "Ronin") not in _index(library)
    library.bob.post(f"/c/{cid}/delete")
    assert ("collection", "Ronin") not in _index(library)
    with library.app_context(), write_transaction() as db:
        series = db.scalar(select(Series).where(Series.title == "Wire"))
        series.listed = False
    assert ("series", "Wire") not in _index(library)
    # A genre leaves when no visible video has it any more.
    library.alice.post("/library/manage", data={"video_id": [v["Seven Samurai"]], "action": "field_remove", "field": "genre", "value": "Action"})
    assert ("field:genre", "Action") not in _index(library)
    # A new field's values come in; a deleted field's go.
    library.alice.post("/library/fields", data={"key": "studio", "label": "Studio", "multi": "1", "browsable": "1"})
    library.alice.post("/library/manage", data={"video_id": [v["Ikiru"]], "action": "field_add", "field": "studio", "value": "Toho"})
    assert ("field:studio", "Toho") in _index(library)
    with library.app_context():
        studio = meta.field_by_key(get_db(), "studio")
    library.alice.post(f"/library/fields/{studio.id}/delete")
    assert not any(name == "Toho" for _kind, name in _index(library))
    # A rebuild gives the same index.
    before = _index(library)
    result = library.test_cli_runner().invoke(args=["search", "rebuild"])
    assert result.exit_code == 0 and _index(library) == before


def test_search_matches_the_start_of_words(library):
    v = ids(library)
    with library.app_context(), write_transaction() as db:
        add_video(db, "Other/clip.mp4", "Pokémon Theme", kind="video", year=2001)
    assert "Seven Samurai" in library.bob.get("/search?q=sam").data.decode()
    assert "Seven Samurai" in library.bob.get("/search?q=SEVEN+sa").data.decode()  # every word, any case
    assert "Seven Samurai" not in library.bob.get("/search?q=amurai").data.decode()  # never inside a word
    assert "Pokémon Theme" in library.bob.get("/search?q=pokemon").data.decode()  # accents don't matter
    weird = library.bob.get('/search?q=%22sam*+(%22').data.decode()  # typed syntax is just words: "sam"
    assert "Seven Samurai" in weird
    assert library.bob.get('/search?q=sam+AND+NEAR(x').status_code == 200  # and words like these are words
    assert library.bob.get("/search?q=").headers["Location"].endswith("/everything")
    assert v


def test_search_results_come_in_sections(library):
    v = ids(library)
    library.alice.post("/library/genres", data={"action": "add", "name": "Samurai"})
    library.alice.post("/library/manage", data={"video_id": [v["Ikiru"]], "action": "field_add", "field": "genre", "value": "Samurai"})
    cid = make_collection(library.bob, title="Samurai Nights")
    carols = make_collection(library.carol, title="Samurai Secrets")  # private: only Carol
    library.alice.post("/library/manage", data={"video_id": [v["Ikiru"]], "action": "field_add", "field": "cast", "value": "Samurai Jack"})
    page = library.bob.get("/search?q=samurai").data.decode()
    # Fields come last, in the fields' order (genre, then cast).
    order = [page.index(f'id="rs-{kind}"') for kind in ("collection", "movie", "field-genre", "field-cast")]
    assert order == sorted(order) and 'id="rs-series"' not in page
    assert "<mark>Samurai</mark>" in page and "Samurai Nights" in page and "Samurai Secrets" not in page
    assert "Samurai Secrets" in library.carol.get("/search?q=samurai").data.decode()
    assert "1 playlist or shelf" in page and "1 genre match" in page and "1 cast match" in page
    assert 'href="/browse/cast/Samurai%20Jack"' in page
    kurosawa = library.bob.get("/search?q=kuro").data.decode()
    assert 'id="rs-field-director"' in kurosawa and "<mark>Kuro</mark>sawa" in kurosawa
    assert carols and cid


def test_see_all_pages_one_kind(library, monkeypatch):
    from sanjuro.library import search_index
    from sanjuro.web.browse import search

    monkeypatch.setattr(search_index, "SEE_ALL", 2)
    monkeypatch.setattr(search, "SECTION", 1)
    monkeypatch.setattr(search, "SEE_ALL_AFTER", 1)
    with library.app_context(), write_transaction() as db:
        for n in range(3):
            add_video(db, f"Other/s{n}.mp4", f"Sample {n}", kind="video")
    page = library.bob.get("/search?q=sample").data.decode()
    assert 'href="/search?q=sample&amp;kind=video"' in page and "See all 3 videos" in page
    first = library.bob.get("/search?q=sample&kind=video").data.decode()
    assert "Sample 0" in first and "Sample 1" in first and "Sample 2" not in first and "data-auto-page" in first
    cursor = re.search(r'after=([^"&]+)" data-next', first).group(1)
    more = library.bob.get(f"/search?q=sample&kind=video&after={cursor}", headers={"X-Fragment": "1"})
    assert "Sample 2" in more.data.decode() and "<html" not in more.data.decode() and "X-Next-Cursor" not in more.headers
    assert library.bob.get("/search?q=sample&kind=nope").status_code == 404


def test_see_all_pages_one_fields_values(library, monkeypatch):
    from sanjuro.library import search_index
    from sanjuro.web.browse import search

    monkeypatch.setattr(search_index, "SEE_ALL", 2)
    monkeypatch.setattr(search, "FIELD_CHIPS", 1)
    v = ids(library)
    for name in ("Toshiro Mifune", "Toshiro Kubo", "Toshiro Other"):
        library.alice.post("/library/manage", data={"video_id": [v["Ikiru"]], "action": "field_add", "field": "cast", "value": name})
    page = library.bob.get("/search?q=toshiro").data.decode()
    assert 'href="/search?q=toshiro&amp;field=cast"' in page and "See all 3" in page
    first = library.bob.get("/search?q=toshiro&field=cast").data.decode()
    assert "Cast matching" in first and first.count('class="rs-chip"') == 2 and "data-auto-page" in first
    cursor = re.search(r'after=([^"&]+)" data-next', first).group(1)
    more = library.bob.get(f"/search?q=toshiro&field=cast&after={cursor}", headers={"X-Fragment": "1"}).data.decode()
    assert more.count('class="rs-chip"') == 1 and "<li>" in more and "<html" not in more
    assert library.bob.get("/search?q=toshiro&field=kind").status_code == 404
    assert library.bob.get("/search?q=toshiro&field=nope").status_code == 404


def test_suggestions_by_kind(library):
    v = ids(library)
    assert library.bob.get("/search/suggest?q=sa").data == b""  # three letters first
    library.alice.post("/library/genres", data={"action": "add", "name": "Samurai"})
    library.alice.post("/library/manage", data={"video_id": [v["Ikiru"]], "action": "field_add", "field": "genre", "value": "Samurai"})
    make_collection(library.bob, title="Samurai Nights")
    body = library.bob.get("/search/suggest?q=sam").data.decode()
    heads = re.findall(r'<p class="sr-head">([^<]+)</p>', body)
    assert heads == ["Playlists &amp; shelves", "Movies", "Genre"]
    assert "<mark>Sam</mark>urai" in body and f'href="/watch/{v["Seven Samurai"]}"' in body
    assert 'data-ac-all' in body and 'href="/search?q=sam"' in body
    nothing = library.bob.get("/search/suggest?q=zzzz").data.decode()
    assert "Nothing starts with that" in nothing


def test_search_query_plans(library):
    """Approved (2026-11-26): FTS5 lookups show as SCAN … VIRTUAL TABLE INDEX; nothing else may scan."""
    from sanjuro.library import search_index

    with library.app_context():
        db = get_db()
        sql = "SELECT kind, ref FROM search_index WHERE search_index MATCH '\"sam\"*'"
        steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
        assert steps and all(s.startswith("SCAN search_index VIRTUAL TABLE INDEX") for s in steps), steps
        assert search_index.match_expression('the "god') == '"the"* "god"*'


def test_metadata_filter_matches_the_start_of_words(library):
    """The Metadata list's filter box: "mst" finds MST3K, not broomsticks; and it isn't the top search box."""
    with library.app_context(), write_transaction() as db:
        add_video(db, "Shows/a.mp4", "Broomsticks and Bones", kind="video")
        add_video(db, "Shows/b.mp4", "The MST3K Special", kind="video")
    page = library.alice.get("/library/metadata?q=mst&sort=title").data.decode()
    assert "The MST3K Special" in page and "Broomsticks and Bones" not in page
    top = page.split('id="q"', 1)[1].split(">", 1)[0]
    assert 'value=""' in top  # the top bar's search box stays empty
    assert 'value="sam"' in library.bob.get("/search?q=sam").data.decode().split('id="q"', 1)[1].split(">", 1)[0]


def test_search_field_reads_seek(library):
    """The field sections read values and fields by primary key, never a scan."""
    with library.app_context():
        db = get_db()
        for sql in (
            "SELECT * FROM field_values JOIN fields ON fields.id = field_values.field_id WHERE field_values.id IN (1, 2, 3)",
            "SELECT * FROM fields WHERE id IN (1, 2)",
        ):
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not any(s.startswith("SCAN") for s in steps), (sql, steps)


def test_metadata_finds_values_by_any_word(library):
    """The rail's value boxes: "kurosawa" suggests "Akira Kurosawa"; submitted, one match is that value, and
    several are offered."""
    v = ids(library)
    suggested = library.alice.get("/library/metadata/values?field=director&q=kuros").get_json()
    assert suggested == [{"value": "Akira Kurosawa", "count": 3}]
    response = library.alice.get("/library/metadata?field=director&value=kurosawa")
    assert "f=director:Akira+Kurosawa" in response.headers["Location"]
    for name in ("Joel and Ethan Coen", "Ethan and Joel Coen"):
        library.alice.post("/library/manage", data={"video_id": [v["Ikiru"]], "action": "field_add", "field": "director", "value": name})
    response = library.alice.get("/library/metadata?field=director&value=coen")
    assert "f=director:coen" in response.headers["Location"]
    page = library.alice.get(response.headers["Location"]).data.decode()
    assert "No director is “coen”" in page and "Joel and Ethan Coen" in page and "Ethan and Joel Coen" in page
    assert "f=director:Joel+and+Ethan+Coen" in page.replace("&amp;", "&")
    assert "No director is" not in library.alice.get("/library/metadata?f=director:Akira+Kurosawa").data.decode()


def test_featured_titles_step_down_by_length():
    from sanjuro.web.common import title_size

    assert title_size("Кавказская пленница") == ""
    assert title_size("x" * 24) == ""
    assert title_size("Операция „Ы“ и другие приключения Шурика") == "long"
    assert title_size("x" * 45) == "longer"
    assert title_size("x" * 70) == "longest"
    assert title_size(None) == ""
    for template in ("movies.html", "series_list.html"):
        source = (Path(__file__).parents[1] / "sanjuro/templates/browse" / template).read_text()
        assert "| title_size" in source and 'class="feature-title{% if size %} is-{{ size }}{% endif %}"' in source


def test_card_menus_offer_the_watch_pages_actions(library):
    """A card's ⋮ has the watch page's verbs, in its order: My List, Add to playlist, ..., Edit details."""
    v = ids(library)
    series_ref = wire(library)
    with library.app_context():
        db = get_db()
        wire_series = db.scalar(select(Series).where(Series.title == "Wire"))
        listed = wire_series.listed
        episode = ref(library, "video", db.scalar(select(Video.id).where(Video.series_id == wire_series.id)))

    def menu(client, query):
        return client.get(f"/collections/actions?{query}", headers={"X-Fragment": "1"}).data.decode()

    def labels(client, query):
        return re.findall(r"<(?:a|button)[^>]*>([^<]+)</(?:a|button)>", menu(client, query))

    assert labels(library.bob, f"video={v['Ikiru']}") == ["Add to My List", "Add to playlist"]
    library.bob.post("/my-list/toggle", data={"video_id": v["Ikiru"]})
    # Saved: only a card in a My List row offers Remove; elsewhere ⋮ has nothing for My List.
    assert labels(library.bob, f"video={v['Ikiru']}") == ["Add to playlist"]
    assert labels(library.bob, f"video={v['Ikiru']}&my_list=1")[0] == "Remove from My List"
    assert labels(library.alice, f"video={v['Ikiru']}")[-1] == "Edit details"
    assert labels(library.alice, f"series={series_ref}") == ["Add to My List", "Add to playlist", "Edit details"]
    assert listed and labels(library.bob, f"video={episode}")[:2] == ["Add “Wire” to My List", "Add this episode to My List"]
    # The series saved: its episode's menu (Continue watching, say) offers only the episode, not Remove “Wire”.
    library.bob.post("/my-list/toggle", data={"series_id": series_ref})
    assert labels(library.bob, f"video={episode}")[:2] == ["Add this episode to My List", "Add to playlist"]
    assert labels(library.bob, f"series={series_ref}&my_list=1")[0] == "Remove from My List"
    library.bob.post("/my-list/toggle", data={"series_id": series_ref})
    assert f'data-my-list data-video="{v["Ikiru"]}"' in menu(library.bob, f"video={v['Ikiru']}&my_list=1")
