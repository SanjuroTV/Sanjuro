from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, session, url_for

from ..db import get_db, write_transaction
from ..extensions import limiter
from ..settings import signup_enabled
from ..web.util import safe_next
from . import sessions
from .accounts import AccountError, AccountTaken, SignupClosed, authenticate, create_account, name_for, record_login, rehashed
from .forms import LoginForm, SignupForm

bp = Blueprint("auth", __name__)


def signed_in(user, destination, password=None):
    """Start a session, in a write transaction of its own. `password`: a sign-in, recorded on the account."""
    new_hash = rehashed(user.password_hash, password) if password is not None else None
    user_id = user.id
    get_db().rollback()
    with write_transaction() as db:
        if password is not None:
            record_login(db, user_id, new_hash)
        token = sessions.create_session(db, user_id)
    # Drop the pre-login CSRF token and flashes along with the old identity.
    session.clear()
    response = redirect(destination)
    sessions.set_cookie(response, token)
    return response


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    destination = safe_next(request.args.get("next")) or url_for("browse.home")
    if g.principal.is_authenticated:
        return redirect(destination)

    form = LoginForm()
    if form.validate_on_submit():
        db = get_db()
        user = authenticate(db, form.identifier.data, form.password.data)
        if user is not None:
            return signed_in(user, destination, form.password.data)
        db.rollback()
        form.form_errors.append("Invalid email or password.")
    db = get_db()
    signup_open = signup_enabled(db)
    db.rollback()
    return render_template("auth/login.html", form=form, signup_open=signup_open)


@bp.route("/signup", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def signup():
    """Everyone's but the first account: that one, the admin's, is made in the welcome flow alone (`create_admin`)."""
    if g.principal.is_authenticated:
        return redirect(url_for("browse.home"))

    db = get_db()
    enabled = signup_enabled(db)
    db.rollback()
    if not enabled:
        return _closed()

    form = SignupForm()
    if form.validate_on_submit():
        try:
            user = create_account(form.email.data, form.password.data, form.name.data)
        except SignupClosed:
            return _closed()
        except AccountTaken as taken:
            getattr(form, taken.field).errors.append(taken.message)
        except AccountError as why:
            form.email.errors.append(str(why))
        else:
            return signed_in(user, url_for("browse.home"))
    return render_template("auth/signup.html", form=form, signup_enabled=enabled)


@bp.get("/signup/name")
@limiter.limit("60 per minute")
def signup_name():
    """`?email=…&name=…` → `{"name", "free", "problem"}`: the first profile's name a new account would get (the typed
    one, else the email's user part) and whether it can be used. For the forms' preview: sign-up while it's open, and
    Library → Users → Add account for admins. One seek on `ux_profiles_name_all`."""
    db = get_db()
    allowed = signup_enabled(db) or g.principal.is_superuser
    if not allowed:
        return jsonify(error="closed"), 403
    name, problem = name_for(db, request.args.get("email", ""), request.args.get("name", ""))
    db.rollback()
    return jsonify(name=name, free=problem is None, problem=problem)


def _closed():
    status = 403 if request.method == "POST" else 200
    return render_template("auth/signup.html", form=None, signup_enabled=False, signup_open=False), status


@bp.post("/logout")
def logout():
    get_db().rollback()
    with write_transaction() as db:
        sessions.end_session(db, g.auth_token)
    session.clear()
    flash("You’ve signed out.", "success")
    response = redirect(url_for("auth.login"))
    sessions.clear_cookie(response)
    return response
