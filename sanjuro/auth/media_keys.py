"""Signed video addresses, for players that can't send the sign-in cookie: AirPlay hands the Apple TV the
video's address and it fetches the file itself.

A key names one video, the session that made it (by its token's hash, which is the sessions table's key) and when
it ends. It works while that session lives and its account may watch, so signing out or losing `video.view` ends
it too. It lasts six hours, or the rest of the video plus two hours when that's longer, so a long film paused for a
while still plays to the end. Checking one is four primary-key seeks: the session, its user and profile, and the
user's permissions (`load_principal`).
"""

import time
from datetime import timedelta

from flask import current_app
from itsdangerous import BadSignature, URLSafeSerializer

from ..models import AuthSession, utcnow
from .permissions import can, load_principal
from .sessions import token_hash

SALT = "sanjuro.media-key"
LEAST = timedelta(hours=6)
SLACK = timedelta(hours=2)


def _serializer():
    return URLSafeSerializer(current_app.config["SECRET_KEY"], salt=SALT)


def lifetime(duration_s, start_s):
    """Six hours, or the part of the video still to play plus two hours, whichever is longer."""
    left = max(0, (duration_s or 0) - (start_s or 0))
    return max(LEAST, timedelta(seconds=left) + SLACK)


def make(video_id, token, duration_s=None, start_s=0):
    """A key for this video and the session whose token is `token`."""
    ends = time.time() + lifetime(duration_s, start_s).total_seconds()
    return _serializer().dumps([int(video_id), int(ends), token_hash(token)])


def viewer(db, key, video_id):
    """Whose `key` opens this video now, as a Principal, or None when it doesn't: it has to be signed here, for this
    video, not ended, its session alive, and its account allowed to watch."""
    if not key:
        return None
    try:
        found_id, ends, hashed = _serializer().loads(key)
    except (BadSignature, ValueError, TypeError):
        return None
    if found_id != int(video_id) or not isinstance(ends, int) or ends <= time.time():
        return None
    session = db.get(AuthSession, hashed) if isinstance(hashed, str) else None
    if session is None or session.expires_at <= utcnow():
        return None
    principal = load_principal(db, session.user, session.profile)
    return principal if principal.is_authenticated and can(principal, "video.view") else None
