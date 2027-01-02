from pathlib import Path

from flask import Flask, current_app, g, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFError
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix

from . import config as app_config
from . import db, full_disk, migrate, public_ids
from .auth import sessions
from .auth.permissions import Principal, can, load_principal, sync_permissions
from .extensions import csrf, limiter

ERRORS = {
    400: ("Something went wrong", "The request couldn’t be processed. Go back and try again."),
    403: ("Not allowed", "Your account doesn’t have access to this page."),
    404: ("Not found", "There’s nothing here."),
    429: ("Slow down", "Too many attempts. Wait a minute and try again."),
    507: ("The disk is full", f"{full_disk.WHY} Videos can still be watched, but nothing can be saved until there’s space again."),
}


def create_app(overrides=None):
    app = Flask(__name__)
    app.config.from_mapping(app_config.from_env())
    if overrides:
        app.config.update(overrides)
    app.config["SECRET_KEY"] = app_config.resolve_secret_key(app.config)
    if not app.config.get("DATABASE_URL"):
        Path(app.config["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
        app.config["DATABASE_URL"] = app_config.database_url(app.config["DATA_DIR"])

    from .plugin_host import registry

    # Kept in the config, so a restore's staging app, whose data folder is another, has the same plugins.
    app.config.setdefault("PLUGIN_CODE", str(Path(app.config["DATA_DIR"]) / "plugin-code"))
    registry.look_in(app.config["PLUGIN_CODE"], app.config["PLUGIN_PATH"])

    proxies = app.config.get("PROXY_COUNT", 0)
    if proxies > 0:
        # Take the client's address and scheme from the proxies' headers, for rate limits and sessions.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies, x_host=proxies)

    db.init_app(app)
    # Before anything reads or writes the database: setting up the app does (`sync_permissions`, below).
    migrate.refuse_unknown(app.extensions["sanjuro.engine"])
    public_ids.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)

    from .auth.routes import bp as auth_bp
    from . import web
    from .web import static_files

    app.register_blueprint(auth_bp)
    web.register(app)

    from .cli import register as register_cli

    register_cli(app)

    from . import channel, runs

    runs.init_app(app)
    # After a restore left running is marked interrupted (`runs.init_app`), so what's read then is right.
    channel.serve(app)
    app.add_url_rule("/up", "up", _up)
    app.before_request(_whether_up)
    app.before_request(_being_tried)
    app.before_request(_restoring)
    from . import plugin_host
    from .plugin_host import directory, fetching, libraries, reload  # noqa: F401  (`fetching` and `reload` answer messages)

    # Services start in the background process, or with the first request, when `NIGHTLY` is on, so `flask` commands
    # (migrations, recovery) never run them. Before the checks below, which may answer the first request themselves.
    from . import update_checks
    from .background import serve
    from .library import featured, watch

    from .queues import runner as queue_runner

    serve(app, [update_checks.SERVICE, featured.SERVICE, watch.SERVICE, directory.SERVICE, libraries.SERVICE, *plugin_host.services(), *queue_runner.services()])
    app.before_request(_load_principal)
    app.before_request(_setting_up)
    app.before_request(_outage)
    app.before_request(_require_profile)
    app.jinja_env.globals["admins_outage"] = _admins_outage
    plugin_host.init_app(app)
    app.after_request(_sync_cookie)
    app.after_request(_security_headers)
    static_files.init_app(app)
    app.jinja_env.globals["can"] = lambda action, thing=None: can(g.principal, action, thing)
    _register_errors(app)

    with app.app_context():
        sync_permissions(db.get_db())

    return app


def _load_principal():
    g.auth_token = None
    g.refresh_cookie = False
    g.clear_cookie = False
    if request.endpoint == "static":
        g.principal = Principal(user=None)
    else:
        database = db.get_db()
        # The API (`/api/v1/`) takes only a bearer token, so a web page can't make it act with the cookie.
        # Elsewhere the cookie comes first; a bearer token works too, for the app's media, subtitles and images.
        cookie = None if "api" in request.blueprints else request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])
        token = cookie or sessions.bearer_token()
        auth_session, refreshed = sessions.load_session(database, token)
        user = auth_session.user if auth_session else None
        # The session's profile, read with it; `load_principal` drops one that isn't this account's.
        g.principal = load_principal(database, user, auth_session.profile if auth_session else None)
        if g.principal.is_authenticated:
            g.auth_token = token
            g.refresh_cookie = refreshed and cookie is not None
        elif cookie:
            g.clear_cookie = True
    g.user = g.principal.user
    g.profile = g.principal.profile
    g.permissions = g.principal.permissions


# What someone signed in can reach before picking a profile: the picker and managing profiles, signing out, their
# account, the end of setting up a new server, pictures and static files; and in the API, what the app needs to pick one.
NO_PROFILE_NEEDED = {
    "static", "auth.login", "auth.logout", "auth.signup", "browse.account",
    "browse.about", "browse.own_license", "browse.core_licenses", "browse.plugin_licenses", "browse.license_text",
    "browse.profiles", "browse.pick_profile", "browse.manage_profiles", "browse.add_profile", "browse.edit_profile",
    "browse.delete_profile", "browse.profile_picture",
    "welcome.after", "welcome.joining", "welcome.intro", "welcome.recap", "welcome.look_again", "welcome.done",
    "welcome.videos", "welcome.mount", "welcome.folders", "welcome.zone",
    "welcome.sign_in", "api.server", "api.sign_in", "api.sign_out", "api.profiles", "api.choose_profile",
    "api.about", "api.own_license", "api.core_licenses", "api.plugin_licenses", "api.license_text",
}  # fmt: skip


def _up():
    """Whether Sanjuro works: the launcher's check after an update, and the image's health check. It says nothing else."""
    from sqlalchemy import text

    with db.engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    return "up\n", {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"}


def _whether_up():
    """Answered before anything else can: there's no outage, setup or signing in for it."""
    return _up() if request.endpoint == "up" else None


def _being_tried():
    """503 for everyone while a new version is being tried after an update (`outage`). The launcher's page, if someone has it open, knows by
    the header to wait a little more."""
    from . import outage

    if request.endpoint == "static" or not outage.current().unconfirmed:
        return None
    message = "Sanjuro is being updated. Try again shortly."
    if request.path.startswith("/api/"):
        from .web.api.common import error

        response = error(503, "updating", message)
    else:
        response = current_app.make_response((render_template("updating.html"), 503))
    response.headers["Retry-After"] = "5"
    response.headers["X-Sanjuro-Launcher"] = "confirming"
    return response


# What answers while a backup is being restored: its progress page (and what that page loads).
OPEN_WHILE_RESTORING = {"static", "admin.backup_run", "welcome.progress"}
RESTORING_RETRY_S = 10


def _restoring():
    """503 while a backup is being restored (`outage`, from memory); the API answers `restoring`."""
    from . import outage

    if request.endpoint in OPEN_WHILE_RESTORING or not outage.current().restoring:
        return None
    from .backup import jobs

    if request.method == "GET" and "welcome_run" in session and jobs.running_id() == session["welcome_run"]:
        # The browser that's restoring onto a new server, come back: its progress.
        return redirect(url_for("welcome.progress", run_id=session["welcome_run"]))
    if request.path.startswith("/api/"):
        from .web.api.common import error

        response = error(503, "restoring", "A backup is being restored. Try again shortly.")
    else:
        response = current_app.make_response(
            (render_template("error.html", title="Restoring", message="A backup is being restored. This page will be back shortly."), 503)
        )
    response.headers["Retry-After"] = str(RESTORING_RETRY_S)
    return response


# What answers while a new server is being set up (`sanjuro/welcome.py`): before it has an account, and from then until
# its admin leaves the setup for Home. A client can check an address with `api.server` all along.
OPEN_BEFORE_AN_ACCOUNT = {
    "static", "api.server", "welcome.start", "welcome.account", "welcome.account_name", "welcome.upload",
    "welcome.upload_post", "welcome.review", "welcome.unlock", "welcome.discard", "welcome.restore", "welcome.progress", "welcome.ask_for_plugins",
}  # fmt: skip
OPEN_UNTIL_SET_UP = {
    "static", "api.server", "auth.logout", "welcome.progress", "welcome.sign_in", "welcome.after", "welcome.joining",
    "welcome.features", "welcome.approve", "welcome.install_features", "welcome.ask_for_features", "welcome.skip_features",
    "welcome.intro", "welcome.recap", "welcome.look_again", "welcome.done",
    "welcome.videos", "welcome.mount", "welcome.folders", "welcome.zone",
}  # fmt: skip


def _setting_up():
    """Until a new server is set up, every other address leads to its setup, signing in and up too; the API answers
    `setup`."""
    from . import welcome

    stage = welcome.unfinished()
    if stage is None:
        return None
    before = stage == welcome.NO_ACCOUNT
    if request.endpoint in (OPEN_BEFORE_AN_ACCOUNT if before else OPEN_UNTIL_SET_UP):
        return None
    if request.path.startswith("/api/"):
        from .web.api.common import error

        return error(503, "setup", "This Sanjuro is still being set up. Finish that in a browser, at its address.")
    if before:
        return redirect(url_for("welcome.start"))
    return redirect(url_for("welcome.after" if g.principal.is_superuser else "welcome.sign_in"))


# What answers anyone during an admin's outage: signing in and out (so an admin can get in), and what a client checks
# an address with. Admins get everything.
OPEN_DURING_OUTAGE = {"static", "auth.login", "auth.logout", "api.server", "api.sign_in", "api.sign_out"}
OUTAGE_RETRY_S = 60


def _outage():
    """503 for everyone but admins while an admin has switched an outage on; the API answers `outage`, with its
    message."""
    from . import outage

    switched = outage.current().admins
    if switched is None or g.principal.is_superuser or request.endpoint in OPEN_DURING_OUTAGE:
        return None
    if request.path.startswith("/api/"):
        from .web.api.common import error

        response = error(503, "outage", switched.message or "Sanjuro is down for now. Try again later.")
    else:
        response = current_app.make_response(
            (render_template("outage.html", message=switched.message, admins_sign_in=not g.principal.is_authenticated), 503)
        )
    response.headers["Retry-After"] = str(OUTAGE_RETRY_S)
    return response


def _admins_outage():
    """An admin's outage, for the line admins see on every page while it's on; None for everyone else."""
    from . import outage

    if not g.get("principal") or not g.principal.is_superuser:
        return None
    return outage.current().admins


def _require_profile():
    """Signed in without a profile (an account with several, before someone picks): Who's watching? first. The API
    answers 409 `profile_required` instead."""
    if not g.principal.is_authenticated or g.profile is not None or request.endpoint in NO_PROFILE_NEEDED:
        return None
    if "api" in request.blueprints:
        from .web.api.common import error

        return error(409, "profile_required", "Pick a profile first: PUT /api/v1/session/profile.")
    if request.method == "GET" and not request.headers.get("X-Fragment"):
        return redirect(url_for("browse.profiles", next=request.full_path.rstrip("?")))
    return redirect(url_for("browse.profiles"))


def _sync_cookie(response):
    name = current_app.config["AUTH_COOKIE_NAME"]
    if any(header.startswith(f"{name}=") for header in response.headers.getlist("Set-Cookie")):
        return response
    if g.get("refresh_cookie"):
        sessions.set_cookie(response, g.auth_token)
    elif g.get("clear_cookie"):
        sessions.clear_cookie(response)
    return response


SECURITY_HEADERS = {
    # No page is shown in a frame, here or elsewhere: a framed page's buttons could be clicked through a disguise,
    # which CSRF tokens don't stop.
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
    # Files are what their Content-Type says, never sniffed into HTML or script.
    "X-Content-Type-Options": "nosniff",
    # Other sites see where a link came from, not the page's address (search words, ids).
    "Referrer-Policy": "same-origin",
}


def _security_headers(response):
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


def _register_errors(app):
    def render(code):
        if request.path.startswith("/api/"):  # an address under the API that has no view: answer in its JSON
            from .web.api.common import error

            return error(code)
        title, message = ERRORS[code]
        return render_template("error.html", title=title, message=message), code

    def no_room(problem):
        if not full_disk.caused(problem):
            raise problem
        app.logger.error("%s %s: %s", request.method, request.path, full_disk.WHY)
        return render(507)

    app.register_error_handler(OSError, no_room)
    app.register_error_handler(OperationalError, no_room)
    for code in set(ERRORS) - {507}:  # which Werkzeug has no exception for
        app.register_error_handler(code, lambda _error, code=code: render(code))
    app.register_error_handler(CSRFError, lambda _error: render(400))
