from types import SimpleNamespace

import pytest
from sqlalchemy import select

from sanjuro.auth.permissions import Principal, can, sync_permissions
from sanjuro.db import get_db, write_transaction
from sanjuro.models import Permission, UserPermission, role_permissions

from .conftest import grant_to_role, grant_to_user, login, new_client, profile_id, revoke_from_role, revoke_from_user, signup, user


@pytest.fixture
def admin_and_user(app):
    signup(app.test_client(), "alice")
    signup(app.test_client(), "bob")
    return new_client(app, "alice"), new_client(app, "bob")


def test_role_changes_apply_on_the_next_request(app, admin_and_user):
    _, bob = admin_and_user
    revoke_from_role(app, "user", "video.view")
    assert bob.get("/_test/video").status_code == 403

    grant_to_role(app, "user", "video.view")
    assert bob.get("/_test/video").status_code == 200
    assert b"video.view" in bob.get("/account").data

    revoke_from_role(app, "user", "video.view")
    assert bob.get("/_test/video").status_code == 403


def test_user_grants_add_to_the_role(app, admin_and_user):
    _, bob = admin_and_user
    revoke_from_role(app, "user", "video.view")
    grant_to_user(app, "bob", "video.view")
    assert bob.get("/_test/video").status_code == 200
    revoke_from_user(app, "bob", "video.view")
    assert bob.get("/_test/video").status_code == 403


def test_unknown_permission_is_rejected(admin_and_user):
    with pytest.raises(ValueError):
        can(Principal(user=None), "video.veiw")


def test_superuser_passes_every_check(admin_and_user):
    alice, _ = admin_and_user
    assert alice.get("/_test/video").status_code == 200
    assert alice.get("/_test/playlists/999/edit").status_code == 200
    assert b"All permissions" in alice.get("/account").data


def test_anonymous_visitors_use_the_anonymous_role(app, client):
    signup(app.test_client(), "alice")
    response = client.get("/_test/video")
    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login?next=/_test/video")

    grant_to_role(app, "anonymous", "video.view")
    assert client.get("/_test/video").status_code == 200


def test_home_requires_login(app, client):
    signup(app.test_client(), "alice")
    response = client.get("/")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_items_are_hidden_with_404(app, admin_and_user):
    _, bob = admin_and_user
    bob_id = profile_id(app, "bob")  # what's someone's own is their profile's
    revoke_from_role(app, "user", "playlist.edit.own")
    assert bob.get(f"/_test/playlists/{bob_id}/edit").status_code == 404

    grant_to_role(app, "user", "playlist.edit.own")
    assert bob.get(f"/_test/playlists/{bob_id}/edit").status_code == 200
    assert bob.get(f"/_test/playlists/{bob_id + 1}/edit").status_code == 404

    grant_to_role(app, "user", "playlist.edit.any")
    assert bob.get(f"/_test/playlists/{bob_id + 1}/edit").status_code == 200


def test_own_versus_any():
    me, watching = SimpleNamespace(id=1), SimpleNamespace(id=7, account_id=1)
    mine, theirs = SimpleNamespace(owner_id=7), SimpleNamespace(owner_id=1)  # the account's id isn't the profile's

    own = Principal(user=me, permissions=frozenset({"playlist.edit.own"}), profile=watching)
    assert can(own, "playlist.edit", mine)
    assert not can(own, "playlist.edit", theirs)
    assert not can(own, "playlist.edit")

    assert not can(Principal(user=me, permissions=frozenset({"playlist.edit.own"})), "playlist.edit", mine)
    anyone = Principal(user=me, permissions=frozenset({"playlist.edit.any"}), profile=watching)
    assert can(anyone, "playlist.edit", theirs)

    assert not can(Principal(user=None, permissions=frozenset({"playlist.edit.own"})), "playlist.edit", mine)


def test_disabled_user_loses_everything(app, admin_and_user):
    alice, bob = admin_and_user
    grant_to_role(app, "user", "video.view")
    page = f"/admin/users/{user(app, 'bob').id}"
    assert alice.post(page, data={"action": "disable"}).status_code == 302
    assert bob.get("/_test/video").status_code == 302
    assert login(app.test_client(), "bob").status_code == 200

    assert alice.post(page, data={"action": "enable"}).status_code == 302
    assert login(app.test_client(), "bob").status_code == 302


def test_last_admin_is_protected(app, cli, admin_and_user):
    result = cli.invoke(args=["users", "set-role", "alice", "user"])
    assert result.exit_code != 0
    assert "last active admin" in result.output
    assert user(app, "alice").role.name == "admin"

    assert cli.invoke(args=["users", "set-role", "bob", "admin"]).exit_code == 0
    assert cli.invoke(args=["users", "set-role", "alice", "user"]).exit_code == 0
    assert user(app, "alice").role.name == "user"


def test_anonymous_role_cannot_be_assigned(cli, admin_and_user):
    result = cli.invoke(args=["users", "set-role", "bob", "anonymous"])
    assert result.exit_code != 0


def test_each_page_is_on_the_blueprint_for_who_it_is_for(app):
    """Administration is `admin`, Manage library is `manage`, the rest of the site is `browse` (see `library.web`)."""
    old_admin = ("/library/users", "/library/roles", "/library/backup")
    from sanjuro.plugin_host import registry

    for rule in app.url_map.iter_rules():
        blueprint = rule.endpoint.split(".")[0]
        if blueprint in registry.available():
            continue  # a plugin's pages are its own blueprint's
        if rule.rule.startswith("/admin") or rule.rule.startswith(old_admin):
            assert blueprint == "admin", rule.rule
        elif rule.rule.startswith("/library"):
            assert blueprint == "manage", rule.rule
        elif blueprint == "admin":
            raise AssertionError(f"{rule.rule} is an Administration page outside /admin")
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert {"browse.home", "browse.watch", "browse.account", "manage.series_edit", "manage.arrange"} <= endpoints
    assert not any(endpoint.startswith("library.") for endpoint in endpoints)


def test_a_permission_the_app_no_longer_has_leaves_its_roles_and_people(app, admin_and_user):
    with app.app_context():
        with write_transaction() as db:
            db.add(Permission(code="comment.post", description="Post comments"))
        grant_to_role(app, "user", "comment.post")
        grant_to_user(app, "bob", "comment.post")
        sync_permissions(get_db())  # as a server does when it starts
        for held in (role_permissions.c.permission_code, UserPermission.permission_code, Permission.code):
            assert "comment.post" not in set(get_db().scalars(select(held)))
