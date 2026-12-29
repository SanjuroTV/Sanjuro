from dataclasses import dataclass, field
from functools import wraps

from flask import abort, g, redirect, request, url_for
from sqlalchemy import delete, inspect, select, union

from ..models import ANONYMOUS_ROLE, Permission, Profile, Role, User, UserPermission, role_permissions

# Every permission the app knows about. Names are `area.action`; actions that
# depend on who owns the item come as a `.own` / `.any` pair.
PERMISSIONS = {
    "video.view": "Watch videos",
    "library.edit": "Edit library metadata, fields, genres, import rules and shelves",
    "library.scan": "Scan the media folder and manage background queues",
    "playlist.edit.own": "Create and edit your own playlists",
    "playlist.edit.any": "Edit anyone's playlists",
    "profile.manage": "Add, rename and delete their own account's profiles",
}


# Permissions in groups, with plain words, for Roles & permissions, a person's page and their account.
GROUPS = (
    ("Watching", (("video.view", "Watch videos", "See Movies, Series and Playlists, and play videos."),)),
    ("Playlists", (
        ("playlist.edit.own", "Make their own playlists", "Create playlists and use My List, and edit their own."),
        ("playlist.edit.any", "Edit anyone’s playlists", "Including other people’s private ones."),
    )),
    ("Profiles", (
        ("profile.manage", "Manage their profiles",
         "Add, rename and delete the profiles on their account, and change their pictures. Everyone can pick and switch between the profiles they have."),
    )),
    ("Library", (
        ("library.edit", "Edit the library", "Metadata, fields, genres, import rules and shelves. Opens Library."),
        ("library.scan", "Scan the media folder", "Start and stop scans, and pause background queues or move videos to their front. Opens Library."),
    )),
)  # fmt: skip
LABELS = {code: label for _group, rows in GROUPS for code, label, _hint in rows}
# Anything the app knows but the groups don't list still shows, under its code.
assert set(LABELS) <= set(PERMISSIONS)


def groups():
    known = set(LABELS)
    extra = tuple((code, code, PERMISSIONS[code]) for code in PERMISSIONS if code not in known)
    return GROUPS + ((("Other", extra),) if extra else ())


@dataclass(frozen=True)
class Principal:
    """Who is making the request, and what they're allowed to do.

    `user` is the account, whose role and grants are the permissions, for every profile on it. `profile` is who's
    watching on this device: what they watch and keep is theirs, and `.own` actions are about their things. None
    until someone picks one (Who's watching?).
    """

    user: User | None
    permissions: frozenset[str] = field(default_factory=frozenset)
    is_superuser: bool = False
    profile: Profile | None = None

    @property
    def is_authenticated(self):
        return self.user is not None


def _is_ownership_action(action):
    return f"{action}.own" in PERMISSIONS or f"{action}.any" in PERMISSIONS


def can(principal, action, thing=None):
    """Decide whether `principal` may perform `action`, optionally on `thing`.

    For ownership actions such as `playlist.edit`, `.any` allows it on every
    item and `.own` allows it when `thing.owner_id` is the principal's profile.
    """
    ownership = _is_ownership_action(action)
    if action not in PERMISSIONS and not ownership:
        raise ValueError(f"unknown permission: {action}")
    if principal.is_superuser:
        return True
    if not ownership:
        return action in principal.permissions
    if f"{action}.any" in principal.permissions:
        return True
    if f"{action}.own" in principal.permissions and thing is not None and principal.profile is not None:
        return getattr(thing, "owner_id", None) == principal.profile.id
    return False


def load_principal(db, user, profile=None):
    if user is None or not user.is_active:
        role = db.scalar(select(Role).where(Role.name == ANONYMOUS_ROLE))
        if role is None:
            return Principal(user=None)
        codes = db.scalars(
            select(role_permissions.c.permission_code).where(role_permissions.c.role_id == role.id)
        )
        return Principal(user=None, permissions=frozenset(codes), is_superuser=role.is_superuser)

    codes = db.scalars(
        union(
            select(role_permissions.c.permission_code).where(role_permissions.c.role_id == user.role_id),
            select(UserPermission.permission_code).where(UserPermission.user_id == user.id),
        )
    )
    if profile is not None and profile.account_id != user.id:
        profile = None
    return Principal(user=user, permissions=frozenset(codes), is_superuser=user.role.is_superuser, profile=profile)


def sync_permissions(db):
    """Make the permissions table match PERMISSIONS. Removed codes cascade away."""
    if not inspect(db.get_bind()).has_table("permissions"):
        return
    existing = {p.code: p for p in db.scalars(select(Permission))}
    for code, description in PERMISSIONS.items():
        if code in existing:
            existing[code].description = description
        else:
            db.add(Permission(code=code, description=description))
    stale = set(existing) - set(PERMISSIONS)
    if stale:
        db.execute(delete(Permission).where(Permission.code.in_(stale)))
    db.commit()


def deny():
    """Respond to a page the current principal may not use."""
    if not g.principal.is_authenticated:
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
    abort(403)


def deny_item():
    """Respond to an item the current principal may not use, without revealing it exists."""
    if not g.principal.is_authenticated:
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
    abort(404)


def require_permission(action):
    if action not in PERMISSIONS:
        raise ValueError(f"unknown permission: {action}")

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not can(g.principal, action):
                return deny()
            return view(*args, **kwargs)

        return wrapped

    return decorator


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.principal.is_authenticated:
            return deny()
        return view(*args, **kwargs)

    return wrapped
