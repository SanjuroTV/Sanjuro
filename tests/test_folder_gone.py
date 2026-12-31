"""The media folder goes away during a scan (an unplugged drive, a network folder that dropped out): the scan stops and takes
nothing for missing, and the watcher's full scan is tried again (library/scan.py, library/tries.py)."""

import os
import shutil
from datetime import UTC, datetime, timedelta

import pytest

from sanjuro.db import write_transaction
from sanjuro.library import scan as scan_module
from sanjuro.library import scanning, tries, watch
from sanjuro.library.scan import FULL_SCAN_AT
from sanjuro.settings import set_setting

from .test_scan import put
from .test_watch import files, folders, full_scan, poll, runs, settle, site, touch_folder, visible  # noqa: F401  (site: a fixture)

ALL = ["Movies/Alien (1979).mp4", "Movies/Heat (1995).mp4", "top.mp4"]
ZONE = datetime.now().astimezone().tzinfo


def removed(content):
    content.rename(content.with_name("unplugged"))


def replaced(content):
    """The drive is gone, and the empty folder it was connected at is still there."""
    removed(content)
    content.mkdir()


def unreadable(content):
    content.chmod(0)


def bring_back(content):
    away = content.with_name("unplugged")
    if away.exists():
        shutil.rmtree(content, ignore_errors=True)
        away.rename(content)
    content.chmod(0o755)


@pytest.fixture(params=[removed, replaced, unreadable])
def take_away(request, site):  # noqa: F811
    if request.param is unreadable and os.geteuid() == 0:
        pytest.skip("root can read any folder")
    yield lambda: request.param(site.content)
    bring_back(site.content)


def when_listing(monkeypatch, folder, do):
    """Do something just before a scan opens `folder`."""
    real = scan_module._list

    def listing(root, rel):
        if rel == folder:
            do()
        return real(root, rel)

    monkeypatch.setattr(scan_module, "_list", listing)


def statuses(app):
    return {path: f.status for path, f in files(app).items()}


def again_at(app, minutes_ago=0):
    """Make the next try due."""
    with app.app_context(), write_transaction() as db:
        tried, _at = tries.parse(tries.get_setting(db, tries.AGAIN))
        at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=minutes_ago)
        set_setting(db, tries.AGAIN, f'{{"tries": {tried}, "at": "{at.isoformat()}"}}')


def test_a_full_scan_stops_and_marks_nothing_missing(site, take_away, monkeypatch):  # noqa: F811
    full_scan(site)
    with monkeypatch.context() as patch:
        when_listing(patch, "Movies", take_away)
        full_scan(site)
    run = runs(site)[-1]
    assert run.state == "failed" and run.active is None and run.counts["missing"] == 0
    assert run.error.startswith("The videos’ folder went away during the scan")
    assert set(statuses(site).values()) == {"ok"} and visible(site) == ALL
    assert "Movies" in folders(site)
    page = site.bob.get(f"/library?done={run.id}").data.decode()
    assert "The videos’ folder went away" in page and "nothing went missing" not in page
    # Back again: the next scan finds everything as it was.
    bring_back(site.content)
    full_scan(site)
    assert runs(site)[-1].state == "finished" and visible(site) == ALL


def test_it_can_go_away_after_the_last_folder_was_read(site, take_away, monkeypatch):  # noqa: F811
    """Every folder was read, but it's looked at once more before files are marked missing."""
    full_scan(site)
    (site.content / "Movies/Heat (1995).mp4").unlink()
    real = scan_module._scan_batch

    def batch(*args, **kwargs):
        stopped = real(*args, **kwargs)
        take_away()
        return stopped

    monkeypatch.setattr(scan_module, "_scan_batch", batch)
    full_scan(site)
    assert runs(site)[-1].state == "failed" and set(statuses(site).values()) == {"ok"}


def test_a_scan_of_changed_folders_stops_too(site, take_away, monkeypatch):  # noqa: F811
    full_scan(site)
    touch_folder(site.content / "Movies")
    when_listing(monkeypatch, "Movies", take_away)
    poll(site)
    run = runs(site)[-1]
    assert (run.trigger, run.state) == ("watch", "failed")
    assert set(statuses(site).values()) == {"ok"} and visible(site) == ALL


def test_folders_that_were_finished_keep_their_marks(site, monkeypatch):  # noqa: F811
    """Files that were gone while the folder was still there are missing; nothing after that is marked."""
    settle(put(site.content, "A/one.mp4"), put(site.content, "B/two.mp4"), put(site.content, "C/three.mp4"))
    full_scan(site)
    (site.content / "A/one.mp4").unlink()
    (site.content / "B/two.mp4").unlink()
    monkeypatch.setattr(scan_module, "BATCH_SIZE", 1)
    when_listing(monkeypatch, "C", lambda: removed(site.content))
    with site.app_context():
        run_id = scanning.runs.claim("scan", "busy", lambda db: {"trigger": "watch", "counts": {}, "errors": ""})
        with pytest.raises(scan_module.FolderGone):
            scan_module.scan(site.content, run_id=run_id, batch_size=1, probe=site.probe, folders=["A", "B", "C"])
    found = statuses(site)
    assert found["A/one.mp4"] == "missing"
    assert found["B/two.mp4"] == found["C/three.mp4"] == "ok"


@pytest.mark.parametrize("watching", [15, None])
def test_the_empty_folder_left_behind_is_not_the_videos_folder(site, watching, monkeypatch):  # noqa: F811
    """No scan or look after the one that stopped takes it for a library whose videos are all gone."""
    full_scan(site)
    with site.app_context():
        with write_transaction() as db:
            set_setting(db, FULL_SCAN_AT, "2026-01-01T00:00:00")
            watch.save(db, watching, True)
        night = datetime.now().astimezone().replace(hour=2, minute=0, second=0, microsecond=0) + timedelta(days=1)
        with monkeypatch.context() as patch:
            when_listing(patch, "Movies", lambda: replaced(site.content))
            assert watch.turn(site, night)[0].startswith("full scan")
        assert runs(site)[-1].state == "failed"
        count = len(runs(site))
        put(site.content, ".DS_Store")  # hidden files don't make it any less empty
        # The watcher's next turn, a look, a try at each time that's due, and someone who presses Scan.
        for minutes in (1, 5, 20, 60, 120, 240):
            watch.turn(site, night + timedelta(minutes=minutes))
        assert "is empty" in watch.poll(site)
        with pytest.raises(scanning.NoFolder, match="is empty"):
            scanning.start(site, None)
        assert len(runs(site)) == count and visible(site) == ALL
        bring_back(site.content)
        again_at(site)
        assert watch.turn(site, night + timedelta(minutes=300))[0].startswith("full scan")
    assert runs(site)[-1].state == "finished" and visible(site) == ALL


def test_a_new_library_may_have_an_empty_folder(site):  # noqa: F811
    replaced(site.content)
    full_scan(site)
    assert runs(site)[-1].state == "finished"


def test_a_folder_inside_that_is_gone_is_still_missing(site):  # noqa: F811
    full_scan(site)
    shutil.rmtree(site.content / "Movies")
    full_scan(site)
    assert runs(site)[-1].state == "finished"
    assert statuses(site) == {ALL[0]: "missing", ALL[1]: "missing", ALL[2]: "ok"}


def test_the_file_being_read_when_it_goes_away_is_not_unplayable(site):  # noqa: F811
    """It would stay so once the folder is back, as the file itself hasn't changed."""
    full_scan(site)
    settle(put(site.content, "Movies/broken.mp4"))
    settle(put(site.content, "Movies/Heat (1995).mp4", b"changed, and broken off halfway"))

    def probe(path):
        if site.content.exists():
            removed(site.content)
        return None, "It can’t be read."

    site.config["LIBRARY_PROBE"] = probe
    full_scan(site)
    assert runs(site)[-1].state == "failed"
    assert statuses(site) == dict.fromkeys(ALL, "ok")


def test_waits_grow(site):  # noqa: F811
    now = datetime(2026, 12, 8, 1, 0)
    waits = []
    with site.app_context():
        for _ in range(7):
            with write_transaction() as db:
                waits.append(tries.again(db, now))
            now += waits[-1] + timedelta(seconds=30)
        assert [w.total_seconds() / 60 for w in waits] == [5, 10, 20, 40, 60, 60, 60]
        # Another night starts over.
        with write_transaction() as db:
            assert tries.again(db, now + timedelta(hours=18)) == tries.WAITS[0]


def test_a_night_without_the_folder(site):  # noqa: F811
    """It can't start, so it's tried with longer waits until 08:00, or until the folder's back."""
    full_scan(site)
    removed(site.content)
    now = night = datetime(2026, 12, 8, 2, 0, tzinfo=ZONE)
    with site.app_context():
        with write_transaction() as db:
            set_setting(db, FULL_SCAN_AT, "2026-01-01T00:00:00")
            watch.save(db, None, True)  # not looking for changes in between
        waits = []
        while now < night + timedelta(hours=6):
            done, wait = watch.turn(site, now)
            assert "doesn't exist" in done
            waits.append(wait / 60)
            now += timedelta(seconds=wait)
        assert waits == [5, 10, 20, 40, 60, 60, 60, 60, 60]
        done, wait = watch.turn(site, now)
        assert done == "waiting for a full scan" and wait > 17 * 3600
        # The next night, with the folder back after the first try.
        night += timedelta(days=1)
        assert watch.turn(site, night)[1] == 5 * 60
        bring_back(site.content)
        assert watch.turn(site, night + timedelta(minutes=2)) == ("waiting for a full scan", 3 * 60)
        assert watch.turn(site, night + timedelta(minutes=5))[0].startswith("full scan")
        assert runs(site)[-1].state == "finished"
        assert watch.read().again_at is None


def test_the_watchers_scan_is_tried_again_when_the_folder_went_away(site, monkeypatch):  # noqa: F811
    """Here the first full scan, which has no hours. The watcher is woken, as it may be asleep until the next night."""
    woken = []
    monkeypatch.setattr(scan_module.background, "wake", woken.append)
    with site.app_context():
        with monkeypatch.context() as patch:
            when_listing(patch, "Movies", lambda: removed(site.content))
            assert watch.turn(site)[0].startswith("full scan")
        assert runs(site)[-1].state == "failed" and woken == [watch.NAME]
        config = watch.read()
        assert config.full_started is None and config.full_at is None
        done, wait = watch.turn(site)
        assert done == "waiting for a full scan" and 4 * 60 < wait <= 5 * 60
        site.config["NIGHTLY"] = True
        page = site.bob.get("/library").data.decode()
        site.config["NIGHTLY"] = False
        assert "The server tries again " in page and "starts one shortly" not in page
        bring_back(site.content)
        again_at(site)
        assert watch.turn(site)[0].startswith("full scan")
        assert runs(site)[-1].state == "finished" and watch.read().again_at is None


def test_other_ends_are_not_tried_again(site, monkeypatch):  # noqa: F811
    """One that someone stopped, one that failed for another reason, and one that someone started by hand."""
    with site.app_context():
        with monkeypatch.context() as patch:
            patch.setattr(scan_module._Run, "stop_requested", lambda self: True)
            assert watch.turn(site)[0].startswith("full scan")
        assert runs(site)[-1].state == "stopped"
        assert watch.turn(site)[0] == "waiting for a full scan" and watch.read().again_at is None
        with write_transaction() as db:
            tries.not_started(db)
        with monkeypatch.context() as patch:
            patch.setattr(scan_module, "_mark_missing", lambda *args: 1 / 0)
            watch.turn(site)
        assert runs(site)[-1].state == "failed" and watch.read().full_started and watch.read().again_at is None
        with monkeypatch.context() as patch:
            when_listing(patch, "Movies", lambda: removed(site.content))
            scanning.start(site, None)
        assert "went away" in runs(site)[-1].error and watch.read().again_at is None
    bring_back(site.content)
