"""Watching the media folder (library/watch.py): folder scans of changed folders, files still being copied, the
nightly full scan, how each scan says it started, and who may stop one."""

import os
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sanjuro import runs as all_runs
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import scanning, tries, watch
from sanjuro.library.scan import FULL_SCAN_AT
from sanjuro.models import MediaFile, MediaFolder, ScanRun, Video
from sanjuro.settings import set_setting

from .conftest import grant_to_user, new_client, signup
from .test_scan import Probe, new_run, put


def runs(app):
    with app.app_context(), Session(engine()) as read:
        return list(read.scalars(select(ScanRun).order_by(ScanRun.id)))


def files(app):
    with app.app_context(), Session(engine()) as read:
        return {f.path: f for f in read.scalars(select(MediaFile))}


def folders(app):
    with app.app_context(), Session(engine()) as read:
        return {f.path: f for f in read.scalars(select(MediaFolder))}


def visible(app):
    with app.app_context(), Session(engine()) as read:
        return sorted(v.file.path for v in read.scalars(select(Video).where(Video.visible)))


def settle(*paths):
    """Make files look as if they were copied a while ago."""
    old = time.time() - 600
    for path in paths:
        os.utime(path, (old, old))


def touch_folder(path):
    """Move a folder's time on, as a real change would, even on file systems with coarse times."""
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + 5))


@pytest.fixture
def site(make_app, tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    settle(put(content, "Movies/Alien (1979).mp4"), put(content, "Movies/Heat (1995).mp4"), put(content, "top.mp4"))
    probe = Probe()
    app = make_app(
        CONTENT_DIR=str(content), LIBRARY_PROBE=probe, LIBRARY_THUMBNAILER=lambda *args: None, JOB_RUNNER="inline"
    )
    signup(app.test_client(), "alice")  # first account: admin
    signup(app.test_client(), "bob")
    signup(app.test_client(), "carol")
    grant_to_user(app, "bob", "library.scan")
    app.content, app.probe = content, probe
    app.alice, app.bob, app.carol = (new_client(app, n) for n in ("alice", "bob", "carol"))
    return app


def full_scan(app):
    with app.app_context():
        scanning.start(app, None, trigger="nightly")


def poll(app):
    with app.app_context():
        return watch.poll(app)


def test_a_full_scan_records_folders_and_each_files_folder(site):
    full_scan(site)
    found = folders(site)
    assert set(found) == {"", "Movies"}
    assert found["Movies"].parent_id == found[""].id and found[""].parent_id is None
    assert found["Movies"].mtime == (site.content / "Movies").stat().st_mtime and found[""].checked_at is not None
    by_path = files(site)
    assert by_path["Movies/Heat (1995).mp4"].folder_id == found["Movies"].id
    assert by_path["top.mp4"].folder_id == found[""].id
    with site.app_context():
        assert watch.read().full_at is not None
    # Unchanged since: nothing to do, and no run is written.
    assert poll(site) == "nothing changed"
    assert len(runs(site)) == 1


def test_a_new_file_shows_up_after_one_look(site):
    full_scan(site)
    settle(put(site.content, "Movies/Ran (1985).mp4"))
    put(site.content, "Shows/Mushishi/Mushishi - S01E01.mp4")
    settle(site.content / "Shows/Mushishi/Mushishi - S01E01.mp4")
    site.probe.calls.clear()
    assert poll(site) == "scanning 4 changed folders"  # Movies, the root (Shows is new), Shows, Shows/Mushishi
    run = runs(site)[-1]
    assert (run.trigger, run.folders, run.started_by, run.state) == ("watch", 4, None, "finished")
    assert run.counts["added"] == 2 and run.counts["missing"] == 0
    # Only the new files were read; the unchanged ones beside them were skipped by size and time.
    assert sorted(site.probe.calls) == ["Mushishi - S01E01.mp4", "Ran (1985).mp4"]
    assert "Shows/Mushishi/Mushishi - S01E01.mp4" in visible(site)
    assert folders(site)["Shows/Mushishi"].parent_id == folders(site)["Shows"].id
    assert poll(site) == "nothing changed"


def test_a_copy_that_puts_folder_times_back_is_noticed(site):
    """`rsync -t` gives a new folder its original time, and gives it back once the files are in."""
    folder = site.content / "Movies/Ran (1985)"
    folder.mkdir()
    settle(folder)
    original = folder.stat()
    full_scan(site)
    assert poll(site) == "nothing changed"
    settle(put(site.content, "Movies/Ran (1985)/Ran.mp4"))
    os.utime(folder, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert folder.stat().st_mtime == folders(site)["Movies/Ran (1985)"].mtime
    assert poll(site) == "scanning 1 changed folder"
    assert "Movies/Ran (1985)/Ran.mp4" in visible(site)
    assert poll(site) == "nothing changed"


def test_folders_recorded_before_change_times_are_scanned_once(site):
    full_scan(site)
    with site.app_context(), write_transaction() as db:
        db.execute(text("UPDATE media_folders SET ctime = NULL"))
    assert poll(site) == "scanning 2 changed folders"
    assert runs(site)[-1].counts["missing"] == 0
    assert poll(site) == "nothing changed"


def test_a_file_still_being_copied_waits(site):
    full_scan(site)
    copying = put(site.content, "Movies/Ran (1985).mp4")  # its time is now
    assert poll(site) == "scanning 1 changed folder"
    run = runs(site)[-1]
    assert run.counts["waiting"] == 1 and run.counts["added"] == 0
    assert "Movies/Ran (1985).mp4" not in files(site)
    # Its folder is recorded without a time, so the next look scans it again.
    assert folders(site)["Movies"].mtime is None
    page = site.bob.get("/library").data.decode()
    assert "1 file was still being copied" in page
    settle(copying)
    assert poll(site) == "scanning 1 changed folder"
    assert "Movies/Ran (1985).mp4" in visible(site)
    assert folders(site)["Movies"].mtime is not None
    assert poll(site) == "nothing changed"


def test_a_manual_scan_takes_files_still_changing(site):
    put(site.content, "Movies/Ran (1985).mp4")
    site.bob.post("/library/scan")
    assert "Movies/Ran (1985).mp4" in visible(site)


def test_removed_and_renamed_folders(site):
    settle(put(site.content, "Old/Deep/a.mp4"), put(site.content, "Old/b.mp4"), put(site.content, "Gone/c.mp4"))
    full_scan(site)
    with site.app_context():
        moved_id = get_db().scalar(select(MediaFile.id).where(MediaFile.path == "Old/Deep/a.mp4"))
    (site.content / "Old").rename(site.content / "New")
    for name in ("Gone/c.mp4",):
        (site.content / name).unlink()
    (site.content / "Gone").rmdir()
    touch_folder(site.content)
    poll(site)
    run = runs(site)[-1]
    assert run.trigger == "watch" and run.state == "finished"
    by_path = files(site)
    # The renamed folder's files are the same files, moved; the removed folder's are missing.
    assert by_path["New/Deep/a.mp4"].id == moved_id and by_path["New/Deep/a.mp4"].status == "ok"
    assert "Old/Deep/a.mp4" not in by_path
    assert by_path["Gone/c.mp4"].status == "missing"
    assert run.counts["moved"] == 2 and run.counts["missing"] == 1 and run.counts["added"] == 0
    assert {"Old", "Old/Deep", "Gone"}.isdisjoint(folders(site))
    assert {"New", "New/Deep"} <= set(folders(site))
    assert visible(site) == sorted(["Movies/Alien (1979).mp4", "Movies/Heat (1995).mp4", "New/Deep/a.mp4", "New/b.mp4", "top.mp4"])


def test_a_file_removed_from_a_folder_goes_missing(site):
    full_scan(site)
    (site.content / "Movies/Heat (1995).mp4").unlink()
    assert poll(site) == "scanning 1 changed folder"
    assert files(site)["Movies/Heat (1995).mp4"].status == "missing"
    assert files(site)["top.mp4"].status == "ok"
    assert runs(site)[-1].counts["missing"] == 1


def test_a_running_scan_skips_the_look(site):
    full_scan(site)
    settle(put(site.content, "Movies/Ran (1985).mp4"))
    with site.app_context():
        new_run()
    assert poll(site) == "a scan is running"
    assert len(runs(site)) == 2


def test_turns(site, monkeypatch):
    zone = datetime.now().astimezone().tzinfo
    noon = datetime(2026, 12, 7, 12, 0, tzinfo=zone)
    with site.app_context():
        # Watching is on by default, and needs a full scan first: the watcher starts one, once.
        assert watch.read().interval == 15 and watch.read().nightly
        done, wait = watch.turn(site, noon)
        assert done.startswith("full scan") and wait == 15 * 60
        assert runs(site)[-1].trigger == "nightly"
        # The scan recorded the real clock as its finish; put it at the simulated noon instead.
        with write_transaction() as db:
            set_setting(db, FULL_SCAN_AT, noon.astimezone(UTC).replace(tzinfo=None).isoformat())
    with site.app_context():
        assert watch.turn(site, noon + timedelta(minutes=15))[0] == "nothing changed"
        # 02:00 the next night: a full scan; not again that night, even if it was stopped.
        night = datetime(2026, 12, 8, 2, 0, 30, tzinfo=zone)
        assert watch.turn(site, night)[0].startswith("full scan")
        assert watch.turn(site, night + timedelta(minutes=15))[0] == "nothing changed"
        # A scan running at 02:00: try again soon.
        with write_transaction() as db:
            set_setting(db, watch.FULL_STARTED, "2026-01-01T00:00:00")
            set_setting(db, FULL_SCAN_AT, "2026-01-01T00:00:00")
        new_run()
        done, wait = watch.turn(site, night)
        assert done == "a scan is running" and wait == watch.RETRY_S
        # Off: nothing at all.
        with write_transaction() as db:
            watch.save(db, None, False)
        assert watch.turn(site, night) == ("off", watch.OFF_WAIT_S)


def cut_off(app, **values):
    """A scan was running as the server went away, and it's back."""
    with app.app_context():
        with write_transaction() as db:
            now = datetime.now(UTC).replace(tzinfo=None)
            db.add(ScanRun(**{"state": "running", "active": 1, "trigger": "manual", "counts": {}, "started_at": now - timedelta(minutes=2), "heartbeat_at": now, **values}))
        all_runs.end_left_over()


def turn(app):
    with app.app_context():
        return watch.turn(app)


@pytest.mark.parametrize("off", [False, True])
def test_a_full_scan_that_was_cut_off_starts_again(site, off):
    """Whoever started it, and with watching and the nightly scan off too. The first time at once, then it waits longer each time."""
    full_scan(site)
    if off:
        with site.app_context(), write_transaction() as db:
            set_setting(db, watch.INTERVAL, "off")
            set_setting(db, watch.NIGHTLY, "false")
    cut_off(site)
    cut = runs(site)[-1]
    assert cut.state == "interrupted" and "starts again by itself" in cut.error
    assert "starts again by itself" in site.bob.get("/library").data.decode()
    assert turn(site)[0].startswith("full scan") and [r.state for r in runs(site)] == ["finished", "interrupted", "finished"]
    # Done: nothing waits any more.
    done, wait = turn(site)
    assert not done.startswith("full scan") and wait >= 60 and len(runs(site)) == 3
    with site.app_context():
        assert watch.read().cut_off is False and watch.read().again_at is None

    # Cut off time after time.
    cut_off(site)
    cut_off(site)
    done, wait = turn(site)
    assert not done.startswith("full scan") and 200 < wait <= 300
    cut_off(site)
    assert 200 < turn(site)[1] <= (600 if off else 900)
    # Someone doesn't wait for it.
    site.bob.post("/library/scan")
    assert runs(site)[-1].state == "finished"
    with site.app_context():
        assert watch.read().cut_off is False


@pytest.mark.parametrize("page", ["/library", "/library/scan/panel"])
def test_a_page_can_be_the_first_to_notice(site, page):
    """After a power cut the web server answers before background work starts, and the scan has been silent for long."""
    full_scan(site)
    long_ago = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=20)
    with site.app_context(), write_transaction() as db:
        db.add(ScanRun(state="running", active=1, trigger="manual", counts={}, started_at=long_ago, heartbeat_at=long_ago))
    assert site.bob.get(page).status_code == 200
    assert runs(site)[-1].state == "interrupted"
    with site.app_context():
        all_runs.end_left_over()
        assert watch.read().cut_off
    assert "starts again by itself" in runs(site)[-1].error
    assert turn(site)[0].startswith("full scan") and [r.state for r in runs(site)] == ["finished", "interrupted", "finished"]


def test_scans_cut_off_after_hours_wait_longer_each_time_too(site):
    full_scan(site)
    waits = []
    for _ in range(7):
        cut_off(site)
        with site.app_context(), write_transaction() as db:
            tried, at = tries.parse(tries.get_setting(db, tries.AGAIN))
            waits.append(round((at - datetime.now(UTC).replace(tzinfo=None)).total_seconds() / 60))
            # It started when it was due, and ran for three hours.
            set_setting(db, tries.AGAIN, f'{{"tries": {tried}, "at": "{(at - timedelta(hours=3, minutes=waits[-1])).isoformat()}"}}')
    assert waits == [0, 5, 10, 20, 40, 60, 60]


def test_what_else_was_cut_off_is_left_to_the_watcher(site):
    """A scan someone was stopping stays stopped, and changed folders are found again by the next look."""
    full_scan(site)
    cut_off(site, state="stopping", stop_requested=True)
    cut_off(site, trigger="watch", folders=1)
    assert [r.state for r in runs(site)] == ["finished", "interrupted", "interrupted"]
    assert not any("starts again" in r.error for r in runs(site)[1:])
    assert turn(site)[0] == "nothing changed"


def test_a_cut_off_scan_waits_for_the_folder(site):
    """The drive isn't back yet: the scan is tried again until it is."""
    full_scan(site)
    cut_off(site)
    away = site.content.with_name("away")
    site.content.rename(away)
    done, wait = turn(site)
    assert not done.startswith("full scan") and wait > 200
    away.rename(site.content)
    with site.app_context(), write_transaction() as db:
        tried, _at = tries.parse(tries.get_setting(db, tries.AGAIN))
        set_setting(db, tries.AGAIN, f'{{"tries": {tried}, "at": "2020-01-01T00:00:00"}}')
    assert turn(site)[0].startswith("full scan")


def test_nightly_window():
    zone = datetime.now().astimezone().tzinfo
    config = watch.Config(full_at=None)

    def at(hour, minute=0):
        return datetime(2026, 12, 8, hour, minute, tzinfo=zone)

    assert not watch.nightly_due(at(1, 59), config)
    assert watch.nightly_due(at(2), config) and watch.nightly_due(at(7, 59), config)
    assert not watch.nightly_due(at(8), config)
    config.full_at = (at(1) - timedelta(days=1)).astimezone().replace(tzinfo=None)
    assert watch.nightly_due(at(3), config)
    # A manual full scan after 02:00 counts.
    config.full_at = at(2, 30).astimezone(UTC).replace(tzinfo=None)
    assert not watch.nightly_due(at(3), config)
    # So does one the watcher started, even if it was stopped.
    config.full_at, config.full_started = None, at(2).astimezone(UTC).replace(tzinfo=None)
    assert not watch.nightly_due(at(3), config)


def test_how_scans_started_is_shown(site):
    full_scan(site)
    page = site.bob.get("/library").data.decode()
    assert "Scheduled scan" in page
    settle(put(site.content, "Movies/Ran (1985).mp4"))
    poll(site)
    page = site.bob.get("/library").data.decode()
    assert "Automatic scan of 1 changed folder" in page
    site.bob.post("/library/scan")
    assert "Started by bob" in site.bob.get("/library").data.decode()
    history = site.bob.get("/library/scan/history").data.decode()
    assert "<th>By</th>" in history
    assert "<td>bob</td>" in history and "<td>Automatic · 1 folder</td>" in history and "<td>Scheduled</td>" in history


def test_any_scanner_may_stop_an_automatic_scan(site):
    with site.app_context():
        run_id = new_run()
        with write_transaction() as db:
            db.get(ScanRun, run_id).trigger = "watch"
    page = site.bob.get("/library").data.decode()
    assert ">Stop scan</button>" in page and "can stop this scan" not in page
    assert site.carol.post(f"/library/scan/{run_id}/stop").status_code == 403  # can't scan
    assert site.bob.post(f"/library/scan/{run_id}/stop").status_code == 302
    assert runs(site)[-1].state == "stopping"


def test_a_scan_whose_starter_was_deleted(site):
    with site.app_context():
        new_run(started_by=None)
    bob_page = site.bob.get("/library").data.decode()
    assert "Started by a deleted user" in bob_page and "Only an admin can stop this scan" in bob_page
    assert ">Stop scan</button>" in site.alice.get("/library").data.decode()


def test_watch_settings(site):
    page = site.bob.get("/library").data.decode()
    assert 'action="/library/scan/watch"' in page
    assert '<option value="15" selected>Every 15 minutes</option>' in page and 'name="nightly" value="1" checked' in page
    # Under bin/dev (and the tests), the watcher doesn't run, and the panel says so.
    assert "flask library watch-once" in page
    response = site.bob.post("/library/scan/watch", data={"interval": "60"})
    assert response.status_code == 302
    with site.app_context():
        config = watch.read()
    assert (config.interval, config.nightly) == (60, False)
    site.bob.post("/library/scan/watch", data={"interval": "off", "nightly": "1"})
    with site.app_context():
        assert (watch.read().interval, watch.read().nightly) == (None, True)
    # scan.js saves each change as it's made, and gets the status line back to show what's set now.
    assert 'data-scan-watch' in page and '<noscript><button type="submit" class="md-btn">Save</button></noscript>' in page
    saved = site.bob.post("/library/scan/watch", data={"interval": "off"}, headers={"X-Requested-With": "fetch"})
    line = saved.data.decode().strip()
    assert saved.status_code == 200 and line.startswith('<p class="adm-sub" data-scan-watch-status')
    with site.app_context():
        assert (watch.read().interval, watch.read().nightly) == (None, False)
    assert site.bob.post("/library/scan/watch", data={"interval": "7"}).status_code == 400
    assert site.carol.post("/library/scan/watch", data={"interval": "5"}).status_code == 403


def test_status_line(site):
    site.config["NIGHTLY"] = True
    page = site.bob.get("/library").data.decode()
    assert "Watching starts once a full scan has recorded the folders" in page
    full_scan(site)
    poll(site)
    assert "nothing new." in site.bob.get("/library").data.decode()
    settle(put(site.content, "Movies/Ran (1985).mp4"))
    poll(site)
    assert "1 changed folder." in site.bob.get("/library").data.decode()
    site.config["NIGHTLY"] = False


def test_watch_once_command(site):
    runner = site.test_cli_runner()
    result = runner.invoke(args=["library", "watch-once"])
    assert "ran one" in result.output and runs(site)[-1].trigger == "nightly"
    settle(put(site.content, "Movies/Ran (1985).mp4"))
    result = runner.invoke(args=["library", "watch-once"])
    assert "Scanning 1 changed folder." in result.output
    assert "Movies/Ran (1985).mp4" in visible(site)


def test_query_plans(site):
    full_scan(site)
    with site.app_context():
        db = get_db()
        # Without statistics, as on a library whose tables are large: with ANALYZE on these tiny tables SQLite
        # reads a handful of rows rather than seek for each of an `IN` list.
        statements = {
            "folders by path": "SELECT path, mtime FROM media_folders WHERE path IN ('a', 'b')",
            "subfolders": "SELECT id, path, parent_id FROM media_folders WHERE parent_id IN (1, 2)",
            "a folder's unseen files": (
                "SELECT id FROM media_files WHERE folder_id = 1 AND status = 'ok' AND last_seen_at < '2026-01-01' LIMIT 200"
            ),
            "whether there are files": "SELECT id FROM media_files WHERE status = 'ok' LIMIT 1",
            "settings": "SELECT key, value FROM settings WHERE key IN ('scan_watch', 'scan_nightly')",
        }
        for label, sql in statements.items():
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            assert not [s for s in steps if s.startswith("SCAN")], f"{label}: {steps}"
            assert any("ix_media_files_folder" in s for s in steps) or label != "a folder's unseen files"
