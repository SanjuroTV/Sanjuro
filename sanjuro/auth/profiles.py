"""Profiles: the people watching on one account (`models.Profile`).

An account has one to `MAX` profiles, in the order they were made. Each has a name (unique across the server,
ignoring case for A–Z), a color from `PALETTE`, and optionally a picture (`avatars`). The account is shown by its
first profile's name (`first_names`, `accounts.label`). What someone watches and keeps belongs to their
profile; the account keeps the password, role, permissions and devices. Profiles aren't a boundary between the people
on an account: anyone signed in to it can open any of its profiles.

Every read here is a range of `ix_profiles_account (account_id)`, at most `MAX` rows, a primary-key seek, or a seek
on `ux_profiles_name_all (name)`.
"""

import re

from sqlalchemy import func, select

from ..models import Collection, Profile, utcnow

MAX = 5
NAME_MAX = 20
# The accent red first (an account's first profile, like the avatar before profiles), then the avatar palette.
PALETTE = ("#d6403a", "#3b5b7a", "#8a4b3c", "#4d6b4f", "#6a4f7a", "#7a6a3b", "#3b6f72", "#5a5f66")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class ProfileError(ValueError):
    pass


def clean_name(raw):
    name = " ".join((raw or "").split())
    if not name or len(name) > NAME_MAX or CONTROL.search(name):
        raise ProfileError(f"Profile names are 1 to {NAME_MAX} characters.")
    return name


def clean_color(raw, fallback=PALETTE[0]):
    return raw if raw in PALETTE else fallback


def of_account(db, account_id):
    """This account's profiles, in the order they were made: a range of `ix_profiles_account`."""
    return list(db.scalars(select(Profile).where(Profile.account_id == account_id).order_by(Profile.id)))


def of_accounts(db, account_ids):
    """`{account_id: [profiles]}` for several accounts in one statement (Users): `account_id IN (...)`."""
    found = {account_id: [] for account_id in account_ids}
    if account_ids:
        for profile in db.scalars(
            select(Profile).where(Profile.account_id.in_(list(account_ids))).order_by(Profile.account_id, Profile.id)
        ):
            found[profile.account_id].append(profile)
    return found


def only_profile_id(db, account_id):
    """The account's profile when it has exactly one (a new session starts on it), else None."""
    ids = list(db.scalars(select(Profile.id).where(Profile.account_id == account_id).order_by(Profile.id).limit(2)))
    return ids[0] if len(ids) == 1 else None


def first_id(db, account_id):
    """The account's first profile: `min(id)` on `ix_profiles_account`, one seek."""
    return db.scalar(select(func.min(Profile.id)).where(Profile.account_id == account_id))


TAKEN = "That name is taken on this server."


def by_name(db, account_id, name):
    """A profile of this account by name, ignoring case: one seek on `ux_profiles_name_all`."""
    return db.scalar(select(Profile).where(Profile.name == name, Profile.account_id == account_id))


def named(db, name):
    """The profile with this name anywhere on the server, ignoring case, or None: one seek on `ux_profiles_name_all`."""
    return db.scalar(select(Profile).where(Profile.name == name))


def taken(db, name, except_id=None):
    """Whether another profile on the server has this name."""
    found = named(db, name)
    return found is not None and found.id != except_id


def first_names(db, account_ids):
    """`{account_id: its first profile's name}`, in one statement: the accounts' profiles, a range of
    `ix_profiles_account` each (at most `MAX` rows an account), and the first of each by id."""
    ids = list(dict.fromkeys(account_ids))
    found = {}
    if ids:
        rows = db.execute(
            select(Profile.account_id, Profile.name).where(Profile.account_id.in_(ids)).order_by(Profile.account_id, Profile.id)
        )
        for account_id, name in rows:
            found.setdefault(account_id, name)
    return found


def next_color(taken):
    """The first palette color no profile on the account has yet (the first again once all are used)."""
    return next((color for color in PALETTE if color not in taken), PALETTE[0])


def create_first(db, user, name):
    """A new account's first profile: the one it's shown by. ProfileError when the name is taken."""
    name = clean_name(name)
    if taken(db, name):
        raise ProfileError(TAKEN)
    profile = Profile(account_id=user.id, name=name, color=PALETTE[0], created_at=utcnow())
    db.add(profile)
    db.flush()
    return profile


def create(db, account_id, name, color=None, **fields):
    """Add a profile to an account, in the caller's write transaction. ProfileError past `MAX` or for a name
    another profile on the server has."""
    name = clean_name(name)
    existing = of_account(db, account_id)
    if len(existing) >= MAX:
        raise ProfileError(f"An account can have {MAX} profiles.")
    if taken(db, name):
        raise ProfileError(TAKEN)
    color = clean_color(color, next_color({p.color for p in existing}))
    profile = Profile(account_id=account_id, name=name, color=color, created_at=utcnow(), **fields)
    db.add(profile)
    db.flush()
    return profile


def rename(db, profile, name, color=None):
    name = clean_name(name)
    if taken(db, name, except_id=profile.id):
        raise ProfileError(TAKEN)
    profile.name = name
    if color is not None:
        profile.color = clean_color(color, profile.color)


def deletable(db, profile):
    """Whether it can go: an account keeps at least one profile."""
    return db.scalar(select(Profile.id).where(Profile.account_id == profile.account_id, Profile.id != profile.id).limit(1)) is not None


def owned_counts(db, profile_ids):
    """`{profile_id: playlists}` for several profiles in one statement: `ix_collections_owner`, grouped."""
    found = dict.fromkeys(profile_ids, 0)
    if profile_ids:
        found.update(
            db.execute(
                select(Collection.owner_id, func.count())
                .where(Collection.owner_id.in_(list(profile_ids)), Collection.purpose.is_(None))
                .group_by(Collection.owner_id)
            ).all()
        )
    return found


def collection_ids(db, profile_ids):
    """Every collection of these profiles (playlists and My List), whose images go with them: `ix_collections_owner`."""
    if not profile_ids:
        return []
    return list(db.scalars(select(Collection.id).where(Collection.owner_id.in_(list(profile_ids)))))


def as_json(profile, picture_url=None):
    return {"id": profile.id, "name": profile.name, "color": profile.color, "picture": picture_url}
