import hashlib
import secrets
from datetime import timedelta

from flask import current_app, request
from sqlalchemy import bindparam, delete, select, text, update

from .. import full_disk
from ..db import write_transaction
from ..models import AuthSession, utcnow
from .profiles import only_profile_id

# How stale last_seen_at may get before a request refreshes it; avoids a write
# on every request, such as each chunk of a video.
TOUCH_INTERVAL = timedelta(minutes=5)


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def token_hash(token):
    """A session token's key in the sessions table (signed video addresses name their session by it)."""
    return _hash(token)


def _idle():
    return timedelta(days=current_app.config["SESSION_IDLE_DAYS"])


def create_session(db, user_id):
    """Start a session for this user in the caller's write transaction, and return the token for the cookie.

    An account with one profile starts on it; with more, the session has none until someone picks (Who's watching?).
    """
    token = secrets.token_urlsafe(32)
    now = utcnow()
    db.execute(delete(AuthSession).where(AuthSession.expires_at < now))
    db.add(
        AuthSession(
            token_hash=_hash(token),
            user_id=user_id,
            profile_id=only_profile_id(db, user_id),
            created_at=now,
            last_seen_at=now,
            expires_at=now + _idle(),
            ip=request.remote_addr,
            user_agent=(request.user_agent.string or "")[:512] or None,
        )
    )
    return token


def load_session(db, token):
    """Look up the live session for `token` in the request's read session.

    Returns `(session, refreshed)`; `refreshed` means the expiry moved and the
    cookie should be sent again. `session` is None if there's no live session.
    Ending or refreshing it is a primary-key write in a write transaction of its
    own: the read session's transaction can't become a writer safely.
    """
    if not token:
        return None, False
    token_hash = _hash(token)
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == token_hash))
    if session is None:
        return None, False
    now = utcnow()
    if session.expires_at <= now:
        with full_disk.without_it(), write_transaction() as writing:
            writing.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash))
        return None, False
    if now - session.last_seen_at < TOUCH_INTERVAL:
        return session, False
    expires = now + _idle()
    with full_disk.without_it(), write_transaction() as writing:
        writing.execute(
            update(AuthSession).where(AuthSession.token_hash == token_hash).values(last_seen_at=now, expires_at=expires)
        )
        return session, True
    return session, False  # until it runs out, it's as good as it was


def bearer_token():
    """The token an `Authorization: Bearer <token>` header carries (the API and its media requests), or None."""
    scheme, _, token = (request.headers.get("Authorization") or "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def choose_profile(db, token_hash, profile_id):
    """Put this session on a profile (or none): a primary-key write. The caller checks the profile is the account's."""
    db.execute(update(AuthSession).where(AuthSession.token_hash == token_hash).values(profile_id=profile_id))


def end_session(db, token):
    if token:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == _hash(token)))


def end_all_sessions(db, user_id):
    db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))


def set_cookie(response, token):
    config = current_app.config
    response.set_cookie(
        config["AUTH_COOKIE_NAME"],
        token,
        max_age=int(_idle().total_seconds()),
        httponly=True,
        secure=config["SESSION_COOKIE_SECURE"],
        samesite="Lax",
    )


def clear_cookie(response):
    config = current_app.config
    response.delete_cookie(
        config["AUTH_COOKIE_NAME"],
        httponly=True,
        secure=config["SESSION_COOKIE_SECURE"],
        samesite="Lax",
    )


def live_sessions_of(db, user_ids):
    """`{user_id: live sessions}`, newest first (the devices on Users and on your account): `ix_sessions_user_id`, one statement."""
    found = {user_id: [] for user_id in user_ids}
    if user_ids:
        now = utcnow()
        # Pinned to the index: on a small table SQLite would otherwise read every session.
        # (SQLAlchemy doesn't render index hints for SQLite, hence the SQL.)
        columns = AuthSession.__table__.c
        query = text(
            "SELECT token_hash, user_id, profile_id, created_at, last_seen_at, expires_at, ip, user_agent "
            "FROM sessions INDEXED BY ix_sessions_user_id WHERE user_id IN :ids"
        ).bindparams(bindparam("ids", expanding=True))
        query = query.columns(columns.token_hash, columns.user_id, columns.profile_id, columns.created_at,
                              columns.last_seen_at, columns.expires_at, columns.ip, columns.user_agent)  # fmt: skip
        for session in db.execute(query, {"ids": list(user_ids)}):
            if session.expires_at > now:
                found[session.user_id].append(session)
        for sessions in found.values():
            sessions.sort(key=lambda s: s.last_seen_at, reverse=True)
    return found


def current_token_hash():
    """The hash of this request's session token, or None."""
    token = request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])
    return _hash(token) if token else None


def end_other_sessions(db, user_id):
    """End every session of this person but the one making this request."""
    current = current_token_hash()
    query = delete(AuthSession).where(AuthSession.user_id == user_id)
    if current:
        query = query.where(AuthSession.token_hash != current)
    db.execute(query)
