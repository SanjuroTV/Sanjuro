"""No free space left in the data folder: pages can be read and videos watched, and what can't be saved says why."""

import errno
import shutil
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from sanjuro.auth import sessions
from sanjuro.db import engine
from sanjuro.library import scan, scanning, thumbs
from sanjuro.models import MediaFile, ScanRun, utcnow

from .test_scan import put
from .test_watch import full_scan, site  # noqa: F401


@pytest.fixture
def full(site, monkeypatch):  # noqa: F811
    """No folder can be made, and there's none for backups yet."""
    full_scan(site)
    shutil.rmtree(Path(site.config["DATA_DIR"]) / "backups", ignore_errors=True)

    def no_room(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "mkdir", no_room)
    return site


def test_pages_open_and_a_wide_still_falls_back(full, tmp_path):
    for address in ("/", "/library", "/admin/backup"):
        assert full.alice.get(address).status_code == 200, address
    assert thumbs.make_wide(tmp_path, 1, tmp_path / "film.mp4", 60) is False


def test_a_still_without_room_is_not_a_failed_try(site, monkeypatch):  # noqa: F811
    """FFmpeg only says that it failed. Counted as tries, three scans on a full disk would give up the picture for good."""
    site.config["LIBRARY_THUMBNAILER"] = None  # the real one
    put(site.content, "New.mp4")
    room = shutil.disk_usage(site.config["DATA_DIR"])
    monkeypatch.setattr(thumbs.probe, "make_thumbnail", lambda *_args, **_kwargs: False)
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "disk_usage", lambda _folder: room._replace(free=0))
        for _ in range(scan.STILL_TRIES + 1):
            full_scan(site)
    with site.app_context(), Session(engine()) as db:
        run = db.scalars(select(ScanRun).order_by(ScanRun.id.desc())).first()
        assert run.state == "failed" and "no free space left" in run.error
        assert not any("still_tries" in (probed or {}) for probed in db.scalars(select(MediaFile.probe)))


def test_everyone_stays_signed_in(site, monkeypatch):  # noqa: F811
    """A page notes now and then when the session was last used. Without room for that it's shown all the same."""
    later = utcnow() + sessions.TOUCH_INTERVAL + timedelta(minutes=1)
    monkeypatch.setattr(sessions, "utcnow", lambda: later)

    def renewed(answer):
        return any(cookie.startswith(site.config["AUTH_COOKIE_NAME"] + "=") for cookie in answer.headers.getlist("Set-Cookie"))

    @contextmanager
    def no_room():
        raise OperationalError("UPDATE", {}, Exception("database or disk is full"))
        yield

    with monkeypatch.context() as patch:
        patch.setattr(sessions, "write_transaction", no_room)
        answer = site.alice.get("/library")
        assert answer.status_code == 200 and not renewed(answer)
    assert renewed(site.alice.get("/library"))


def test_what_cannot_be_saved_says_why(site, monkeypatch):  # noqa: F811
    def claim(*_args):
        raise OperationalError("INSERT", {}, Exception("database or disk is full"))

    monkeypatch.setattr(scanning.runs, "claim", claim)
    page = site.bob.post("/library/scan")
    assert page.status_code == 507 and "no free space left" in page.data.decode() and "Videos can still be watched" in page.data.decode()


def test_the_api_says_why_too(site):  # noqa: F811
    with site.test_request_context("/api/v1/videos/x"):
        response = site.make_response(site.handle_user_exception(OSError(errno.ENOSPC, "No space left on device")))
    assert response.status_code == 507 and response.json["error"] == "507" and "no free space" in response.json["message"]


def test_other_errors_stay_what_they_are(site):  # noqa: F811
    with site.test_request_context("/library"), pytest.raises(OSError, match="broken"):
        site.handle_user_exception(OSError(errno.EIO, "broken"))


def test_a_scan_says_why_it_ended(site, monkeypatch):  # noqa: F811
    def no_room(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    full_scan(site)
    put(site.content, "New.mp4")
    monkeypatch.setattr(scan, "_record", no_room)
    with site.app_context():
        scanning.start(site, None)
        with Session(engine()) as db:
            run = db.scalars(select(ScanRun).order_by(ScanRun.id.desc())).first()
            assert run.state == "failed" and run.error == "There’s no free space left where Sanjuro keeps its data."
            assert db.scalar(text("SELECT count(*) FROM videos")) == 3
