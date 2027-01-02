"""Chosen images: a frame picked for a movie or episode, a series or a collection.

Without a choice every card keeps the image it gets automatically, so most of
these tests check both sides: the default untouched, and the choice applied.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.library import art, collection_store, meta, rules
from sanjuro.library.thumbs import thumb_path
from sanjuro.models import Collection, Series, Video

from .library_helpers import add_video, assert_counters_match_recount
from .test_backup import by_path, chips, collection, make_backup, restore, source, target  # noqa: F401  (fixtures)
from .test_library_web import ids, library, ref, wire  # noqa: F401  (fixture)

BOX = {"x": "0.1", "y": "0", "w": "0.8", "h": "1"}


@pytest.fixture
def grabs(monkeypatch):
    """Stands in for ffmpeg: each grab writes files saying which time and box they came from."""
    made = []

    def fake_grab(data_dir, source, owner, owner_id, shape, time_s, box, dar=None):
        x, y, w, h = art.clean_box(box)
        images = {suffix: f"{shape}{suffix} at {time_s:g} of {Path(source).name}".encode() for suffix, _w, _h in art.SHAPES[shape][1]}
        value = art.adopt(data_dir, owner, owner_id, shape, images)
        made.append((owner, owner_id, shape, time_s, (x, y, w, h)))
        return value

    monkeypatch.setattr(art, "grab", fake_grab)
    monkeypatch.setattr(art, "frame", lambda source, time_s, width, dar=None: f"frame {width} at {time_s:g}".encode())
    monkeypatch.setattr(art, "bars", lambda source, duration, width, height: (0.0, 0.125, 1.0, 0.75))
    monkeypatch.setattr(art, "frame_rate", lambda source: 23.976)
    return made


def _stills(app):
    """A scan-made still for every video, saying whose it is."""
    with app.app_context():
        data = Path(app.config["DATA_DIR"])
        for video in get_db().scalars(select(Video)):
            path = thumb_path(data, video.id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"scan still of {video.title}".encode())


def _choose(client, url, video_id, shape="still", t="12.5"):
    return client.post(url, data={"shape": shape, "video": str(video_id), "t": t, **BOX})


def _art_files(app):
    with app.app_context():
        found = art.root(app.config["DATA_DIR"])
        return sorted(str(p.relative_to(found)) for p in found.rglob("*.jpg")) if found.exists() else []


# Defaults: nothing changes until someone chooses.


def test_without_a_choice_every_image_is_the_automatic_one(library):
    _stills(library)
    v = ids(library)
    series_id = wire(library)
    with library.app_context(), write_transaction() as db:
        kurosawa = collection(db, "Kurosawa")
        collection_store.append_entry(db, kurosawa.id, video_id=v["Ikiru"], added_by=None)
        kurosawa_id = ref(library, "collection", kurosawa.id)
    for url in ("/", "/movies", "/series", f"/series/{series_id}", f"/watch/{v['Ikiru']}", f"/c/{kurosawa_id}"):
        page = library.alice.get(url).data.decode()
        # No chosen-image URLs. Static files and plugins' scripts carry their version.
        assert "v=" not in re.sub(r"/static/[^\s\"')]+", "", page).replace("nav=", ""), url
        assert "/still" not in page, url
    assert library.bob.get(f"/thumb/{v['Ikiru']}").data == b"scan still of Ikiru"
    assert library.bob.get(f"/series/{series_id}/still").data == b"scan still of Episode 1"  # the first episode's
    with library.app_context():
        db = get_db()
        assert db.scalar(select(Video.id).where(Video.art_still.is_not(None))) is None
        assert db.scalar(select(Series.id).where(Series.art_still.is_not(None) | Series.art_poster.is_not(None))) is None
    assert "collection-banner" not in library.alice.get(f"/c/{kurosawa_id}").data.decode()
    assert _art_files(library) == []


# Movies and episodes


def test_an_empty_still_counts_as_none(library):
    """A power cut could leave one in an older version."""
    _stills(library)
    ikiru = ids(library)["Ikiru"]
    assert library.bob.get(f"/thumb/{ikiru}").data == b"scan still of Ikiru"
    with library.app_context():
        video_id = get_db().scalar(select(Video.id).where(Video.title == "Ikiru"))
        thumb_path(Path(library.config["DATA_DIR"]), video_id).write_bytes(b"")
    shown = library.bob.get(f"/thumb/{ikiru}")
    assert shown.status_code == 200 and shown.data and shown.data != b"scan still of Ikiru"  # its poster


def test_a_chosen_still_replaces_the_scan_still_until_its_reset(library, grabs):
    _stills(library)
    v = ids(library)
    ikiru = v["Ikiru"]
    picker = library.alice.get(f"/library/videos/{ikiru}/image?t=61.5")
    assert picker.status_code == 200 and b'data-start="61.5"' in picker.data and b"Use this frame" in picker.data
    response = _choose(library.alice, f"/library/videos/{ikiru}/image", ikiru)
    assert response.status_code == 302 and response.headers["Location"].endswith(f"/library/videos/{ikiru}")
    assert grabs[0][2:4] == ("still", 12.5)

    with library.app_context():
        db = get_db()
        token = art.token(db.get(Video, ikiru).art_still)
        assert token
        assert_counters_match_recount(db)
    assert library.bob.get(f"/thumb/{ikiru}").data == b"still-sm at 12.5 of Ikiru (1952).mp4"
    assert library.bob.get(f"/thumb/{ikiru}?size=wide").data == b"still at 12.5 of Ikiru (1952).mp4"
    assert f"/thumb/{ikiru}?v={token}" in library.bob.get("/movies/all").data.decode()
    assert library.bob.get(f"/thumb/{v['Rashomon']}").data == b"scan still of Rashomon"  # others untouched

    edit = library.alice.get(f"/library/videos/{ikiru}").data.decode()
    assert "Chosen" in edit and "Use automatic" in edit

    _choose(library.alice, f"/library/videos/{ikiru}/image", ikiru, t="30")
    assert len(_art_files(library)) == 2  # the old pair was removed
    library.alice.post(f"/library/videos/{ikiru}/image", data={"action": "reset", "shape": "still"})
    with library.app_context():
        assert get_db().get(Video, ikiru).art_still is None
    assert _art_files(library) == []
    assert library.bob.get(f"/thumb/{ikiru}").data == b"scan still of Ikiru"


def test_watch_page_offers_the_paused_frame_to_editors(library):
    video_id = ids(library)["Ikiru"]
    assert b"Use this frame" in library.alice.get(f"/watch/{video_id}").data
    assert b"Use this frame" not in library.bob.get(f"/watch/{video_id}").data


def test_an_episodes_frame_can_go_to_the_series(library, grabs):
    series_id = wire(library)
    with library.app_context():
        episode = ref(library, "video", by_path(get_db(), "Wire/Season 1/S01E02.mp4").id)
    page = library.alice.get(f"/watch/{episode}").data.decode()
    menu = page.split("data-frame-menu>")[1].split("</details>")[0]
    assert "Use this frame for the episode…" in menu and "Use this frame for the series…" in menu
    link = re.search(r'href="(/series/[^"]+/image/pick\?[^"]+)" data-frame-link', page).group(1).replace("&amp;", "&")
    assert f"video={episode}" in link and "shape=still" in link
    pick = library.alice.get(link + "&t=42.5")
    assert pick.status_code == 200 and 'data-start="42.5"' in pick.data.decode()
    _choose(library.alice, f"/series/{series_id}/image", episode, shape="still", t="42.5")
    with library.app_context():
        assert get_db().get(Series, series_id).art_still
        assert get_db().get(Video, episode).art_still is None  # the episode keeps its own image
    movie = library.alice.get(f"/watch/{ids(library)['Ikiru']}").data.decode()
    menu = movie.split("data-frame-menu>")[1].split("</details>")[0]
    assert "Use this frame…" in menu and "for the series" not in menu  # one link, in ⋯
    assert "data-frame-link" not in library.bob.get(f"/watch/{episode}").data.decode()  # ⋯ without the editor tools


def test_a_copy_of_the_metadata_has_its_own_files(library, grabs):
    v = ids(library)
    ikiru = v["Ikiru"]
    _choose(library.alice, f"/library/videos/{ikiru}/image", ikiru)
    with library.app_context(), write_transaction() as db:
        copy = add_video(db, "copy of ikiru.mp4", "Ikiru copy")
        meta.copy_metadata(db, copy, db.get(Video, ikiru))
        assert copy.art_still.startswith(f"video/{copy.id}/") and copy.art_still != db.get(Video, ikiru).art_still
        copy_id = copy.id
    assert len(_art_files(library)) == 4
    with library.app_context(), write_transaction() as db:
        meta.delete_video(db, db.get(Video, copy_id))
        assert len(_art_files(library)) == 4  # files go once the transaction commits
    assert len(_art_files(library)) == 2


def test_choosing_needs_library_edit(library, grabs):
    video_id = ids(library)["Ikiru"]
    series_id = wire(library)
    for url in (f"/library/videos/{video_id}/image", f"/series/{series_id}/image"):
        assert library.bob.get(url).status_code == 403, url
        assert _choose(library.bob, url, video_id).status_code == 403, url
    assert grabs == []
    # Frames and bars are for anyone who can watch the video.
    frame = library.bob.get(f"/frame/{video_id}?t=5&w=320")
    assert frame.status_code == 200 and frame.mimetype == "image/jpeg" and frame.data == b"frame 320 at 5"
    assert library.bob.get(f"/frame/{video_id}?t=5&w=999").status_code == 404
    assert library.bob.get(f"/frame/{video_id}?t=99999&w=1280").data == b"frame 1280 at 5400"  # clamped to the duration
    assert library.bob.get(f"/frame/{video_id}/info").get_json() == {"box": [0.0, 0.125, 1.0, 0.75], "fps": 23.976}


def test_bad_choices_are_refused(library, grabs):
    video_id = ids(library)["Ikiru"]
    url = f"/library/videos/{video_id}/image"
    library.alice.post(url, data={"shape": "still", "video": str(video_id), "t": "-4", **BOX})
    library.alice.post(url, data={"shape": "still", "video": str(video_id), "t": "nope", **BOX})
    library.alice.post(url, data={"shape": "still", "video": "zzzz", "t": "4", **BOX})
    assert library.alice.post(url, data={"shape": "poster", "video": str(video_id), "t": "4", **BOX}).status_code == 404
    assert grabs == []
    with library.app_context():
        assert get_db().scalar(select(Video.id).where(Video.art_still.is_not(None))) is None


# Series


def test_series_still_and_poster(library, grabs):
    _stills(library)
    series_id = wire(library)
    with library.app_context():
        episode = ref(library, "video", by_path(get_db(), "Wire/Season 1/S01E02.mp4").id)
    chooser = library.alice.get(f"/series/{series_id}/image?shape=poster").data.decode()
    assert "Season 2" in chooser and f"/series/{series_id}/image/pick?video=" in chooser and "shape=poster" in chooser
    assert f'<a class="back" href="/series/{series_id}" aria-label="Back to Wire">' in chooser
    pick = library.alice.get(f"/series/{series_id}/image/pick?video={episode}&shape=poster")
    assert pick.status_code == 200 and b'value="poster" data-shape checked' in pick.data
    assert library.alice.get(f"/series/{series_id}/image/pick?video=zzzz").status_code == 404

    _choose(library.alice, f"/series/{series_id}/image", episode, shape="still")
    with library.app_context():
        series = get_db().get(Series, series_id)
        still = art.token(series.art_still)
        assert series.art_poster is None
    home = library.bob.get("/").data.decode()
    # No poster yet: the poster card is made from the chosen still.
    assert f'class="made-frame" src="/series/{series_id}/still?v={still}"' in home
    assert library.bob.get(f"/series/{series_id}/still").data == b"still-sm at 12.5 of S01E02.mp4"
    assert library.bob.get(f"/series/{series_id}/still?size=wide").data == b"still at 12.5 of S01E02.mp4"

    _choose(library.alice, f"/series/{series_id}/image", episode, shape="poster")
    with library.app_context():
        poster = art.token(get_db().get(Series, series_id).art_poster)
    home = library.bob.get("/").data.decode()
    assert f"/series/{series_id}/poster?v={poster}" in home and "thumb poster" in home  # posters by default
    off = library.bob.post("/preferences", data={"key": "core.posters", "value": "0"}, headers={"X-Fragment": "1"})
    assert off.status_code == 200
    home = library.bob.get("/").data.decode()
    assert f"/series/{series_id}/still?v={still}" in home and "thumb poster" not in home  # stills, when turned off
    library.bob.post("/preferences", data={"key": "core.posters", "value": "1"}, headers={"X-Fragment": "1"})
    assert library.bob.get(f"/series/{series_id}/poster").data == b"poster at 12.5 of S01E02.mp4"

    library.alice.post(f"/series/{series_id}/image", data={"action": "reset", "shape": "poster"})
    home = library.bob.get("/").data.decode()
    # Without one, a poster is made on the page from the still and the title.
    assert f"/series/{series_id}/poster" not in home and 'class="made-poster"' in home and "made-title\">Wire<" in home
    library.alice.post(f"/series/{series_id}/image", data={"action": "reset", "shape": "still"})
    assert _art_files(library) == []
    assert library.bob.get(f"/series/{series_id}/still").data == b"scan still of Episode 1"


def test_detail_pages_show_the_poster_beside_the_about_box(library, grabs):
    """A movie's and a series' own page show the poster whatever the Posters preference; none without one, and never
    on an episode's page."""
    v = ids(library)
    series_id = wire(library)
    with library.app_context(), write_transaction() as db:
        data = library.config["DATA_DIR"]
        ikiru = db.get(Video, int(v["Ikiru"]))
        meta.set_poster(db, ikiru, art.adopt(data, "video", ikiru.id, "poster", {"": b"\xff\xd8ikiru"}))
        token = art.token(ikiru.art_poster)
        episode = by_path(db, "Wire/Season 1/S01E02.mp4")
        meta.set_poster(db, episode, art.adopt(data, "video", episode.id, "poster", {"": b"\xff\xd8ep"}))
        episode_id = ref(library, "video", episode.id)
    page = library.bob.get(f"/watch/{v['Ikiru']}").data.decode()
    assert 'class="about has-poster"' in page and f'<img src="/thumb/{v["Ikiru"]}/poster?v={token}"' in page
    assert "detail-poster" not in library.bob.get(f"/watch/{v['Rashomon']}").data.decode()
    assert "detail-poster" not in library.bob.get(f"/watch/{episode_id}").data.decode()

    assert "detail-poster" not in library.bob.get(f"/series/{series_id}").data.decode()
    _choose(library.alice, f"/series/{series_id}/image", episode_id, shape="poster")
    page = library.bob.get(f"/series/{series_id}").data.decode()
    assert f'class="detail-poster"><img src="/series/{series_id}/poster?v=' in page


# Collections


def test_collection_cards_and_banner(library, grabs):
    _stills(library)
    v = ids(library)
    series_id = wire(library)
    with library.app_context(), write_transaction() as db:
        # Alice's public collections: Bob sees them under "Public collections from others".
        alice = {"owner_id": db.scalar(text("SELECT p.id FROM profiles p JOIN users u ON u.id = p.account_id WHERE u.email = 'alice@example.com'")), "visibility": "public"}
        films = collection(db, "Films", **alice)
        collection_store.append_entry(db, films.id, video_id=v["Rashomon"], added_by=None)
        collection_store.append_entry(db, films.id, video_id=v["Ikiru"], added_by=None)
        shows = collection(db, "Shows", **alice)
        collection_store.append_entry(db, shows.id, series_id=series_id, added_by=None)
        smart = collection(db, "Dramas", rules=rules.validate(db, {"match": [{"field": "genre", "op": "has", "value": "Drama"}], "sort": "title"}), **alice)
        empty = collection(db, "Empty", **alice)
        films_id, shows_id, smart_id, empty_id = (ref(library, "collection", c.id) for c in (films, shows, smart, empty))

    page = library.bob.get("/collections").data.decode()
    assert "Public playlists from others" in page and "alice · Playlist · 2 items" in page
    assert f'/thumb/{v["Rashomon"]}' in page and "collection-name" in page  # covers: the first entry; the smart one shows its name
    assert library.bob.get(f"/c/{films_id}/thumb").data == b"scan still of Rashomon"  # the first entry
    assert library.bob.get(f"/c/{shows_id}/thumb").data == b"scan still of Episode 1"  # a series' first episode
    assert library.bob.get(f"/c/{smart_id}/thumb").mimetype == "image/svg+xml"
    assert library.bob.get(f"/c/{empty_id}/thumb").mimetype == "image/svg+xml"
    with library.app_context(), write_transaction() as db:
        meta.set_visible(db, db.get(Video, v["Rashomon"]), False)
    assert library.bob.get(f"/c/{films_id}/thumb").data == b"scan still of Ikiru"  # hidden entries are passed over

    chooser = library.alice.get(f"/c/{shows_id}/image").data.decode()
    assert "Series · choose an episode" in chooser and f"series={series_id}" in chooser
    episodes = library.alice.get(f"/c/{shows_id}/image?series={series_id}").data.decode()
    assert f"/c/{shows_id}/image/pick?video=" in episodes
    assert "/image/pick?video=" in library.alice.get(f"/c/{smart_id}/image").data.decode()

    _choose(library.alice, f"/c/{films_id}/image", v["Ikiru"])
    with library.app_context():
        token = art.token(get_db().get(Collection, films_id).art_still)
    assert f"/c/{films_id}/thumb?v={token}" in library.bob.get("/collections").data.decode()
    assert library.bob.get(f"/c/{films_id}/thumb").data == b"still-sm at 12.5 of Ikiru (1952).mp4"
    banner = library.bob.get(f"/c/{films_id}").data.decode()
    assert "collection-banner" in banner and f"/c/{films_id}/thumb?size=wide&amp;v={token}" in banner
    assert "Change image" not in banner and "Change image" in library.alice.get(f"/c/{films_id}").data.decode()

    library.alice.post(f"/c/{films_id}/delete")
    assert _art_files(library) == []


def test_owners_choose_for_their_own_collections(library, grabs):
    video_id = ids(library)["Ikiru"]
    with library.app_context(), write_transaction() as db:
        bobs = collection(db, "Bob's", owner_id=db.scalar(text("SELECT p.id FROM profiles p JOIN users u ON u.id = p.account_id WHERE u.email = 'bob@example.com'")))
        collection_store.append_entry(db, bobs.id, video_id=video_id, added_by=None)
        library_one = collection(db, "Library one")
        bobs_id, library_id = ref(library, "collection", bobs.id), ref(library, "collection", library_one.id)
    assert library.bob.get(f"/c/{bobs_id}/image").status_code == 200
    assert library.bob.get(f"/c/{bobs_id}/image/pick?video={video_id}").status_code == 200
    assert _choose(library.bob, f"/c/{bobs_id}/image", video_id).status_code == 302
    assert library.carol.get(f"/c/{bobs_id}/image").status_code == 404  # private: not even visible
    assert library.bob.get(f"/c/{library_id}/image").status_code == 404  # as editing it is
    assert _choose(library.bob, f"/c/{library_id}/image", video_id).status_code == 404
    assert [g[0] for g in grabs] == ["collection"]


# Backups


def test_chosen_images_travel_with_a_backup(source, target, tmp_path):
    with source.app_context(), write_transaction() as db:
        data = source.config["DATA_DIR"]
        ran = by_path(db, "Movies/Ran.mp4")
        images = {suffix: f"ran{suffix}".encode().join([b"\xff\xd8", b""]) for suffix, _w, _h in art.SHAPES["still"][1]}
        meta.set_art(db, ran, art.adopt(data, "video", ran.id, "still", images))
        meta.set_poster(db, ran, art.adopt(data, "video", ran.id, "poster", {"": b"\xff\xd8ran poster"}))
        wire_series = db.get(Series, by_path(db, "Shows/Wire/S01E01.mp4").series_id)
        wire_series.art_poster = art.adopt(data, "series", wire_series.id, "poster", {"": b"\xff\xd8wire poster"})
        kurosawa = db.scalar(select(Collection).where(Collection.title == "Kurosawa"))
        kurosawa.art_still = art.adopt(data, "collection", kurosawa.id, "still", images)
    path = make_backup(source, tmp_path)

    done = restore(target, path)
    assert chips(done["metadata"])["chosen images"] == 3  # Ran's still and poster, The Wire's poster
    with target.app_context():
        db = get_db()
        data = target.config["DATA_DIR"]
        ran = by_path(db, "Movies/Ran.mp4")
        assert ran.art_still and art.file_for(data, ran.art_still, small=True).read_bytes() == b"\xff\xd8ran-sm"
        assert art.file_for(data, ran.art_poster).read_bytes() == b"\xff\xd8ran poster"
        wire_series = db.scalar(select(Series).where(Series.title == "The Wire"))
        assert art.file_for(data, wire_series.art_poster).read_bytes() == b"\xff\xd8wire poster"
        kurosawa = db.scalar(select(Collection).where(Collection.title == "Kurosawa"))
        assert art.file_for(data, kurosawa.art_still).read_bytes() == b"\xff\xd8ran"
    again = restore(target, path)  # restoring twice gives the same images
    assert chips(again["metadata"])["chosen images"] == 3
    with target.app_context():
        db = get_db()
        ran = by_path(db, "Movies/Ran.mp4")
        assert art.file_for(data, ran.art_still, small=True).read_bytes() == b"\xff\xd8ran-sm"
        kurosawa = db.scalar(select(Collection).where(Collection.title == "Kurosawa"))
        assert art.file_for(data, kurosawa.art_still).read_bytes() == b"\xff\xd8ran"
        # The first restore's images went with the data they belonged to.
        assert len(list((Path(data) / "art" / "video").iterdir())) == 1


# FFmpeg itself, on a generated letterboxed clip


needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg isn't installed")


@pytest.fixture
def letterboxed(tmp_path):
    """Four seconds of a 320x180 frame whose picture is the middle 320x120, with black bars above and below."""
    path = tmp_path / "letterboxed.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x120:rate=25:duration=4",
         "-vf", "pad=320:180:0:30:black", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        check=True, capture_output=True,
    )  # fmt: skip
    return path


@needs_ffmpeg
def test_ffmpeg_grabs_crops_and_finds_bars(tmp_path, letterboxed):
    assert art.bars(letterboxed, 4.0, 320, 180) == (0.0, 0.1778, 1.0, 0.6444)  # 30px bars, plus 2px inward
    assert art.frame_rate(letterboxed) == 25
    assert art.frame(letterboxed, 1.0, 320)[:2] == b"\xff\xd8"
    still = art.grab(tmp_path, letterboxed, "video", 7, "still", 1.0, (0.1, 0.1667, 0.6, 0.6667))
    poster = art.grab(tmp_path, letterboxed, "series", 3, "poster", 1.0, (0.4, 0.1667, 0.25, 0.6667))
    sizes = {}
    for value, small in ((still, False), (still, True), (poster, False)):
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(art.file_for(tmp_path, value, small=small))],
            capture_output=True, text=True, check=True,
        )
        sizes[(value.split("/")[0], small)] = out.stdout.strip()
    assert sizes == {("video", False): "1280,720", ("video", True): "480,270", ("series", False): "400,600"}
    assert not list(art.root(tmp_path).rglob("*.part.jpg"))
    with pytest.raises(art.ArtError):
        art.grab(tmp_path, tmp_path / "missing.mp4", "video", 7, "still", 1.0, (0, 0, 1, 1))


def test_values_name_only_our_files(tmp_path):
    assert art.file_for(tmp_path, "work/1/still-0123abcd", small=True) == art.root(tmp_path) / "work/1/still-0123abcd-sm.jpg"
    assert art.file_for(tmp_path, "work/1/poster-0123abcd", small=True) == art.root(tmp_path) / "work/1/poster-0123abcd.jpg"
    for bad in ("../../etc/passwd", "work/1/still-0123abcd/../x", "work/x/still-0123abcd", None, ""):
        assert art.file_for(tmp_path, bad) is None
    with pytest.raises(art.ArtError):
        art.clean_box(("0", "0", "0", "1"))
    assert art.clean_box(("0.9", "-1", "0.5", "2")) == (0.5, 0.0, 0.5, 1.0)


# Reads


def test_image_queries_seek(library):
    with library.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        statements = {
            "collection first entries": "SELECT video_id, series_id FROM collection_items WHERE collection_id = 1 ORDER BY position, id LIMIT 12",
        }
        for label, sql in statements.items():
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)
