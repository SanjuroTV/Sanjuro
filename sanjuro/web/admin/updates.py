"""Library → Updates: the version of Sanjuro that runs, the newest one with what's new in it, and the button that has the launcher install
it (`sanjuro/updating.py`). Superusers only.

Reads: files in the data folder; for what's in the way, the active backup and plugin runs, seeks on their `active` indexes."""

import re
import time
from datetime import UTC, date, datetime

from flask import flash, redirect, render_template, request, url_for
from markupsafe import Markup, escape

from ... import activity, helper, licenses, update_checks, updating
from ...db import get_db, write_transaction
from ..common import admin_bp, superuser_required
from ..util import saved
from .plugins import notes_parts

# The steps, as the launcher calls them (its `updating.py`): to come, happening, done, and how full the bar is as each begins. Sanjuro is
# away in those of AWAY, so the page brings them along (`updating.js`).
STEPS = (
    ("downloading", "Download Sanjuro", "Downloading Sanjuro…", "Sanjuro downloaded", 5),
    ("packages", "Download requirements", "Downloading requirements…", "Requirements downloaded", 25),
    ("trying", "Try the new version", "Trying the new version…", "New version tried", 75),
    ("switching", "Switch to the new version", "Switching to the new version…", "Switched", 85),
    ("confirming", "Make sure that it works", "Making sure that it works…", "It works", 92),
)
AWAY = ("switching", "confirming")
# How long the page says that it was just updated.
JUST_S = 24 * 3600
# An image this old lacks security fixes for what comes with it.
OLD_IMAGE_DAYS = 183


def _when(seconds):
    """Seconds since 1970 as this app keeps times: naive UTC."""
    return datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None) if seconds else None


def _notes(version):
    """What's new in a version, as `notes_parts` has it, with its bold words bold, and a line that goes on under a bullet part of it."""
    text = re.sub(r"\n[ \t]+(?![-*+] )(?=\S)", " ", updating.notes(version))
    marked = lambda line: Markup(re.sub("\x01(.+?)\x01", r"<b>\1</b>", str(escape(line))).replace("\x01", ""))  # noqa: E731, S704  (escaped)
    parts = notes_parts(text.replace("\x01", "").replace("**", "\x01"))
    return [(kind, [marked(line) for line in what] if kind == "list" else marked(what)) for kind, what in parts]


def _going(progress):
    """The steps of an update that's under way: `{"percent", "steps": [(state, text, detail)], "away"}`. A step that isn't in `STEPS`, of a
    newer launcher's, counts as the last."""
    at = next((i for i, step in enumerate(STEPS) if step[0] == progress.get("step")), len(STEPS) - 1)
    percent, detail = STEPS[at][4], str(progress.get("detail") or "")
    if counted := re.fullmatch(r"(\d+) of (\d+)", detail):
        following = STEPS[at + 1][4] if at + 1 < len(STEPS) else 100
        percent += (following - percent) * int(counted[1]) // max(1, int(counted[2]))
    same = STEPS[at][0] != "packages" and updating.same_requirements(progress.get("version"))
    steps = [
        ("done", "Requirements haven’t changed" if step == "packages" and same else done, "") if i < at else ("now", now, detail) if i == at else ("todo", todo, "Sanjuro is away" if step == "switching" else "")
        for i, (step, todo, now, done, _percent) in enumerate(STEPS)
    ]
    return {"percent": percent, "steps": steps, "away": STEPS[at][0] in AWAY}


def _in_the_way(said):
    """Why the newest release can't be installed now, or None: `{"kind": "image" | "launcher" | "system" | "room" | "busy", …}`.
    Without Docker it's the launcher that's too old, or the system, whose Python it is."""
    if not updating.fits(said):
        if not updating.launcher_package():
            return {"kind": "image"}
        if not updating.python_fits(said):
            return {"kind": "system"}
        there = helper.glance() if helper.present() else None
        return {"kind": "launcher", "computer": (there or {}).get("computer") or "server"}
    needs, free = updating.room()
    if free < needs:
        return {"kind": "room", "needs": needs, "free": free}
    if what := updating.busy():
        return {"kind": "busy", "what": what}
    return None


def _image():
    """The Docker image: its version, how old it is in words, and whether that's too old. None without one."""
    if (found := updating.image()) is None:
        return None
    version, built = found
    if built is None:
        return {"version": version, "age": "", "old": False}
    days = max(0, (date.today() - built).days)
    n, unit = (days, "day") if days < 14 else (days // 7, "week") if days < 60 else (days // 30, "month")
    return {"version": version, "age": f"{n} {unit}{'' if n == 1 else 's'}" if days else "a day", "old": days > OLD_IMAGE_DAYS}


@admin_bp.get("/admin/updates")
@superuser_required
def updates_page():
    now = updating.installed()
    if now is None:
        return render_template("admin/updates.html", own=True, version=licenses.version())
    said, offered, last, asked = updating.newest(), updating.offered(), updating.progress() or {}, updating.asked()
    going = _going(last) if last.get("state") == "running" else None
    failed = last if last.get("state") == "failed" and offered and last.get("version") == offered["version"] else None
    done = last.get("state") == "done" and last.get("version") == now and time.time() - last.get("at", 0) < JUST_S
    blocked = _in_the_way(offered) if offered and not going else None
    return render_template(
        "admin/updates.html",
        own=False,
        version=now,
        offered=offered,
        going=going,
        away={step: _going({"version": last.get("version"), "step": step}) for step in AWAY} if going else {},
        going_to=last.get("version"),
        failed=failed and {"why": updating.why(failed.get("why")), "back": failed.get("why") in updating.WENT_BACK, "at": _when(failed.get("at"))},
        done=_when(last.get("at")) if done else None,
        withdrawn=bool(said) and updating.number(said["version"]) < updating.number(now),
        checked=_when(asked.get("checked")),
        problem=asked.get("problem", ""),
        notes=_notes(offered["version"] if offered else now),
        blocked=blocked,
        left_behind=updating.plugins_left_behind(offered) if offered and not blocked else [],
        watching=activity.watching(),
        image=_image(),
        launcher=updating.launcher_package(),
        free=updating.room()[1],
        automatic=update_checks.automatic(get_db()),
        asking_to_install=bool(offered and not going and not blocked and request.args.get("install")),
    )


@admin_bp.post("/admin/updates/check")
@superuser_required
def check_updates():
    """Ask now: someone pressed the button, so this waits for the answer."""
    get_db().rollback()
    try:
        updating.check()
    except updating.CantUpdate:
        pass  # the page says why
    except OSError:
        flash("The answer couldn’t be saved. Is the disk full?")
    return redirect(url_for("admin.updates_page"))


@admin_bp.post("/admin/updates/automatic")
@superuser_required
def updates_automatic():
    get_db().rollback()
    with write_transaction() as db:
        update_checks.set_automatic(db, request.form.get("automatic") == "1")
    return saved(url_for("admin.updates_page"))


@admin_bp.post("/admin/updates/install")
@superuser_required
def install_update():
    """Ask the launcher for the release that was shown. What's in the way is said by the page."""
    offered = updating.offered()
    if offered is None or (request.form.get("version"), request.form.get("sha256")) != (offered["version"], offered["file"]["sha256"]):
        flash("There’s another version by now. Read what’s new in it, then update.")
    elif _in_the_way(offered) is None:
        try:
            updating.install(offered)
        except updating.CantUpdate as error:
            flash(str(error))
    get_db().rollback()
    return redirect(url_for("admin.updates_page"))
