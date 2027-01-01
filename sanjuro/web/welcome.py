"""Setting up a new server: `/welcome` (docs/plans/2026-12-24-12-20-12-welcome.md).

Until it's done these are the only pages there are: everything else leads here (`_setting_up` in `sanjuro/__init__.py`).

Before the first account there's nobody to sign in as, so they're open to whoever gets there first, as making the first
account always was: a new library (the admin account) or a backup's restore. Each checks that
there still are no accounts (`max(users.id)`, one seek); starting the restore checks again under the write lock.
An uploaded backup is known to the browser that sent it alone, by its session.

After it, for an admin (who signs in here when need be) while `sanjuro.welcome` says something is left to show: who can
join, the plugins the directory suggests, and the intro; or how the restore went. **Go to Home** ends it. Both follow the
first scan, which finds the videos (a restore made every file a missing one). A new library's starts once its plugins are settled.
"""

import re
from dataclasses import dataclass, field
from datetime import timedelta
from functools import wraps

from flask import abort, current_app, g, jsonify, redirect, render_template, request, session, url_for
from sqlalchemy import func, select

from .. import helper, runs, welcome
from ..auth.accounts import AccountError, AccountTaken, SignupClosed, authenticate, create_admin, has_users, name_for
from ..auth.forms import LoginForm, SignupForm
from ..auth.routes import signed_in
from ..backup import jobs
from ..backup.restore import Backup, BackupError, PasswordNeeded, describe
from ..db import get_db, write_transaction
from ..extensions import limiter
from ..library import scanning
from ..models import LibraryStats, MediaFile, PluginRun, utcnow
from ..plugin_host import directory, fetching, lifecycle, manifest, registry, reload, restoring, state as plugin_state
from ..settings import SIGNUP_ENABLED, set_setting, signup_enabled
from . import videos_folder
from .common import superuser_required, welcome_bp

MAX_PASSWORD = 1024
UPLOAD = "welcome_upload"
RUN = "welcome_run"
GONE = "That upload is gone. Add the backup again."
CHANGED = "The list of plugins has changed since this page was opened. Look at what they can do now, then approve it."


# --- Before the first account -----------------------------------------------------------------------------------


def new_server(view):
    """Only while there are no accounts; afterwards these addresses lead to signing in (or Home)."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        db = get_db()
        set_up = has_users(db)
        db.rollback()
        if set_up:
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)

    return wrapped


@welcome_bp.get("/welcome")
@new_server
def start():
    return render_template("welcome/start.html", helped=helper.present())


@welcome_bp.route("/welcome/account", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
@new_server
def account():
    """The first account, the admin's."""
    form = SignupForm()
    if form.validate_on_submit():
        try:
            user = create_admin(form.email.data, form.password.data, form.name.data)
        except SignupClosed:  # someone else is restoring a backup, or has just set the server up
            return redirect(url_for("auth.login"))
        except AccountTaken as taken:
            getattr(form, taken.field).errors.append(taken.message)
        except AccountError as why:
            form.email.errors.append(str(why))
        else:
            return signed_in(user, url_for("welcome.after"))
    return render_template("welcome/account.html", form=form)


@welcome_bp.get("/welcome/account/name")
@limiter.limit("60 per minute")
@new_server
def account_name():
    """The first profile's name, for the form's preview, as `auth.signup_name` answers it."""
    db = get_db()
    name, problem = name_for(db, request.args.get("email", ""), request.args.get("name", ""))
    db.rollback()
    return jsonify(name=name, free=problem is None, problem=problem)


def _upload_page(error=None, status=200):
    return render_template("welcome/upload.html", error=error), status


def _drop_upload():
    """Forget this browser's upload, and delete it."""
    kept = session.pop(UPLOAD, None)
    path = jobs.upload_path(current_app, kept["token"]) if kept else None
    if path is not None:
        path.unlink(missing_ok=True)


@welcome_bp.get("/welcome/restore")
@new_server
def upload():
    return _upload_page()


@welcome_bp.post("/welcome/restore")
@limiter.limit("20 per hour")
@new_server
def upload_post():
    sent = request.files.get("file")
    if sent is None or not sent.filename:
        return _upload_page("Choose a backup file.", 400)
    _drop_upload()
    try:
        token, found = jobs.save_upload(current_app._get_current_object(), sent, sent.filename)
    except BackupError as error:
        return _upload_page(str(error), 400)
    if found is not None:
        found.close()
    session[UPLOAD] = {"token": token, "name": sent.filename[:200]}
    return redirect(url_for("welcome.review"))


def _locked(name, error=None, status=200):
    return render_template("welcome/locked.html", name=name, error=error), status


@welcome_bp.get("/welcome/restore/review")
@new_server
def review(error=None, status=200):
    """What the backup holds, from its manifest, and what it leaves out."""
    kept = session.get(UPLOAD)
    path = jobs.upload_path(current_app, kept["token"]) if kept else None
    if path is None:
        return _upload_page(GONE if kept else None)
    try:
        found = Backup(path, kept["name"])
    except PasswordNeeded:
        return _locked(kept["name"])
    except BackupError as why:
        _drop_upload()
        return _upload_page(str(why), 400)
    found.close()
    plugins = registry.available()
    on = [name for name, entry in found.plugins.items() if entry.get("state") == plugin_state.ENABLED]
    return render_template(
        "welcome/review.html",
        name=kept["name"],
        size=path.stat().st_size,
        manifest=found.manifest,
        rows=[(label, _held(found, names)) for label, names in HELD],
        plugins=", ".join(plugins[name].label for name in found.plugins),
        needs=restoring.review(get_db(), found),
        remade=_remade(on),
        error=error,
    ), status


@welcome_bp.post("/welcome/restore/unlock")
@limiter.limit("30 per minute")
@new_server
def unlock():
    kept = session.get(UPLOAD)
    if not kept:
        return _upload_page(GONE, 400)
    password = request.form.get("password", "")[:MAX_PASSWORD]
    if not password:
        return _locked(kept["name"], "Type the backup’s password.", 400)
    try:
        jobs.unlock(current_app._get_current_object(), kept["token"], password, kept["name"])
    except PasswordNeeded as error:
        return _locked(kept["name"], str(error), 400)
    except BackupError as error:
        _drop_upload()
        return _upload_page(str(error), 400)
    return redirect(url_for("welcome.review"))


@welcome_bp.post("/welcome/restore/plugins")
@limiter.limit("30 per minute")
@new_server
def ask_for_plugins():
    """Ask for the list of plugins again, to download those the backup has."""
    if session.get(UPLOAD):
        get_db().rollback()
        directory.refresh()  # the review says how it went
    return redirect(url_for("welcome.review"))


@welcome_bp.post("/welcome/restore/discard")
@new_server
def discard():
    _drop_upload()
    return redirect(url_for("welcome.upload"))


@welcome_bp.post("/welcome/restore/start")
@new_server
def restore():
    kept = session.get(UPLOAD)
    if not kept:
        return _upload_page(GONE, 400)
    try:
        run_id = jobs.start_restore(current_app._get_current_object(), None, kept["token"], fresh=True, plugins=restoring.approved(request.form))
    except jobs.SetUp:
        _drop_upload()
        return redirect(url_for("auth.login"))
    except jobs.JobError as error:
        return review(str(error), 409)
    session[RUN] = run_id
    return redirect(url_for("welcome.progress", run_id=run_id))


@welcome_bp.get("/welcome/restoring/<int:run_id>")
def progress(run_id):
    """Answers while everything else is unavailable, to the browser that started it."""
    if session.get(RUN) != run_id:
        abort(404)
    run = jobs.get_run(run_id)
    if run is None:
        abort(404)
    if not run.active:
        # Done, or it failed after the backup's accounts were in place: sign in.
        if run.state == "finished" or has_users(get_db()):
            session.pop(UPLOAD, None)
            return redirect(url_for("welcome.sign_in"))
    kept = session.get(UPLOAD)  # still there when a plugin couldn't be had
    again = "welcome.review" if kept and jobs.upload_path(current_app, kept["token"]) else "welcome.upload"
    done = sum(step["state"] == "done" for step in run.steps)
    return render_template("welcome/progress.html", run=run, again=again, percent=round(100 * done / max(len(run.steps), 1)))


# --- After it, for the admin ------------------------------------------------------------------------------------


def _pending(kind):
    """What's left to show if it's of this kind, else None."""
    found = welcome.pending(get_db())
    return found if found is not None and found["kind"] == kind else None


@welcome_bp.route("/welcome/sign-in", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def sign_in():
    """Signing in to finish the setup: after a restore, or when the admin was signed out on the way. Admins only, as
    nothing else is open yet."""
    db = get_db()
    found = welcome.pending(db)
    if found is None:
        return redirect(url_for("auth.login"))
    if g.principal.is_superuser:
        return redirect(url_for("welcome.after"))
    form = LoginForm()
    if form.validate_on_submit():
        user = authenticate(db, form.identifier.data, form.password.data)
        if user is not None and user.role.is_superuser:
            return signed_in(user, url_for("welcome.after"), form.password.data)
        form.form_errors.append(
            "Invalid email or password." if user is None else "This account isn’t an admin. You can sign in with it once an admin has finished setting up."
        )
    db.rollback()
    return render_template("welcome/sign_in.html", form=form, restored=found["kind"] == welcome.RESTORE, failed=_restore_failed(found))


def _restore_failed(found):
    """Whether the restore broke off after the backup's data was in place."""
    run = jobs.get_run(found["run"]) if found["kind"] == welcome.RESTORE else None
    return run is not None and not run.active and run.state != "finished"


@welcome_bp.get("/welcome/next")
@superuser_required
def after():
    """Where an admin goes on after signing in to a server that has just been set up."""
    found = welcome.pending(get_db())
    if found is None:
        return redirect(url_for("browse.home"))
    if (stop := videos_folder.first()) is not None:
        return stop
    if found["kind"] == welcome.RESTORE:
        return redirect(url_for("welcome.recap"))
    return redirect(url_for("welcome.features" if found.get("settled") or found.get("plugins") else "welcome.joining"))


@welcome_bp.route("/welcome/accounts", methods=["GET", "POST"])
@superuser_required
def joining():
    """Whether others can create accounts: the setting Library → Sign-up has."""
    db = get_db()
    if _pending(welcome.NEW) is None:
        return redirect(url_for("browse.home"))
    if (stop := videos_folder.first()) is not None:
        return stop
    if request.method == "POST":
        mode = request.form.get("mode")
        if mode not in ("open", "closed"):
            abort(400)
        db.rollback()
        with write_transaction() as db:
            set_setting(db, SIGNUP_ENABLED, "true" if mode == "open" else "false")
        return redirect(url_for("welcome.features"))
    directory.ask_if_old(db)  # so the list is here by the next page
    return render_template("welcome/accounts.html", open=signup_enabled(db))


# How long the page waits for the server to have loaded the plugins before the setup goes on without.
LOADING_FOR = timedelta(minutes=2)


def _choosing(view):
    """Only while a new library's plugins aren't settled."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        found = _pending(welcome.NEW)
        if found is None or found.get("settled"):
            return redirect(url_for("browse.home" if found is None else "welcome.intro"))
        return videos_folder.first() or view(found, *args, **kwargs)

    return superuser_required(wrapped)


def _settled():
    """The plugins are here, or won't be: find the videos, and go on."""
    get_db().rollback()
    with write_transaction() as db:
        welcome.note(db, settled=True)
    if scanning.last_run() is None:
        _scan()
    return redirect(url_for("welcome.intro"))


@welcome_bp.get("/welcome/plugins")
@_choosing
def features(found):
    """The plugins the directory suggests to a new server (its `suggested.json`), to choose from; then how installing them goes.
    With none to suggest the setup goes on. `?plugin=`: the ones ticked before, coming **Back**."""
    if found.get("plugins") is not None and "plugin" not in request.args:
        shown = _installing(found["plugins"])
        if shown is not None:
            return shown
    directory.ask_if_old(get_db())
    copy = directory.copy()
    if copy is None:
        return render_template("welcome/features_list.html", asking=directory.asking(), problem=directory.problem())
    offered = fetching.suggested(copy)
    if not offered:
        return _settled()
    before = request.args.getlist("plugin")
    ticked = {p.name for p, on in offered if (p.name in before if "plugin" in request.args else on)}
    return render_template("welcome/features.html", offered=[p for p, _on in offered], ticked=ticked)


def _installing(run_id):
    """How far the run is, or what it couldn't install; the setup goes on once every process has loaded the plugins. Two seeks."""
    run = get_db().get(PluginRun, run_id)
    if run is None:
        return None
    done = [item for item in run.items if run.state == "finished" and not item["error"]]
    failed = [item for item in run.items if item not in done]
    if run.active:
        return render_template("welcome/features_progress.html", items=run.items, step=run.step, steps=fetching.steps(run.step, run.items))
    if done and run.step == "restart":
        return render_template("welcome/features_failed.html", done=done, failed=failed, error=run.error, restart=True)
    if done and not reload.everywhere({item["name"]: item["version"] for item in done}) and utcnow() - run.finished_at < LOADING_FOR:
        return render_template("welcome/features_progress.html", items=done, step="load", steps=fetching.steps("load", done))
    if failed:
        return render_template("welcome/features_failed.html", done=done, failed=failed, error=run.error, restart=False)
    return _settled()


@welcome_bp.get("/welcome/plugins/approve")
@_choosing
def approve(found, error=None, status=200):
    """What the ticked ones can do. With none ticked, the setup goes on."""
    wanted = {value.partition(":")[0] for value in request.values.getlist("plugin")}
    if not wanted:
        return _settled()
    chosen = [
        {
            "name": p.name, "label": p.label, "sha256": p.usable.sha256, "in_short": manifest.in_short(p.usable.said),
            "uses": [(item["group"], item["text"]) for item in p.usable.said["access"]],
        }
        for p, _on in fetching.suggested(directory.copy()) if p.name in wanted
    ]  # fmt: skip
    if not chosen:
        return redirect(url_for("welcome.features"))
    return render_template("welcome/features_approve.html", chosen=chosen, error=error), status


@welcome_bp.post("/welcome/plugins/install")
@_choosing
def install_features(found):
    """Install those whose uses were shown (`plugin`: `name:SHA-256`)."""
    wanted = dict(value.partition(":")[::2] for value in request.form.getlist("plugin"))
    offered = {p.name for p, _on in fetching.suggested(directory.copy())}
    get_db().rollback()
    try:
        if not wanted or not wanted.keys() <= offered:
            raise lifecycle.PluginError(CHANGED)
        run_id = fetching.start(wanted, user_id=g.user.id)
    except lifecycle.PluginError:
        return approve(error=CHANGED, status=409)
    except runs.Busy:  # pressed twice: its page shows the first
        run_id = runs.active_id(get_db(), PluginRun)
        get_db().rollback()
    if run_id is not None:
        with write_transaction() as db:
            welcome.note(db, plugins=run_id)
    return redirect(url_for("welcome.features"))


@welcome_bp.post("/welcome/plugins/ask")
@limiter.limit("30 per minute")
@_choosing
def ask_for_features(found):
    """Ask for the list again."""
    get_db().rollback()
    directory.refresh()  # the page says how it went
    return redirect(url_for("welcome.features"))


@welcome_bp.post("/welcome/plugins/skip")
@_choosing
def skip_features(found):
    """Go on without them, or without those that failed."""
    if runs.active_id(get_db(), PluginRun) is not None:  # from an older page
        return redirect(url_for("welcome.features"))
    return _settled()


@welcome_bp.get("/welcome/ready")
@superuser_required
def intro():
    found = _pending(welcome.NEW)
    if found is None or not found.get("settled"):
        return redirect(url_for("browse.home" if found is None else "welcome.features"))
    there = helper.glance()
    return render_template(
        "welcome/intro.html", files=first_scan(get_db()), profile=g.profile, remade=_remade(_plugins_on()), zone=videos_folder.zone_shown(there), helped=helper.present(),
    )  # fmt: skip


@welcome_bp.get("/welcome/restored")
@superuser_required
def recap():
    """How a new server's restore went."""
    found = _pending(welcome.RESTORE)
    run = jobs.get_run(found.get("run")) if found is not None else None
    if run is None or run.kind != "restore":
        return redirect(url_for("browse.home"))
    if (stop := videos_folder.first()) is not None:
        return stop
    files = first_scan(get_db())
    issues = issues_of(run.result or [])
    missing = _missing_files(get_db()) if files.state == DONE else 0
    return render_template(
        "welcome/recap.html",
        run=run,
        files=files,
        issues=issues,
        missing=missing,
        many=MANY,
        rows=_restored(run.result or []),
        remade=_remade(_plugins_on()),
        zone=videos_folder.zone_shown(helper.glance()),
        helped=helper.present(),
    )


@welcome_bp.post("/welcome/scan")
@superuser_required
def look_again():
    """Look again: another full scan, once the media folder has been put right."""
    if welcome.pending(get_db()) is None:
        return redirect(url_for("browse.home"))
    get_db().rollback()
    _scan()
    return redirect(url_for("welcome.recap" if _pending(welcome.RESTORE) else "welcome.intro"))


@welcome_bp.post("/welcome/done")
@superuser_required
def done():
    """Go to Home: nothing is left to show."""
    if (stop := videos_folder.first()) is not None:
        return stop
    get_db().rollback()
    with write_transaction() as db:
        welcome.finish(db)
    return redirect(url_for("browse.home"))


def _scan():
    try:
        scanning.start(current_app._get_current_object(), g.user.id)
    except scanning.ScanError as error:  # the page says what's wrong (`first_scan`)
        current_app.logger.warning("The first scan didn't start: %s", error)


# What the first scan has come to. `MISSING` and `UNREADABLE` are the media folder's (`scanning.folder_problem`); `AWAY` is it too, on a server that knows what it's on (`helper`).
AWAY = "away"
SCANNING = "scanning"
EMPTY = "empty"
STOPPED = "stopped"
DONE = "done"


@dataclass(frozen=True)
class Files:
    state: str
    seen: int = 0
    error: str = ""


def first_scan(db):
    """How finding the videos is going: the folder itself, then the newest scan (a seek or two)."""
    problem = scanning.folder_problem(current_app)
    if problem == scanning.MISSING and (there := helper.glance()) and there["chosen"] and not there["chosen"]["available"]:
        return Files(AWAY, error=helper.whats_away(there["chosen"]))
    if problem is not None:
        return Files(problem)
    active = scanning.active_run()
    run = active or scanning.last_run()
    if run is None:
        return Files(STOPPED)
    seen = sum(run.counts.get(key, 0) for key in ("seen", "added", "updated", "moved"))
    if active is not None:
        return Files(SCANNING, seen)
    if run.state != "finished":
        return Files(STOPPED, seen, run.error or "")
    if not seen and not db.scalar(select(LibraryStats.visible_videos).where(LibraryStats.id == 1)):
        return Files(EMPTY)
    return Files(DONE, seen)


MANY = 1000


def _missing_files(db):
    """How many of the restored videos have no file here, up to `MANY` + 1: that many entries of an
    index on `status` at most."""
    some = select(MediaFile.id).where(MediaFile.status == "missing").limit(MANY + 1).subquery()
    return db.scalar(select(func.count()).select_from(some))


# --- What a backup held and how it went -------------------------------------------------------------------------

# The review's rows, each some of the backup's sections.
HELD = (
    ("Metadata", ("metadata",)),
    ("Accounts", ("users",)),
    ("Watch history", ("watch_history",)),
    ("Shelves and playlists", ("library_collections", "personal_collections")),
    ("Artwork and subtitles", ("thumbnails", "subtitles")),
)
NOTHING = re.compile(r"(for |from )?0 ")
# What the recap counts of each: the outcomes' chips by their text (`backup/restore.py`), and what to call them.
COUNTED = {
    "metadata": {"records": ("video", "videos"), "series": ("series", "series")},
    "users": {"accounts": ("account", "accounts"), "profiles": ("profile", "profiles")},
    "watch_history": {"resume points": ("resume point", "resume points"), "in My List": ("in My List", "in My List")},
    "library_collections": {"shelves": ("shelf", "shelves")},
    "personal_collections": {"playlists": ("playlist", "playlists")},
    "thumbnails": {"stills": ("still", "stills")},
    "subtitles": {"tracks": ("subtitle track", "subtitle tracks")},
}
# An issue's title, and the page in Library that helps with it. Named, not linked: until the setup is left for Home, no
# other page opens.
ISSUES = {
    "metadata": ("Some metadata wasn’t restored", "Metadata"),
    "users": ("Some accounts weren’t restored", "Users"),
    "import_rules": ("Some import rules weren’t restored", "Import rules"),
    "library_collections": ("Some shelves weren’t restored completely", "Rows"),
    "personal_collections": ("Some playlists weren’t restored completely", None),
    "watch_history": ("Some watch history wasn’t restored", None),
}


@dataclass
class Issue:
    title: str
    lines: list = field(default_factory=list)
    page: str | None = None


def _held(backup, names):
    """What some of a backup's sections hold, without what there's none of: "5 stills", or "None"."""
    parts = [part for n in names for part in describe(n, backup.counts.get(n, {})).split(" · ")]
    return " · ".join(part for part in parts if not NOTHING.match(part)) or "None"


def _restored(result):
    """The recap's rows: `[(label, "1,284 videos · 42 series")]`."""
    chips = {outcome["name"]: {text: count for _kind, count, text in outcome["chips"]} for outcome in result}
    rows = []
    for label, names in HELD:
        parts = [
            f"{count:,} {one if count == 1 else many}"
            for name in names
            for text, (one, many) in COUNTED[name].items()
            if (count := chips.get(name, {}).get(text))
        ]
        rows.append((label, " · ".join(parts) or "None"))
    return rows


def issues_of(result):
    """What didn't come across, from the run's outcomes: their `skip` chips and their notes."""
    issues = []
    for outcome in result:
        name = outcome["name"]
        if name.startswith(jobs.LEFT_OUT):
            issues.append(Issue(f"The {outcome['label']} plugin isn’t on this server", ["Its settings and data were left out."]))
            continue
        lines = [f"{count:,} {text}" if count is not None else text for kind, count, text in outcome["chips"] if kind == "skip"]
        lines = [f"{line[:1].upper()}{line[1:]}." for line in lines] + list(outcome["notes"])
        if lines:
            title, page = ISSUES.get(name, (f"{outcome['label']}: something wasn’t restored", None))
            issues.append(Issue(title, lines, page))
    return issues


def _plugins_on():
    return [name for name in registry.available() if plugin_state.enabled(name)]


def _remade(names):
    """What Sanjuro makes again after a restore, in words: these plugins' part, and the core's."""
    available = registry.available()
    found = [available[n].backup.remade for n in names if n in available and available[n].backup is not None and available[n].backup.remade]
    return " and ".join(filter(None, [", ".join(found), "featured picks"]))
