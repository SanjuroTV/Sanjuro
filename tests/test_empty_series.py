"""A series nothing uses is deleted: moving its last episode or record out and restoring."""

from pathlib import Path

from sqlalchemy import select

from sanjuro import public_ids
from sanjuro.db import get_db, write_transaction
from sanjuro.library import collection_store, meta
from sanjuro.models import Collection, CollectionItem, Series, Video

from .library_helpers import add_video, assert_counters_match_recount
from .test_library_web import library, wire  # noqa: F401  (the fixture)


def chosen_still(app, series_id):
    image = Path(app.config["DATA_DIR"]) / "art" / "series" / str(int(series_id)) / "still-0123abcd.jpg"
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(b"jpeg")
    return image


def test_moving_every_episode_out_deletes_the_series(library):
    show = wire(library)
    image = chosen_still(library, show)
    with library.app_context(), write_transaction() as db:
        listing = Collection(id=public_ids.new_id(db, "collection"), title="Shows", sort_title="Shows", description="", owner_id=None, visibility="private")
        db.add(listing)
        db.flush()
        collection_store.append_entry(db, listing.id, series_id=show, added_by=None)
        listing_id = listing.id
        episodes = list(db.scalars(select(Video).where(Video.series_id == show)))
        for episode in episodes[:-1]:
            meta.apply_changes(db, episode, {"series": "The Wire"})
        assert db.get(Series, show) is not None  # one episode still in it
        meta.apply_changes(db, episodes[-1], {"series": "The Wire"})
        assert db.get(Series, show) is None
        assert image.exists()  # removed once the transaction commits
    assert not image.exists()
    with library.app_context():
        db = get_db()
        assert db.scalars(select(CollectionItem).where(CollectionItem.collection_id == listing_id)).all() == []
        db.rollback()
        with write_transaction() as writing:
            assert_counters_match_recount(writing)


def test_a_series_a_missing_episode_still_uses_stays(library):
    with library.app_context(), write_transaction() as db:
        video = add_video(db, "pilot.mp4", "Pilot", kind="episode", series="Waiting", season=1, episode=1)
        waiting = video.series_id
        later = add_video(db, "later.mp4", "Later", kind="episode", series="Waiting", season=1, episode=2)
        meta.set_visible(db, later, False)
        meta.apply_changes(db, video, {"series": ""})
        assert db.get(Series, waiting) is not None  # the episode waiting for its file holds it
        meta.delete_video(db, later)
        assert db.get(Series, waiting) is None  # and takes it along


def test_a_rolled_back_release_keeps_the_images(library):
    show = wire(library)
    image = chosen_still(library, show)
    with library.app_context():
        try:
            with write_transaction() as db:
                for episode in list(db.scalars(select(Video).where(Video.series_id == show))):
                    meta.apply_changes(db, episode, {"series": ""})
                assert db.get(Series, show) is None
                raise RuntimeError("undo")
        except RuntimeError:
            pass
        assert get_db().get(Series, show) is not None
    assert image.exists()


def test_a_merge_keeps_the_collection_entries_of_a_series_with_no_records_left(library):
    show = wire(library)
    with library.app_context(), write_transaction() as db:
        stray = add_video(db, "stray.mp4", "Stray", kind="episode", series="Wire Bits", season=3, episode=1)
        listing = Collection(id=public_ids.new_id(db, "collection"), title="Bits", sort_title="Bits", description="", owner_id=None, visibility="private")
        db.add(listing)
        db.flush()
        collection_store.append_entry(db, listing.id, series_id=stray.series_id, added_by=None)
        listing_id, bits = listing.id, stray.series_id
    assert library.alice.post(f"/series/{show}/edit", data={"action": "merge", "other": "Wire Bits"}).status_code == 302
    with library.app_context():
        db = get_db()
        assert db.get(Series, bits) is None
        assert db.scalars(select(CollectionItem.series_id).where(CollectionItem.collection_id == listing_id)).all() == [show]
