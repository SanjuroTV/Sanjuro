"""Is this Sanjuro, signing in for a token, picking who's watching, and signing out. There's no sign-up here:
accounts are made on the web, and so are profiles."""

from flask import g, jsonify, request, url_for

from ...auth import profiles as profile_rules
from ...auth import sessions
from ...auth.accounts import authenticate, label, record_login, rehashed
from ...db import get_db, write_transaction
from ...extensions import limiter
from ...models import Profile
from ..common import api_bp
from .common import API_VERSION, error


def profile_json(profile):
    """A profile as the app shows it: its picture's address (send the token with it, as with images), or None for
    its letter on its color."""
    picture = (
        url_for("browse.profile_picture", profile_id=profile.id, name=profile.picture) if profile.picture else None
    )
    return profile_rules.as_json(profile, picture)


@api_bp.get("/server")
def server():
    """No sign-in needed: what the app checks an address with. Anything else answering there isn't Sanjuro. `outage`:
    while an admin has taken it offline, `{"message", "since"}` (everything else answers `503 outage` but to admins);
    otherwise null. `setup`: whether the server is new and still to be set up in a browser (until then the
    rest of the API answers `503 setup`)."""
    from ... import outage, welcome

    switched = outage.current().admins
    found = None if switched is None else {"message": switched.message, "since": switched.since.isoformat() + "Z"}
    return jsonify(app="sanjuro", api=API_VERSION, outage=found, setup=welcome.unfinished() is not None)


@api_bp.post("/session")
@limiter.limit("10 per minute")
def sign_in():
    """`{"identifier", "password"}` (JSON or a form) → `{"token", "user": {"name", "email", "username"}, "profile"}`.

    `identifier` is the account's email: signing in takes nothing else. `name` is how the account is shown (its first
    profile's name); `username` is the same, kept for older clients.

    The token is a session like the web's, with its idle expiry; send it as `Authorization: Bearer <token>`.
    `profile` is who's watching: the account's profile when it has one, else null, and the app picks one
    (`GET /profiles`, `PUT /session/profile`) before anything else answers.
    """
    body = request.get_json(silent=True) if request.is_json else request.form
    if not hasattr(body, "get"):
        body = {}
    identifier, password = (body.get("identifier") or "").strip(), body.get("password") or ""
    if not identifier or not password:
        return error(400, "missing", "Enter your email and your password.")
    db = get_db()
    user = authenticate(db, identifier, password)
    if user is None:
        db.rollback()
        return error(401, "invalid", "Invalid email or password.")
    new_hash = rehashed(user.password_hash, password)
    user_id, email, name = user.id, user.email, label(db, user.id)
    db.rollback()
    with write_transaction() as writing:
        record_login(writing, user_id, new_hash)
        token = sessions.create_session(writing, user_id)
        chosen = writing.get(Profile, profile_rules.only_profile_id(writing, user_id) or 0)
        profile = profile_json(chosen) if chosen is not None else None
    return jsonify(token=token, user={"name": name, "email": email, "username": name}, profile=profile)


@api_bp.get("/profiles")
def profiles():
    """`{"profiles": [{"id", "name", "color", "picture"}], "current"}`: this account's profiles in their order, and
    the one this token is on (null before one is picked)."""
    if not g.principal.is_authenticated:
        return error(401, "signed_out")
    shown = profile_rules.of_account(get_db(), g.user.id)
    return jsonify(profiles=[profile_json(p) for p in shown], current=g.profile.id if g.profile else None)


@api_bp.put("/session/profile")
def choose_profile():
    """`{"profile": id}` → `{"profile"}`: watch as this profile with this token. Only the account's own."""
    if not g.principal.is_authenticated:
        return error(401, "signed_out")
    body = request.get_json(silent=True)
    wanted = body.get("profile") if isinstance(body, dict) else None
    if isinstance(wanted, bool) or not isinstance(wanted, int):
        return error(400, "bad_request", "profile is a profile's id.")
    db = get_db()
    profile = db.get(Profile, wanted)
    if profile is None or profile.account_id != g.user.id:
        return error(404)
    shown = profile_json(profile)
    db.rollback()
    with write_transaction() as writing:
        sessions.choose_profile(writing, sessions.token_hash(g.auth_token), wanted)
    return jsonify(profile=shown)


@api_bp.delete("/session")
def sign_out():
    """End the session this request's token belongs to. Signed out already is fine too."""
    token = g.get("auth_token")
    if token:
        get_db().rollback()
        with write_transaction() as writing:
            sessions.end_session(writing, token)
    return "", 204
