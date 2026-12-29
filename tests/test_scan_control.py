import threading
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import sanjuro
from sanjuro import config
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.library import scanning
from sanjuro.library.probe import ToolMissing
from sanjuro.models import MediaFile, ScanRun, Video, utcnow

from .conftest import grant_to_user, new_client, signup
from .test_scan import Probe, new_run, put, run_scan


def runs(app):
    with app.app_context(), Session(engine()) as read:
        return list(read.scalars(select(ScanRun).order_by(ScanRun.id)))


@pytest.fixture
def setup(make_app, tmp_path):
    content = tmp_path / "content"
    content.mkdir()
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        put(content, name)
    probe = Probe()
    app = make_app(
        CONTENT_DIR=str(content),
        LIBRARY_PROBE=probe,
        LIBRARY_THUMBNAILER=lambda *args: None,
        JOB_RUNNER="inline",
    )
    signup(app.test_client(), "alice")  # first account: admin (superuser)
    signup(app.test_client(), "bob")
    signup(app.test_client(), "carol")
    grant_to_user(app, "bob", "library.scan")
    app.content, app.probe = content, probe
    app.alice, app.bob, app.carol = (new_client(app, n) for n in ("alice", "bob", "carol"))
    return app


def test_start_runs_a_scan(setup):
    response = setup.bob.post("/library/scan")
    assert response.status_code == 302 and response.headers["Location"].endswith("/library")
    (run,) = runs(setup)
    assert (run.state, run.active, run.counts["added"]) == ("finished", None, 3)
    # Scan now is a button that starts a scan, on Manage library, which shows how it went.
    page = setup.bob.get("/library").data.decode()
    assert 'action="/library/scan"' in page and ">Scan now</button>" in page and 'http-equiv="refresh"' not in page
    assert "Finished " in page and "Scan finished" not in page
    done = setup.bob.get(f"/library?done={run.id}").data.decode()
    assert "Scan finished in" in done and "3 videos added." in done and "+3 from this scan" in done
    assert "new video" not in done  # bob can scan but not edit
    # The run recorded the videos it added, and the panel links an editor to them.
    with setup.app_context():
        newest = get_db().scalar(select(func.max(Video.id)))
    assert (run.video_id_before, run.video_id_after) == (0, newest)
    assert f'href="/library/metadata?scan={run.id}">Review the 3 new videos' in setup.alice.get("/library").data.decode()
    # The old Scan page goes to the panel.
    old = setup.bob.get("/library/scan")
    assert old.status_code == 302 and old.headers["Location"].endswith("/library")
    with setup.app_context():
        assert get_db().scalar(select(func.count()).select_from(Video)) == 3


def test_second_start_is_refused(setup):
    with setup.app_context():
        new_run()
    page = setup.bob.post("/library/scan", data={}, follow_redirects=True).data.decode()
    assert "A scan is already running" in page
    assert 'http-equiv="refresh"' in page and "Scan now" not in page and 'data-state="running"' in page
    assert [r.active for r in runs(setup)] == [1]


@pytest.mark.parametrize("unset", [None, ""])
def test_the_media_folder_is_beside_the_code_unless_set(monkeypatch, unset):
    monkeypatch.delenv("SANJURO_MEDIA_DIR", raising=False)
    if unset is not None:
        monkeypatch.setenv("SANJURO_MEDIA_DIR", unset)
    assert config.from_env()["CONTENT_DIR"] == Path(sanjuro.__file__).resolve().parent.parent / "media"


def test_the_media_folder_can_be_a_link_that_changes(make_app, tmp_path, monkeypatch):
    """SANJURO_MEDIA_DIR is used as given, and a link is followed each time, so another drive needs no restart."""
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    link = tmp_path / "videos"
    link.symlink_to(tmp_path / "one")
    monkeypatch.setenv("SANJURO_MEDIA_DIR", str(link))
    given = config.from_env()["CONTENT_DIR"]
    assert given == link
    app = make_app(CONTENT_DIR=given)
    assert scanning.content_root(app) == (tmp_path / "one").resolve()
    link.unlink()
    assert scanning.folder_problem(app) == scanning.MISSING
    link.symlink_to(tmp_path / "two")
    assert scanning.content_root(app) == (tmp_path / "two").resolve()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SANJURO_MEDIA_DIR", "two")
    assert config.from_env()["CONTENT_DIR"] == tmp_path / "two"


def test_missing_media_folder_and_ffprobe(make_app, monkeypatch):
    app = make_app(CONTENT_DIR="/definitely/not/here")
    with app.app_context():
        with pytest.raises(scanning.ScanError, match="doesn't exist"):
            scanning.start(app, None)
        app.config["CONTENT_DIR"] = str(app.config["DATA_DIR"])

        def missing(_name):
            raise ToolMissing("ffprobe isn't installed.")

        monkeypatch.setattr(scanning, "require_tool", missing)
        with pytest.raises(scanning.ScanError, match="ffprobe"):
            scanning.start(app, None)


def test_scan_routes_need_library_scan(setup):
    with setup.app_context():
        run_id = new_run()
    assert setup.carol.get("/library/scan").status_code == 403
    assert setup.carol.get("/library/scan/panel").status_code == 403
    assert setup.carol.get("/library/scan/history").status_code == 403
    assert setup.carol.post("/library/scan").status_code == 403
    assert setup.carol.post(f"/library/scan/{run_id}/stop").status_code == 403
    assert setup.carol.get("/library").status_code == 403
    index = setup.bob.get("/library").data.decode()
    assert 'action="/library/scan"' not in index and "Edit videos" not in index  # a scan is running
    # Someone who can scan but not edit gets the Scan panel full width: no Fix up, no Organize.
    assert 'adm-cols is-single' in index and "Fix up" not in index and 'data-scan-history' in index
    # Scan is reached from Manage library, which anyone who can scan has in the account menu.
    assert 'href="/library/scan">Scan</a>' not in index and 'role="menuitem" href="/library">' in index
    assert 'href="/library"' not in setup.carol.get("/").data.decode()
    assert setup.bob.get("/library/metadata").status_code == 403
    assert setup.bob.post("/library/scan/9999/stop").status_code == 404


def test_the_starter_or_an_admin_can_stop(make_app, tmp_path):
    content = tmp_path / "content"
    for name in ("a.mp4", "b.mp4", "c.mp4", "gone.mp4"):
        put(content, name)
    probe = Probe()
    app = make_app(
        CONTENT_DIR=str(content), LIBRARY_PROBE=probe, LIBRARY_THUMBNAILER=lambda *a: None, JOB_RUNNER="thread"
    )
    signup(app.test_client(), "alice")
    signup(app.test_client(), "bob")
    signup(app.test_client(), "carol")
    grant_to_user(app, "bob", "library.scan")
    grant_to_user(app, "carol", "library.scan")
    alice, bob, carol = new_client(app, "alice"), new_client(app, "bob"), new_client(app, "carol")

    # A first, complete scan; then remove a file so a full scan would mark it missing.
    alice.post("/library/scan")
    thread = next(t for t in threading.enumerate() if t.name.startswith("scan-"))
    thread.join(10)
    (content / "gone.mp4").unlink()
    put(content, "d.mp4")

    entered, release = threading.Event(), threading.Event()

    def hold(path):
        if path.name == "d.mp4":
            entered.set()
            assert release.wait(10)

    probe.during = hold
    bob.post("/library/scan")
    assert entered.wait(10)
    run_id = runs(app)[-1].id

    bob_page = bob.get("/library").data.decode()
    assert f'action="/library/scan/{run_id}/stop"' in bob_page and ">Stop scan</button>" in bob_page
    assert "Started by bob · Today" in bob_page
    # Another scanner can't stop bob's scan; an admin can.
    carol_page = carol.get("/library").data.decode()
    assert "Stop scan" not in carol_page and "Only bob or an admin can stop this scan" in carol_page
    assert ">Scanning…</button>" in carol_page and 'data-state="running"' in carol_page
    # The panel alone, as the page refreshes it while scanning.
    panel = carol.get("/library/scan/panel", headers={"X-Fragment": "1"}).data.decode()
    assert panel.lstrip().startswith("<div") and 'data-state="running"' in panel and "Now at" in panel
    assert f'data-done="/library?done={run_id}"' in panel
    assert carol.post(f"/library/scan/{run_id}/stop").status_code == 403
    alice_page = alice.get("/library").data.decode()
    assert ">Stop scan</button>" in alice_page and "can stop this scan" not in alice_page

    assert alice.post(f"/library/scan/{run_id}/stop").status_code == 302
    assert runs(app)[-1].state == "stopping"
    release.set()
    thread = next(t for t in threading.enumerate() if t.name == f"scan-{run_id}")
    thread.join(10)
    assert not thread.is_alive()

    run = runs(app)[-1]
    assert (run.state, run.active, run.stop_requested) == ("stopped", None, True)
    with app.app_context():
        db = get_db()
        statuses = dict(db.execute(select(MediaFile.path, MediaFile.status)).all())
    # d.mp4 was being probed when the stop came: it's written. gone.mp4 isn't marked missing.
    assert statuses["d.mp4"] == "ok" and statuses["gone.mp4"] == "ok"
    page = bob.get("/library").data.decode()
    assert "Stopped " in page and "may not have been checked or removed yet" in page
    assert 'data-state="idle"' in alice.get("/library/scan/panel").data.decode()
    assert "already ended" in bob.post(f"/library/scan/{run_id}/stop", follow_redirects=True).data.decode()


def test_stale_scans_are_interrupted(setup):
    with setup.app_context():
        run_id = new_run()
        with write_transaction() as db:
            db.get(ScanRun, run_id).heartbeat_at = utcnow() - timedelta(minutes=6)
    page = setup.bob.get("/library").data.decode()
    assert "Interrupted " in page and "server may have restarted" in page
    setup.bob.post("/library/scan")
    states = [r.state for r in runs(setup)]
    assert states == ["interrupted", "finished"]


def test_a_recent_heartbeat_keeps_the_scan_active(setup):
    with setup.app_context():
        run_id = new_run()
        with write_transaction() as db:
            db.get(ScanRun, run_id).heartbeat_at = utcnow() - timedelta(minutes=4)
    assert "Scanning…" in setup.bob.get("/library").data.decode()


def test_progress_is_written_with_each_batch(setup):
    seen = []

    def check(path):
        if path.name == "c.mp4":
            with Session(engine()) as read:
                seen.append(read.get(ScanRun, read.scalar(select(func.max(ScanRun.id)))).counts)

    setup.probe.during = check
    with setup.app_context():
        run_scan(setup.content, probe=setup.probe, batch_size=2)
    assert seen == [{"seen": 0, "added": 2, "updated": 0, "moved": 0, "unplayable": 0, "missing": 0}]
