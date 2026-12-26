"""Administration: who can get in and how the server is set up (shown on Library's Overview), sign-up, and the
old URLs.

Admins (superusers) only. Users, Roles and Backup & restore live in `users` and `backups`, under `/admin` too.

Reads (see the administration plan's "Table scans and approvals"): the overview counts every user (approved:
a few admin-only rows); the rest are settings and roles by key, and files in the data folder. The outage comes from
memory (`outage`), with the name of who switched it on (one account's profiles, by `ix_profiles_account`).
"""

from pathlib import Path

from flask import current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func, select

from ... import outage
from ...auth.accounts import label
from ...backup import jobs
from ...db import get_db, write_transaction
from ...library import featured
from ...models import ANONYMOUS_ROLE, Role, User
from ...plugin_host import fetching, state as plugin_state
from ...settings import DEFAULT_SIGNUP_ROLE, SIGNUP_ENABLED, get_setting, set_setting, signup_enabled
from .users import assignable_roles, blind_role, role_codes
from .. import times
from ..common import admin_bp, superuser_required


def _database_size(data_dir):
    """The database file and its write-ahead log, in bytes."""
    total = 0
    for name in ("sanjuro.db", "sanjuro.db-wal"):
        try:
            total += (Path(data_dir) / name).stat().st_size
        except OSError:
            pass
    return total


def _visitors_can_watch(db):
    role = db.scalar(select(Role).where(Role.name == ANONYMOUS_ROLE))
    return role is not None and "video.view" in role_codes(db, [role.id])[role.id]


def server_overview(db):
    """What admins see on Library's Overview, under the library's own status: who can get in, the last backup, and
    how the server is set up."""
    config = current_app.config
    accounts = {"all": 0, "admins": 0, "disabled": 0}
    # approved: a few admin-only rows, as on Users
    for is_superuser, is_active, n in db.execute(
        select(Role.is_superuser, User.is_active, func.count()).join(Role, Role.id == User.role_id).group_by(Role.is_superuser, User.is_active)
    ):
        accounts["all"] += n
        accounts["admins"] += n if is_superuser else 0
        accounts["disabled"] += 0 if is_active else n
    return {
        "accounts": accounts,
        "signup": signup_enabled(db),
        "signup_role": get_setting(db, DEFAULT_SIGNUP_ROLE, "user"),
        "visitors_watch": _visitors_can_watch(db),
        "latest": jobs.latest_export(),
        "server": {
            "media": config["CONTENT_DIR"],
            "data": config["DATA_DIR"],
            "database_size": _database_size(config["DATA_DIR"]),
            "cookie_secure": bool(config.get("SESSION_COOKIE_SECURE")),
            "proxies": config.get("PROXY_COUNT", 0),
            "idle_days": config["SESSION_IDLE_DAYS"],
            "nightly": bool(config.get("NIGHTLY")),
            "featured_day": featured.built_day(db),
            "rebuilt_at": times.server_clock((featured.RUN_AT_HOUR, 0)) + times.zone_suffix(),
        },
        "insecure_cookies": request.is_secure and not config.get("SESSION_COOKIE_SECURE"),
        "blind": blind_role(db),
        "outage": _outage_panel(db),
        "updates": fetching.updates(),
        "blocked": [(plugin_state.label(name), plugin_state.why(name)) for name in plugin_state.from_outside() if plugin_state.status(name) == plugin_state.BLOCKED],
    }


def _outage_panel(db):
    """The admin's outage for its panel, with who switched it on: from memory, and one profile name."""
    switched = outage.current().admins
    if switched is None:
        return None
    by = label(db, switched.by) if switched.by is not None else None
    return {"message": switched.message, "since": switched.since, "by": by, "max": outage.MESSAGE_MAX}


@admin_bp.post("/admin/outage")
@superuser_required
def start_outage():
    """Switch an outage on: everyone but admins sees the outage page, and background work waits. Again while one is
    on, it changes the message."""
    get_db().rollback()
    with write_transaction() as db:
        outage.switch_on(db, request.form.get("message", ""), g.user.id)
    flash("The outage is on: only admins can use Sanjuro until you end it.")
    return redirect(url_for("manage.admin_index") + "#outage")


@admin_bp.post("/admin/outage/end")
@superuser_required
def end_outage():
    get_db().rollback()
    with write_transaction() as db:
        ended = outage.switch_off(db)
    flash("The outage is over: everyone can use Sanjuro again." if ended else "There was no outage to end.")
    return redirect(url_for("manage.admin_index") + "#outage")


@admin_bp.get("/admin")
@superuser_required
def admin_overview():
    """Administration's overview is now part of Library's."""
    return redirect(url_for("manage.admin_index"))


@admin_bp.route("/admin/signup", methods=["GET", "POST"])
@superuser_required
def signup_settings():
    """Whether people can create their own accounts, and the role they get."""
    db = get_db()
    roles = assignable_roles(db)
    if request.method == "POST":
        names = {r.name for r in roles}
        role = request.form.get("role", "")
        is_open = request.form.get("mode") == "open"
        db.rollback()
        with write_transaction() as writing:
            set_setting(writing, SIGNUP_ENABLED, "true" if is_open else "false")
            if role in names:
                set_setting(writing, DEFAULT_SIGNUP_ROLE, role)
        flash("Sign-up is open." if is_open else "Sign-up is closed: only admins can add accounts.")
        return redirect(url_for("admin.signup_settings"))
    return render_template(
        "admin/signup_settings.html",
        signup=signup_enabled(db),
        signup_role=get_setting(db, DEFAULT_SIGNUP_ROLE, "user"),
        roles=roles,
        blind=blind_role(db),
    )


# The old addresses, from when these pages were under Manage. 308 keeps a form's POST a POST.


def _moved(target):
    query = request.query_string.decode()
    return redirect(target + ("?" + query if query else ""), code=308)


@admin_bp.route("/library/users/signup", methods=["GET", "POST"])
def old_signup_settings():
    return _moved("/admin/signup")


@admin_bp.route("/library/users", defaults={"rest": ""}, methods=["GET", "POST"])
@admin_bp.route("/library/users/<path:rest>", methods=["GET", "POST"])
def old_users(rest):
    return _moved("/admin/users" + ("/" + rest if rest else ""))


@admin_bp.route("/admin/genres", defaults={"rest": ""}, methods=["GET", "POST"])
@admin_bp.route("/admin/genres/<path:rest>", methods=["GET", "POST"])
def old_genres(rest):
    """Genres are in Library now, for library editors."""
    return _moved("/library/genres" + ("/" + rest if rest else ""))


@admin_bp.route("/library/roles", methods=["GET", "POST"])
def old_roles():
    return _moved("/admin/roles")


@admin_bp.route("/library/backup", defaults={"rest": ""}, methods=["GET", "POST"])
@admin_bp.route("/library/backup/<path:rest>", methods=["GET", "POST"])
def old_backup(rest):
    return _moved("/admin/backup" + ("/" + rest if rest else ""))
