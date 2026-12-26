"""Preferences: the page where the profile watching sets its own (`GET /preferences`), and the one route that saves
any of its preferences on the web (`POST /preferences`): the page's form, and the player's switches (Autoplay
next, Skip intros, subtitles on or off). Only the watching profile's; another's means switching to it
(docs/plans/2026-12-11-18-35-04-profile-preferences.md).

Reads: the profile's preferences, `profile_prefs WHERE profile_id = ?`, once (`prefs.of`).
"""

from flask import g, jsonify, redirect, render_template, request, url_for

from ... import prefs
from ...auth.permissions import deny
from ...db import get_db
from ...library.subtitles import LANGUAGES
from ..common import browse_bp, viewer_required
from ..pages import writes
from ..util import saved, safe_next


def _page_prefs():
    return [pref for pref in prefs.definitions().values() if pref.page]


@browse_bp.get("/preferences")
@viewer_required
def preferences():
    if g.get("profile") is None:
        return deny()
    db = get_db()
    values = prefs.of(db, g.profile.id)
    shown = _page_prefs()
    device = prefs.device_languages(request.accept_languages)
    return render_template(
        "browse/preferences.html",
        core=[p for p in shown if p.owner == prefs.CORE and p != prefs.THEME],
        appearance=[prefs.THEME],
        plugins=[p for p in shown if p.owner != prefs.CORE],
        values=values,
        device_language=LANGUAGES.get(device[0]) if device else None,
        DEVICE=prefs.DEVICE,
    )


@browse_bp.post("/preferences")
@viewer_required
def save_preferences():
    """One preference (`key` and `value`, from the player; JSON back with `X-Fragment`), or the page's form (each
    preference the page shows, by key; saved as it changes, `data-autosave`, or with Save)."""
    if g.get("profile") is None:
        return deny()
    known = prefs.definitions()
    form = request.form
    if "key" in form:
        pref = known.get(form["key"])
        values = {form["key"]: pref.from_form(form.get("value", "")) if pref else form.get("value")}
    else:
        values = {p.key: p.from_form(form.getlist(p.key)[-1]) for p in _page_prefs() if p.key in form}
    done, errors = writes.save_prefs(values)
    if prefs.THEME.key in done:
        g.theme = done[prefs.THEME.key]  # remembered for the pages without a profile (web/theme.py)
    if request.headers.get("X-Fragment") == "1":
        return jsonify(values=done, errors=errors), (400 if errors and not done else 200)
    if "key" in form:
        # The switch beside Up next, posted without the player's script: back to the video.
        return redirect(safe_next(form.get("next")) or url_for("browse.preferences"))
    return saved(url_for("browse.preferences"), errors)
