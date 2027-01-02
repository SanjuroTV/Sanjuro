import os
import sqlite3
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from sanjuro import whole_files
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import meta
from sanjuro.library.scan import FULL_SCAN_AT, STILL_TRIES, _batches, purge, scan
from sanjuro.models import FieldValue, ImportRule, MediaFile, ScanRun, Series, Video, utcnow
from sanjuro.settings import get_setting

from .library_helpers import assert_counters_match_recount, review_kinds


def new_run(started_by=None):
    """Claim the active slot the way `scanning.start` does, without starting anything."""
    now = utcnow()
    with write_transaction() as db:
        run = ScanRun(
            started_at=now,
            started_by=started_by,
            state="running",
            active=1,
            heartbeat_at=now,
            counts={},
            errors="",
        )
        db.add(run)
        db.flush()
        return run.id


def run_scan(content, **kwargs):
    return scan(content, run_id=new_run(), **kwargs)


class Probe:
    """Stands in for ffprobe: files whose name contains "broken" are unplayable."""

    def __init__(self, duration=5400):
        self.duration = duration
        self.calls = []
        self.during = None

    def __call__(self, path):
        self.calls.append(path.name)
        if self.during is not None:
            self.during(path)
        if "broken" in path.name:
            return None, "Video codec mpeg2video can't play in browsers."
        return {"duration": self.duration, "video_codec": "h264"}, None


@pytest.fixture
def content(tmp_path):
    root = tmp_path / "content"
    root.mkdir()
    return root


def put(root, rel, data=None):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if data is not None else rel.encode())
    return path


def videos(db):
    return {v.file.path: v for v in db.scalars(select(Video))}


def test_first_scan_and_unchanged_rescan(app, content):
    put(content, "Ikiru (1952).mp4")
    put(content, "BreakingBad/Season 1/S01E01.mp4")
    put(content, "BreakingBad/Season 1/S01E02.mkv")
    put(content, "broken.avi")
    put(content, "notes.txt")
    put(content, ".hidden/secret.mp4")
    with app.app_context():
        probe = Probe()
        result = run_scan(content, probe=probe, batch_size=2)
        assert result.counts["added"] == 3 and result.counts["unplayable"] == 1
        db = get_db()
        found = videos(db)
        assert set(found) == {"Ikiru (1952).mp4", "BreakingBad/Season 1/S01E01.mp4", "BreakingBad/Season 1/S01E02.mkv"}
        ikiru = found["Ikiru (1952).mp4"]
        assert (ikiru.title, ikiru.year, ikiru.kind) == ("Ikiru", 1952, "movie")
        show = db.scalar(select(Series).where(Series.title == "Breaking Bad"))
        assert show.visible_episodes == 2
        broken = db.scalar(select(MediaFile).where(MediaFile.path == "broken.avi"))
        assert broken.status == "unplayable" and "mpeg2video" in broken.reason
        db.rollback()

        again = Probe()
        result = run_scan(content, probe=again, batch_size=2)
        assert again.calls == []
        assert result.counts["seen"] == 4 and result.counts["added"] == 0
        with write_transaction() as db:
            assert_counters_match_recount(db)


def test_edits_survive_rescans_moves_and_returns(app, content):
    put(content, "a/Film.mp4", b"film bytes")
    with app.app_context():
        run_scan(content, probe=Probe())
        with write_transaction() as db:
            film = next(iter(videos(db).values()))
            meta.apply_changes(db, film, {"title": "My Title", "genre": ["Drama"]})
            film_id = film.id

        (content / "b").mkdir()
        (content / "a/Film.mp4").rename(content / "b/Moved.mp4")
        result = run_scan(content, probe=Probe())
        assert (result.counts["moved"], result.counts["added"], result.counts["missing"]) == (1, 0, 0)
        db = get_db()
        film = db.get(Video, film_id)
        assert film.file.path == "b/Moved.mp4" and film.title == "My Title" and film.visible
        db.rollback()

        (content / "b/Moved.mp4").unlink()
        result = run_scan(content, probe=Probe())
        assert result.counts["missing"] == 1
        db = get_db()
        film = db.get(Video, film_id)
        db.refresh(film)
        assert not film.visible and film.file.status == "missing"
        assert db.scalar(select(FieldValue.video_count).where(FieldValue.value == "Drama")) == 0
        db.rollback()

        put(content, "c/Back.mp4", b"film bytes")
        result = run_scan(content, probe=Probe())
        assert (result.counts["moved"], result.counts["added"]) == (1, 0)
        db = get_db()
        film = db.get(Video, film_id)
        db.refresh(film)
        assert film.visible and film.file.path == "c/Back.mp4" and film.title == "My Title"
        db.rollback()
        with write_transaction() as db:
            assert_counters_match_recount(db)


def test_purge_deletes_missing(app, content):
    put(content, "gone.mp4")
    put(content, "kept.mp4")
    with app.app_context():
        run_scan(content, probe=Probe())
        (content / "gone.mp4").unlink()
        run_scan(content, probe=Probe())
        assert purge(batch_size=1) == 1
        db = get_db()
        assert set(videos(db)) == {"kept.mp4"}
        db.rollback()
        with write_transaction() as db:
            assert_counters_match_recount(db)


def test_a_full_scan_deletes_files_missing_for_30_days(app, content):
    start = utcnow()

    def scan_on(day, **kwargs):
        return run_scan(content, probe=Probe(), now=lambda: utcnow() + timedelta(days=day), **kwargs)

    put(content, "kept.mp4")
    put(content, "back.mp4", b"back")
    put(content, "gone.mp4", b"gone")
    with app.app_context():
        scan_on(0)
        (content / "gone.mp4").unlink()
        (content / "back.mp4").unlink()
        # Long unseen, but only now found missing: the 30 days start here.
        with write_transaction() as db:
            for row in db.scalars(select(MediaFile)):
                row.last_seen_at = start - timedelta(days=90)
        result = scan_on(1)
        assert (result.counts["missing"], result.removed) == (2, 0)
        assert scan_on(30).removed == 0
        put(content, "back.mp4", b"back")
        assert scan_on(32, folders=[""]).removed == 0  # only a full scan deletes
        result = scan_on(32)
        assert result.removed == 1 and result.counts_for_run()["removed"] == 1
        db = get_db()
        assert set(videos(db)) == {"kept.mp4", "back.mp4"}
        assert db.scalar(select(func.count()).select_from(Video)) == 2
        assert list(db.scalars(select(MediaFile.missing_since))) == [None, None]
        db.rollback()
        with write_transaction() as db:
            assert_counters_match_recount(db)


def test_stopping_while_files_are_deleted_is_recorded(app, content, monkeypatch):
    def scan_on(day):
        run_id = new_run()
        result = scan(content, run_id=run_id, probe=Probe(), batch_size=1, now=lambda: utcnow() + timedelta(days=day))
        with Session(engine()) as db:
            return result, db.get(ScanRun, run_id).state, get_setting(db, FULL_SCAN_AT)

    put(content, "kept.mp4")
    gone = [put(content, f"gone{n}.mp4", b"gone%d" % n) for n in range(3)]
    with app.app_context():
        scan_on(0)
        for path in gone:
            path.unlink()
        _, state, finished_at = scan_on(1)
        assert state == "finished"

        delete_video = meta.delete_video

        def press_stop(db, video):
            delete_video(db, video)
            db.execute(update(ScanRun).where(ScanRun.active == 1).values(stop_requested=True))

        monkeypatch.setattr(meta, "delete_video", press_stop)
        result, state, full_at = scan_on(32)
        assert (result.removed, state, full_at) == (1, "stopped", finished_at)
        monkeypatch.undo()
        result, state, full_at = scan_on(32)
        assert (result.removed, state) == (2, "finished") and full_at != finished_at


def test_an_empty_media_folder_deletes_nothing(app, content):
    path = put(content, "film.mp4")
    with app.app_context():
        run_scan(content, probe=Probe())
        path.unlink()
        run_scan(content, probe=Probe())
        later = run_scan(content, probe=Probe(), now=lambda: utcnow() + timedelta(days=60))
        assert later.removed == 0 and set(videos(get_db())) == {"film.mp4"}
        get_db().rollback()


def test_expired_files_are_an_index_range(app):
    with app.app_context():
        rows = get_db().execute(text(
            "EXPLAIN QUERY PLAN SELECT * FROM media_files WHERE status = 'missing' AND missing_since <= '2026-01-01'"
            " AND path > 'a' ORDER BY path LIMIT 200"
        )).all()  # fmt: skip
        detail = " ".join(row[-1] for row in rows)
        assert "ix_media_files_status_path (status=? AND path>?)" in detail and "TEMP B-TREE" not in detail
        get_db().rollback()


def test_media_folder_can_be_a_symlink(app, content, tmp_path):
    put(content, "a/one.mp4")
    media = tmp_path / "media"
    media.symlink_to(content)
    with app.app_context():
        result = run_scan(media, probe=Probe())
        assert result.counts["added"] == 1
        assert get_db().scalar(select(MediaFile.path)) == "a/one.mp4"


def test_writers_are_not_blocked_while_probing(app, content):
    for i in range(4):
        put(content, f"v{i}.mp4")
    with app.app_context():
        database = app.config["DATABASE_URL"].removeprefix("sqlite:///")
        probe = Probe()
        wrote = []

        def write(_path):
            conn = sqlite3.connect(database, timeout=0.05, isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE library_stats SET visible_videos = visible_videos WHERE id = 1")
                conn.execute("COMMIT")
                wrote.append(True)
            finally:
                conn.close()

        probe.during = write
        run_scan(content, probe=probe, batch_size=2)
        assert len(wrote) == 4


def test_resume_after_interruption(app, content):
    for i in range(5):
        put(content, f"v{i}.mp4")
    with app.app_context():
        probe = Probe()

        def stop(path):
            if path.name == "v3.mp4":
                raise KeyboardInterrupt

        probe.during = stop
        with pytest.raises(KeyboardInterrupt):
            run_scan(content, probe=probe, batch_size=2)
        db = get_db()
        assert set(videos(db)) == {"v0.mp4", "v1.mp4"}
        db.rollback()

        again = Probe()
        result = run_scan(content, probe=again, batch_size=2)
        assert sorted(again.calls) == ["v2.mp4", "v3.mp4", "v4.mp4"]
        assert result.counts["added"] == 3
        with write_transaction() as db:
            assert_counters_match_recount(db)


def test_the_first_batches_are_small():
    """So a new or restored library shows its first videos soon; folders don't count toward it."""
    items = [("dir", n) for n in range(8)] + [("file", n) for n in range(500)]
    found = list(_batches(items, 200))
    assert [len(files) for _folders, files in found] == [5, 10, 20, 40, 80, 160, 185]
    assert [n for _folders, files in found for n in files] == list(range(500)) and len(found[0][0]) == 8
    assert [len(files) for _folders, files in _batches(items[8:], 2)][:3] == [2, 2, 2]


def test_the_first_videos_show_while_the_scan_runs(app, content):
    for n in range(8):
        put(content, f"v{n}.mp4")
    seen = []
    with app.app_context():
        probe = Probe()
        probe.during = lambda path: seen.append(_visible())
        run_scan(content, probe=probe)
    assert seen == [0] * 5 + [5] * 3


def _visible():
    with Session(engine()) as db:
        return db.scalar(select(func.count()).select_from(Video).where(Video.visible.is_(True)))


def test_import_rules_apply_to_new_files(app, content):
    put(content, "Anime/Akira (1988).mp4")
    with app.app_context():
        with write_transaction() as db:
            db.add(ImportRule(glob="Anime/**", prefix="Anime/", sets={"genre": ["Animation"]}, priority=0))
        run_scan(content, probe=Probe())
        db = get_db()
        akira = next(iter(videos(db).values()))
        assert meta.values_of(db, [akira.id])[akira.id]["genre"] == ["Animation"]
        assert review_kinds(db, akira.id) == []


def test_scan_extracts_text_subtitles_once(app, content):
    """Files whose probe lists text subtitle tracks are handed to the extractor after each batch, unchanged ones
    too (a library scanned before this catches up); image tracks don't count."""
    from sanjuro.library import subtitles

    put(content, "Shows/Boom/S01E01.mp4")
    put(content, "Shows/Boom/S01E02.mp4")
    put(content, "Movies/Plain.mp4")

    class WithTracks(Probe):
        def __call__(self, path):
            doc, reason = super().__call__(path)
            if "S01E01" in path.name:
                doc["subtitle_tracks"] = [{"codec": "hdmv_pgs_subtitle", "language": "eng"}, {"codec": "mov_text", "language": "eng"}]
            if "S01E02" in path.name:
                doc["subtitle_tracks"] = [{"codec": "dvd_subtitle", "language": "fre"}]
            return doc, reason

    calls = []

    def extract(fingerprint_, source, probed):
        calls.append(source.name)
        from sanjuro.db import write_transaction

        with write_transaction() as db:
            if subtitles.extracted(db, fingerprint_):
                return
            for n, language in subtitles.text_tracks(probed):
                subtitles.add_track(
                    db, app.config["DATA_DIR"], fingerprint_, language,
                    "WEBVTT\n\n00:01.000 --> 00:02.000\nHello\n", generated=False, origin=str(n),
                )
            subtitles._mark_extracted(db, fingerprint_)

    with app.app_context():
        run_scan(content, probe=WithTracks(), subtitles=extract)
        assert calls == ["S01E01.mp4"]  # only text tracks count
        run_scan(content, probe=WithTracks(), subtitles=extract)
        assert calls == ["S01E01.mp4", "S01E01.mp4"]  # unchanged, still offered; the extractor skips it
        db = get_db()
        episode = videos(db)["Shows/Boom/S01E01.mp4"]
        tracks = subtitles.tracks_for(db, app.config["DATA_DIR"], episode.file)
        assert [(t["label"], t["srclang"], t["name"]) for t in tracks] == [("English", "en", "en.vtt")]


def test_scan_imports_subtitle_files_beside_videos(app, content):
    """Subtitle files beside a video are stored as UTF-8 WebVTT, with the source's mtime on the row.
    A changed one is imported again, an unchanged one isn't, and a deleted one is kept."""
    import os

    from sanjuro.library import subtitles

    put(content, "Movies/Movie.mp4")
    put(content, "Movies/Movie.Part2.mp4")
    srt = put(content, "Movies/Movie.en.srt", "1\r\n00:00:01,000 --> 00:00:02,000\r\nCafé\r\n".encode("cp1252"))
    put(content, "Movies/Movie.vtt", b"\xef\xbb\xbfWEBVTT\n\n00:03.000 --> 00:04.000\nPlain\n")
    put(content, "Movies/Movie.Part2.fr.srt", "1\n00:00:01,000 --> 00:00:02,000\nÉté\n".encode())
    put(content, "Movies/Movie.en.txt", b"not a subtitle")
    with app.app_context():
        run_scan(content, probe=Probe())
        db = get_db()
        movie, part2 = videos(db)["Movies/Movie.mp4"].file, videos(db)["Movies/Movie.Part2.mp4"].file
        data_dir = app.config["DATA_DIR"]
        stored = subtitles.path_of(data_dir, movie.fingerprint, "en.vtt")
        plain = subtitles.path_of(data_dir, movie.fingerprint, "und.vtt")
        assert stored.is_file() and plain.is_file()  # Part2's file is Part2's alone
        assert stored.read_text(encoding="utf-8").startswith("WEBVTT") and "Café" in stored.read_text(encoding="utf-8")
        assert "00:00:01.000 --> 00:00:02.000" in stored.read_text(encoding="utf-8")
        row = next(r for r in subtitles._rows(db, movie.fingerprint) if r.name == "en.vtt")
        assert row.source_mtime_ns == srt.stat().st_mtime_ns and row.origin == "en.srt"
        assert plain.read_text(encoding="utf-8").startswith("WEBVTT\n\n00:03.000")  # BOM gone
        tracks = subtitles.tracks_for(db, data_dir, movie)
        assert [(t["name"], t["label"], t["srclang"]) for t in tracks] == [
            ("en.vtt", "English", "en"), ("und.vtt", "Subtitles", None)
        ]
        assert [t["label"] for t in subtitles.tracks_for(db, data_dir, part2)] == ["French"]

        # Unchanged (same mtime): left alone, even if the copy differs.
        stored.write_text("WEBVTT\n\nkept\n")
        run_scan(content, probe=Probe())
        assert "kept" in stored.read_text()
        # Changed: imported again.
        srt.write_bytes(b"1\n00:00:05,000 --> 00:00:06,000\nNew\n")
        os.utime(srt, ns=(srt.stat().st_atime_ns, srt.stat().st_mtime_ns + 5_000_000_000))
        run_scan(content, probe=Probe())
        assert "New" in stored.read_text()
        db.rollback()
        assert next(r for r in subtitles._rows(db, movie.fingerprint) if r.name == "en.vtt").source_mtime_ns == srt.stat().st_mtime_ns
        # Deleted beside the video: kept here, still in the menu.
        srt.unlink()
        run_scan(content, probe=Probe())
        assert stored.exists() and len(subtitles.tracks_for(db, data_dir, movie)) == 2

        # Renamed together with its video: same fingerprint, same suffix, one copy.
        (content / "Movies/Movie.vtt").rename(content / "Movies/Film.vtt")
        (content / "Movies/Movie.mp4").rename(content / "Movies/Film.mp4")
        run_scan(content, probe=Probe())
        assert stored.is_file() and plain.is_file()


def test_extraction_is_marked_done(app, tmp_path):
    """A row says extraction ran. A sidecar on its own doesn't."""
    from sanjuro.db import get_db, write_transaction
    from sanjuro.library import subtitles

    with app.app_context():
        data_dir = app.config["DATA_DIR"]
        fingerprint = "a" * 64
        with write_transaction() as db:
            subtitles.add_track(db, data_dir, fingerprint, "en", "WEBVTT\n", generated=False, origin="en.srt")
            assert not subtitles.extracted(db, fingerprint)
        assert subtitles.extract(tmp_path / "missing.mkv", data_dir, fingerprint, {"subtitle_tracks": []}) == 0
        assert subtitles.extracted(get_db(), fingerprint)
        assert subtitles.path_of(data_dir, fingerprint, "en.vtt").is_file()


def test_subtitle_names():
    from sanjuro.library import subtitles

    assert subtitles.label("eng") == "English" and subtitles.label("en.forced") == "English (forced)"
    assert subtitles.label("xx") == "xx" and subtitles.label(None) == "Subtitles"
    assert subtitles.srclang("fre") == "fr" and subtitles.srclang("klingon") is None
    assert subtitles.text_tracks({"subtitle_tracks": [{"codec": "dvd_subtitle"}, {"codec": "subrip", "language": "spa"}]}) == [(1, "spa")]
    assert subtitles.language_of("en.forced.srt") == "en.forced" and subtitles.language_of("srt") is None
    assert subtitles.decode("hi".encode("utf-16")) == ("hi", "UTF-16")


def test_unchanged_files_gain_chapters_once(app, content):
    """A file probed before chapters were stored is filled on the next scan, and not read again.

    A failed read leaves the key absent. A present key, including an empty list, is left alone.
    """
    put(content, "Film.mp4")
    put(content, "Other.mp4")
    with app.app_context():
        run_scan(content, probe=Probe())

        calls = []

        def read(path, duration):
            calls.append((path.name, duration))
            if path.name == "Other.mp4":
                return None
            return [{"start": 0.0, "title": "Start"}, {"start": 60.0, "title": "Later"}]

        run_scan(content, probe=Probe(), read_chapters=read)
        assert set(calls) == {("Film.mp4", 5400.0), ("Other.mp4", 5400.0)}
        get_db().rollback()
        film = get_db().scalar(select(MediaFile).where(MediaFile.path == "Film.mp4")).probe
        other = get_db().scalar(select(MediaFile).where(MediaFile.path == "Other.mp4")).probe
        assert film["video_codec"] == "h264" and film["chapters"] == [
            {"start": 0.0, "title": "Start"}, {"start": 60.0, "title": "Later"}
        ]
        assert "chapters" not in other

        calls.clear()

        def again(path, duration):
            calls.append(path.name)
            return []

        run_scan(content, probe=Probe(), read_chapters=again)
        assert calls == ["Other.mp4"]
        get_db().rollback()
        assert get_db().scalar(select(MediaFile).where(MediaFile.path == "Other.mp4")).probe["chapters"] == []

        calls.clear()
        run_scan(content, probe=Probe(), read_chapters=again)
        assert calls == []


def test_black_bars_are_found_on_new_files_and_once_on_known_ones(app, content):
    """New files get `bars` on their probe and a cropped still; files scanned before get them once, and a
    still made again when bars turn up. A file with none stores None and isn't looked at again."""
    put(content, "Wide.mp4")
    put(content, "Full.mp4")
    box = (0.0, 0.12, 1.0, 0.76)
    stills = []

    def thumbnail(video_id, absolute, duration, found=None):
        stills.append((absolute.name, found))

    def find(path, probed):
        assert probed["video_codec"] == "h264"
        looks.append(path.name)
        return box if "Wide" in path.name else None

    with app.app_context():
        looks = []
        run_scan(content, probe=Probe(), thumbnail=thumbnail, find_bars=find)
        assert sorted(looks) == ["Full.mp4", "Wide.mp4"]
        assert sorted(stills) == [("Full.mp4", None), ("Wide.mp4", list(box))]
        get_db().rollback()
        probes = {f.path: f.probe for f in get_db().scalars(select(MediaFile))}
        assert probes["Wide.mp4"]["bars"] == list(box) and probes["Full.mp4"]["bars"] is None

        # Known files: nothing looked at again, no still made.
        looks.clear()
        stills.clear()
        run_scan(content, probe=Probe(), thumbnail=thumbnail, find_bars=find)
        assert looks == [] and stills == []

        # A file probed before bars were stored: looked at once, its still made again, cropped.
        put(content, "Old Wide.mp4")
        run_scan(content, probe=Probe(), thumbnail=thumbnail)
        stills.clear()
        run_scan(content, probe=Probe(), thumbnail=thumbnail, find_bars=find)
        assert looks == ["Old Wide.mp4"] and stills == [("Old Wide.mp4", list(box))]
        get_db().rollback()
        assert get_db().scalar(select(MediaFile).where(MediaFile.path == "Old Wide.mp4")).probe["bars"] == list(box)
        looks.clear()
        run_scan(content, probe=Probe(), thumbnail=thumbnail, find_bars=find)
        assert looks == []


def test_a_still_that_was_never_made_is_made_by_the_next_scan(app, content, tmp_path):
    """The server went away between adding a video and making its still, or left an empty one."""
    for name in ("Gone.mp4", "Empty.mp4", "Whole.mp4"):
        put(content, name)
    made = []

    def has_still(video_id):
        return whole_files.there(tmp_path / f"{video_id}.jpg")

    def thumbnail(video_id, absolute, duration, box=None):
        made.append((absolute.name, duration, box))
        (tmp_path / f"{video_id}.jpg").write_bytes(b"still")

    with app.app_context():
        run_scan(content, probe=Probe(), thumbnail=thumbnail, has_still=has_still)
        video = {f.path: v for v, f in get_db().execute(select(Video.id, MediaFile).join(MediaFile, Video.file_id == MediaFile.id))}
        get_db().rollback()
        duration = made[0][1]
        made.clear()
        (tmp_path / f"{video['Gone.mp4']}.jpg").unlink()
        (tmp_path / f"{video['Empty.mp4']}.jpg").write_bytes(b"")
        run_scan(content, probe=Probe(), thumbnail=thumbnail, has_still=has_still)
        assert sorted(made) == [("Empty.mp4", duration, None), ("Gone.mp4", duration, None)]
        made.clear()
        run_scan(content, probe=Probe(), thumbnail=thumbnail, has_still=has_still)
        assert made == []


def test_a_still_that_cannot_be_made_is_given_up_until_the_file_changes(app, content):
    put(content, "Sound only.mp4")
    made = []
    given = {"probe": Probe(), "thumbnail": lambda *args: made.append(args[0]), "has_still": lambda video_id: False}
    with app.app_context():
        for _ in range(STILL_TRIES + 3):
            run_scan(content, **given)
        assert len(made) == 1 + STILL_TRIES  # when it was added, and by the next scans
        put(content, "Sound only.mp4", b"another file")
        for _ in range(STILL_TRIES + 3):
            run_scan(content, **given)
        assert len(made) == 1 + 2 * STILL_TRIES


def test_a_still_that_cannot_be_made_keeps_what_was_found_in_the_same_scan(app, content):
    put(content, "Old.mp4")
    looks = []
    given = {"probe": Probe(), "thumbnail": lambda *args: None, "has_still": lambda video_id: False}
    with app.app_context():
        run_scan(content, **given)
        for _ in range(2):
            run_scan(content, **given, read_chapters=lambda *_: [], find_bars=lambda path, _probe: looks.append(path.name))
        get_db().rollback()
        probe = get_db().scalar(select(MediaFile)).probe
        assert looks == ["Old.mp4"] and probe["bars"] is None and probe["chapters"] == [] and probe["still_tries"] == 2


def test_a_file_is_on_the_storage_before_it_gets_its_name(tmp_path, monkeypatch):
    done = []
    real = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (done.append("written"), real[0](fd)))
    monkeypatch.setattr(os, "replace", lambda a, b: (done.append("named"), real[1](a, b)))
    (tmp_path / "part").write_bytes(b"still")
    whole_files.put(tmp_path / "part", tmp_path / "still.jpg")
    assert done == ["written", "named"] and (tmp_path / "still.jpg").read_bytes() == b"still"


def test_thumbnail_crop_filter():
    from sanjuro.library.probe import _crop

    assert _crop(None) == "" and _crop([0, 0, 0, 1]) == "" and _crop("nope") == ""
    assert _crop([0.0, 0.12, 1.0, 0.76]) == "crop=trunc(iw*1.0000/2)*2:trunc(ih*0.7600/2)*2:trunc(iw*0.0000):trunc(ih*0.1200),"
    # Rounding can make the box reach a hair past the edge; that's still a crop.
    assert _crop([0.125, 0.0, 0.8751, 1.0]).startswith("crop=")
