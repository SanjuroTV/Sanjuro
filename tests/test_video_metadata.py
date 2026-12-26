"""A video's metadata and its file: copies, moves, and files that go and come back."""

import os
import re

import pytest
from sqlalchemy import func, select, text

from sanjuro.db import get_db, write_transaction
from sanjuro.library import meta
from sanjuro.library.scan import purge
from sanjuro.models import FieldValue, MediaFile, Video

from .library_helpers import add_video, assert_counters_match_recount, review_kinds
from .test_scan import Probe, put, run_scan


@pytest.fixture
def content(tmp_path):
    root = tmp_path / "content"
    root.mkdir()
    return root


def video_at(db, path):
    return db.scalar(select(Video).join(MediaFile, MediaFile.id == Video.file_id).where(MediaFile.path == path))


def scan(content):
    return run_scan(content, probe=Probe())


def edit(path, changes):
    with write_transaction() as db:
        meta.apply_changes(db, video_at(db, path), changes)


def check_counters():
    with write_transaction() as db:
        assert_counters_match_recount(db)


def test_a_copy_starts_with_the_others_metadata(app, content):
    from sanjuro.plugin_host import lifecycle
    from sanjuro.plugins.captions.models import CaptionVideoChoice
    from sanjuro.plugins.lookups.models import VideoSource

    with app.app_context():
        for name in ("lookups", "captions"):
            lifecycle.install(name)
        put(content, "Alien (1979).mp4", b"alien bytes")
        scan(content)
        edit("Alien (1979).mp4", {"title": "Alien", "genre": ["Horror"], "description": "In space"})
        with write_transaction() as db:
            first = video_at(db, "Alien (1979).mp4")
            first.spoken_language = "en"
            db.add(VideoSource(video_id=first.id, provider="omdb", ref="tt0078748", filled=["description"]))
            db.add(CaptionVideoChoice(video_id=first.id, captions="off"))
        put(content, "Backup/Alien copy.mp4", b"alien bytes")
        scan(content)
        db = get_db()
        copy = video_at(db, "Backup/Alien copy.mp4")
        assert (copy.title, copy.description, copy.spoken_language) == ("Alien", "In space", "en")
        assert meta.values_of(db, [copy.id])[copy.id]["genre"] == ["Horror"] and review_kinds(db, copy.id) == []
        # What plugins keep about the other is the copy's too.
        source = db.get(VideoSource, (copy.id, "omdb"))
        assert (source.ref, source.filled) == ("tt0078748", ["description"])
        assert db.get(CaptionVideoChoice, copy.id).captions == "off"
        db.rollback()
        # From then on each is edited on its own.
        edit("Backup/Alien copy.mp4", {"year": 1979, "genre": ["Horror", "Sci-Fi"]})
        db = get_db()
        first = video_at(db, "Alien (1979).mp4")
        assert first.year == 1979 and meta.values_of(db, [first.id])[first.id]["genre"] == ["Horror"]
        db.rollback()
        check_counters()


def test_files_with_the_same_contents_moved_together_keep_their_own_details(app, content):
    with app.app_context():
        for name in ("a.mp4", "b.mp4", "c.mp4"):
            put(content, f"Old/{name}", b"same bytes")
        scan(content)
        for name in ("a", "b", "c"):
            edit(f"Old/{name}.mp4", {"title": name.upper()})
        db = get_db()
        before = {v.title: v.id for v in db.scalars(select(Video))}
        db.rollback()
        for name in ("a.mp4", "b.mp4", "c.mp4"):
            (content / "Old" / name).unlink()
        # Found in another order than they were added; b also has a new name.
        for name in ("c.mp4", "a.mp4", "0-b-renamed.mp4"):
            put(content, f"New/{name}", b"same bytes")
        scan(content)
        db = get_db()
        found = {path: (v.title, v.id) for path, v in db.execute(select(MediaFile.path, Video).join(Video, Video.file_id == MediaFile.id))}
        assert len(found) == 3 and {i for _t, i in found.values()} == set(before.values())
        db.rollback()
        check_counters()


def test_metadata_comes_back_with_a_missing_file_but_not_after_a_purge(app, content):
    with app.app_context():
        path = put(content, "Ran.mp4", b"ran bytes")
        scan(content)
        edit("Ran.mp4", {"title": "Ran", "year": 1985, "director": "Akira Kurosawa"})
        db = get_db()
        old_video = video_at(db, "Ran.mp4")
        old_id = old_video.id
        db.rollback()
        path.unlink()
        scan(content)
        db = get_db()
        # The value stays while the file is missing: no visible videos, but the hidden one still has it.
        director = db.scalar(select(FieldValue).where(FieldValue.value == "Akira Kurosawa"))
        assert (director.video_count, director.link_count) == (0, 1)
        db.rollback()
        put(content, "Elsewhere/ran-1985.mp4", b"ran bytes")
        scan(content)
        db = get_db()
        back = video_at(db, "Elsewhere/ran-1985.mp4")
        assert back.id == old_id
        assert (back.title, back.year) == ("Ran", 1985) and review_kinds(db, back.id) == []
        assert meta.values_of(db, [back.id])[back.id]["director"] == ["Akira Kurosawa"]
        db.rollback()

        (content / "Elsewhere/ran-1985.mp4").unlink()
        scan(content)
        assert purge() == 1
        db = get_db()
        assert db.get(Video, old_id) is None
        assert db.scalar(select(FieldValue).where(FieldValue.value == "Akira Kurosawa")) is None
        db.rollback()
        put(content, "Ran.mp4", b"ran bytes")
        scan(content)
        db = get_db()
        again = video_at(db, "Ran.mp4")
        assert again.id != old_id and "director" not in meta.values_of(db, [again.id])[again.id]
        db.rollback()
        check_counters()


def test_purging_a_copy_leaves_the_other(app, content):
    with app.app_context():
        put(content, "Ran.mp4", b"ran bytes")
        copy = put(content, "Copy/Ran.mp4", b"ran bytes")
        scan(content)
        edit("Ran.mp4", {"title": "Ran", "year": 1985})
        copy.unlink()
        scan(content)
        assert purge() == 1
        db = get_db()
        kept = video_at(db, "Ran.mp4")
        assert (kept.title, kept.year) == ("Ran", 1985) and db.scalar(select(func.count()).select_from(Video)) == 1
        db.rollback()
        check_counters()


def test_different_bytes_at_the_same_path_are_flagged(app, content):
    with app.app_context():
        path = put(content, "Movie.mp4", b"first cut")
        scan(content)
        edit("Movie.mp4", {"title": "The Movie"})
        path.write_bytes(b"a different, longer file")
        os.utime(path, (1, 1))
        scan(content)
        db = get_db()
        video = video_at(db, "Movie.mp4")
        assert video.title == "The Movie" and review_kinds(db, video.id) == ["changed"]
        db.rollback()
        check_counters()


def test_files_that_swap_names_lose_nothing(app, content):
    with app.app_context():
        put(content, "a.mp4", b"episode one")
        put(content, "b.mp4", b"episode two!")
        scan(content)
        edit("a.mp4", {"title": "One", "genre": ["Drama"]})
        edit("b.mp4", {"title": "Two"})
        put(content, "a.mp4", b"episode two!")
        put(content, "b.mp4", b"episode one")
        scan(content)
        db = get_db()
        a, b = video_at(db, "a.mp4"), video_at(db, "b.mp4")
        # A path keeps its video; someone looks at what changed.
        assert (a.title, b.title) == ("One", "Two")
        assert review_kinds(db, a.id) == review_kinds(db, b.id) == ["changed"]
        db.rollback()
        check_counters()


def test_copy_metadata_replaces_what_was_there(app):
    with app.app_context():
        with write_transaction() as db:
            a = add_video(db, "a.mp4", "Alpha", year=1990, values={"genre": ["Drama"]}, series="Show", kind="episode", season=1, episode=2)
            b = add_video(db, "b.mp4", "Beta", values={"genre": ["Comedy"], "director": ["Someone"]})
            meta.copy_metadata(db, b, a)
            assert (b.title, b.year, b.kind, b.series_id, b.season_no, b.episode_no) == ("Alpha", 1990, "episode", a.series_id, 1, 2)
            assert meta.values_of(db, [b.id])[b.id] == {"genre": ["Drama"], "kind": ["episode"]}
            comedy = db.scalar(select(FieldValue).where(FieldValue.value == "Comedy"))
            assert (comedy.video_count, comedy.link_count) == (0, 0)  # a genre stays: the list is closed
            assert db.scalar(select(FieldValue).where(FieldValue.value == "Someone")) is None
            assert_counters_match_recount(db)
            c = add_video(db, "c.mp4", "Gamma")
            meta.copy_metadata(db, a, c)  # out of its series again
            assert (a.kind, a.series_id, a.season_no, a.year) == ("movie", None, 0, None)
            assert_counters_match_recount(db)


def test_deleting_a_video_takes_everything_about_it(app):
    from sanjuro.library import art
    from sanjuro.models import GenreUnmapped, GenreWaiting, QueueJob, Series

    with app.app_context():
        with write_transaction() as db:
            video = add_video(db, "a.mp4", "Mole Hunt", kind="episode", series="Archer", values={"director": ["Reed"]})
            add_video(db, "b.mp4", "Ikiru", values={"genre": ["Drama"]})
            meta.apply_changes(db, video, {"genre": ["Spy comedy"]}, source="restore")
            video.art_still = art.new_value("video", video.id, "still")
            db.execute(text("INSERT OR IGNORE INTO queue_status (queue, state) VALUES ('lookups.lookups', 'idle')"))
            db.add(QueueJob(queue="lookups.lookups", subject_kind="video", subject_id=video.id, state="queued", rank=1, reason="new", queued_at=video.added_at))
            video_id = video.id
        folder = art.root(app.config["DATA_DIR"]) / "video" / str(video_id)
        folder.mkdir(parents=True)
        (folder / "still.jpg").write_bytes(b"jpg")
        with write_transaction() as db:
            meta.delete_video(db, db.get(Video, video_id))
        assert not folder.exists()
        db = get_db()
        assert [v.title for v in db.scalars(select(Video))] == ["Ikiru"]
        assert db.scalar(select(Series.id)) is None and db.scalar(select(GenreWaiting.video_id)) is None
        assert db.scalar(select(GenreUnmapped.waiting).where(GenreUnmapped.term == "Spy comedy")) == 0
        assert db.scalar(select(QueueJob.id).where(QueueJob.subject_id == video_id)) is None
        assert db.scalar(select(FieldValue).where(FieldValue.value == "Reed")) is None
        db.rollback()
        check_counters()


def test_new_lookups_seek(app):
    with app.app_context():
        with write_transaction() as db:
            add_video(db, "a.mp4", "Alpha", values={"genre": ["Drama"]})
        db = get_db()
        db.execute(text("ANALYZE"))
        cases = {
            "a video with the same contents": "SELECT v.id FROM videos v JOIN media_files m ON m.id = v.file_id WHERE m.fingerprint = 'x'",
            "a video's value ids": "SELECT value_id FROM video_values WHERE video_id = 1",
            "current values": "SELECT fv.id, fv.value FROM field_values fv JOIN video_values vv ON vv.value_id = fv.id"
            " WHERE vv.video_id = 1 AND fv.field_id = 1",
            "videos by title": "SELECT id FROM videos WHERE visible = 1 AND sort_title >= 'a' AND sort_title < 'b' ORDER BY sort_title, id LIMIT 20",
            "cascade: waiting": "SELECT 1 FROM genre_waiting WHERE video_id = 1",
            "trigger: queued jobs": "SELECT 1 FROM queue_jobs WHERE subject_kind = 'video' AND subject_id = 1",
        }
        for label, sql in cases.items():
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not [s for s in steps if s.startswith("SCAN") or "TEMP B-TREE" in s], (label, steps)


def test_review_lists_changed_files(app, content):
    from .conftest import new_client, signup

    with app.app_context():
        path = put(content, "Movie.mp4", b"first cut")
        scan(content)
        path.write_bytes(b"a different, longer file")
        os.utime(path, (1, 1))
        scan(content)
    signup(app.test_client(), "alice")  # first account: admin
    alice = new_client(app, "alice")
    assert alice.get("/library/metadata?view=review").headers["Location"].endswith("/library/review")
    page = alice.get("/library/review").data.decode()
    assert "Changed files" in page and "Nothing needs review" not in page
    group = re.search(r'href="/library/metadata\?review=(\d+)"><b>Changed files', page).group(1)
    listed = alice.get(f"/library/metadata?review={group}").data.decode()
    assert "A different file now sits at a known path" in listed and "Needs review: Changed files" in listed
    assert ">Movie<" in listed


def test_deleted_ids_are_not_reused(app):
    from sanjuro import public_ids
    from sanjuro.models import Collection

    with app.app_context():
        with write_transaction() as db:
            first = add_video(db, "a.mp4", "Alpha")
            collection = Collection(
                id=public_ids.new_id(db, "collection"), title="C", sort_title="C", description="", visibility="private"
            )
            db.add(collection)
            db.flush()
            first_id, collection_id = first.id, collection.id
            meta.delete_video(db, first)
            db.delete(collection)
        with write_transaction() as db:
            assert add_video(db, "b.mp4", "Beta").id == first_id + 1
            assert public_ids.new_id(db, "collection") == collection_id + 1


def test_use_metadata_from_copies_it(app):
    from sanjuro import public_ids

    from .conftest import new_client, signup

    with app.app_context(), write_transaction() as db:
        keep = add_video(db, "keep.mp4", "Keeper", year=1999, values={"genre": ["Drama"]})
        other = add_video(db, "other.mp4", "Other")
        ids = {"keep": keep.id, "other": other.id}
    signup(app.test_client(), "alice")  # first account: admin
    alice = new_client(app, "alice")
    with app.app_context():
        keep_pid, other_pid = public_ids.encode("video", ids["keep"]), public_ids.encode("video", ids["other"])

    picked = alice.post("/library/manage", data={"video_id": [other_pid], "action": "link", "next": "/library/manage"})
    assert picked.status_code == 302 and f"video={other_pid}" in picked.headers["Location"]
    page = alice.get(picked.headers["Location"] + "&q=kee").data.decode()
    assert "Keeper" in page and "keep.mp4" in page and "Other" in page
    source = re.search(r'name="source" value="([^"]+)"', page).group(1)
    assert source == keep_pid
    done = alice.post("/library/link", data={"video": [other_pid], "source": source, "next": "/library/manage"})
    assert done.status_code == 302 and done.headers["Location"].endswith("/library/manage")
    with app.app_context():
        db = get_db()
        moved = db.get(Video, ids["other"])
        assert (moved.title, moved.year) == ("Keeper", 1999)
        assert meta.values_of(db, [moved.id])[moved.id]["genre"] == ["Drama"]

    # A copy: editing one leaves the other.
    alice.post(f"/library/videos/{other_pid}", data={"title": "Keeper (director's cut)", "kind": "movie", "year": "1999"})
    with app.app_context():
        db = get_db()
        assert db.get(Video, ids["keep"]).title == "Keeper"
        assert db.get(Video, ids["other"]).title == "Keeper (director's cut)"
        db.rollback()
        check_counters()
    assert alice.get("/library/unlinked").status_code == 404
