import os

import click
from flask.cli import AppGroup, with_appcontext
from sqlalchemy import select

from . import migrate
from .auth import profiles as profile_rules
from .auth.accounts import find_user, label, removes_last_admin
from .auth.passwords import MAX_LENGTH, MIN_LENGTH, hash_password
from .auth.permissions import sync_permissions
from .auth.sessions import end_all_sessions
from .db import engine, get_db, write_transaction
from .models import ANONYMOUS_ROLE, Role, User

db_cli = AppGroup("db", help="Manage the database.")
users_cli = AppGroup("users", help="Recover accounts when nobody can sign in. Everything else is in Library → Users.")
library_cli = AppGroup("library", help="Maintain the video library. Scans run from the web admin.")
search_cli = AppGroup("search", help="The search index.")
featured_cli = AppGroup("featured", help="The titles the Movies and Series carousels feature.")
plugins_cli = AppGroup("plugins", help="Plugins: what Library → Plugins → Manage does, from the command line.")
outage_cli = AppGroup(
    "outage",
    help="Take Sanjuro offline for everyone but admins (what Library → Overview → Outage does). Alone: whether it is.",
    invoke_without_command=True,
)


update_cli = AppGroup("update", help="Update Sanjuro to its newest release.")


def register(app):
    app.cli.add_command(db_cli)
    app.cli.add_command(users_cli)
    app.cli.add_command(library_cli)
    app.cli.add_command(search_cli)
    app.cli.add_command(featured_cli)
    app.cli.add_command(plugins_cli)
    app.cli.add_command(outage_cli)
    app.cli.add_command(background_cli)
    app.cli.add_command(update_cli)


@db_cli.command("upgrade")
def db_upgrade():
    """Apply database migrations (the core's, then each installed plugin's) and sync the permission list."""
    migrate.upgrade(engine())
    wrong = migrate.upgrade_installed(engine())
    sync_permissions(get_db())
    for name, error in wrong.items():
        click.echo(f"The {name} plugin's migrations failed, so it's off: {error}", err=True)
    click.echo("Database is up to date.")


def _user(db, identifier):
    """The account with this email, or the one with a profile of this name."""
    user = find_user(db, identifier)
    if user is None and (profile := profile_rules.named(db, identifier.strip())) is not None:
        user = db.get(User, profile.account_id)
    if user is None:
        raise click.ClickException(f"No user matches {identifier!r}.")
    return user


@users_cli.command("set-role")
@click.argument("identifier")
@click.argument("role_name")
def set_role(identifier, role_name):
    """Move a user to a different role."""
    with write_transaction() as db:
        user = _user(db, identifier)
        role = db.scalar(select(Role).where(Role.name == role_name))
        if role is None:
            raise click.ClickException(f"No role named {role_name!r}.")
        if role.name == ANONYMOUS_ROLE:
            raise click.ClickException("The anonymous role can't be assigned to a user.")
        if removes_last_admin(db, user, new_role=role):
            raise click.ClickException("Refusing to remove the last active admin.")
        user.role = role
        name = label(db, user.id)
    click.echo(f"{name} now has the {role.name} role.")


@users_cli.command("reset-password")
@click.argument("identifier")
@click.password_option(prompt="New password")
def reset_password(identifier, password):
    """Set a new password for a user and end their sessions."""
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise click.ClickException(f"Passwords need at least {MIN_LENGTH} characters.")
    password_hash = hash_password(password)
    with write_transaction() as db:
        user = _user(db, identifier)
        user.password_hash = password_hash
        end_all_sessions(db, user.id)
        name = label(db, user.id)
    click.echo(f"Password reset for {name}.")


@library_cli.command("purge")
def library_purge():
    """Delete every missing file now, with its video and metadata (a full scan does after 30 days)."""
    from .library.scan import purge

    click.echo(f"Removed {purge()} missing files.")


@library_cli.command("watch-once")
def library_watch_once():
    """Look at the media folder once, as the watcher does, and scan what changed here, to the end (under bin/dev,
    where the watcher doesn't run). Before any full scan has recorded the folders, runs one."""
    from flask import current_app

    from .library import scanning, watch
    from .plugin_host import state

    state.refresh()  # plugins hear of new videos
    app = current_app._get_current_object()
    app.config["JOB_RUNNER"] = "inline"
    if watch.read().full_at is None:
        try:
            scanning.start(app, None, trigger="nightly")
        except scanning.ScanError as error:
            raise click.ClickException(str(error)) from None
        click.echo("No full scan had recorded the folders: ran one.")
        return
    click.echo(watch.poll(app).capitalize() + ".")


@library_cli.command("recount")
def library_recount():
    """Recompute counters, copies, folded names and id high-water marks from the source rows (reads everything)."""
    from .library.meta import recount

    with write_transaction() as db:
        recount(db)
    click.echo("Counters recomputed.")


@library_cli.command("check")
def library_check():
    """Check every copy, counter and index against its source, changing nothing (reads everything).

    Exits with status 1 when something differs, and says which command fixes it.
    """
    from sqlalchemy.orm import Session

    from .library.check import BY_KEY, SHOWN, check

    # A write transaction, because the check runs `recount` to learn what things should be; rolled back.
    session = Session(engine().execution_options(sqlite_immediate=True))
    try:
        session.begin()
        found = check(session)
        session.rollback()
    finally:
        session.close()
    if not found:
        click.echo(f"Everything checks out ({len(BY_KEY)} checks: " + "; ".join(i.label for i in BY_KEY.values()) + ").")
        return
    fixes = []
    for key, differences in found.items():
        invariant = BY_KEY[key]
        click.echo(f"{invariant.label}: {len(differences)} wrong (kept by {invariant.kept_by})")
        for line in differences[:SHOWN]:
            click.echo(f"  {line}")
        if len(differences) > SHOWN:
            click.echo(f"  … and {len(differences) - SHOWN} more")
        if invariant.fix not in fixes:
            fixes.append(invariant.fix)
    # recount first: it rewrites titles the search index copies.
    fixes.sort(key=lambda fix: fix != "flask library recount")
    click.echo("To fix: " + ", then ".join(fixes) + ".")
    raise SystemExit(1)


@search_cli.command("rebuild")
def search_rebuild():
    """Recreate the search index from the library's tables. Triggers keep it in step; this is for repairs."""
    from .db import write_transaction
    from .library import search_index

    with write_transaction() as db:
        search_index.rebuild(db)
    click.echo("Search index rebuilt.")


@featured_cli.command("refresh")
def featured_refresh():
    """Build today's featured picks now. The container does this nightly; under bin/dev, this is how."""
    from flask import current_app

    from . import runs
    from .library import featured
    from .models import FeaturedRun
    from .plugin_host import state

    state.refresh()  # plugins hear when it's built
    day = featured.today()
    try:
        run_id = runs.claim("featured", "Featured picks are already being built.", {"day": day, "counts": {}})
    except runs.Busy as error:
        raise click.ClickException(str(error)) from None
    featured.build(current_app._get_current_object(), run_id, day)
    counts = get_db().get(FeaturedRun, run_id).counts
    click.echo(
        f"Featured picks for {day}: {counts['movie_picks']} of {counts['movies']} movies, "
        f"{counts['series_picks']} of {counts['series']} series."
    )


@plugins_cli.command("list")
def plugins_list():
    """Each plugin on this server and its state."""
    from .plugin_host import registry, state

    state.refresh()
    for name, plugin in registry.available().items():
        click.echo(f"{name}\t{state.status(name)}\t{plugin.label}")
    for name in state.without_code():
        click.echo(f"{name}\t{state.status(name)}\t{state.label(name)}\t{state.why(name)}")


@plugins_cli.command("browse")
@click.option("--refresh", is_flag=True, help="Ask for the newest list first.")
@click.option("--automatic", type=click.Choice(["on", "off"]), help="Whether the server asks for it by itself, once a day.")
def plugins_browse(refresh, automatic):
    """The plugins that can be installed, from this server's copy of the directory. It's asked for when there's none yet."""
    from .plugin_host import directory, state

    if automatic:
        with write_transaction() as db:
            directory.set_automatic(db, automatic == "on")
        if automatic == "on":
            click.echo("The server asks for the list by itself once a day, while a plugin is installed.")
        else:
            click.echo("The server asks for the list only when an admin does.")
        if not refresh:
            return
    if refresh or directory.copy() is None:
        wrong = directory.refresh()
        if wrong:
            click.echo(wrong, err=True)
    copy = directory.copy()
    if copy is None:
        raise SystemExit(1)
    state.refresh()
    for plugin in copy.directory.plugins.values():
        release, row = plugin.usable, state.recorded(plugin.name)
        if row is not None:
            why = plugin.blocked_why(row.version)
            what = f"{row.version} is installed" + (f", and blocked: {why}" if why else "")
        elif release is None:
            what = plugin.releases[0].why if plugin.releases else "It has no version to install."
        else:
            what = ""
        click.echo("\t".join([plugin.name, release.version if release else "-", plugin.label, f"by {plugin.publisher}", what]).rstrip())
    click.echo(f"Plugins: {len(copy.directory.plugins)}. The list is from {copy.checked:%Y-%m-%d %H:%M} UTC.")


@plugins_cli.command("check-directory")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
def plugins_check_directory(path):
    """Check a directory's list (index.json) before it's published, as a server reads it."""
    from pathlib import Path

    from .plugin_host import directory

    try:
        found = directory.read(Path(path).read_bytes())
    except directory.Unreadable as error:
        raise click.ClickException(str(error)) from None
    if found.left_out:
        raise click.ClickException("\n".join(["Servers would leave out:", *found.left_out]))
    click.echo(f"Servers can read it. Plugins: {len(found.plugins)}")


def _plugin_change(change, done, name):
    from .plugin_host import lifecycle, state

    state.refresh()
    try:
        change(lifecycle, name)
    except lifecycle.PluginError as error:
        raise click.ClickException(str(error)) from None
    click.echo(done.format(name=name))


@plugins_cli.command("install")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Don't ask before installing a file.")
def plugins_install(name, yes):
    """Install a plugin and turn it on, approving everything it uses (listed first). NAME is a plugin that's here, or a
    plugin's file (example-1.2.0.zip): another version of one that's installed replaces it."""
    from .plugin_host import registry

    if name.endswith(".zip") or "/" in name:
        return _install_file(name, yes)
    plugin = registry.available().get(name)
    for item in plugin.access() if plugin is not None else ():
        click.echo(f"  {item.text}")
    _plugin_change(lambda lc, n: lc.install(n), "{name} is installed and on.", name)


def _install_file(path, yes):
    from .plugin_host import installer, lifecycle

    try:
        said, digest, row = installer.look(path)
        click.echo(f"{said['label']} {said['version']}: {said['description']}")
        click.echo(f"License: {said['license'] or 'it doesn’t say'}. SHA-256: {digest}")
        if row is not None:
            click.echo(f"Version {row.version} is installed.")
        for item in said["access"]:
            click.echo(f"  {item['text']}")
        if not yes:
            click.confirm("It's code that can do anything Sanjuro can. Install it, approving all of this?", abort=True)
        said, loading = installer.install(path)
    except lifecycle.PluginError as error:
        raise click.ClickException(str(error)) from None
    click.echo(f"{said['label']} {said['version']} is installed.")
    if loading:
        click.echo("The server is loading it, once no restore is running; its background work starts when no scan, edit or backup is.")
    else:
        click.echo("Restart Sanjuro to load it.")


@plugins_cli.command("update")
@click.argument("name", required=False)
@click.option("--yes", is_flag=True, help="Don't ask, also when a version needs more than was approved.")
def plugins_update(name, yes):
    """Update NAME to the newest version on this server's copy of the directory's list, or without it, every plugin whose newest
    version needs nothing that wasn't approved."""
    import tempfile

    from .plugin_host import directory, fetching, installer, lifecycle, reload, state

    state.refresh()
    if directory.copy() is None:
        raise click.ClickException("This server has no list of plugins yet: flask plugins browse --refresh")
    if name is not None and not state.installed(name):
        raise click.ClickException(f"There's no plugin named {name} installed.")
    found = [u for u in fetching.updates() if name in (None, u.name)]
    if not found:
        click.echo("There's nothing to update.")
        return
    wrong, done = [], False
    with tempfile.TemporaryDirectory(prefix="sanjuro-plugin-") as folder:
        for update in found:
            if update.more and name is None:
                click.echo(f"{update.label} {update.version} needs more than was approved: flask plugins update {update.name}")
                continue
            if name is not None:
                click.echo(f"{update.label} {update.before} is installed. {update.version}:")
                if update.release.notes:
                    click.echo(update.release.notes)
                click.echo(f"Full changelog: {update.changelog}")
                for _group, text in update.more:
                    click.echo(f"  It will also: {text}")
                if not yes:
                    click.confirm("Going back needs a backup from before. Update it?", abort=True)
            release = update.release
            try:
                path = fetching.fetch(
                    folder, update.name, update.label, update.version, url=release.url, sha256=release.sha256, size=release.size,
                    access_hash=release.said["access_hash"],
                )  # fmt: skip
                installer.install(path, load=False)
            except lifecycle.PluginError as error:
                wrong.append(str(error))
                continue
            done = True
            click.echo(f"{update.label} is updated to {update.version}.")
    if done:
        click.echo("The server is loading it." if reload.reload() else "Restart Sanjuro to load it.")
    if wrong:
        raise click.ClickException("\n".join(wrong))


@plugins_cli.command("check")
@click.argument("path", type=click.Path(exists=True))
def plugins_check(path):
    """Check a plugin's files, without running them. PATH is its checkout (the folder with sanjuro_<name>/), or its file."""
    _checked(path)
    click.echo("Nothing wrong found.")


def _checked(path):
    import tempfile
    from pathlib import Path

    from .plugin_host import checks, packages

    try:
        with tempfile.TemporaryDirectory() as scratch:
            if Path(path).is_file():
                packages.unpack(path, scratch)
                path = scratch
            name, package = packages.package_in(path)
            wrong = checks.problems(package, package.name, name)
    except packages.BadPackage as error:
        raise click.ClickException(str(error)) from None
    if wrong:
        raise click.ClickException("\n".join([f"{len(wrong)} wrong:", *wrong]))
    return name


@plugins_cli.command("pack")
@click.argument("folder", type=click.Path(exists=True, file_okay=False))
@click.option("--out", default="dist", show_default=True, type=click.Path(file_okay=False), help="Where to put the file.")
@click.option("--tag", help="Refuse unless this is v and the plugin's version (a release's tag).")
def plugins_pack(folder, out, tag):
    """Make a plugin's file from its checkout: check it, install and uninstall it in an empty library, and write
    plugin.json from its manifest."""
    from .plugin_host import packages, trial

    name = _checked(folder)
    try:
        said = packages.check_description(trial.run("exercise", name, folder=os.path.abspath(folder))["plugin"])
    except (trial.Failed, packages.BadPackage) as error:
        raise click.ClickException(str(error)) from None
    if tag is not None and tag != f"v{said['version']}":
        raise click.ClickException(f"The tag is {tag}, and the plugin's version is {said['version']}: tag v{said['version']}.")
    click.echo(packages.write(folder, said, out))


@plugins_cli.command("libraries")
@click.argument("name")
def plugins_libraries(name):
    """Download the Python packages NAME brings for its own programs, as the server does by itself once it's on, and check that
    About can list each with its license. Prints their folder."""
    from . import licenses
    from .plugin_host import libraries, registry

    plugin = registry.available().get(name)
    if plugin is None:
        raise click.ClickException(f"There's no plugin named {name}.")
    if libraries.file_of(name) is None:
        raise click.ClickException(f"{plugin.label} brings no Python packages.")
    try:
        folder = libraries.download(name)
    except libraries.Failed as error:
        why = error.__cause__ or error
        raise click.ClickException("\n".join([f"They couldn't be downloaded: {why}", *getattr(why, "__notes__", ())])) from None
    wrong = licenses.brought_problems(plugin, folder)
    if wrong:
        raise click.ClickException("\n".join(wrong))
    click.echo(folder)


@plugins_cli.command("enable")
@click.argument("name")
def plugins_enable(name):
    """Turn an installed plugin on."""
    _plugin_change(lambda lc, n: lc.enable(n), "{name} is on.", name)


@plugins_cli.command("disable")
@click.argument("name")
def plugins_disable(name):
    """Turn a plugin off. Its data stays."""
    _plugin_change(lambda lc, n: lc.disable(n), "{name} is off.", name)


@plugins_cli.command("run")
@click.argument("name")
def plugins_run(name):
    """Take one turn of a plugin's background work now, as the server would (under bin/dev, where it doesn't run by
    itself). It follows the schedule set in Library → Plugins → Manage (Background tasks)."""
    from flask import current_app

    from .plugin_host import registry, run_services, state

    state.refresh()
    plugin = registry.available().get(name)
    if plugin is None:
        raise click.ClickException(f"There's no plugin called {name}.")
    if not state.enabled(name):
        raise click.ClickException(f"{plugin.label} isn't on: Library → Plugins → Manage.")
    if not plugin.services and not plugin.queues:
        raise click.ClickException(f"{plugin.label} has no background work.")
    for what, did, wait in run_services(current_app._get_current_object(), name):
        click.echo(f"{what}: {did}; its next turn would be in {int(wait)} s.")


@plugins_cli.command("uninstall")
@click.argument("name")
@click.confirmation_option(prompt="This deletes the plugin's tables, settings and preferences. Go on?")
def plugins_uninstall(name):
    """Uninstall a plugin with its data. Make a backup first to keep a copy."""
    _plugin_change(lambda lc, n: lc.uninstall(n), "{name} is uninstalled.", name)


background_cli = AppGroup("background", help="Background work.")


@background_cli.command("run")
def background_run():
    """Run background work until stopped: what the container runs beside the web server (launcher/)."""
    import logging
    import os

    from flask import current_app
    from flask.logging import default_handler

    from . import background

    # Both processes write to the container's log.
    default_handler.setFormatter(logging.Formatter("[%(asctime)s] background %(levelname)s in %(module)s: %(message)s"))
    app = current_app._get_current_object()
    background.keep_log(app)
    # Playback goes first when every core is busy. What this starts (ffmpeg, a plugin's programs) inherits it.
    os.nice(10)
    app.logger.info("Background work started")
    try:
        background.run(app)
    except background.AlreadyRunning:
        raise click.ClickException("Background work is already running on this data folder.") from None
    app.logger.info("Background work stopped")


@outage_cli.result_callback()
@with_appcontext
def _outage_status(*_args, **_kwargs):
    """After `on` or `off`, and alone: what there is now. A running server has been told (over its socket)."""
    from . import outage

    outage.reload()
    state = outage.current()
    if state.restoring:
        click.echo("A backup is being restored: pages answer 503 until it's done.")
    switched = state.admins
    if switched is None:
        click.echo("No outage: everyone can use Sanjuro." if not state.restoring else "No outage switched on by an admin.")
        return
    who = label(get_db(), switched.by) if switched.by is not None else "a flask command"
    click.echo(f"Outage on since {switched.since:%Y-%m-%d %H:%M} UTC, by {who}: only admins can use Sanjuro.")
    if switched.message:
        click.echo(f"Message: {switched.message}")


@outage_cli.command("on")
@click.argument("message", required=False, default="")
def outage_on(message):
    """Switch an outage on, with a message for viewers (again: change the message)."""
    from . import outage

    with write_transaction() as db:
        outage.switch_on(db, message)


@outage_cli.command("off")
def outage_off():
    """End the outage."""
    from . import outage

    with write_transaction() as db:
        outage.switch_off(db)


def _newest_release():
    """What it can be updated to, asked for now. None, having said so, when it's up to date."""
    from . import updating

    try:
        said = updating.check()
    except updating.CantUpdate as error:
        raise click.ClickException(str(error)) from None
    if updating.offered() is None:
        now = updating.installed()
        if updating.number(said["version"]) < updating.number(now):
            click.echo(f"Sanjuro {now} was withdrawn. A fixed release will have a higher number; there's none yet.")
        else:
            click.echo(f"Sanjuro {now} is the newest release.")
        return None
    return said


@update_cli.command("check")
def update_check():
    """Say whether there's a newer release, and what's new in it."""
    from . import updating

    said = _newest_release()
    if said is not None:
        click.echo(f"Sanjuro {said['version']} is available (this is {updating.installed()}).")
        if said.get("notes"):
            click.echo(f"\n{said['notes']}\n")
        click.echo("To install it: flask update install")


@update_cli.command("install")
def update_install():
    """Update to the newest release. Sanjuro is away for a few minutes, and goes back by itself if the new version doesn't work."""
    import time

    from . import updating

    said = _newest_release()
    if said is None:
        return
    try:
        updating.install(said)
    except updating.CantUpdate as error:
        raise click.ClickException(str(error)) from None
    steps = {
        "downloading": "Downloading Sanjuro…",
        "packages": "Downloading requirements…",
        "trying": "Trying the new version…",
        "switching": "Updating the database. Sanjuro is away for a moment…",
        "confirming": "Starting the new version, and making sure that it keeps running…",
    }
    shown = None
    while True:
        now = updating.progress() or {}
        if now.get("version") == said["version"]:
            if now["state"] == "done":
                click.echo(f"Sanjuro is updated to {said['version']}.")
                return
            if now["state"] == "failed":
                raise click.ClickException(f"Sanjuro wasn’t updated. {updating.why(now['why'])}")
            if now["step"] != shown and now["step"] in steps:
                shown = now["step"]
                click.echo(steps[shown])
        time.sleep(0.5)


@update_cli.command("ready", hidden=True)
def update_ready():
    """For the launcher, before it stops Sanjuro (`sanjuro/start.py`)."""
    from . import updating

    if not updating.get_ready():
        raise SystemExit(updating.BUSY)
