"""Library → Users: everyone who can sign in, one person's account, adding one, and what each role can do.

Admins (superusers) only, like Backup & restore. Your own account is `sanjuro.web.browse.account`, for everyone signed in.

Reads (see the users plan's "Table scans and approvals"): the list reads every user, and the roles grid every
role and permission; both approved as small admin-only tables. Devices are `sessions` by `ix_sessions_user_id`.
"""

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import delete, func, insert, select

from ...auth import accounts, avatars
from ...auth import profiles as profile_rules
from ...auth.accounts import AccountError, device_name
from ...auth.passwords import hash_password
from ...auth.permissions import PERMISSIONS, groups
from ...auth.sessions import end_all_sessions, live_sessions_of
from ...db import get_db, write_transaction
from ...models import ANONYMOUS_ROLE, Role, User, UserPermission, role_permissions, utcnow
from ...settings import DEFAULT_SIGNUP_ROLE, get_setting, signup_enabled
from ...library import art
from ..common import admin_bp, superuser_required

TABS = {"all": "Everyone", "admins": "Admins", "users": "Users", "disabled": "Disabled"}


def assignable_roles(db):
    """Every role a person can have: all but the not-signed-in one. A few rows."""
    return [r for r in db.scalars(select(Role).order_by(Role.is_superuser.desc(), Role.name)) if r.name != ANONYMOUS_ROLE]


def role_codes(db, role_ids):
    """`{role_id: {codes}}` by `role_permissions`' primary key."""
    found = {role_id: set() for role_id in role_ids}
    if role_ids:
        for role_id, code in db.execute(
            select(role_permissions.c.role_id, role_permissions.c.permission_code).where(role_permissions.c.role_id.in_(role_ids))
        ):
            found[role_id].add(code)
    return found


def blind_role(db):
    """The role new sign-ups get, when it isn't an admin role and can't watch: the warning on Users and Roles."""
    name = get_setting(db, DEFAULT_SIGNUP_ROLE, "user")
    role = db.scalar(select(Role).where(Role.name == name))
    if role is None or role.is_superuser:
        return None
    return role if "video.view" not in role_codes(db, [role.id])[role.id] else None


def _user_or_404(db, user_id):
    user = db.get(User, user_id)
    if user is None:
        abort(404)
    return user


# The list


@admin_bp.get("/admin/users")
@superuser_required
def users():
    db = get_db()
    tab = request.args.get("tab") if request.args.get("tab") in TABS else "all"
    q = (request.args.get("q") or "").strip().casefold()
    everyone = list(db.scalars(select(User)))  # approved: a few admin-only rows
    # Each account is shown by its first profile, with the others under it; found by any of their names or the email.
    theirs = profile_rules.of_accounts(db, [u.id for u in everyone])
    labels = {u.id: (theirs[u.id][0].name if theirs[u.id] else "someone") for u in everyone}
    everyone.sort(key=lambda u: labels[u.id].casefold())
    counts = {
        "all": len(everyone),
        "admins": sum(1 for u in everyone if u.role.is_superuser),
        "users": sum(1 for u in everyone if not u.role.is_superuser),
        "disabled": sum(1 for u in everyone if not u.is_active),
    }
    shown = [
        u
        for u in everyone
        if (tab == "all" or (tab == "admins" and u.role.is_superuser) or (tab == "users" and not u.role.is_superuser)
            or (tab == "disabled" and not u.is_active))
        and (not q or any(q in p.name.casefold() for p in theirs[u.id]) or q in (u.email or "").casefold())
    ]  # fmt: skip
    extras = {}
    if shown:
        for user_id, n in db.execute(
            select(UserPermission.user_id, func.count()).where(UserPermission.user_id.in_([u.id for u in shown])).group_by(UserPermission.user_id)
        ):
            extras[user_id] = n
    return render_template(
        "admin/users.html",
        users=shown,
        labels=labels,
        others={u.id: [p.name for p in theirs[u.id][1:]] for u in shown},
        devices=live_sessions_of(db, [u.id for u in shown]),
        extras=extras,
        tab=tab,
        tabs=TABS,
        counts=counts,
        q=request.args.get("q", ""),
        signup=signup_enabled(db),
        blind=blind_role(db),
    )


# One person


def _render_user(db, user, *, errors=(), form=None, password=None, status=200):
    roles = assignable_roles(db)
    return render_template(
        "admin/user.html",
        user=user,
        name=accounts.label(db, user.id),
        roles=roles,
        role_has=role_codes(db, [r.id for r in roles]),
        extra={code for (code,) in db.execute(select(UserPermission.permission_code).where(UserPermission.user_id == user.id))},
        groups=groups(),
        devices=live_sessions_of(db, [user.id])[user.id],
        device_name=device_name,
        me=user.id == g.user.id,
        profiles=(theirs := profile_rules.of_account(db, user.id)),
        owned=profile_rules.owned_counts(db, [p.id for p in theirs]),
        palette=profile_rules.PALETTE,
        next_color=profile_rules.next_color({p.color for p in theirs}),
        profile_max=profile_rules.MAX,
        errors=list(errors),
        form=form,
        made_up=password,
    ), status


@admin_bp.route("/admin/users/<int:user_id>", methods=["GET", "POST"])
@superuser_required
def user_edit(user_id):
    db = get_db()
    user = _user_or_404(db, user_id)
    if request.method == "GET":
        return _render_user(db, user)
    form = request.form
    action = form.get("action", "save")
    made_up = None
    db.rollback()
    try:
        with write_transaction() as writing:
            editing = writing.get(User, user_id)
            if action == "save":
                message = _save_user(writing, editing, form)
            elif action == "password":
                password = form.get("password") or ""
                if form.get("make_up"):
                    password = made_up = accounts.made_up_password()
                editing.password_hash = hash_password(accounts.check_password(password))
                if form.get("sign_out"):
                    end_all_sessions(writing, editing.id)
                message = f"New password set for {accounts.label(writing, editing.id)}."
            elif action == "sign_out":
                end_all_sessions(writing, editing.id)
                message = f"Signed {accounts.label(writing, editing.id)} out everywhere."
            elif action == "disable":
                if editing.id == g.user.id:
                    raise AccountError("You can’t disable your own account.")
                if accounts.removes_last_admin(writing, editing, deactivate=True):
                    raise AccountError("That’s the last active admin; make someone else an admin first.")
                editing.is_active = False
                end_all_sessions(writing, editing.id)
                message = f"Disabled {accounts.label(writing, editing.id)}. They’re signed out and can’t sign in."
            elif action == "enable":
                editing.is_active = True
                message = f"{accounts.label(writing, editing.id)} can sign in again."
            else:
                abort(400)
    except AccountError as error:
        db = get_db()
        return _render_user(db, db.get(User, user_id), errors=[str(error)], form=form, status=400)
    if made_up:
        # Shown once, on this response: never in a flash message, which lives in a readable cookie.
        db = get_db()
        return _render_user(db, db.get(User, user_id), password=made_up)
    flash(message)
    return redirect(url_for("admin.user_edit", user_id=user_id))


def _save_user(db, user, form):
    email = accounts.clean_email(form.get("email"))
    if accounts.email_taken(db, user.id, email):
        raise AccountError("That email is already in use.")
    role = db.get(Role, form.get("role", type=int) or user.role_id)
    if role is None or role.name == ANONYMOUS_ROLE:
        raise AccountError("Pick a role.")
    if role.id != user.role_id:
        if user.id == g.user.id and not role.is_superuser:
            raise AccountError("You can’t take away your own admin role; ask another admin.")
        if accounts.removes_last_admin(db, user, new_role=role):
            raise AccountError("That’s the last active admin; make someone else an admin first.")
    user.email, user.role = email, role
    wanted = {code for code in form.getlist("extra") if code in PERMISSIONS}
    have = {grant.permission_code: grant for grant in db.scalars(select(UserPermission).where(UserPermission.user_id == user.id))}
    for code in set(have) - wanted:
        db.delete(have[code])
    for code in wanted - set(have):
        db.add(UserPermission(user_id=user.id, permission_code=code, granted_by=g.user.id, granted_at=utcnow()))
    return f"Saved {accounts.label(db, user.id)}."


@admin_bp.route("/admin/users/<int:user_id>/delete", methods=["GET", "POST"])
@superuser_required
def user_delete(user_id):
    """Delete an account for good. Only a disabled one, never yourself, and only after typing its name."""
    db = get_db()
    user = _user_or_404(db, user_id)
    if user.id == g.user.id or user.is_active:
        return redirect(url_for("admin.user_edit", user_id=user_id))
    from ...models import Collection, WatchProgress

    # Across their profiles (at most five): `ix_collections_owner` and the `watch_progress` key, by profile.
    profile_ids = [p.id for p in profile_rules.of_account(db, user.id)]
    owned = db.scalar(select(func.count()).select_from(Collection).where(Collection.owner_id.in_(profile_ids))) if profile_ids else 0
    watched = db.scalar(select(func.count()).select_from(WatchProgress).where(WatchProgress.profile_id.in_(profile_ids))) if profile_ids else 0
    error = None
    name = accounts.label(db, user.id)
    if request.method == "POST":
        if (request.form.get("confirm") or "").strip() != name:
            error = f"Type {name} exactly to delete the account."
        else:
            db.rollback()
            with write_transaction() as writing:
                # Their profiles go with them, and the profiles' collections, history and resume points with those
                # (ON DELETE CASCADE): `ix_collections_owner`'s range for each profile.
                theirs = profile_rules.of_account(writing, user_id)
                pictures = [p.picture for p in theirs if p.picture]
                collections = profile_rules.collection_ids(writing, [p.id for p in theirs])
                writing.delete(writing.get(User, user_id))
            # Chosen images and pictures live in the data folder, not the database: removed once the delete has
            # committed.
            for collection_id in collections:
                art.remove_owner(current_app.config["DATA_DIR"], "collection", collection_id)
            for picture in pictures:
                avatars.remove(current_app.config["DATA_DIR"], picture)
            flash(f"Deleted {name}, with their playlists and watch history.")
            return redirect(url_for("admin.users"))
    return render_template("admin/user_delete.html", user=user, name=name, owned=owned, watched=watched, error=error), (400 if error else 200)


@admin_bp.route("/admin/users/new", methods=["GET", "POST"])
@superuser_required
def user_new():
    db = get_db()
    roles = assignable_roles(db)
    default = get_setting(db, DEFAULT_SIGNUP_ROLE, "user")
    if request.method == "GET":
        return render_template("admin/user_new.html", roles=roles, default=default, form=None, errors=[], made_up=accounts.made_up_password())
    form = request.form
    try:
        email = accounts.clean_email(form.get("email"))
        password = accounts.check_password(form.get("password") or "")
        role = db.get(Role, form.get("role", type=int) or 0)
        if role is None or role.name == ANONYMOUS_ROLE:
            raise AccountError("Pick a role.")
        db.rollback()
        with write_transaction() as writing:
            # Checked again here, in the transaction that makes the account: the email, then the name.
            if accounts.email_taken(writing, None, email):
                raise AccountError("That email is already in use.")
            name, problem = accounts.name_for(writing, email, form.get("name"))
            if problem:
                raise AccountError(problem)
            user = User(email=email, password_hash=hash_password(password), role_id=role.id, created_at=utcnow())
            writing.add(user)
            writing.flush()
            profile_rules.create_first(writing, user, name)
            user_id = user.id
    except (AccountError, profile_rules.ProfileError) as error:
        return render_template(
            "admin/user_new.html", roles=roles, default=default, form=form, errors=[str(error)], made_up=form.get("password") or accounts.made_up_password()
        ), 400
    # The password is shown once, here: not in a flash message, which lives in a readable cookie.
    return render_template("admin/user_added.html", name=name, email=email, password=password, user_id=user_id)


# Roles


@admin_bp.route("/admin/roles", methods=["GET", "POST"])
@superuser_required
def roles_page():
    """What each role can do. Admin roles can always do everything; the others are a grid of ticks."""
    db = get_db()
    roles = assignable_roles(db)  # approved: a few rows
    if request.method == "POST":
        db.rollback()
        with write_transaction() as writing:
            for role in roles:
                if role.is_superuser:
                    continue
                wanted = {code for code in request.form.getlist(f"role-{role.id}") if code in PERMISSIONS}
                writing.execute(delete(role_permissions).where(role_permissions.c.role_id == role.id))
                if wanted:
                    writing.execute(insert(role_permissions), [{"role_id": role.id, "permission_code": c} for c in sorted(wanted)])
        flash("Saved what each role can do. It applies at once, on everyone’s next page.")
        return redirect(url_for("admin.roles_page"))
    people = dict(db.execute(select(User.role_id, func.count()).group_by(User.role_id)).all())  # approved: users
    return render_template(
        "admin/roles.html",
        roles=roles,
        has=role_codes(db, [r.id for r in roles]),
        people=people,
        groups=groups(),
        blind=blind_role(db),
    )
