from datetime import timedelta
from urllib.parse import urlencode

from sqlalchemy import select, update

from sanjuro.db import get_db, write_transaction
from sanjuro.extensions import limiter
from sanjuro.models import AuthSession, Profile, utcnow

from .conftest import PASSWORD, login, logout, new_client, signup, user


def test_session_cookie_flags(app, client):
    signup(client, "alice")
    logout(client)
    response = login(client, "alice")
    cookie = next(h for h in response.headers.getlist("Set-Cookie") if h.startswith("sanjuro_session="))
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie


def test_each_login_gets_a_new_token(app, client):
    signup(client, "alice")
    first = client.get_cookie("sanjuro_session").value
    logout(client)
    login(client, "alice")
    assert client.get_cookie("sanjuro_session").value != first


def test_logout_ends_the_session(app, client):
    signup(client, "alice")
    token = client.get_cookie("sanjuro_session").value
    logout(client)

    replay = app.test_client()
    replay.set_cookie("sanjuro_session", token)
    assert replay.get("/").status_code == 302


def test_force_logout(app):
    """Administration → Users → Sign out everywhere."""
    signup(app.test_client(), "alice")  # first account: admin
    signup(app.test_client(), "bob")
    admin, browser = new_client(app, "alice"), new_client(app, "bob")
    assert browser.get("/account").status_code == 200
    bob_id = user(app, "bob").id
    assert admin.post(f"/admin/users/{bob_id}", data={"action": "sign_out"}).status_code == 302
    assert browser.get("/account").status_code == 302


def test_reset_password_ends_sessions(app, cli):
    signup(app.test_client(), "alice")
    browser = new_client(app, "alice")
    result = cli.invoke(args=["users", "reset-password", "alice"], input="a brand new password\n" * 2)
    assert result.exit_code == 0, result.output
    assert browser.get("/").status_code == 302
    assert login(app.test_client(), "alice").status_code == 200
    assert login(app.test_client(), "alice", "a brand new password").status_code == 302


def test_expired_session_is_rejected(app, client):
    signup(client, "alice")
    with app.app_context(), write_transaction() as db:
        db.execute(update(AuthSession).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert client.get("/").status_code == 302


def test_idle_session_is_extended(app, client):
    signup(client, "alice")
    stale = utcnow() - timedelta(days=29)
    with app.app_context(), write_transaction() as db:
        db.execute(update(AuthSession).values(last_seen_at=stale, expires_at=stale + timedelta(days=30)))
    response = client.get("/")
    assert response.status_code == 200
    assert any(h.startswith("sanjuro_session=") for h in response.headers.getlist("Set-Cookie"))


def test_next_only_redirects_within_the_site(app, client):
    signup(client, "alice")
    logout(client)
    for target, expected in (("/somewhere", "/somewhere"), ("//evil.example", "/"), ("https://evil.example", "/")):
        response = client.post(f"/login?next={target}", data={"identifier": "alice@example.com", "password": PASSWORD})
        assert response.headers["Location"] == expected, target
        logout(client)


def test_csrf_is_required(app):
    signup(app.test_client(), "alice")
    app.config["WTF_CSRF_ENABLED"] = True
    client = app.test_client()
    response = client.post("/login", data={"identifier": "alice@example.com", "password": PASSWORD})
    assert response.status_code == 400
    page = client.get("/login")
    assert b'name="csrf_token"' in page.data


def test_login_is_rate_limited(make_app):
    app = make_app(RATELIMIT_ENABLED=True)
    limiter.reset()
    signup(app.test_client(), "alice")
    client = app.test_client()
    statuses = [login(client, "nobody", "wrong password!").status_code for _ in range(11)]
    assert statuses[:10] == [200] * 10
    assert statuses[10] == 429
    assert b"Too many attempts" in login(client, "nobody").data


def test_pages_work_without_javascript(app, client):
    signup(app.test_client(), "alice")
    for path in ("/login", "/signup"):
        page = client.get(path)
        assert page.status_code == 200
        assert b'<form method="post"' in page.data
    # Both pages' one shared script only steadies the move between them (auth-transition.js): without it, the tabs are
    # links. Sign-up's other only previews the profile name; the form posts and is checked without it.
    for path, expected in (("/login", 1), ("/signup", 2)):
        page = client.get(path).data.decode()
        assert page.count("<script") == expected and "js/auth-transition.js" in page
    assert "js/name-preview.js" in client.get("/signup").data.decode()


def test_signing_in_while_something_else_writes(app, client, monkeypatch):
    """Another writer committing while the password is checked (a scan, a player saving its place) used to
    make the sign-in's commit fail with "database is locked"; it writes in a transaction of its own now."""
    from sanjuro.auth import accounts
    from sanjuro.models import Setting

    signup(client, "alice")
    logout(client)
    real = accounts.verify_password

    def verify_while_writing(password_hash, password):
        with write_transaction() as other:
            other.merge(Setting(key="elsewhere", value=str(utcnow())))
        return real(password_hash, password)

    monkeypatch.setattr(accounts, "verify_password", verify_while_writing)
    response = login(client, "alice")
    assert response.status_code == 302 and client.get_cookie("sanjuro_session") is not None
    assert user(app, "alice").last_login_at is not None


def test_a_refresh_while_something_else_writes(app, client):
    signup(client, "alice")
    token = client.get_cookie("sanjuro_session").value
    with app.app_context(), write_transaction() as db:
        db.execute(update(AuthSession).values(last_seen_at=utcnow() - timedelta(minutes=10)))
    response = client.get("/")
    assert any(h.startswith("sanjuro_session=") for h in response.headers.getlist("Set-Cookie"))
    assert client.get_cookie("sanjuro_session").value == token


def test_next_never_leaves_the_site(app, client):
    signup(client, "alice")
    with app.app_context():
        url = f"/profiles/{get_db().scalar(select(Profile.id))}"
    for target in ("/\\evil.example", "//evil.example", "https://evil.example", "/ok\x00", "/\tevil"):
        response = client.post(url, data={"name": "alice", "next": target})
        assert response.headers["Location"] == "/profiles/manage", target
        response = client.post(f"{url}?{urlencode({'next': target})}", data={"name": "alice"})
        assert response.headers["Location"] == "/profiles/manage", target
    assert client.post(url, data={"name": "alice", "next": "/movies?x=1"}).headers["Location"] == "/movies?x=1"
