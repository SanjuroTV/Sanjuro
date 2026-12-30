import fcntl
import os
import shutil
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from argon2 import PasswordHasher
from flask import g
from sqlalchemy import func, select

from sanjuro import create_app, migrate
from sanjuro.auth import passwords
from sanjuro.auth.permissions import can, deny_item, require_permission, sync_permissions
from sanjuro.db import engine, get_db, write_transaction
from sanjuro.models import Profile, Role, User, UserPermission, role_permissions
from sanjuro.plugin_host import registry
from sanjuro.settings import SIGNUP_ENABLED, set_setting

# The tests' example plugin is on every test server, available to install (tests/plugins/example), and so is a
# small one for tests that need two (tests/plugins/second).
registry.EXTRA.extend(["tests.plugins.example", "tests.plugins.second"])
registry.reset()

PASSWORD = "correct horse battery"

# A server's password hashes are slow on purpose, and nearly every test signs people up and in: the tests' are the
# cheapest Argon2 makes. `strong_passwords` has a server's own.
STRONG = passwords._hasher
passwords._hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
passwords._DUMMY_HASH = passwords._hasher.hash("not a real password")


@pytest.fixture
def strong_passwords(monkeypatch):
    """From here on, passwords are hashed as a server does."""
    monkeypatch.setattr(passwords, "_hasher", STRONG)


def until(check, seconds=20):
    """What `check()` returns, once it's something: for work another thread or process does."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError("it never happened")


@contextmanager
def code_gone(name):
    """As if a plugin's code had been deleted. It's put back where it was: the plugins are kept in name order."""
    here = registry.available()
    before = dict(here)
    del here[name]
    try:
        yield
    finally:
        here.clear()
        here.update(before)


@pytest.fixture(scope="session")
def made_once(tmp_path_factory):
    """`made_once(name, make)`: a folder that `make(folder)` filled, once for the whole run, whichever of its processes needs
    it first. Tests only read it, or copy it."""
    root = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        root = root.parent  # each process has a folder of its own in the run's

    def get(name, make):
        folder, draft = root / f"once-{name}", root / f"once-{name}.new"
        with open(root / f"once-{name}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not folder.exists():
                shutil.rmtree(draft, ignore_errors=True)
                draft.mkdir()
                make(draft)
                draft.rename(folder)
        return folder

    return get


@pytest.fixture
def make_app(tmp_path):
    apps = []

    def make(**overrides):
        app = build_app(tmp_path / f"app{len(apps)}", overrides)
        apps.append(app)
        return app

    yield make
    for app in apps:
        with app.app_context():
            engine().dispose()


@pytest.fixture
def app(make_app):
    return make_app()


def build_app(data_dir, overrides):
    data_dir.mkdir()
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "DATA_DIR": data_dir,
            "DATABASE_URL": f"sqlite:///{data_dir / 'test.db'}",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
            "PLUGIN_DIRECTORY": "https://plugins.invalid/index.json",
            **overrides,
        }
    )

    @app.get("/_test/video")
    @require_permission("video.view")
    def video():
        return "watching"

    @app.get("/_test/playlists/<int:owner_id>/edit")
    def edit_playlist(owner_id):
        if not can(g.principal, "playlist.edit", SimpleNamespace(owner_id=owner_id)):
            return deny_item()
        return "editable"

    with app.app_context():
        migrate.upgrade(engine())
        sync_permissions(get_db())
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def cli(app):
    return app.test_cli_runner()


def email_of(name):
    """The tests' accounts sign up as `<name>@example.com`, with a first profile called `name`."""
    return name if "@" in name else f"{name}@example.com"


def signup(client, name, password=PASSWORD, email=None, profile=None):
    """Sign up with `email` (else `<name>@example.com`) and a first profile called `profile` (else `name`)."""
    data = {"email": email or email_of(name), "name": name if profile is None else profile, "password": password}
    response = client.post("/signup", data=data)
    if response.headers.get("Location") != "/welcome":
        return response
    # A new server: this is its admin, who goes straight through the rest of the setup (tests/test_welcome.py has it).
    response = client.post("/welcome/account", data=data)
    return client.post("/welcome/done") if response.status_code == 302 else response


def login(client, identifier, password=PASSWORD):
    """Sign in with an email, or a test account's name (`email_of`)."""
    return client.post("/login", data={"identifier": email_of(identifier), "password": password})


def logout(client):
    return client.post("/logout")


def new_client(app, name):
    client = app.test_client()
    assert login(client, name).status_code == 302
    return client


def account_where(name):
    """A test account by its email, or by any of its profiles' names."""
    by_profile = select(Profile.account_id).where(Profile.name == name).scalar_subquery()
    return (User.email == email_of(name)) | (User.id == by_profile)


def user(app, name):
    with app.app_context():
        return get_db().scalar(select(User).where(account_where(name)))


def profile_id(app, name):
    """The account's first profile (the one it was made with): where its history, My List and playlists go."""
    with app.app_context():
        account = get_db().scalar(select(User.id).where(account_where(name)))
        return get_db().scalar(select(func.min(Profile.id)).where(Profile.account_id == account))


def pref(app, profile, key):
    """A profile's preference as stored (`sanjuro.prefs`), or its default."""
    from sanjuro import prefs

    with app.app_context():
        return prefs.of(get_db(), profile)[key]


def set_pref(app, profile, key, value):
    from sanjuro import prefs

    with app.app_context(), write_transaction() as db:
        _saved, errors = prefs.save(db, profile, {key: value})
        assert not errors, errors


def grant_to_role(app, role_name, code):
    with app.app_context(), write_transaction() as db:
        role = db.scalar(select(Role).where(Role.name == role_name))
        db.execute(role_permissions.insert().prefix_with("OR IGNORE").values(role_id=role.id, permission_code=code))


def revoke_from_role(app, role_name, code):
    with app.app_context(), write_transaction() as db:
        role = db.scalar(select(Role).where(Role.name == role_name))
        db.execute(
            role_permissions.delete().where(
                role_permissions.c.role_id == role.id, role_permissions.c.permission_code == code
            )
        )


def grant_to_user(app, username, code):
    """A permission for one person on top of their role's (Administration → Users does this in the app)."""
    with app.app_context(), write_transaction() as db:
        user = db.scalar(select(User).where(account_where(username)))
        db.add(UserPermission(user_id=user.id, permission_code=code))


def revoke_from_user(app, username, code):
    with app.app_context(), write_transaction() as db:
        user = db.scalar(select(User).where(account_where(username)))
        grant = db.get(UserPermission, (user.id, code))
        if grant is not None:
            db.delete(grant)


def set_signup(app, on):
    with app.app_context(), write_transaction() as db:
        set_setting(db, SIGNUP_ENABLED, "true" if on else "false")
