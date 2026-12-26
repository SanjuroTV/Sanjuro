"""The JSON API, `/api/v1/` (blueprint `api`), for clients other than the web. It was first made for an Apple TV
app, since removed (docs/plans/2026-11-26-21-32-18-apple-tv.md).

Signed in with `Authorization: Bearer <token>` only: cookies are ignored here, and so is CSRF, since a web page
can't send the header. A token is an ordinary session (`auth/sessions.py`). Responses are what `web/pages/`
returns, so the API and the browse pages read the same rows the same way. Errors are JSON:
`{"error": code, "message"}`. The shapes are in docs/api.md.
"""

from . import about, auth, library, writes  # noqa: F401  (registers their routes)
