"""The theme a page is drawn in: System, Light or Dark (docs/plans/2026-12-19-19-00-00-menu-profiles-and-theme.md).

It's a preference of the profile watching (`core.theme`), set on the Preferences page. Pages with no profile to ask
(signing in, Who's watching?) use the last one shown in this browser, which the `theme` cookie remembers: `light` or
`dark`, and no cookie for System.

Reads: the profile's preferences, `profile_prefs WHERE profile_id = ?`, once per request (`prefs.of`).
"""

from flask import g, request
from sqlalchemy.exc import SQLAlchemyError

from .. import prefs
from ..db import get_db
from .common import browse_bp

COOKIE = "theme"
COOKIE_AGE = 60 * 60 * 24 * 365
SYSTEM = prefs.THEME.default


def _remembered():
    theme = request.cookies.get(COOKIE)
    return theme if theme in ("light", "dark") else SYSTEM


@browse_bp.app_template_global()
def page_theme():
    """`system`, `light` or `dark`, for the page being drawn."""
    if g.get("profile") is None:
        return _remembered()
    try:
        theme = prefs.value(get_db(), g.profile.id, prefs.THEME.key)
    except SQLAlchemyError:
        return _remembered()  # an error page about the database still has to be drawn
    g.theme = theme
    return theme


@browse_bp.after_app_request
def _remember(response):
    """Keep the cookie at the theme the profile was last shown in, or just chose."""
    theme = g.get("theme")
    if theme is None or theme == _remembered():
        return response
    if theme == SYSTEM:
        response.delete_cookie(COOKIE, samesite="Lax")
    else:
        response.set_cookie(COOKIE, theme, max_age=COOKIE_AGE, samesite="Lax", httponly=True)
    return response
