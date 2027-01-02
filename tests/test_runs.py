"""The shared machinery of background runs (`sanjuro.runs`): slots, waiting on each other, heartbeats, reaping."""

import subprocess
import sys
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from sanjuro import runs
from sanjuro.db import engine, write_transaction
from sanjuro.library import edits
from sanjuro.library.scan import _Run
from sanjuro.models import BackupRun, EditRun, ScanRun, utcnow


def add(model, **values):
    with write_transaction() as db:
        run = model(state="running", active=1, heartbeat_at=utcnow(), **values)
        db.add(run)
        db.flush()
        return run.id


def get(model, run_id):
    with Session(engine()) as read:
        return read.get(model, run_id)


EDIT = {"summary": "", "plan": {}, "total": 1, "done": 0, "changed": 0}


def test_a_restore_waits_for_scans_and_edits_and_they_for_it(app):
    with app.app_context():
        scan_id = add(ScanRun, counts={})
        with pytest.raises(runs.Busy, match="scan is running"):
            runs.claim("restore", "busy", {"kind": "restore", "steps": []})
        with write_transaction() as db:
            runs.end(db.get(ScanRun, scan_id), "finished")
        edit_id = add(EditRun, **EDIT)
        with pytest.raises(runs.Busy, match="edit to many videos is running"):
            runs.claim("restore", "busy", {"kind": "restore", "steps": []})
        with write_transaction() as db:
            runs.end(db.get(EditRun, edit_id), "finished")
        restore_id = runs.claim("restore", "busy", {"kind": "restore", "steps": []})
        with pytest.raises(runs.Busy, match="backup is being restored"):
            runs.claim("scan", "busy", {"counts": {}})
        with pytest.raises(runs.Busy, match="backup is being restored"):
            runs.claim("edit", "busy", EDIT)
        # A second run of the same table is told its own reason.
        with pytest.raises(runs.Busy, match="^busy$"):
            runs.claim("export", "busy", {"kind": "export", "steps": []})
        assert get(BackupRun, restore_id).active == 1


def test_scans_and_edits_run_side_by_side(app):
    with app.app_context():
        add(ScanRun, counts={})
        assert runs.claim("edit", "busy", EDIT)


def test_a_dead_run_is_reaped_before_a_claim_waits_on_it(app):
    with app.app_context():
        scan_id = add(ScanRun, counts={})
        with write_transaction() as db:
            db.get(ScanRun, scan_id).heartbeat_at = utcnow() - runs.STALE_AFTER - timedelta(seconds=1)
        assert runs.claim("restore", "busy", {"kind": "restore", "steps": []})
        reaped = get(ScanRun, scan_id)
        assert (reaped.state, reaped.active) == ("interrupted", None) and "starts again by itself" in reaped.error
        assert reaped.video_id_after == 0


def test_a_beat_keeps_only_an_active_run_alive(app):
    with app.app_context():
        old = utcnow() - timedelta(minutes=4)
        live = add(EditRun, **EDIT)
        with write_transaction() as db:
            db.get(EditRun, live).heartbeat_at = old
        runs.beat(EditRun, live)
        assert get(EditRun, live).heartbeat_at > old
        with write_transaction() as db:
            run = db.get(EditRun, live)
            assert runs.end(run, "finished") and not runs.end(run, "failed")
            run.heartbeat_at = old
        runs.beat(EditRun, live)
        assert get(EditRun, live).heartbeat_at == old


def test_a_reaped_scan_stops_itself(app):
    with app.app_context():
        scan_id = add(ScanRun, counts={})
        run = _Run(scan_id, utcnow)
        assert not run.stop_requested()
        with write_transaction() as db:
            db.get(ScanRun, scan_id).heartbeat_at = utcnow() - runs.STALE_AFTER - timedelta(seconds=1)
        runs.reap_stale(ScanRun)
        assert run.stop_requested()


def test_a_thread_run_beats_while_its_work_is_slow(make_app, monkeypatch):
    import threading

    monkeypatch.setattr(runs, "HEARTBEAT_EVERY_S", 0.01)
    app = make_app()
    release, beaten = threading.Event(), threading.Event()
    with app.app_context():
        run_id = add(EditRun, **EDIT)
        with write_transaction() as db:
            db.get(EditRun, run_id).heartbeat_at = utcnow() - timedelta(minutes=4)
        real_beat = runs.beat

        def beat(model, number):
            real_beat(model, number)
            beaten.set()

        monkeypatch.setattr(runs, "beat", beat)
        monkeypatch.setitem(runs._WORK, "edit", lambda app, run_id: release.wait(5))
        runs.launch("edit", run_id)
        assert beaten.wait(5)
        release.set()
        assert get(EditRun, run_id).heartbeat_at > utcnow() - timedelta(minutes=1)


def test_work_that_raises_ends_its_run_as_failed(make_app, monkeypatch):
    app = make_app(JOB_RUNNER="inline")

    def broken(app, run_id, what):
        raise ValueError(what)

    monkeypatch.setitem(runs._WORK, "edit", broken)
    with app.app_context():
        run_id = runs.claim("edit", "busy", EDIT)
        with pytest.raises(ValueError):
            runs.launch("edit", run_id, what="boom")
        run = get(EditRun, run_id)
        assert (run.state, run.active, run.error) == ("failed", None, "ValueError: boom")


def test_every_kind_of_run_has_its_work(app):
    assert set(runs._WORK) == set(runs.MODELS)


def test_every_kind_of_edit_is_known_once_the_app_is_made():
    # In a process of its own: here, other tests have imported everything.
    code = "from sanjuro import create_app; create_app({'SECRET_KEY': 'x', 'TESTING': True, 'DATABASE_URL': 'sqlite://'}); "
    code += "from sanjuro.library import edits; print(sorted(edits.JOBS))"
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert found.stdout.strip() == "['change', 'collection_add', 'genre', 'undo']", found.stderr


def test_an_unknown_kind_of_edit_says_why_it_stopped(make_app):
    app = make_app(JOB_RUNNER="inline")
    with app.app_context():
        run_id = edits.start_job("sideways", None, "Something", {}, 1, "/")
        run = get(EditRun, run_id)
        assert run.state == "failed" and "doesn’t know how to do this kind of edit (sideways)" in run.error
