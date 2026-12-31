"""Dates and times are shown in the viewer's zone (web/times.py, .cursor/rules/dates-and-times.mdc)."""

import os
import re
import time as clock
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from sanjuro.db import write_transaction
from sanjuro.models import User
from sanjuro.web import times

from .conftest import new_client, signup

TEMPLATES = Path(__file__).resolve().parent.parent / "sanjuro" / "templates"


@pytest.fixture
def site(make_app):
    app = make_app()
    signup(app.test_client(), "alice")  # the first account: admin
    app.alice = new_client(app, "alice")
    return app


def test_local_uses_the_viewers_zone_and_says_utc_without_one(app):
    moment = datetime(2026, 12, 6, 3, 5)  # naive UTC, as stored
    with app.test_request_context(headers={"Cookie": "tz=America%2FLos_Angeles"}):
        assert times.format_local(moment) == "2026-12-05 19:05"
        assert times.format_local(moment, "date") == "2026-12-05"
        assert times.format_local(moment, "time") == "19:05"
        assert times.format_local(moment, "seconds") == "19:05:00"
        assert times.format_local(moment, "short") == "Dec 5 19:05"
        assert times.format_local("2026-12-06T03:05:00Z") == "2026-12-05 19:05"  # a backup's manifest
        assert times.format_local(moment.replace(tzinfo=UTC)) == "2026-12-05 19:05"
        assert times.format_local(None, never="Never") == "Never"
    with app.test_request_context():
        assert times.format_local(moment) == "2026-12-06 03:05 UTC"
        assert times.format_local(moment, "date") == "2026-12-06"  # a date alone doesn't say
    with app.test_request_context(headers={"Cookie": "tz=Not%2FAZone"}):
        assert times.format_local(moment, "time") == "03:05 UTC"


def test_when_says_today_and_yesterday_by_the_viewers_day(app):
    with app.test_request_context(headers={"Cookie": "tz=Asia%2FTokyo"}):
        now = datetime.now(UTC).replace(tzinfo=None)
        assert times.format_local(now, "when").startswith("Today ")
        assert times.format_local(now - timedelta(days=1), "when").startswith("Yesterday ")
        assert "UTC" not in times.format_local(now, "when")


def test_server_clock_converts_a_server_time_of_day(app, monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    day = datetime(2026, 12, 6).date()
    with app.test_request_context(headers={"Cookie": "tz=America%2FNew_York"}):
        assert times.server_clock(time(4, 0), on=day) == "07:00"
    with app.test_request_context():
        assert times.server_clock(time(4, 0), on=day) == "12:00" and times.zone_suffix() == " UTC"


@pytest.fixture
def system_zone(monkeypatch):
    """The system's own zone is Tokyo's, and no `TZ` names it: what the C library knows, but `os.environ` doesn't."""
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "Asia/Tokyo")
        clock.tzset()
        patch.setattr(times.os, "environ", {k: v for k, v in os.environ.items() if k != "TZ"})
        yield
    clock.tzset()


def test_server_clock_uses_the_systems_zone_without_tz(app, system_zone):
    """A server that isn't in Docker has no `TZ`, and its nightly work runs by the system's zone."""
    day = datetime(2026, 12, 6).date()
    with app.test_request_context(headers={"Cookie": "tz=America%2FNew_York"}):
        assert times.server_clock(time(2, 0), on=day) == "12:00"
    with app.test_request_context():
        assert times.server_clock(time(2, 0), on=day) == "17:00"
        assert datetime.now(UTC).astimezone(times.viewer_zone()).utcoffset() == timedelta(hours=9)


def test_users_page_shows_the_viewers_time(site):
    with site.app_context(), write_transaction() as db:
        alice = db.query(User).filter_by(email="alice@example.com").one()
        alice.last_login_at = datetime(2026, 12, 6, 3, 5)
        alice.created_at = datetime(2026, 12, 6, 3, 5)
    site.alice.set_cookie("tz", "America%2FLos_Angeles")
    page = site.alice.get("/admin/users", follow_redirects=True).data.decode()
    assert "2026-12-05 19:05" in page and "2026-12-05" in page
    assert "UTC" not in page and "location.reload()" not in page
    site.alice.delete_cookie("tz")
    page = site.alice.get("/admin/users", follow_redirects=True).data.decode()
    assert "2026-12-06 03:05 UTC" in page
    assert "location.reload()" in page  # read once more when site.js has set the zone


def test_templates_format_times_only_through_local():
    """No template formats a stored time itself, or names UTC except where a design says so."""
    allowed_utc = {
        "admin/metadata.html",  # "counted per day (UTC)": the providers' budget day
        "layout.html",  # the reload when a page had to show UTC
    }
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text()
        name = path.relative_to(TEMPLATES).as_posix()
        assert "strftime" not in text, name
        if name not in allowed_utc:
            assert not re.search(r"\bUTC\b", text), name
