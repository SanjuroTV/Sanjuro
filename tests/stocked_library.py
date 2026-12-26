"""A test library with something on every kind of card: progress, a finished movie, My List entries of each kind,
library collections on Home, Movies and Series, someone else's public collection, a private one, a smart one, a field
value to search for, rows long enough to continue, seasons past six, and a hidden video. For tests of what pages
and the API show (`stocked`)."""

import random

import pytest
from sqlalchemy import select

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import collection_store, meta, pages
from sanjuro.models import Collection, Setting, Video, WatchProgress, utcnow

from .conftest import profile_id
from .library_helpers import add_video
from .test_library_web import ids, library, make_collection, ref, wire  # noqa: F401  (library is a fixture)

GENRES = ("Adventure", "Animation", "Biography", "Comedy", "Crime", "Fantasy", "Horror", "Mystery")


@pytest.fixture
def stocked(library, monkeypatch):  # noqa: F811
    """The test library with something on every card: progress, a finished video, My List entries of each kind,
    a library collection placed on Home and Movies, someone else's public collection, a smart collection."""
    with library.app_context(), write_transaction() as db:  # the same public ids every run
        db.get(Setting, public_ids.KEY_SETTING).value = "00" * 32
    library.extensions.pop(public_ids._EXTENSION, None)
    real_random = random.Random
    monkeypatch.setattr(random, "Random", lambda *args: real_random(7))  # the showcases' featured picks
    v = ids(library)
    series_id = wire(library)
    for title in ("Ikiru", "Rashomon"):
        library.bob.post(f"/watch/{v[title]}/progress", data={"position": "60"})
    with library.app_context():
        episodes = get_db().scalars(select(Video.id).where(Video.series_id == int(series_id)).order_by(Video.id)).all()
    first_episode = ref(library, "video", episodes[0])
    library.bob.post(f"/watch/{first_episode}/progress", data={"position": "30", "in": f"series:{series_id}"})
    for target in ({"series_id": series_id}, {"video_id": first_episode}, {"video_id": v["Ikiru"]}):
        library.bob.post("/my-list/toggle", data=target)
    with library.app_context(), write_transaction() as db:
        db.add(WatchProgress(profile_id=profile_id(library, "bob"), video_id=int(v["Seven Samurai"]), position_s=0, completed=True, updated_at=utcnow()))
        shown = Collection(title="Kurosawa", sort_title="Kurosawa", description="", owner_id=None, visibility="public")
        carols = Collection(title="Carol's", sort_title="Carol's", description="", owner_id=profile_id(library, "carol"), visibility="public")
        bobs = Collection(title="Bob's", sort_title="Bob's", description="", owner_id=profile_id(library, "bob"), visibility="private")
        db.add_all([shown, carols, bobs])
        db.flush()
        for title in ("Seven Samurai", "Ikiru", "Rashomon"):
            for target in (shown, carols, bobs):
                collection_store.append_entry(db, target.id, video_id=int(v[title]), added_by=None)
        collection_store.append_entry(db, bobs.id, series_id=int(series_id), added_by=None)
        for page in ("home", "movies"):
            pages.place(db, shown, page, True)
        meta.apply_changes(db, db.get(Video, int(v["Ikiru"])), {"cast": ["Takashi Shimura"]})
        # Enough movies for a row to continue past six, and genres for more rows than Movies shows at first.
        extras = [
            add_video(db, f"extra{i}.mp4", f"Extra Film {i}", year=1960 + i, values={"genre": ["Drama", GENRES[i], GENRES[(i + 1) % 8]]})
            for i in range(8)
        ]
        db.flush()
        for video in extras[:7]:
            collection_store.append_entry(db, shown.id, video_id=video.id, added_by=None)
        # Enough series for Recently added and a library collection of series to continue, a season past six
        # episodes, and more seasons than a series page shows at first.
        shows = [f"Show {i}" for i in range(7)]
        for i, title in enumerate(shows):
            add_video(db, f"{title}/S01E01.mp4", f"{title} pilot", kind="episode", series=title, season=1, episode=1)
        for n in range(3, 10):
            add_video(db, f"Wire/Season 1/x{n}.mp4", f"Wire extra {n}", kind="episode", series="Wire", season=1, episode=n)
        for season in range(3, 9):
            add_video(db, f"Wire/Season {season}/S{season:02}E01.mp4", f"Wire season {season}", kind="episode", series="Wire", season=season, episode=1)
        db.flush()
        series_rows = Collection(title="Shows", sort_title="Shows", description="", owner_id=None, visibility="public")
        db.add(series_rows)
        db.flush()
        for title in shows:
            collection_store.append_entry(db, series_rows.id, series_id=meta.series_by_title(db, title).id, added_by=None)
        pages.place(db, series_rows, "series", True)
        gone = add_video(db, "gone.mp4", "Gone Film", year=1970, values={"genre": ["Drama"], "director": ["Nobody"]})
        db.flush()
        meta.set_visible(db, gone, False)
        library.hidden_video = ref(library, "video", gone.id)
        library.collections = {name: ref(library, "collection", c.id) for name, c in (("shown", shown), ("carols", carols), ("bobs", bobs))}
    library.collections["smart"] = make_collection(
        library.bob, title="Dramas", smart="1", c0_field="genre", c0_op="is", c0_value="Drama", sort="oldest"
    )
    library.first_episode = first_episode
    return library
