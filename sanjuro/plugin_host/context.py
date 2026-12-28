"""`PluginContext`: what a plugin's code reaches the server through. Its sessions run in its database scope; its
settings, preferences, files and programs are its own, and checked against its access."""

import logging
import os
import re
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path

from flask import current_app, g, render_template
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import engine, get_db, write_transaction
from ..library.probe import run_tool as _run_tool
from ..models import Setting
from ..settings import set_setting
from . import access, libraries, registry, state
from .access import AccessDenied


def _variable(name):
    """A name as an environment variable has it: "omdb-key" is `OMDB_KEY`."""
    return re.sub(r"[^A-Z0-9]", "_", name.upper())


class Settings:
    """The plugin's own settings, `plugin.<name>.<key>` in `settings`, read by primary key. One given to the server as
    `SANJURO_PLUGIN_<NAME>_<KEY>` in its environment is used instead of what's saved."""

    def __init__(self, name):
        self.prefix = f"plugin.{name}."
        self.variables = f"SANJURO_PLUGIN_{_variable(name)}_"

    def given(self, key):
        """What the server's environment says a setting is, or None when it says nothing (or is empty)."""
        return os.environ.get(self.variables + _variable(key)) or None

    @access.core_api
    def many(self, db, keys):
        """`{key: value}` for those that are set: one statement, primary keys `IN (...)`."""
        rows = db.execute(select(Setting.key, Setting.value).where(Setting.key.in_([self.prefix + k for k in keys])))
        saved = {key[len(self.prefix):]: value for key, value in rows}
        return saved | {key: value for key in keys if (value := self.given(key)) is not None}

    def get(self, db, key, default=None):
        return self.many(db, [key]).get(key, default)

    @access.core_api
    def set(self, db, key, value):
        set_setting(db, self.prefix + key, value)
        db.flush()  # in the core's scope: a flush in the plugin's would be refused


class Prefs:
    """Profiles' preferences that are the plugin's, `<name>.<key>` (`sanjuro.prefs`): declared in its manifest
    (`Plugin.prefs`), typed, read with the rest of the profile's and saved through the same `prefs.save`."""

    def __init__(self, name):
        self.prefix = f"{name}."

    @access.core_api
    def get(self, db, profile_id, key, default=None):
        from .. import prefs

        found = prefs.of(db, profile_id).get(self.prefix + key)
        return default if found is None else found

    @access.core_api
    def set(self, db, profile_id, key, value):
        """Save one; ValueError when it isn't declared or doesn't fit."""
        from .. import prefs

        _saved, errors = prefs.save(db, profile_id, {self.prefix + key: value})
        if errors:
            raise ValueError(next(iter(errors.values())))


class PluginContext:
    def __init__(self, plugin):
        self.plugin = plugin
        self.name = plugin.name
        self.settings = Settings(plugin.name)
        self.prefs = Prefs(plugin.name)
        self.log = logging.getLogger(f"sanjuro.plugins.{plugin.name}")

    @property
    def app(self):
        return current_app._get_current_object()

    @property
    @access.core_api
    def user_id(self):
        """Who's signed in (None for nobody). Read in the core's scope: after a rollback, `g.user` loads again."""
        return g.user.id if g.get("user") is not None else None

    @property
    @access.core_api
    def user_name(self):
        from ..auth import accounts
        from ..db import get_db

        return accounts.label(get_db(), g.user.id) if g.get("user") is not None else None

    @property
    @access.core_api
    def profile_id(self):
        """The profile watching (None for none)."""
        return g.profile.id if g.get("profile") is not None else None

    def queue(self, name):
        """One of its queues (`Plugin.queues`), kept and run by the core: `sanjuro.queues.handle.QueueHandle`."""
        from ..queues.handle import QueueHandle

        handles = self.__dict__.setdefault("_queues", {})
        if name not in handles:
            handles[name] = QueueHandle(self.name, name)
        return handles[name]

    def wake(self, service):
        """Cut one of its services' wait short, so it takes its next turn now (work queued to the front)."""
        from .. import background

        background.wake(f"{self.name}:{service}")

    @property
    def enabled(self):
        return state.enabled(self.name)

    def policy(self):
        return state.policy(self.name)

    @contextmanager
    def scope(self):
        """Run the block in the plugin's database scope."""
        if access.current() is not None and access.current().name == self.name:
            yield
            return
        with access.scope(self.policy()):
            yield

    def db(self):
        """This request's read session."""
        return get_db()

    @contextmanager
    def read(self):
        """A read session of its own, in the plugin's scope."""
        with self.scope(), Session(engine()) as session:
            yield session

    @contextmanager
    def write(self):
        """A write transaction (BEGIN IMMEDIATE), in the plugin's scope."""
        with self.scope(), write_transaction() as session:
            yield session

    @cached_property
    def files(self):
        """Its own folder, `DATA_DIR/plugins/<name>/`, made when first asked for."""
        folder = Path(current_app.config["DATA_DIR"]) / "plugins" / self.name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @property
    def has_libraries(self):
        """Whether the Python packages its programs use (`Plugin.libraries`) are here. Its queues wait for them by themselves."""
        return not libraries.missing(self.name)

    @property
    def media(self):
        """The media folder, read-only, when its manifest says it reads the video files."""
        if not self.plugin.media:
            raise AccessDenied(f"{self.plugin.label} doesn't say it reads the video files.")
        return Path(current_app.config["CONTENT_DIR"])

    @access.core_api
    def render(self, template, **values):
        """Render one of its templates (the core's layout and helpers read in the core's scope)."""
        return render_template(template, **values)


def _program(command):
    """The program a command runs: its first word, or what `nice` (and its `-n N`) runs."""
    parts = list(command)
    if parts and Path(parts[0]).name == "nice":
        parts = parts[1:]
        if parts[:1] == ["-n"]:
            parts = parts[2:]
        elif parts and parts[0].startswith("-n"):
            parts = parts[1:]
    return Path(parts[0]).name if parts else ""


def run_tool(command, **kwargs):
    """Run a program (as `library.probe.run_tool`) when the scope's plugin names it in its manifest; `nice` may lead it."""
    policy = access.current()
    if policy is not None:
        program = _program(command)
        if program not in policy.programs:
            raise AccessDenied(f"{policy.name} doesn't say it runs {program}.")
    return _run_tool(command, **kwargs)


def _python_module(command):
    """The module a `python -m <module>` command runs, or None."""
    for i, part in enumerate(command[:-2]):
        if Path(part).name.startswith("python") and command[i + 1] == "-m":
            return command[i + 2]
    return None


def run_child(command, should_stop, on_line, cwd=None):
    """Run a program as `background.run_child` does, when the scope's plugin names it: a program in its manifest
    (`programs`), or one of its own modules run as a program (`children`, `python -m <package>.<module>`).
    `nice` may lead it. Its own has the packages the plugin brings (`libraries`) on its path; without them it raises RuntimeError."""
    from .. import background

    policy, env = access.current(), None
    if policy is not None:
        plugin = registry.available()[policy.name]
        module = _python_module(command)
        folder = registry.folder(policy.name)
        added = [str(folder)] if folder is not None else []  # its code isn't on the server's own path
        if module is not None:
            if module not in {f"{plugin.package}.{child}" for child in plugin.children}:
                raise AccessDenied(f"{policy.name} doesn't say it runs {module}.")
            if libraries.missing(policy.name):
                raise RuntimeError("its libraries aren’t downloaded yet")
            if (brought := libraries.folder(policy.name)) is not None:
                added.append(str(brought))
        else:
            program = _program(command)
            if program not in policy.programs:
                raise AccessDenied(f"{policy.name} doesn't say it runs {program}.")
        if added:
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [*added, os.environ.get("PYTHONPATH")]))}
    return background.run_child(command, should_stop, on_line, cwd=cwd, env=env)


def fetch(url, timeout):
    """GET an outside address, `(status, headers, body)`, when the scope's plugin names its host in its manifest
    (`hosts`). Raises OSError and its kin when there's no answer."""
    from urllib.parse import urlsplit

    from .. import outside

    policy = access.current()
    if policy is not None:
        plugin = registry.available()[policy.name]
        host = (urlsplit(url).hostname or "").lower()
        if urlsplit(url).scheme != "https" or host not in {h.lower() for h, _why in plugin.hosts}:
            raise AccessDenied(f"{policy.name} doesn't say it calls {host or url}.")
    return outside.get(url, timeout)


def context(name):
    """The context of an available plugin."""
    contexts = current_app.extensions.setdefault("sanjuro.plugin_contexts", {})
    if name not in contexts:
        contexts[name] = PluginContext(registry.available()[name])
    return contexts[name]
