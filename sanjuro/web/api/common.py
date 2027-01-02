"""What the API's views share: JSON errors and the sign-in guard."""

from functools import wraps

from flask import g, jsonify
from werkzeug.exceptions import HTTPException

from ...auth.permissions import can
from ...extensions import csrf
from ..common import api_bp

API_VERSION = 1

csrf.exempt(api_bp)

MESSAGES = {
    400: "The request couldn't be read.",
    401: "Sign in first.",
    403: "Your account can't do that.",
    404: "There's nothing here.",
    405: "That method isn't allowed here.",
    429: "Too many attempts. Wait a minute and try again.",
    507: "There’s no free space left where Sanjuro keeps its data, so nothing can be saved.",
}


def error(status, code=None, message=None):
    """A JSON error response: `{"error": code, "message"}` with this status."""
    response = jsonify(error=code or str(status), message=message or MESSAGES.get(status, "Something went wrong."))
    response.status_code = status
    return response


@api_bp.errorhandler(HTTPException)
def _http_error(exc):
    return error(exc.code)


def viewer_required(view):
    """Signed in (401 without a token, or with one that has ended) and allowed to watch (403)."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.principal.is_authenticated:
            return error(401, "signed_out")
        if not can(g.principal, "video.view"):
            return error(403, "no_access")
        return view(*args, **kwargs)

    return wrapped
