import threading

from argon2 import Type, extract_parameters
from sqlalchemy import select

from sanjuro.auth.accounts import SignupClosed, create_admin
from sanjuro.db import get_db
from sanjuro.models import User

from .conftest import PASSWORD, login, set_signup, signup, user


def test_first_user_is_admin_and_later_users_get_default_role(app, client):
    assert b"Create admin account" in client.get("/welcome/account").data
    assert signup(client, "alice").status_code == 302
    assert user(app, "alice").role.name == "admin"

    other = app.test_client()
    assert b"Create admin account" not in other.get("/signup").data
    assert signup(other, "bob").status_code == 302
    assert user(app, "bob").role.name == "user"


def test_two_first_accounts_at_once_make_one_admin(app):
    """The other is refused, rather than becoming a user who wasn't asked for."""
    barrier = threading.Barrier(2)
    errors = []

    def attempt(name):
        try:
            with app.app_context():
                barrier.wait()
                create_admin(f"{name}@example.com", PASSWORD)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=attempt, args=(name,)) for name in ("first", "second")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert [type(error) for error in errors] == [SignupClosed]
    with app.app_context():
        assert [u.role.name for u in get_db().scalars(select(User))] == ["admin"]


def test_sign_in_takes_the_email_ignoring_case(app, client):
    signup(client, "Alice", email="alice@example.com")
    client.post("/logout")
    for identifier in ("alice@example.com", "ALICE@example.com"):
        fresh = app.test_client()
        response = fresh.post("/login", data={"identifier": identifier, "password": PASSWORD})
        assert response.status_code == 302, identifier
        assert b"Signed in as alice@example.com" in fresh.get("/account").data
    # A profile's name isn't a way in.
    response = app.test_client().post("/login", data={"identifier": "Alice", "password": PASSWORD})
    assert response.status_code == 200 and b"Invalid email or password." in response.data


def test_bad_credentials_get_one_generic_error(app, client):
    signup(client, "alice")
    for identifier, password in (("alice", "wrong password!"), ("nobody", PASSWORD)):
        response = login(app.test_client(), identifier, password)
        assert response.status_code == 200
        assert b"Invalid email or password." in response.data


def test_emails_and_profile_names_are_unique_ignoring_case(app, client):
    signup(client, "alice", email="alice@example.com")
    other = app.test_client()
    assert b"That email is already in use." in signup(other, "bob", email="Alice@Example.com").data
    taken = signup(other, "ALICE", email="alice@elsewhere.com").data.decode()
    assert "ALICE is taken on this server. Choose a different profile name." in taken
    assert user(app, "alice@elsewhere.com") is None  # nothing made


def test_the_profile_name_comes_from_the_email_when_left_empty(app, client):
    assert signup(client, "x", email="foo@hotmail.com", profile="").status_code == 302
    assert user(app, "foo") is not None and user(app, "foo").email == "foo@hotmail.com"
    other = app.test_client()
    # foo@gmail.com would be "foo" too: refused until another name is chosen.
    refused = signup(other, "x", email="foo@gmail.com", profile="").data.decode()
    assert "foo is taken on this server. Choose a different profile name." in refused
    assert signup(other, "x", email="foo@gmail.com", profile="Foo G").status_code == 302
    assert user(app, "Foo G").email == "foo@gmail.com"
    long = signup(app.test_client(), "x", email="a-very-long-user-part-indeed@example.com", profile="").data.decode()
    assert "longer than 20 characters" in long


def test_the_name_preview(app, client):
    signup(client, "alice")
    visitor = app.test_client()
    assert visitor.get("/signup/name?email=bob@example.com").json == {"name": "bob", "free": True, "problem": None}
    taken = visitor.get("/signup/name?email=alice@else.com").json
    assert taken["free"] is False and taken["name"] == "alice" and "taken on this server" in taken["problem"]
    typed = visitor.get("/signup/name?email=alice@else.com&name=Ally").json
    assert typed == {"name": "Ally", "free": True, "problem": None}
    page = visitor.get("/signup").data.decode()
    assert 'data-name-preview="/signup/name"' in page and 'data-np-email' in page and 'id="np-hint" aria-live="polite"' in page
    set_signup(app, False)
    assert visitor.get("/signup/name?email=bob@example.com").status_code == 403


def test_signup_validation(client):
    assert b"Enter a valid email address." in signup(client, "alice", email="not-an-email").data
    assert b"at least 10 characters" in signup(client, "alice", password="short").data


def test_signup_switched_off(app, client, cli):
    signup(client, "alice")
    set_signup(app, False)

    visitor = app.test_client()
    page = visitor.get("/signup")
    assert page.status_code == 200
    assert b"Signups are closed" in page.data
    assert signup(visitor, "bob").status_code == 403
    assert user(app, "bob") is None

    set_signup(app, True)
    assert signup(visitor, "bob").status_code == 302


def test_first_admin_can_sign_up_even_with_signup_off(app, client, cli):
    set_signup(app, False)
    assert signup(client, "alice").status_code == 302
    assert user(app, "alice").role.name == "admin"


def test_emails_are_kept_in_one_form(app, client):
    """Sign-up stores an email as Add account and Account settings do (the domain lower case, an international one in
    one form), and signing in finds it however its domain is typed."""
    signup(client, "alice", email="Alice@EXAMPLE.com")
    signup(app.test_client(), "bob", email="bob@xn--bcher-kva.example")
    assert user(app, "alice").email == "Alice@example.com"
    assert user(app, "bob").email == "bob@bücher.example"
    for identifier in ("alice@example.com", "bob@bücher.example", "bob@xn--bcher-kva.example", "BOB@BÜCHER.example"):
        response = app.test_client().post("/login", data={"identifier": identifier, "password": PASSWORD})
        assert response.status_code == 302, identifier
    # The same address in its other form is the same account.
    again = signup(app.test_client(), "bobby", email="bob@bücher.example").data.decode()
    assert "That email is already in use." in again
    token = app.test_client().post("/api/v1/session", json={"identifier": "bob@XN--BCHER-KVA.example", "password": PASSWORD})
    assert token.status_code == 200 and token.json["user"]["email"] == "bob@bücher.example"


def test_a_name_with_a_control_character_says_so(app):
    from sanjuro.auth.accounts import name_for
    from sanjuro.db import get_db

    with app.app_context():
        db = get_db()
        assert name_for(db, "x@example.com", "a\x07b")[1] == "Profile names are 1 to 20 characters."
        assert "longer than 20 characters" in name_for(db, "x@example.com", "a" * 21)[1]


def test_passwords_are_hashed_as_a_server_does_and_weaker_hashes_replaced(app, client, request):
    signup(client, "alice")  # with the tests' cheap hashes
    weak = user(app, "alice").password_hash
    request.getfixturevalue("strong_passwords")
    assert login(app.test_client(), "alice", "wrong password!").status_code == 200
    assert user(app, "alice").password_hash == weak
    assert login(app.test_client(), "alice").status_code == 302
    strong = user(app, "alice").password_hash
    assert strong != weak
    found = extract_parameters(strong)
    # What OWASP asks of Argon2id at least: 19 MiB, twice.
    assert found.type is Type.ID and found.memory_cost >= 19 * 1024 and found.time_cost >= 2
    assert login(app.test_client(), "alice").status_code == 302
    assert user(app, "alice").password_hash == strong
