"""Your account: your name and email, your password, the devices you're signed in on (and who's watching on each),
and your profiles. A profile's preferences are on its Preferences page (`preferences.py`).

Everyone signed in, whatever their role. Other people's accounts are in Library → Users.
"""

from flask import abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

from ...auth import accounts, permissions
from ...auth import profiles as profile_rules
from ...auth.accounts import AccountError, device_name
from ...auth.passwords import hash_password, verify_password
from ...auth.permissions import deny
from ...auth.sessions import current_token_hash, end_other_sessions, live_sessions_of
from ...db import get_db, write_transaction
from ...extensions import limiter
from ...models import AuthSession, User
from ..common import browse_bp


def _password_attempt():
    return request.method == "POST" and request.form.get("action") == "password"


def _attempt_key():
    """Wrong current passwords count per account, so a stolen session can't guess at speed from many addresses."""
    user = g.get("user")
    return f"account-password:{user.id}" if user is not None else f"account-password:{request.remote_addr}"


@browse_bp.route("/account", methods=["GET", "POST"])
# Only a password change that fails (400) counts; saving details, devices and Autoplay next never do.
@limiter.limit(
    "5 per minute;20 per hour",
    key_func=_attempt_key,
    exempt_when=lambda: not _password_attempt(),
    deduct_when=lambda response: response.status_code == 400,
)
def account():
    if not g.principal.is_authenticated:
        return deny()
    db = get_db()
    errors = []
    if request.method == "POST":
        form = request.form
        action = form.get("action")
        db.rollback()
        try:
            with write_transaction() as writing:
                me = writing.get(User, g.user.id)
                if action == "details":
                    email = accounts.clean_email(form.get("email"))
                    if accounts.email_taken(writing, me.id, email):
                        raise AccountError("That email is already in use.")
                    me.email = email
                    message = "Saved."
                elif action == "password":
                    if not verify_password(me.password_hash, form.get("current") or ""):
                        raise AccountError("Your current password isn’t right.")
                    me.password_hash = hash_password(accounts.check_password(form.get("new") or ""))
                    if form.get("sign_out"):
                        end_other_sessions(writing, me.id)
                    message = "Password changed."
                elif action == "sign_out":
                    key = form.get("session", "")
                    for session in writing.scalars(select(AuthSession).where(AuthSession.user_id == me.id)):
                        if session.token_hash[:16] == key and session.token_hash != current_token_hash():
                            writing.delete(session)
                    message = "Signed that device out."
                elif action == "sign_out_others":
                    end_other_sessions(writing, me.id)
                    message = "Signed out everywhere else."
                else:
                    abort(400)
        except AccountError as error:
            errors.append(str(error))
        else:
            flash(message)
            return redirect(url_for("browse.account"))
        db = get_db()
    me = db.get(User, g.user.id)
    mine = profile_rules.of_account(db, me.id)
    return render_template(
        "browse/account.html",
        me=me,
        name=mine[0].name if mine else "someone",
        profiles=mine,
        profile_names={p.id: p for p in mine},
        devices=live_sessions_of(db, [me.id])[me.id],
        device_name=device_name,
        current=current_token_hash(),
        errors=errors,
        form=request.form if errors else None,
        labels=permissions.LABELS,
    ), (400 if errors else 200)
