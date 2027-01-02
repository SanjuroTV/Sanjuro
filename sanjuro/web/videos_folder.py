"""Choosing the folder with the videos, on servers that have a helper for it (`sanjuro.helper`;
docs/plans/2026-12-31-18-40-00-videos-folder.md). Elsewhere these addresses don't exist.

One set of pages, in Welcome's look: the places there are (`choose`), mounting a drive (`mount`), and the folders in a place (`folders`).
**Welcome** has them right after the admin account or a restore, and goes no further without a folder; **Library → Videos folder**
(`videos_folder`) opens them later. The time zone is here too, as the helper sets it.

Admins only. Reads nothing from the database but how far the setup is; what's there comes from the helper each time.
"""

import hashlib
import json
from datetime import timedelta
from functools import wraps
from zoneinfo import available_timezones

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for

from .. import helper, welcome
from ..db import get_db
from ..library import scanning
from ..models import utcnow
from . import times
from .common import manage_bp, superuser_required, welcome_bp

# What a system has when nobody chose a zone.
NO_ZONE = (None, "UTC", "Etc/UTC", "Etc/UCT", "Etc/GMT", "GMT")
CONTINENTS = ("Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific")


def helped(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not helper.present():
            abort(404)
        return view(*args, **kwargs)

    return superuser_required(wrapped)


def _setting_up():
    """Which setup this is a step of: `welcome.NEW`, `welcome.RESTORE`, or None later on."""
    found = welcome.pending(get_db())
    get_db().rollback()
    return found["kind"] if found else None


def first():
    """In the setup: where to go when no folder is chosen yet, else None."""
    return None if helper.folder_chosen() else redirect(url_for("welcome.videos"))


@welcome_bp.app_template_filter("room")
def room(size):
    """A drive's size as it's sold: "4 TB", "983 GB", "9.8 GB"."""
    size, unit = float(size or 0) / 1e6, "MB"
    for larger in ("GB", "TB"):
        if size >= 999.5:
            size, unit = size / 1000, larger
    return f"{size:.0f} {unit}" if size >= 99.95 or f"{size:.1f}".endswith(".0") else f"{size:.1f} {unit}"


def name_of(place):
    """What to call it: the drive's own name, or what it is."""
    if place.get("name"):
        return place["name"]
    if place.get("kind") in ("elsewhere", "other"):
        return place["at"].rsplit("/", 1)[-1] or place["at"]
    return "USB drive" if place.get("usb") else "Drive"


def _page(template, status=200, **more):
    return render_template(f"welcome/videos_{template}.html", setup=_setting_up(), name_of=name_of, **more), status


def _said(there):
    """A few letters that change when what's shown does, for the page to load itself again (`welcome.js`)."""
    kept = [[p.get(key) for key in ("id", "name", "problem", "at")] for group in ("mounted", "not_mounted") for p in there[group]]
    return hashlib.sha256(json.dumps([kept, there.get("power") == "low"]).encode()).hexdigest()[:12]


def _trouble(why, *, place="", name="", at="", computer="server", again=None):
    """A page that says why something wasn't done."""
    if why == "gone":
        there = helper.glance() or {}
        chosen = there.get("chosen") or {}
        return _page("gone", 404, name=name or chosen.get("name") or "", drive=place.startswith("drive:"), low=there.get("power") == "low",
                     computer=there.get("computer") or computer)  # fmt: skip
    return _page("trouble", 409, why=why, place=place, name=name, at=at, computer=computer, again=again or url_for("welcome.videos"))


@welcome_bp.get("/videos-folder")
@helped
def videos():
    """The places there are: what's mounted, the drives that aren't, and the card."""
    try:
        there = helper.places()
    except helper.Problem as problem:
        return _trouble(problem.why)
    usable = there["mounted"] or [d for d in there["not_mounted"] if d["id"]]
    return _page("places", there=there, live=_said(there), usable=usable)


def _found(there, place):
    if not place:
        return None  # drives that can't be mounted have no ID either
    return next((p for group in ("mounted", "not_mounted") for p in there[group] if p["id"] == place), None)


@welcome_bp.route("/videos-folder/mount", methods=["GET", "POST"])
@helped
def mount():
    """Mount a drive: read-only, unless that's unchecked."""
    place = request.values.get("place", "")
    computer, name = "server", ""
    try:
        there = helper.places()
        drive = _found(there, place)
        if drive is None:
            return _trouble("gone", place=place)
        computer, name = there["computer"], name_of(drive)
        if drive in there["mounted"]:
            return redirect(url_for("welcome.folders", place=place))
        if request.method == "GET":
            if drive["problem"]:
                return _trouble(drive["problem"], place=place, name=name, computer=computer)
            return _page("mount", drive=drive, computer=computer)
        read_only = request.form.get("read_only") == "1" or drive["only_read"]
        helper.ask("mount", within=helper.SLOW_S, place=place, read_only=read_only)
    except helper.Problem as problem:
        if problem.why in ("gone", "away"):
            return _trouble(problem.why, place=place)
        return _trouble(problem.why, place=place, name=name, computer=computer, again=url_for("welcome.mount", place=place))
    return redirect(url_for("welcome.folders", place=place))


@welcome_bp.route("/videos-folder/in", methods=["GET", "POST"])
@helped
def folders():
    """The folders in a place, or in one of its folders, to use one of them."""
    place = request.values.get("place", "")
    # What's chosen on the page (`use`) is the folder shown or one in it.
    folder = request.form.get("use", "") if request.method == "POST" else request.args.get("folder", "")
    at = f"/{folder}" if place == "card" else ""
    computer = "server"
    try:
        there = helper.places()
        computer = there["computer"]
        shown = _found(there, place) if place != "card" else there["card"]
        if shown is None or "at" in shown and shown not in there["mounted"]:
            return _trouble("gone", place=place)
        if place != "card":
            at = shown["at"] + (f"/{folder}" if folder else "")
        if request.method == "POST":
            helper.ask("use", within=helper.SLOW_S, place=place, folder=folder)
            current_app.extensions[helper.CHOSEN] = True
            return _chosen(there)
        inside = helper.ask("folders", place=place, folder=folder)
    except helper.Problem as problem:
        return _trouble(problem.why, place=place, at=at, computer=computer, again=url_for("welcome.folders", place=place, folder=folder.rpartition("/")[0]))
    if place == "card":
        name = "the memory card" if shown["kind"] == "card" else f"the {computer}"
    else:
        name = name_of(shown)
    return _page("folders", place=place, folder=folder, inside=inside, name=name, shown=shown, computer=computer)


def _chosen(there):
    """A folder is chosen: go on with the setup, or look through it."""
    setup = _setting_up()
    if setup is not None and there["zone"] in NO_ZONE:
        # Nobody said where this server is, so it's taken to be where its admin is. The setup's last page says so.
        zone = getattr(times.cookie_zone(), "key", None)
        if zone and zone not in NO_ZONE:
            try:
                helper.set_zone(zone)
            except helper.Problem as problem:
                current_app.logger.warning("The time zone wasn't set (%s)", problem.why)
    if setup == welcome.NEW:
        return redirect(url_for("welcome.after"))
    found = _scan()
    if setup == welcome.RESTORE:
        return redirect(url_for("welcome.recap"))
    flash("Sanjuro is looking through the folder now." if found else "Sanjuro looks through the folder at the next scan.")
    return redirect(url_for("manage.videos_folder"))


def _scan():
    try:
        scanning.start(current_app._get_current_object(), g.user.id)
    except scanning.ScanError as error:
        current_app.logger.warning("The scan of the chosen folder didn't start: %s", error)
        return False
    return True


# --- The time zone ------------------------------------------------------------------------------------------------


def city(zone):
    return (zone or "UTC").rsplit("/", 1)[-1].replace("_", " ")


def zone_shown(there):
    """The server's zone for the setup's last page, by its city, or None without a helper."""
    return city(there.get("zone")) if there else None


@welcome_bp.route("/welcome/time-zone", methods=["GET", "POST"])
@helped
def zone():
    if _setting_up() is None:
        return redirect(url_for("browse.home"))
    error = None
    if request.method == "POST":
        try:
            helper.set_zone(request.form.get("zone", ""))
            return redirect(url_for("welcome.after"))
        except helper.Problem as problem:
            error = "Choose a city from the list." if problem.why == "unknown-zone" else "The time zone couldn’t be changed. Try again."
    now = (helper.glance() or {}).get("zone")
    groups = {}
    for each in sorted(available_timezones(), key=city):
        continent, _, rest = each.partition("/")
        if rest and continent in CONTINENTS:
            groups.setdefault(continent, []).append((each, city(each)))
    known = any(now == each for cities in groups.values() for each, _name in cities)
    return render_template("welcome/time_zone.html", groups=sorted(groups.items()), now=now, known=known, error=error), 400 if error else 200


# --- Library → Videos folder --------------------------------------------------------------------------------------


@manage_bp.get("/library/videos-folder")
@helped
def videos_folder():
    """The folder that's used, and whether its drive is read-only."""
    try:
        there = helper.places()
    except helper.Problem:
        there = None
    chosen = there["chosen"] if there else None
    drive = _found(there, chosen["place"]) if chosen and chosen["place"] != "card" else None
    return render_template(
        "admin/videos_folder.html", there=there, chosen=chosen, drive=drive, name_of=name_of,
        away=helper.whats_away(chosen) if chosen and not chosen["available"] else None,
    )  # fmt: skip


WHY_NOT = {
    "busy": "Something is still using the drive, so nothing was changed. Try again when nobody is watching or copying.",
    "only-read": "This drive can only be read.",
    "gone": "The drive isn’t connected, so nothing was changed.",
}


@manage_bp.get("/library/videos-folder/away")
@helped
def videos_folder_away():
    """204 once the chosen folder is there again: Overview's notice then goes (away.js)."""
    there = helper.glance()
    chosen = there["chosen"] if there else None
    return ("", 204) if chosen and chosen["available"] else ("", 200)


@manage_bp.post("/library/videos-folder/read-only")
@helped
def videos_read_only():
    """Mount the drive the other way."""
    on = request.form.get("read_only") == "1"
    try:
        helper.ask("mount", within=helper.SLOW_S, place=request.form.get("place", ""), read_only=on)
        flash("The drive is read-only now." if on else "The drive can be written to now.")
    except helper.Problem as problem:
        flash(WHY_NOT.get(problem.why, "That didn’t work, so nothing was changed. Try again."))
    return redirect(url_for("manage.videos_folder"))


def notices(there, last_backup, account_made):
    """What Overview says needs doing, of `off` (with its sentence), `weak` and `backup`."""
    if not there:
        return []
    found = []
    chosen = there["chosen"]
    if chosen and not chosen["available"]:
        found.append(("off", helper.whats_away(chosen)))
    if there["power"] == "low":
        found.append(("weak", None))
    month = utcnow() - timedelta(days=30)
    if account_made < month and (last_backup is None or last_backup < month):
        found.append(("backup", None))
    return found
