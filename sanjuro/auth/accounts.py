import re
import secrets

from sqlalchemy import func, select

from .. import welcome
from ..db import write_transaction
from ..models import ADMIN_ROLE, ANONYMOUS_ROLE, USER_ROLE, BackupRun, Permission, Role, User, utcnow
from ..settings import DEFAULT_SIGNUP_ROLE, get_setting, signup_enabled
from . import profiles as profile_rules
from .passwords import MAX_LENGTH, MIN_LENGTH, burn_verify, hash_password, needs_rehash, verify_password


class SignupClosed(Exception):
    pass


class AccountTaken(Exception):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field
        self.message = message


def has_users(db):
    # max(id) is one seek; a count would read every user.
    return db.scalar(select(func.max(User.id))) is not None


def normal_email(raw):
    """An email in the form accounts store it (`clean_email`: the domain lower case, an international one in one
    form), or the text as typed, trimmed, when it isn't a valid address."""
    try:
        return clean_email(raw)
    except AccountError:
        return (raw or "").strip()


def find_user(db, email):
    """The account with this email, ignoring case, in either form of its domain: its unique index. Signing in takes
    nothing else."""
    return db.scalar(select(User).where(User.email == normal_email(email)))


def label(db, user_id):
    """How an account is shown: its first profile's name (`profiles.first_names` for several)."""
    return profile_rules.first_names(db, [user_id]).get(user_id) or "someone"


# What the User role can do from the start, beside managing their profiles.
USERS_CAN = ("video.view", "playlist.edit.own")


def _let_users_watch(db):
    """On a new server, with its first account: people who join can watch and make playlists. Library → Roles &
    permissions changes it, and a restore brings the backup's. Servers set up before this keep what they have."""
    role = db.scalar(select(Role).where(Role.name == USER_ROLE))
    if role is not None:
        held = {p.code for p in role.permissions}
        role.permissions.extend(db.scalars(select(Permission).where(Permission.code.in_(set(USERS_CAN) - held))))


def create_admin(email, password, name=None):
    """Create a new server's first account, its admin, which starts the rest of its setup. The welcome flow's alone:
    refused (SignupClosed) once there's any account, or while a restore, which brings the accounts, is running.

    Both are checked under the write lock the account is made under, so two people setting a server up at once can't
    both make one."""
    email, password_hash = clean_email(email), hash_password(password)
    with write_transaction() as db:
        if has_users(db) or db.scalar(select(BackupRun.kind).where(BackupRun.active == 1)) == "restore":
            raise SignupClosed()
        welcome.begin(db, welcome.NEW)
        _let_users_watch(db)
        return _add(db, email, password_hash, name, ADMIN_ROLE)


def create_account(email, password, name=None):
    """Create the account of someone signing up, with the role new accounts get. Refused (SignupClosed) while sign-up
    is closed, and on a server without accounts: its first is `create_admin`'s."""
    email, password_hash = clean_email(email), hash_password(password)
    with write_transaction() as db:
        if not has_users(db) or not signup_enabled(db):
            raise SignupClosed()
        return _add(db, email, password_hash, name, get_setting(db, DEFAULT_SIGNUP_ROLE, USER_ROLE))


def _add(db, email, password_hash, name, role_name):
    """The account, in the caller's write transaction, with its first profile named `name`, or after the email
    (`profile_name`). `email` is as `clean_email` gives it, as every other path stores it, so the same address can't be
    saved in two forms. The email and the name are checked under the write lock, so two can't take the same."""
    role = db.scalar(select(Role).where(Role.name == role_name))
    if role is None or role.name == ANONYMOUS_ROLE:
        raise RuntimeError(f"signup role {role_name!r} is missing or not assignable")
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise AccountTaken("email", "That email is already in use.")
    profile_name, problem = name_for(db, email, name)
    if problem:
        raise AccountTaken("name", problem)
    user = User(email=email, password_hash=password_hash, role=role)
    db.add(user)
    db.flush()
    profile_rules.create_first(db, user, profile_name)
    return user


def authenticate(db, identifier, password):
    """Return the active user these credentials belong to, or None. Reads only; `record_login` writes."""
    user = find_user(db, identifier)
    if user is None:
        burn_verify(password)
        return None
    if not verify_password(user.password_hash, password) or not user.is_active:
        return None
    return user


def rehashed(password_hash, password):
    """A new hash for this password when its stored one has out-of-date parameters, else None.

    Slow on purpose, so the caller does it before taking the write lock."""
    return hash_password(password) if needs_rehash(password_hash) else None


def record_login(db, user_id, new_hash=None):
    """In the caller's write transaction: the time of this sign-in, and the rehashed password if there is one."""
    user = db.get(User, user_id)
    if new_hash is not None:
        user.password_hash = new_hash
    user.last_login_at = utcnow()


# Rules shared by sign-up, Library → Users, your account and the command line.

WORDS = (
    "amber", "anchor", "aspen", "basil", "birch", "cedar", "clover", "comet", "coral", "delta", "ember", "fable",
    "fern", "harbor", "hazel", "indigo", "juniper", "lantern", "maple", "meadow", "nectar", "otter", "pebble",
    "quartz", "raven", "river", "saffron", "sparrow", "summit", "thistle", "tundra", "velvet", "willow", "zephyr",
)


class AccountError(ValueError):
    pass


def email_name(email):
    """The name an email gives a new account's first profile: its user part, before the last `@`."""
    return " ".join((email or "").rpartition("@")[0].split())


def name_for(db, email, typed=None):
    """`(name, problem)`: the first profile's name for a new account, the typed one or else the email's, and why it
    can't be used ("taken", too long), or None. A seek on `ux_profiles_name_all`."""
    name = " ".join((typed or "").split()) or email_name(email)
    if not name:
        return name, "Choose a profile name."
    if len(name) > profile_rules.NAME_MAX:
        return name, f"{name} is longer than {profile_rules.NAME_MAX} characters. Choose a profile name."
    try:
        name = profile_rules.clean_name(name)
    except profile_rules.ProfileError as why:
        return name, str(why)
    if profile_rules.taken(db, name):
        return name, f"{name} is taken on this server. Choose a different profile name."
    return name, None


def clean_email(raw, required=True):
    """A normalized email. Blank is refused, or None when `required` is false. Same check as sign-up."""
    from email_validator import EmailNotValidError, validate_email

    raw = (raw or "").strip()
    if not raw:
        if required:
            raise AccountError("Enter an email address.")
        return None
    if len(raw) > 254:
        raise AccountError("Emails can be at most 254 characters.")
    try:
        return validate_email(raw, check_deliverability=False).normalized
    except EmailNotValidError:
        raise AccountError("Enter a valid email address.") from None


def check_password(password):
    if not MIN_LENGTH <= len(password or "") <= MAX_LENGTH:
        raise AccountError(f"Passwords need at least {MIN_LENGTH} characters.")
    return password


def made_up_password():
    """Three words and a number, like "maple-otter-41-rivet": easy to read out, about 22 bits.

    Only for a password someone is given to sign in with once and then change."""
    words = [secrets.choice(WORDS) for _ in range(3)]
    return f"{words[0]}-{words[1]}-{secrets.randbelow(90) + 10}-{words[2]}"


def email_taken(db, user_id, email):
    """Whether another account has this email: its unique index."""
    return db.scalar(select(User.id).where(User.email == email, User.id != (user_id or 0))) is not None


def removes_last_admin(db, user, *, new_role=None, deactivate=False, delete=False):
    """Whether this change would leave no active user in a superuser role."""
    if not (user.is_active and user.role.is_superuser):
        return False
    if not deactivate and not delete and (new_role is None or new_role.is_superuser):
        return False
    others = db.scalar(
        select(func.count()).select_from(User).join(Role).where(Role.is_superuser, User.is_active, User.id != user.id)
    )
    return others == 0


def device_name(user_agent):
    """ "Firefox 161 on macOS" from a browser's user agent; "Unknown browser" when there isn't one."""
    agent = user_agent or ""
    browser = None
    for name, pattern in (
        ("Edge", r"Edg/(\d+)"),
        ("Firefox", r"Firefox/(\d+)"),
        ("Chrome", r"Chrome/(\d+)"),
        ("Safari", r"Version/(\d+)[\d.]* .*Safari/"),
    ):
        found = re.search(pattern, agent)
        if found:
            browser = f"{name} {found.group(1)}"
            break
    system = next(
        (label for key, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Mac OS X", "macOS"),
                                  ("Windows", "Windows"), ("CrOS", "ChromeOS"), ("Linux", "Linux")) if key in agent),
        None,
    )  # fmt: skip
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or ("Unknown browser" if not agent else agent[:40])
