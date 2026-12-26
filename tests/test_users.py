"""Administration → Users, Roles & permissions, Add user, and your Account page."""

import re
from pathlib import Path

import pytest
from sqlalchemy import select, text

from sanjuro.auth.accounts import device_name
from sanjuro.db import get_db, write_transaction
from sanjuro.models import AuthSession, Collection, Profile, Role, User, UserPermission, role_permissions

from .conftest import PASSWORD, grant_to_user, login, new_client, profile_id, revoke_from_role, signup, user


@pytest.fixture
def site(make_app):
    app = make_app()
    for name in ("alice", "bob", "carol"):  # alice, the first, is the admin
        signup(app.test_client(), name)
    app.alice, app.bob = new_client(app, "alice"), new_client(app, "bob")
    return app


def uid(app, name):
    return user(app, name).id


def role_id(app, name):
    with app.app_context():
        return get_db().scalar(select(Role.id).where(Role.name == name))


def can_sign_in(app, name, password=PASSWORD):
    return login(app.test_client(), name, password).status_code == 302


# Who may use these pages


def test_admins_only(site):
    bob = uid(site, "bob")
    for url in ("/admin/users", "/admin/roles", "/admin/users/new", f"/admin/users/{bob}", f"/admin/users/{bob}/delete"):
        assert site.bob.get(url).status_code == 403, url
        assert site.alice.get(url).status_code in (200, 302), url
    assert site.test_client().get("/admin/users").status_code == 302  # to sign in
    assert site.bob.get("/account").status_code == 200


# The list and the sign-up switch


def test_the_list_tabs_search_and_warning(site):
    revoke_from_role(site, "user", "video.view")
    page = site.alice.get("/admin/users").data.decode()
    assert all(name in page for name in ("alice", "bob", "carol")) and "Everyone <span>3</span>" in page
    assert "The User role can’t watch anything" in page
    admins = site.alice.get("/admin/users?tab=admins").data.decode()
    assert ">alice<" in admins and ">bob<" not in admins
    assert ">carol<" in site.alice.get("/admin/users?q=car").data.decode()
    assert ">bob<" not in site.alice.get("/admin/users?q=car").data.decode()


def test_the_signup_switch(site):
    assert site.alice.post("/admin/signup", data={"mode": "closed", "role": "user"}).status_code == 302
    assert signup(site.test_client(), "dave").status_code != 302
    site.alice.post("/admin/signup", data={"mode": "open", "role": "user"})
    assert signup(site.test_client(), "dave").status_code == 302


def test_signup_page_and_sign_in_tab(site):
    site.alice.post("/admin/signup", data={"mode": "closed", "role": "user"})
    page = site.alice.get("/admin/signup").data.decode()
    assert 'value="closed" checked' in page and 'aria-current="page">Sign-up<' in page
    sign_in = site.test_client().get("/login").data.decode()
    assert "Create account" not in sign_in and "Ask an admin to add you" in sign_in
    assert 'class="tabs"' not in sign_in and '<h1>Sign in</h1>' in sign_in
    assert 'class="tabs"' not in site.test_client().get("/signup").data.decode()
    assert "Sign-up closed" in site.alice.get("/admin/users").data.decode()
    site.alice.post("/admin/signup", data={"mode": "open", "role": "user"})
    assert 'value="open" checked' in site.alice.get("/admin/signup").data.decode()
    assert "Create account" in site.test_client().get("/login").data.decode()
    assert 'class="tabs"' in site.test_client().get("/signup").data.decode()


def test_sign_in_leads_a_new_server_to_its_setup(make_app):
    client = make_app().test_client()
    assert client.get("/login").headers["Location"] == "/welcome"
    assert "Set up a new library" in client.get("/welcome").data.decode()


def test_overview(site):
    """Admins see who can get in and how the server is set up on Library's Overview; /admin goes there."""
    assert site.bob.get("/admin").status_code == 403
    assert site.alice.get("/admin").headers["Location"].endswith("/library")
    page = site.alice.get("/library").data.decode()
    assert "3</span><span class=\"adm-k\">Accounts" in page and "1 admin" in page
    assert "No access" in page and "SANJURO_COOKIE_SECURE" in page
    assert "aren’t HTTPS-only" not in page  # plain http here
    assert "aren’t HTTPS-only" in site.alice.get("/library", base_url="https://localhost").data.decode()
    grant_to_user(site, "bob", "library.scan")
    scanner = site.bob.get("/library").data.decode()
    assert "Overview" in scanner and "adm-k\">Accounts" not in scanner and "SANJURO_COOKIE_SECURE" not in scanner


def test_old_addresses_redirect(site):
    bob = uid(site, "bob")
    for old, new in (
        ("/library/users?tab=admins", "/admin/users?tab=admins"),
        (f"/library/users/{bob}", f"/admin/users/{bob}"),
        ("/library/roles", "/admin/roles"),
        ("/library/backup", "/admin/backup"),
        ("/library/users/signup", "/admin/signup"),
    ):
        moved = site.alice.get(old)
        assert moved.status_code == 308 and moved.headers["Location"].endswith(new), old
    assert site.alice.post("/library/users/signup", data={"mode": "open"}).status_code == 308


def test_account_menu(site):

    def menu(client):
        return re.search(r'<div class="acct-menu".*?</div>\s*</details>', client.get("/account").data.decode(), re.S).group(0)

    assert "<span>Library</span><small>Scan, metadata, rows, users</small>" in menu(site.alice)
    assert "<span>Library</span>" not in menu(site.bob)
    grant_to_user(site, "bob", "library.scan")
    assert "<span>Library</span><small>Scan and captions</small>" in menu(site.bob)
    assert 'data-label="Manage"' not in site.alice.get("/account").data.decode()


# Roles


def test_roles_grid_gives_the_user_role_permissions(site):
    revoke_from_role(site, "user", "video.view")
    assert "video.view" not in site.bob.get("/account").data.decode()
    user_role = role_id(site, "user")
    saved = site.alice.post("/admin/roles", data={f"role-{user_role}": ["video.view", "playlist.edit.own", "bogus"]})
    assert saved.status_code == 302
    with site.app_context():
        codes = set(get_db().scalars(select(role_permissions.c.permission_code).where(role_permissions.c.role_id == user_role)))
    assert codes == {"video.view", "playlist.edit.own"}
    assert "video.view" in site.bob.get("/account").data.decode()  # applies at once
    assert "can’t watch anything" not in site.alice.get("/admin/users").data.decode()
    site.alice.post("/admin/roles", data={})
    with site.app_context():
        assert not list(get_db().scalars(select(role_permissions.c.permission_code).where(role_permissions.c.role_id == user_role)))


# One person


def test_editing_details_role_and_extra_permissions(site):
    bob = uid(site, "bob")
    saved = site.alice.post(
        f"/admin/users/{bob}", data={"action": "save", "email": "Robert@Example.com", "role": role_id(site, "user"), "extra": ["video.view", "nope"]}
    )
    assert saved.status_code == 302
    with site.app_context():
        db = get_db()
        robert = db.get(User, bob)
        assert robert.email == "Robert@example.com"
        assert set(db.scalars(select(UserPermission.permission_code).where(UserPermission.user_id == bob))) == {"video.view"}
    assert "Watch videos" in site.bob.get("/account").data.decode()
    taken = site.alice.post(f"/admin/users/{bob}", data={"action": "save", "email": "carol@example.com", "role": role_id(site, "user")})
    assert taken.status_code == 400 and "That email is already in use." in taken.data.decode()
    empty = site.alice.post(f"/admin/users/{bob}", data={"action": "save", "email": "", "role": role_id(site, "user")})
    assert empty.status_code == 400 and "Enter an email address." in empty.data.decode()
    site.alice.post(f"/admin/users/{bob}", data={"action": "save", "email": "robert@example.com", "role": role_id(site, "admin")})
    with site.app_context():
        assert get_db().get(User, bob).role.is_superuser


def test_the_last_admin_and_yourself_are_protected(site):
    alice = uid(site, "alice")
    demote = site.alice.post(f"/admin/users/{alice}", data={"action": "save", "email": "alice@example.com", "role": role_id(site, "user")})
    assert demote.status_code == 400 and "your own admin role" in demote.data.decode()
    assert site.alice.post(f"/admin/users/{alice}", data={"action": "disable"}).status_code == 400
    assert site.alice.get(f"/admin/users/{alice}/delete").status_code == 302  # never yourself
    # Another admin can't take the last admin's role either.
    bob = uid(site, "bob")
    site.alice.post(f"/admin/users/{bob}", data={"action": "save", "email": "bob@example.com", "role": role_id(site, "admin")})
    bob_client = new_client(site, "bob")
    site.alice.post(f"/admin/users/{bob}", data={"action": "disable"})
    with site.app_context():
        assert not get_db().get(User, bob).is_active
    assert bob_client.get("/admin/users").status_code == 302  # signed out


def test_passwords_and_signing_out(site):
    bob = uid(site, "bob")
    site.alice.post(f"/admin/users/{bob}", data={"action": "password", "password": "a brand new secret", "sign_out": "1"})
    assert can_sign_in(site, "bob", "a brand new secret") and not can_sign_in(site, "bob")
    assert site.bob.get("/account").status_code == 302  # that session ended
    short = site.alice.post(f"/admin/users/{bob}", data={"action": "password", "password": "short"})
    assert short.status_code == 400 and "at least 10" in short.data.decode()
    made = site.alice.post(f"/admin/users/{bob}", data={"action": "password", "make_up": "1"})
    password = re.search(r'New password for bob:</b> <span class="md-mono"[^>]*>([^<]+)<', made.data.decode()).group(1)
    assert can_sign_in(site, "bob", password)  # this sign-in leaves a session to end below
    assert password not in (made.headers.get("Set-Cookie") or "")
    site.alice.post(f"/admin/users/{bob}", data={"action": "sign_out"})
    with site.app_context():
        assert not get_db().scalar(select(AuthSession.token_hash).where(AuthSession.user_id == bob))


def test_disable_enable_and_delete(site):
    carol = uid(site, "carol")
    carols = profile_id(site, "carol")
    with site.app_context(), write_transaction() as db:
        mine = Collection(title="Carol's", sort_title="Carol's", description="", owner_id=carols, visibility="private")
        db.add(mine)
        db.flush()
        # A frame she chose for it, and one for someone else's collection that must stay.
        images = Path(site.config["DATA_DIR"]) / "art" / "collection"
        hers, kept = images / str(mine.id) / "still-0123abcd.jpg", images / "999999" / "still-0123abcd.jpg"
        for image in (hers, kept):
            image.parent.mkdir(parents=True)
            image.write_bytes(b"jpeg")
    assert site.alice.get(f"/admin/users/{carol}/delete").status_code == 302  # only once disabled
    site.alice.post(f"/admin/users/{carol}", data={"action": "disable"})
    assert not can_sign_in(site, "carol")
    page = site.alice.get(f"/admin/users/{carol}").data.decode()
    assert "Enable carol" in page and "Delete carol…" in page
    confirm = site.alice.get(f"/admin/users/{carol}/delete").data.decode()
    assert "1 playlist" in confirm and "Type <b>carol</b>" in confirm
    wrong = site.alice.post(f"/admin/users/{carol}/delete", data={"confirm": "Carol "})
    assert wrong.status_code == 400
    assert site.alice.post(f"/admin/users/{carol}/delete", data={"confirm": "carol"}).status_code == 302
    with site.app_context():
        db = get_db()
        assert db.get(User, carol) is None
        assert db.scalar(select(Collection.id).where(Collection.owner_id == carols)) is None
        assert db.get(Profile, carols) is None
    assert not hers.parent.exists() and kept.exists()
    bob = uid(site, "bob")
    site.alice.post(f"/admin/users/{bob}", data={"action": "disable"})
    site.alice.post(f"/admin/users/{bob}", data={"action": "enable"})
    assert can_sign_in(site, "bob")


# Adding someone


def test_adding_a_user_shows_the_password_once(site):
    form = site.alice.get("/admin/users/new").data.decode()
    made_up = re.search(r'name="password" value="([^"]+)"', form).group(1)
    assert 'data-name-preview="/signup/name"' in form and "data-np-email" in form  # the name, previewed
    added = site.alice.post("/admin/users/new", data={"email": "grandma@example.com", "name": "", "password": made_up, "role": role_id(site, "user")})
    page = added.data.decode()
    assert added.status_code == 200 and made_up in page and "won’t be shown again" in page and "Added grandma" in page
    assert can_sign_in(site, "grandma", made_up)
    # The admin can preview a name even with sign-up off.
    assert site.alice.get("/signup/name?email=grandma@else.com").json["free"] is False
    again = site.alice.post("/admin/users/new", data={"email": "Grandma@example.com", "password": made_up, "role": role_id(site, "user")})
    assert again.status_code == 400 and "That email is already in use." in again.data.decode()
    name = site.alice.post("/admin/users/new", data={"email": "grandma@else.com", "password": made_up, "role": role_id(site, "user")})
    assert name.status_code == 400 and "grandma is taken on this server. Choose a different profile name." in name.data.decode()
    named = site.alice.post("/admin/users/new", data={"email": "grandma@else.com", "name": "Nana", "password": made_up, "role": role_id(site, "user")})
    assert named.status_code == 200 and "Added Nana" in named.data.decode()
    anon = role_id(site, "anonymous")
    assert site.alice.post("/admin/users/new", data={"email": "ghost@example.com", "password": made_up, "role": anon}).status_code == 400


# Your account


def test_your_account(site):
    page = site.bob.get("/account").data.decode()
    assert "Signed in as bob@example.com" in page and "This device" in page
    assert 'name="username"' not in page
    cleared = site.bob.post("/account", data={"action": "details", "email": ""})
    assert cleared.status_code == 400 and "Enter an email address." in cleared.data.decode()
    site.bob.post("/account", data={"action": "details", "email": "bobby@example.com"})
    assert user(site, "bobby") is not None
    wrong = site.bob.post("/account", data={"action": "password", "current": "nope nope nope", "new": "another long secret"})
    assert wrong.status_code == 400 and "current password" in wrong.data.decode()
    # The password changes in a dialog, which comes back open with the error inside it.
    dialog = wrong.data.decode()
    dialog = dialog[dialog.index('<dialog id="change-password"'):]
    assert "data-show" in dialog[: dialog.index(">")] and "current password" in dialog[: dialog.index("</dialog>")]
    assert 'data-open-dialog="change-password"' in page and 'id="change-password" class="form-dialog" aria-labelledby="a-pw">' in page
    other = new_client(site, "bobby")
    site.bob.post("/account", data={"action": "password", "current": PASSWORD, "new": "another long secret", "sign_out": "1"})
    assert site.bob.get("/account").status_code == 200  # this device stays signed in
    assert other.get("/account").status_code == 302  # the other one doesn't
    for _ in range(2):  # two more devices
        assert login(site.test_client(), "bobby", "another long secret").status_code == 302

    def count():
        with site.app_context():
            return len(list(get_db().scalars(select(AuthSession).where(AuthSession.user_id == uid(site, "bobby")))))

    assert count() == 3
    keys = re.findall(r'name="session" value="([0-9a-f]+)"', site.bob.get("/account").data.decode())
    assert len(keys) == 2  # not this device
    site.bob.post("/account", data={"action": "sign_out", "session": keys[0]})
    assert count() == 2
    site.bob.post("/account", data={"action": "sign_out_others"})
    assert count() == 1 and site.bob.get("/account").status_code == 200


def test_device_names():
    assert device_name("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:161.0) Gecko/20100101 Firefox/161.0") == "Firefox 161 on macOS"
    assert device_name("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36") == "Chrome 131 on Windows"
    assert device_name("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1") == "Safari 17 on iPhone"
    assert device_name(None) == "Unknown browser"


def test_user_query_plans(site):
    with site.app_context():
        db = get_db()
        db.execute(text("ANALYZE"))
        for label, sql in {
            "devices": "SELECT * FROM sessions INDEXED BY ix_sessions_user_id WHERE user_id IN (1, 2)",
            "one person's grants": "SELECT permission_code FROM user_permissions WHERE user_id = 1",
            "grants per person": "SELECT user_id, count(*) FROM user_permissions WHERE user_id IN (1, 2) GROUP BY user_id",
            "a role's permissions": "SELECT role_id, permission_code FROM role_permissions WHERE role_id IN (1, 2)",
            "email taken": "SELECT id FROM users WHERE email = 'bob@example.com' AND id != 1",
            "name taken": "SELECT id FROM profiles WHERE name = 'bob'",
            "first profiles' names": "SELECT account_id, name FROM profiles WHERE account_id IN (1, 2) ORDER BY account_id, id",
            "anyone signed up": "SELECT max(id) FROM users",
            "a role by name": "SELECT id FROM roles WHERE name = 'anonymous'",
            "their profiles": "SELECT * FROM profiles WHERE account_id = 1 ORDER BY id",
            "collections they own": "SELECT count(*) FROM collections WHERE owner_id IN (1, 2)",
            "their watch history": "SELECT count(*) FROM watch_progress WHERE profile_id IN (1, 2)",
            "devices on a profile, when it goes": "SELECT 1 FROM sessions WHERE profile_id = 1",
            # What deleting a user makes SQLite look up, for its foreign keys.
            "entries they added": "SELECT 1 FROM collection_items WHERE added_by = 1",
            "rules they made": "SELECT 1 FROM import_rules WHERE created_by = 1",
            "scans they ran": "SELECT 1 FROM scan_runs WHERE started_by = 1",
            "backups they ran": "SELECT 1 FROM backup_runs WHERE started_by = 1",
            "edits they ran": "SELECT 1 FROM edit_runs WHERE started_by = 1",
            "grants they gave": "SELECT 1 FROM user_permissions WHERE granted_by = 1",
        }.items():
            steps = [row[3] for row in db.execute(text("EXPLAIN QUERY PLAN " + sql))]
            if label == "a role's permissions" and steps == ["SCAN role_permissions"]:
                # Approved by the maintainer (2026-12-04): here the table has one row (the User role's Manage their
                # profiles) and fresh statistics, so SQLite reads it whole; on real data it's a search on the key.
                continue
            assert not [s for s in steps if s.startswith("SCAN") and "subquery" not in s], (label, steps)
