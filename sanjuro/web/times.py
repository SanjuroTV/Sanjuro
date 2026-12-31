"""Dates and times as the viewer reads them: in their own zone, from the `tz` cookie site.js sets on every page.

Times are stored as naive UTC. Every date or time a page shows goes through `local` (the `local` template filter),
never `strftime` on a stored value. Without the cookie (a browser's first page, before site.js has run, or a
browser without Intl time zones) times are shown in UTC and say so. See .cursor/rules/dates-and-times.mdc.
"""

import os
from datetime import UTC, datetime, time, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import g, has_request_context, request

TZ_COOKIE = "tz"
STYLES = {
    "date": "%Y-%m-%d",
    "time": "%H:%M",
    "seconds": "%H:%M:%S",
    "datetime": "%Y-%m-%d %H:%M",
    "datetime_seconds": "%Y-%m-%d %H:%M:%S",
}


def server_zone():
    """The server's own zone: `TZ` (which Docker's setup gives), else None, which `datetime` takes as the system's. The
    nightly work runs by the same one."""
    try:
        return ZoneInfo(os.environ["TZ"]) if os.environ.get("TZ") else None
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


def cookie_zone():
    """The viewer's zone from their browser, or None when it hasn't said (or said something unknown)."""
    if not has_request_context():
        return None
    if "viewer_zone" not in g:
        # site.js writes it with encodeURIComponent ("America%2FLos_Angeles"), and cookies aren't decoded for us.
        name = unquote(request.cookies.get(TZ_COOKIE) or "")
        try:
            g.viewer_zone = ZoneInfo(name) if name else None
        except (ZoneInfoNotFoundError, ValueError):
            g.viewer_zone = None
    return g.viewer_zone


def viewer_zone():
    """The viewer's zone for what isn't shown as a time (Home's greeting): the server's when the browser hasn't said."""
    return cookie_zone() or server_zone()


def shown_zone():
    """The zone dates and times are shown in: the viewer's, else UTC (and then they say so, and layout.html reads
    the page once more when the browser has set its zone)."""
    zone = cookie_zone()
    if zone is None and has_request_context():
        g.shown_utc = True
    return zone or UTC


def zone_suffix():
    """" UTC" after a time shown without the viewer's zone; nothing when it's theirs."""
    return "" if cookie_zone() is not None else " UTC"


def local(moment):
    """A stored time (naive UTC, aware, or ISO text) in the shown zone, or None."""
    if moment is None or moment == "":
        return None
    if isinstance(moment, str):
        try:
            moment = datetime.fromisoformat(moment.removesuffix("Z"))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(shown_zone())


def now():
    return datetime.now(UTC).astimezone(shown_zone())


def _relative(at):
    today = now().date()
    if at.date() == today:
        return f"Today {at:%H:%M}"
    if at.date() == today - timedelta(days=1):
        return f"Yesterday {at:%H:%M}"
    return f"{at:%b} {at.day} {at:%H:%M}"


def format_local(moment, style="datetime", never=""):
    """The `local` filter: `moment` in the viewer's zone. Styles: date, time, seconds, datetime, datetime_seconds,
    short ("Dec 5 14:05"), when ("Today 14:05", "Yesterday 14:05", else short). Times say UTC when the zone is
    unknown; dates alone don't."""
    at = local(moment)
    if at is None:
        return never
    if style == "date":
        return at.strftime(STYLES["date"])
    if style == "short":
        text = f"{at:%b} {at.day} {at:%H:%M}"
    elif style == "when":
        text = _relative(at)
    else:
        text = at.strftime(STYLES[style])
    return text + zone_suffix()


def server_clock(of_day, on=None):
    """A time of day in the server's zone (the nightly window, the featured rebuild) as the viewer's `HH:MM`."""
    day = on or datetime.now(server_zone()).date()
    at = datetime.combine(day, of_day if isinstance(of_day, time) else time(*of_day), server_zone())
    return f"{at.astimezone(shown_zone()):%H:%M}"


def window_text(schedule):
    """The nightly window (`schedule.window`, set in the server's zone) as the viewer's times."""
    start, end = schedule.window
    return f"{server_clock(start)}–{server_clock(end)}{zone_suffix()}"


def span(seconds):
    """`8 h 40 min`, `16 min`, `40 s`."""
    seconds = int(round(seconds or 0))
    if seconds < 60:
        return f"{seconds} s"
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours} h {minutes} min" if hours and minutes else f"{hours} h" if hours else f"{minutes} min"
