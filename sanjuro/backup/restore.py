"""Reading a backup zip: checking it, describing it, and loading its sections into an empty library.

A restore replaces this server's data (`replace.py`): the sections here load the
backup into a staging library made by the migrations, which then takes the place
of this one. So each loader only creates; there is nothing of this server's to
match or keep. Users, fields, series and collections are made as the backup has
them, and each metadata record becomes a video, on this server's file with its
fingerprint or on a missing one (`replace.py`).

How a backup is checked, layer by layer, is in
docs/plans/2026-12-08-17-15-00-full-backup.md: the container's version, the
database schema, each section's version, then each file's size and checksum.
"""

import hashlib
import json
import re
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pyzipper
from flask import current_app
from sqlalchemy import delete, select

from .. import migrate, public_ids, schedule
from ..db import write_transaction
from ..fold import fold
from ..auth import avatars
from ..auth import profiles as profile_rules
from ..auth.accounts import name_for
from ..library import art, collection_store, finished, genres, loaders, meta, pages, resume, rules, sets, subtitles
from ..library.suggest import glob_prefix, validate_sets
from ..library.thumbs import thumb_path, wide_path
from ..models import (
    MY_LIST,
    MY_LIST_TITLE,
    USER_ROLE,
    Collection,
    CollectionItem,
    Field,
    FieldValue,
    GenreMapping,
    GenreMappingTarget,
    GenreUnmapped,
    GenreWaiting,
    ImportRule,
    MediaFile,
    PageRow,
    Permission,
    ProfilePref,
    Role,
    SubtitleExtracted,
    SubtitleTrack,
    User,
    UserPermission,
    Video,
    WatchProgress,
    utcnow,
)
from ..plugin_host import backups as plugin_backups, registry
from ..settings import DEFAULT_SIGNUP_ROLE, SIGNUP_ENABLED, set_setting
from . import FORMAT, LABELS, NAMES, OLDEST, VERSION, VERSIONS
from .records import ART, POSTER, plan_records, spoken_language

CHUNK = 500
BATCH = 200
FIELD_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
FLAT_NAME = re.compile(r"[0-9a-f]{64}\..+\.vtt\Z")
SIDE_NAME = re.compile(r"[^/\\]{1,250}\.vtt\Z")
AUTO_NAME = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*\.(vtt|json)\Z")
MAX_NOTES = 50
BAD_ZIP = (zipfile.BadZipFile, pyzipper.BadZipFile)
FILES = {
    "metadata": "metadata.json",
    "library_collections": "library_collections.json",
    "personal_collections": "personal_collections.json",
    "watch_history": "watch_history.json",
    "import_rules": "import_rules.json",
    "settings": "settings.json",
    "users": "users.json",
    "api_keys": "api_keys.json",
}
EMPTY = {
    "metadata": {},
    "library_collections": [],
    "personal_collections": [],
    "watch_history": [],
    "import_rules": [],
    "settings": {},
    "users": [],
    "api_keys": {},
}


class BackupError(Exception):
    pass


class PasswordNeeded(BackupError):
    """The backup is encrypted, and no password (or a wrong one) was given."""


class Backup:
    """An uploaded zip, checked to be a backup this version can restore whole."""

    def __init__(self, path, name=None, password=None):
        self.path = Path(path)
        self.name = name = name or self.path.name
        not_backup = f"{name} isn’t a Sanjuro backup. Upload the .zip that Backup & restore makes."
        try:
            self.zip = pyzipper.AESZipFile(self.path)
        except (*BAD_ZIP, OSError):
            raise BackupError(not_backup) from None
        try:
            self._open(name, not_backup, password)
        except BackupError:
            self.zip.close()
            raise

    def _read_json(self, entry):
        return json.loads(self.zip.read(entry))

    def _open(self, name, not_backup, password):
        try:
            header = self._read_json("backup.json")
        except KeyError:
            header = None
        except (ValueError, RuntimeError, *BAD_ZIP):
            raise BackupError(not_backup) from None
        if header is None:
            # Backups before format 3 have only a plain manifest.
            try:
                old = self._read_json("manifest.json")
            except (KeyError, ValueError, RuntimeError, *BAD_ZIP):
                raise BackupError(not_backup) from None
            if isinstance(old, dict) and old.get("format") == FORMAT and isinstance(old.get("version"), int):
                raise BackupError(
                    f"{name} was made by an earlier Sanjuro (backup format {old['version']}), which this version "
                    "can’t restore. Make a new backup on that server after updating it."
                )
            raise BackupError(not_backup)
        if not isinstance(header, dict) or header.get("format") != FORMAT:
            raise BackupError(not_backup)
        self._check_version(name, header.get("version"))
        self.encrypted = bool(header.get("encrypted"))
        if self.encrypted:
            if not password:
                raise PasswordNeeded(f"{name} is protected with a password.")
            self.zip.setpassword(password.encode())
        try:
            manifest = self._read_json("manifest.json")
        except RuntimeError:
            raise PasswordNeeded("That password isn’t right.") from None
        except (KeyError, ValueError, *BAD_ZIP):
            raise BackupError(not_backup) from None
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise BackupError(not_backup)
        self._check_version(name, manifest.get("version"))
        schema = (manifest.get("schema") or {}).get("core") if isinstance(manifest.get("schema"), dict) else None
        if not isinstance(schema, str) or not migrate.known(schema):
            raise BackupError(f"{name} was made by a newer Sanjuro (its database is newer). Update this server, then upload it again.")
        listed = manifest.get("sections") if isinstance(manifest.get("sections"), dict) else {}
        unknown = sorted(set(listed) - set(LABELS))
        if unknown:
            raise BackupError(f"{name} has parts this version doesn’t know ({', '.join(unknown)}). Update this server, then upload it again.")
        for section, entry in listed.items():
            version = entry.get("version") if isinstance(entry, dict) else None
            if not isinstance(version, int) or version < 1:
                raise BackupError(f"The backup’s {LABELS[section].lower()} can’t be read.")
            oldest, why = OLDEST.get(section, (1, ""))
            if version < oldest:
                raise BackupError(f"{name} {why}.")
            if version > VERSIONS[section]:
                raise BackupError(
                    f"{name} was made by a newer Sanjuro (its {LABELS[section].lower()} are a newer kind). "
                    "Update this server, then upload it again."
                )
        try:
            self.plugins, self.plugins_left_out = plugin_backups.check(manifest.get("plugins"))
        except ValueError as error:
            why, then = (*error.args, "Update this server, then upload it again.")[:2]
            raise BackupError(f"{name} can’t be restored here: {why}. {then}") from None
        self.plugins_absent = plugin_backups.absent(manifest.get("plugins"))
        self.manifest = manifest
        # A section a backup lacks (one added after it was made) restores as empty.
        self.sections = [n for n in NAMES if n in listed]
        self.counts = {n: listed[n].get("counts") if isinstance(listed[n].get("counts"), dict) else {} for n in self.sections}
        self.files = {n: listed[n].get("files") if isinstance(listed[n].get("files"), dict) else {} for n in self.sections}
        self._check_files()
        self._check_admin()

    @staticmethod
    def _check_version(name, version):
        if version == VERSION:
            return
        if isinstance(version, int) and version > VERSION:
            raise BackupError(f"{name} was made by a newer Sanjuro (backup format {version}). Update this server, then upload it again.")
        raise BackupError(
            f"{name} was made by an earlier Sanjuro (backup format {version}), which this version can’t restore."
        )

    def _check_files(self):
        """Each JSON file's size and SHA-256, and each folder's entry count and total size (summed over sections:
        artwork is in several)."""
        damaged = f"{self.name} is damaged: {{}} doesn’t match what the backup recorded. Make the backup again."
        folders = {}
        listed = [self.files[section] for section in self.sections]
        listed += [plugin_backups.section_files(entry) for entry in self.plugins.values()]
        for files in listed:
            for entry, expected in files.items():
                if not isinstance(expected, dict):
                    raise BackupError(damaged.format(entry))
                if entry.endswith("/"):
                    total = folders.setdefault(entry, [0, 0])
                    total[0] += expected.get("entries") or 0
                    total[1] += expected.get("bytes") or 0
                    continue
                try:
                    body = self.zip.read(entry)
                except (KeyError, RuntimeError, *BAD_ZIP):
                    raise BackupError(damaged.format(entry)) from None
                if len(body) != expected.get("bytes") or hashlib.sha256(body).hexdigest() != expected.get("sha256"):
                    raise BackupError(damaged.format(entry))
        found = {}
        for info in self.zip.infolist():
            folder = info.filename.split("/", 1)[0] + "/"
            if folder in folders and "/" in info.filename:
                total = found.setdefault(folder, [0, 0])
                total[0] += 1
                total[1] += info.file_size
        for folder, expected in folders.items():
            if found.get(folder, [0, 0]) != expected:
                raise BackupError(damaged.format(folder))

    def _check_admin(self):
        """Refuse a backup that would leave nobody able to manage this server: no active account in a superuser role."""
        settings = self.json("settings")
        superusers = {
            r["name"] for r in settings.get("roles") or [] if isinstance(r, dict) and r.get("is_superuser") and isinstance(r.get("name"), str)
        }
        users = self.json("users")
        if not any(
            isinstance(u, dict) and u.get("role") in superusers and u.get("is_active", True) for u in users if isinstance(users, list)
        ):
            raise BackupError(
                f"{self.name} has no admin account. Restoring it would leave nobody able to manage this server."
            )

    def json(self, name):
        if name not in self.sections:
            return EMPTY[name]
        try:
            data = self._read_json(FILES[name])
        except (KeyError, ValueError, RuntimeError):
            raise BackupError(f"The backup’s {LABELS[name].lower()} can’t be read.") from None
        return data if isinstance(data, type(EMPTY[name])) else EMPTY[name]

    def thumbnails(self):
        """`[(fingerprint, wide, name in the zip)]`."""
        found = []
        for name in self.zip.namelist():
            if not name.endswith(".jpg"):
                continue
            if name.startswith("thumbs/wide/"):
                found.append((name[len("thumbs/wide/") : -len(".jpg")], True, name))
            elif name.startswith("thumbs/"):
                found.append((name[len("thumbs/") : -len(".jpg")], False, name))
        return [entry for entry in found if 0 < len(entry[0]) <= 255]

    def subtitles(self):
        """`[("flat", filename, zip entry)]` for the current layout, and `("legacy", fingerprint, relative path, zip
        entry)` for a backup made from per-video folders. Anything else is left out."""
        found = []
        for info in self.zip.infolist():
            parts = info.filename.split("/")
            if not parts or parts[0] != subtitles.FOLDER:
                continue
            if len(parts) == 2 and FLAT_NAME.match(parts[1]):
                found.append(("flat", parts[1], info))
                continue
            if len(parts) not in (3, 4) or not FINGERPRINT.match(parts[1]):
                continue
            rest = parts[2:]
            rel = "/".join(rest)
            legacy = (
                len(rest) == 1 and (subtitles.EMBEDDED_NAME.match(rest[0]) or rest[0] in (subtitles.MARKER, subtitles.NOTHING))
            ) or (
                len(rest) == 2 and rest[0] == subtitles.SIDE and SIDE_NAME.match(rest[1]) and not rest[1].startswith(".")
            ) or (
                len(rest) == 2 and rest[0] == subtitles.AUTO and AUTO_NAME.match(rest[1])
            )
            if legacy:
                found.append(("legacy", parts[1], rel, info))
        return found

    def write_plain(self, path):
        """Copy this (decrypted) backup to `path` without a password, entry by entry, keeping dates."""
        with zipfile.ZipFile(path, "w") as out:
            for info in self.zip.infolist():
                copy = zipfile.ZipInfo(info.filename, info.date_time)
                copy.compress_type = info.compress_type if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) else zipfile.ZIP_DEFLATED
                copy.external_attr = info.external_attr
                body = self.zip.read(info)
                if info.filename == "backup.json":
                    body = (json.dumps({"format": FORMAT, "version": VERSION, "encrypted": False}) + "\n").encode()
                out.writestr(copy, body)

    def close(self):
        self.zip.close()


def describe(name, counts):
    """What a section of the backup holds, for people: "1,284 records · 4 fields · 42 series"."""
    def n(key, one, many=None):
        value = counts.get(key, 0) or 0
        return f"{value:,} {one if value == 1 else (many or one + 's')}"

    parts = {
        "metadata": [n("records", "record"), n("fields", "field"), n("series", "series", "series")],
        "thumbnails": [n("stills", "still")],
        "subtitles": [n("tracks", "track"), f"for {n('files', 'file')}"],
        "library_collections": [n("collections", "shelf", "shelves"), n("entries", "entry", "entries")],
        "personal_collections": [n("collections", "playlist"), f"from {n('users', 'user')}"],
        "watch_history": [
            n("progress", "resume point"), f"{counts.get('watch_later', 0):,} in My List", f"from {n('users', 'user')}",
        ],
        "import_rules": [n("rules", "rule")],
        "settings": ["sign-up settings", n("roles", "role")],
        "users": [n("accounts", "account")] + ([n("profiles", "profile")] if "profiles" in counts else []),
        "api_keys": [n("keys", "key")],
    }[name]
    return " · ".join(parts)


def overview(backup, db):
    """What the backup holds, section by section, for the page shown before restoring:
    `[{"name", "label", "holds", "note"}]`. The counts are the manifest's; the one thing read here is how many of
    the backup's records have a file on this server, by the `media_files.fingerprint` index in chunks. The plugins this server
    doesn't have are `restoring.review`'s."""
    found = []
    for name in NAMES:
        entry = {"name": name, "label": LABELS[name], "holds": describe(name, backup.counts.get(name, {})), "note": ""}
        if name not in backup.sections:
            entry["holds"] = "Nothing (the backup was made before this was included)"
        found.append(entry)
    records = backup.json("metadata").get("records") or []
    prints = [
        [f for f in r.get("fingerprints") or [r.get("fingerprint")] if isinstance(f, str)] for r in records if isinstance(r, dict)
    ]
    here = set()
    flat = list(dict.fromkeys(f for fps in prints for f in fps))
    for start in range(0, len(flat), CHUNK):
        chunk = flat[start : start + CHUNK]
        here.update(db.scalars(select(MediaFile.fingerprint).where(MediaFile.fingerprint.in_(chunk))))
    matched = sum(1 for fps in prints if any(f in here for f in fps))
    absent = len(prints) - matched
    note = f"{matched:,} match files here"
    if absent:
        note += f"; {absent:,} {'has' if absent == 1 else 'have'} no file here and will be missing files until a scan finds them (for 30 days)"
    found[NAMES.index("metadata")]["note"] = note
    for name, entry in backup.plugins.items():
        plugin = registry.available()[name]
        counts = (entry.get("section") or {}).get("counts") if isinstance(entry.get("section"), dict) else None
        holds = " · ".join(f"{v:,} {k.replace('_', ' ')}" for k, v in (counts or {}).items() if isinstance(v, int))
        found.append({"name": f"plugin:{name}", "label": plugin.label, "holds": holds or "Whether it’s on", "note": ""})
    return found


@dataclass
class Outcome:
    """What a section restored: chips like ("ok", 4, "accounts"), and notes."""

    name: str
    chips: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    # A plugin's section is labelled with the plugin's name.
    label: str = ""

    def chip(self, kind, count, text):
        if count is None or count:
            self.chips.append([kind, count, text])

    def note(self, text):
        self.notes.append(text)

    def as_dict(self):
        notes = self.notes[:MAX_NOTES]
        if len(self.notes) > MAX_NOTES:
            notes.append(f"…and {len(self.notes) - MAX_NOTES:,} more.")
        return {"name": self.name, "label": self.label or LABELS[self.name], "chips": self.chips, "notes": notes}


@dataclass
class Context:
    data_dir: Path  # the staging folder the files are written to
    # The backup's readable metadata records (`records.Record`), which become videos once this server's files are known.
    records: list = field(default_factory=list)
    # Chosen images copied, of series and videos.
    images: int = 0


def _art_ref(entry, column):
    """A chosen image's files in the zip (`art/...`), from a series, record or collection entry, or None."""
    ref = entry.get(column) if isinstance(entry, dict) else None
    return ref if isinstance(ref, str) and ref.startswith("art/") and len(ref) <= 255 else None


def _adopt(backup, ctx, ref, owner, owner_id, shape):
    """Copy a chosen image from the zip to its owner. Returns the new value, or None if the zip lacks it."""
    images = {}
    for suffix, _width, _height in art.SHAPES[shape][1]:
        try:
            data = backup.zip.read(f"{ref}{suffix}.jpg")
        except KeyError:
            return None
        if not data.startswith(b"\xff\xd8"):
            return None  # not a JPEG
        images[suffix] = data
    return art.adopt(ctx.data_dir, owner, owner_id, shape, images)


def _parse_time(value):
    try:
        return datetime.fromisoformat(str(value).removesuffix("Z"))
    except ValueError:
        return None


def local_owner(db, owner):
    """`(account id, profile id)` for a backup's owner `{email, profile, first}`, or None when there's no such
    account: the profile by its name (unique across the server), else the account by its email and its first profile.
    Seeks on `ux_profiles_name_all` and the email's unique index."""
    if not isinstance(owner, dict):
        return None
    name = owner.get("profile")
    found = profile_rules.named(db, name) if isinstance(name, str) and name else None
    if found is not None:
        return found.account_id, found.id
    account_id = None
    if isinstance(owner.get("email"), str) and owner["email"]:
        account_id = db.scalar(select(User.id).where(User.email == owner["email"]))
    if account_id is None:
        return None
    return account_id, profile_rules.first_id(db, account_id)


def _restore_prefs(db, profile_id, entry):
    """A profile's preferences from the backup. The core's are checked against their definitions (`sanjuro.prefs`)
    and kept only when they differ from the default; a plugin's are kept as they were, as its own code reads them."""
    from ..prefs import CORE, CORE_PREFS

    found = {}
    stored = entry.get("prefs")
    for key, value in (stored.items() if isinstance(stored, dict) else ()):
        if isinstance(key, str) and "." in key and len(key) <= 128 and isinstance(value, str):
            found[key] = value
    core = {pref.key: pref for pref in CORE_PREFS}
    for key, text in found.items():
        pref = core.get(key)
        if pref is not None:
            try:
                value = pref.check(json.loads(text))
            except ValueError:
                continue
            if value == pref.default:
                continue
            text = json.dumps(value)
        elif key.startswith(f"{CORE}."):
            continue
        db.add(ProfilePref(profile_id=profile_id, key=key, value=text))


def _restore_profiles(backup, ctx, db, account_id, entries):
    """An account's profiles from the backup, with their colors and pictures. Returns how many were made."""
    added = 0
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            name = profile_rules.clean_name(entry.get("name"))
        except profile_rules.ProfileError:
            continue
        if profile_rules.by_name(db, account_id, name) is not None or len(profile_rules.of_account(db, account_id)) >= profile_rules.MAX:
            continue
        try:
            profile = profile_rules.create(db, account_id, name, entry.get("color"))
        except profile_rules.ProfileError:
            continue
        added += 1
        _restore_prefs(db, profile.id, entry)
        picture = entry.get("picture")
        if isinstance(picture, str) and picture.startswith("profiles/") and len(picture) <= 64:
            try:
                profile.picture = avatars.copy_in(ctx.data_dir, profile.id, backup.zip.read(picture))
            except (KeyError, avatars.PictureError):
                pass
    return added


def videos_by_fingerprint(db, fingerprints):
    """`{fingerprint: [(video id, visible)]}`: the `media_files.fingerprint` index, in chunks."""
    fingerprints = list(dict.fromkeys(f for f in fingerprints if isinstance(f, str)))
    found = {}
    for start in range(0, len(fingerprints), CHUNK):
        chunk = fingerprints[start : start + CHUNK]
        rows = db.execute(
            select(MediaFile.fingerprint, Video.id, Video.visible)
            .join(Video, Video.file_id == MediaFile.id)
            .where(MediaFile.fingerprint.in_(chunk))
        )
        for fingerprint, video_id, visible in rows:
            found.setdefault(fingerprint, []).append((video_id, visible))
    return found


# On the staging app: `{(fingerprint, path there): [video ids here]}`, what each of the backup's files became.
RESTORED_FILES = "restored_files"


def remember_file(record, video_id):
    """Say that a video here is for a record's file, so entries naming that file find it (`videos_of_entries`)."""
    files = current_app.extensions.setdefault(RESTORED_FILES, {})
    for fingerprint in record.fingerprints:
        files.setdefault((fingerprint, record.path), []).append(video_id)


def videos_of_entries(db, entries):
    """For each entry naming a file (`export.file_entry`), the ids of the videos here it's about, in order: the
    record's with its fingerprint and path, or, when it has no path (an earlier backup), every video with its
    fingerprint, visible ones first. The `media_files.fingerprint` index, in chunks."""
    files = current_app.extensions.get(RESTORED_FILES, {})
    wanted = []
    for entry in entries:
        prints = entry.get("fingerprints") if isinstance(entry.get("fingerprints"), list) else [entry.get("fingerprint")]
        wanted.append(([f for f in prints if isinstance(f, str) and len(f) <= 64], entry.get("path")))
    loose = videos_by_fingerprint(db, [f for prints, path in wanted for f in prints if not path or (f, path) not in files])
    found = []
    for prints, path in wanted:
        ids = []
        for fingerprint in prints:
            known = files.get((fingerprint, path)) if path else None
            ids += known or [i for i, _visible in sorted(loose.get(fingerprint, ()), key=lambda c: (not c[1], c[0]))]
        found.append(list(dict.fromkeys(ids)))
    return found


# Sections, in the order `replace.py` loads them. Each runs in the staging library's app context.


def restore_settings(backup, ctx):
    data = backup.json("settings")
    outcome = Outcome("settings")
    roles = 0
    default = data.get("default_signup_role")
    with write_transaction() as db:
        set_setting(db, SIGNUP_ENABLED, "true" if data.get("signup_enabled") else "false")
        known = set(db.scalars(select(Permission.code)))
        for entry in data.get("roles") or []:
            name = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name.strip():
                continue
            role = db.scalar(select(Role).where(Role.name == name))
            if role is None:
                role = Role(name=name, is_superuser=bool(entry.get("is_superuser")))
                db.add(role)
            if not role.is_superuser:
                codes = {c for c in entry.get("permissions") or [] if c in known}
                role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(codes))))
            roles += 1
        db.flush()
        if isinstance(default, str) and db.scalar(select(Role.id).where(Role.name == default)) is not None:
            set_setting(db, DEFAULT_SIGNUP_ROLE, default)
        else:
            default = None
        # The schedule last: a backup's own wins over the window an older one kept with the captions.
        captions = data.get("captions") if isinstance(data.get("captions"), dict) else {}
        schedule.restore(db, {k: captions[k] for k in ("window", "idle") if k in captions})
        if isinstance(data.get("schedule"), dict):
            schedule.restore(db, data["schedule"])
    state = "on" if data.get("signup_enabled") else "off"
    outcome.chip("ok", None, f"Sign-up {state}, default role “{default or USER_ROLE}”")
    outcome.chip("ok", roles, "roles")
    return outcome


def restore_users(backup, ctx):
    outcome = Outcome("users")
    accounts = profiles = 0
    with write_transaction() as db:
        known = set(db.scalars(select(Permission.code)))
        fallback = db.scalar(select(Role).where(Role.name == USER_ROLE))
        for entry in backup.json("users"):
            if not isinstance(entry, dict):
                continue
            email, password_hash = entry.get("email"), entry.get("password_hash")
            if not isinstance(email, str) or not email or not isinstance(password_hash, str) or not password_hash:
                outcome.note("An account without an email or password couldn’t be read.")
                continue
            if db.scalar(select(User.id).where(User.email == email)) is not None:
                outcome.note(f"“{email}” is in the backup twice; the second was left out.")
                continue
            user = User(
                email=email,
                password_hash=password_hash,
                role=db.scalar(select(Role).where(Role.name == entry.get("role"))) or fallback,
                is_active=bool(entry.get("is_active", True)),
                created_at=_parse_time(entry.get("created_at")) or utcnow(),
            )
            db.add(user)
            db.flush()
            accounts += 1
            made = _restore_profiles(backup, ctx, db, user.id, entry.get("profiles"))
            if not made:
                name, _problem = name_for(db, email)
                profile_rules.create_first(db, user, name)
                made = 1
            profiles += made
            for code in sorted({c for c in entry.get("permissions") or [] if c in known}):
                db.add(UserPermission(user_id=user.id, permission_code=code))
    outcome.chip("ok", accounts, "accounts")
    outcome.chip("ok", profiles, "profiles")
    return outcome


def restore_api_keys(backup, ctx):
    """Kept for the backup's format: keys are restored with their plugins' parts (Lookups' providers'). A backup
    from before then has its keys here; they're left out, and typed again in the plugin's settings."""
    data = backup.json("api_keys")
    outcome = Outcome("api_keys")
    found = data.get("providers") if isinstance(data, dict) else None
    if isinstance(found, dict) and found:
        outcome.note("Keys kept here by an older server aren’t restored: type them again in Lookups → Settings.")
    return outcome


def restore_metadata(backup, ctx):
    data = backup.json("metadata")
    outcome = Outcome("metadata")
    new_fields = new_series = images = 0
    with write_transaction() as db:
        for entry in data.get("fields") or []:
            key = entry.get("key") if isinstance(entry, dict) else None
            if not isinstance(key, str) or not FIELD_KEY.match(key) or key in meta.RESERVED_KEYS or key == meta.KIND_FIELD:
                continue
            if meta.field_by_key(db, key) is not None:
                continue
            new_fields += 1
            db.add(
                Field(
                    key=key,
                    label=str(entry.get("label") or key)[:64],
                    multi=bool(entry.get("multi")),
                    browsable=bool(entry.get("browsable", True)),
                    position=entry.get("position") if isinstance(entry.get("position"), int) else 0,
                    system=False,
                )
            )
        for entry in data.get("series") or []:
            title = meta.clean_text(entry.get("title") or "") if isinstance(entry, dict) else ""
            if not title or meta.series_by_title(db, title, create=False) is not None:
                continue
            new_series += 1
            series = meta.series_by_title(db, title)
            series.description = entry.get("description") if isinstance(entry.get("description"), str) else ""
            series.poster_path = entry.get("poster_path") if isinstance(entry.get("poster_path"), str) else None
            sort_title = meta.clean_text(entry["sort_title"])[:255] if isinstance(entry.get("sort_title"), str) else ""
            series.sort_title = sort_title or title
            series.spoken_language = spoken_language(entry).get("spoken_language")
            for column in ("art_still", "art_poster"):
                ref = _art_ref(entry, column)
                if ref:
                    value = _adopt(backup, ctx, ref, "series", series.id, column[4:])
                    setattr(series, column, value)
                    images += value is not None
    genre_count = _restore_genres(data.get("genres"))
    records = data.get("records") or []
    with write_transaction() as db:
        keys = {k for r in records if isinstance(r, dict) and isinstance(r.get("values"), dict) for k in r["values"]}
        fields = meta.fields_by_key(db, keys)
    plan = plan_records(records, fields)
    ctx.records = plan.created
    outcome.chip("ok", len(plan.created), "records")
    outcome.chip("", plan.duplicates, "duplicates of a shown record, left out")
    outcome.chip("skip", len(plan.invalid), "couldn’t be read")
    outcome.chip("ok", new_fields, "fields")
    outcome.chip("ok", genre_count, "genres")
    outcome.chip("ok", new_series, "series")
    ctx.images += images
    for text in plan.invalid:
        outcome.note(text)
    return outcome


def adopt_images(backup, ctx, db, video, record):
    """A record's chosen still and poster, copied from the zip for its video."""
    still, poster = record.changes.get(ART), record.changes.get(POSTER)
    if still:
        meta.set_art(db, video, _adopt(backup, ctx, still, "video", video.id, "still"))
        ctx.images += video.art_still is not None
    if poster:
        meta.set_poster(db, video, _adopt(backup, ctx, poster, "video", video.id, "poster"))
        ctx.images += video.art_poster is not None


def _restore_genres(data):
    """The backup's genre list and mappings, in place of those the migrations made. Runs before any record, so no
    video uses a genre yet. Returns how many genres there are."""
    if not isinstance(data, dict):
        return 0
    names = list(dict.fromkeys(meta.clean_text(n) for n in data.get("list") or [] if isinstance(n, str) and meta.clean_text(n)))
    mappings = [m for m in data.get("mappings") or [] if isinstance(m, dict) and isinstance(m.get("term"), str)]
    with write_transaction() as db:
        field_ = genres.genre_field(db)
        if field_ is None:
            return 0
        for model in (GenreMappingTarget, GenreMapping, GenreUnmapped, GenreWaiting):
            db.execute(delete(model))
        wanted = {fold(n) for n in names}
        seeded = {v.fold: v.id for v in db.scalars(select(FieldValue).where(FieldValue.field_id == field_.id))}
        stale = [value_id for key, value_id in seeded.items() if key not in wanted]
        if stale:
            db.execute(delete(PageRow).where(PageRow.value_id.in_(stale)))
            db.execute(delete(FieldValue).where(FieldValue.id.in_(stale)))
        for name in names:
            if fold(name) not in seeded:
                genres.add_genre(db, name)
        db.flush()
        by_fold = {v.fold: v.id for v in db.scalars(select(FieldValue).where(FieldValue.field_id == field_.id))}
        for entry in mappings:
            term = meta.clean_text(entry["term"])
            if not term or not fold(term) or fold(term) in by_fold:
                continue  # a genre means itself
            targets = sorted({by_fold[fold(n)] for n in entry.get("genres") or [] if isinstance(n, str) and fold(n) in by_fold})
            genres.set_mapping(db, term, targets)
    return len(names)


def _zip_mtime_ns(info):
    """A zip entry's time, in nanoseconds. Zip times have a resolution of two seconds."""
    return int(time.mktime(info.date_time + (0, 0, -1)) * 1_000_000_000)


def restore_subtitles(backup, ctx):
    """The subtitle files and the catalog. A version-1 backup (per-video folders) is converted as it's read.

    Runs after this server's files are attached, so a stream's language can be read from the file's probe.
    """
    outcome = Outcome("subtitles")
    version = (backup.manifest.get("sections") or {}).get("subtitles", {}).get("version", 1)
    tracks = _restore_flat(backup, ctx) if isinstance(version, int) and version >= 2 else _restore_legacy(backup, ctx)
    outcome.chip("ok", tracks, "tracks")
    return outcome


def _restore_flat(backup, ctx):
    """Version 2: the flat files, and the rows in `subtitles/catalog.json`."""
    try:
        catalog = json.loads(backup.zip.read(f"{subtitles.FOLDER}/catalog.json"))
    except (KeyError, ValueError):
        catalog = {}
    written = 0
    with write_transaction() as db:
        for row in catalog.get("tracks") or []:
            if not isinstance(row, dict) or not FINGERPRINT.match(str(row.get("fingerprint") or "")):
                continue
            name = row.get("name")
            if not isinstance(name, str) or not name.endswith(".vtt") or "/" in name:
                continue
            db.add(
                SubtitleTrack(
                    fingerprint=row["fingerprint"], name=name, language=str(row.get("language") or "und"),
                    generated=bool(row.get("generated")), note=row.get("note") if isinstance(row.get("note"), dict) else None,
                    origin=row.get("origin") if isinstance(row.get("origin"), str) else None,
                    source_mtime_ns=row.get("source_mtime_ns") if isinstance(row.get("source_mtime_ns"), int) else None,
                )
            )
            written += 1
        for fingerprint in catalog.get("extracted") or []:
            if isinstance(fingerprint, str) and FINGERPRINT.match(fingerprint):
                db.add(SubtitleExtracted(fingerprint=fingerprint))
    folder = ctx.data_dir / subtitles.FOLDER
    for kind, name, info in backup.subtitles():
        if kind != "flat":
            continue
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(backup.zip.read(info))
    return written


def _restore_legacy(backup, ctx):
    """Version 1: per-video folders, converted to the flat names and rows."""
    grouped = {}
    for kind, fingerprint, rel, info in backup.subtitles():
        if kind != "legacy":
            continue
        grouped.setdefault(fingerprint, {})[rel] = (backup.zip.read(info), _zip_mtime_ns(info))
    written = 0
    with write_transaction() as db:
        for fingerprint, files in grouped.items():
            subtitles.adopt(db, ctx.data_dir, fingerprint, files)
            written += sum(1 for rel in files if rel.endswith(".vtt"))
    return written


def restore_import_rules(backup, ctx):
    outcome = Outcome("import_rules")
    added = 0
    with write_transaction() as db:
        for entry in backup.json("import_rules"):
            glob = entry.get("glob") if isinstance(entry, dict) else None
            prefix = glob_prefix(glob) if isinstance(glob, str) else None
            if prefix is None:
                outcome.note(f"A rule with the pattern {glob!r} couldn’t be read.")
                continue
            try:
                found_sets = validate_sets(db, entry.get("sets"))
            except meta.MetadataError as error:
                outcome.note(f"The rule for {glob} wasn’t restored: {error}")
                continue
            priority = entry.get("priority") if isinstance(entry.get("priority"), int) else 0
            db.add(ImportRule(glob=glob, prefix=prefix, sets=found_sets, priority=priority))
            added += 1
    outcome.chip("ok", added, "rules")
    return outcome


def restore_thumbnails(backup, ctx):
    """Each still, for the videos showing its file (they're made before this runs)."""
    outcome = Outcome("thumbnails")
    entries = backup.thumbnails()
    with write_transaction() as db:
        videos = videos_by_fingerprint(db, [fingerprint for fingerprint, _wide, _name in entries])
    written = missing = 0
    for fingerprint, wide, name in entries:
        local = videos.get(fingerprint)
        if not local:
            missing += 1
            continue
        data = backup.zip.read(name)
        for video_id, _visible in local:
            destination = (wide_path if wide else thumb_path)(ctx.data_dir, video_id)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            written += 1
    outcome.chip("ok", written, "stills")
    outcome.chip("", missing, "for files not here")
    return outcome


def _restore_collections(backup, ctx, name):
    outcome = Outcome(name)
    personal = name == "personal_collections"
    entries = [c for c in backup.json(name) if isinstance(c, dict)]
    named = [i for c in entries for i in c.get("items") or [] if isinstance(i, dict) and "fingerprint" in i]
    with write_transaction() as db:
        videos = {id(item): ids for item, ids in zip(named, videos_of_entries(db, named))}
    added = dropped = no_owner = 0
    for entry in entries:
        title = meta.clean_text(entry.get("title") or "")[:255]
        if not title:
            continue
        with write_transaction() as db:
            owner_id = account_id = None
            if personal:
                found = local_owner(db, entry.get("owner"))
                if found is None:
                    no_owner += 1
                    continue
                account_id, owner_id = found
            smart = entry.get("rules")
            if smart is not None:
                try:
                    smart = rules.validate(db, smart)
                except (rules.RuleError, meta.MetadataError) as error:
                    outcome.note(f"“{title}” wasn’t restored: its rules don’t fit this library ({error}).")
                    continue
            items = []
            for item in (entry.get("items") or []) if smart is None else []:
                if not isinstance(item, dict):
                    continue
                if "fingerprint" in item:
                    video_id = next(iter(videos[id(item)]), None)
                    if video_id is None:
                        dropped += 1
                    elif ("video", video_id) not in items:
                        items.append(("video", video_id))
                elif "series" in item:
                    series = meta.series_by_title(db, meta.clean_text(str(item["series"])), create=False)
                    if series is None:
                        dropped += 1
                    elif ("series", series.id) not in items:
                        items.append(("series", series.id))
            visibility = entry.get("visibility") if entry.get("visibility") in ("private", "public") else "private"
            # Older backups pinned library collections to Home with `on_home`, and some marked them `hidden`.
            wanted = entry.get("places") if isinstance(entry.get("places"), list) else (["home"] if entry.get("on_home") else [])
            wanted = [] if personal or entry.get("hidden") else [page for page in pages.PAGES if page in wanted]
            if smart is not None:
                wanted = [page for page in wanted if page in pages.SMART_PAGES]
            if not personal:
                # A library collection's own visibility; before it had one, it was visible while on a page.
                shown = entry["visible"] if isinstance(entry.get("visible"), bool) else bool(wanted)
                visibility = "public" if shown else "private"
            now = utcnow()
            collection = Collection(
                id=public_ids.new_id(db, "collection"),
                owner_id=owner_id,
                title=title,
                sort_title=title,
                description=entry.get("description") if isinstance(entry.get("description"), str) else "",
                visibility=visibility,
                rules=smart,
                # A set (`library.sets`); older backups have none.
                is_set=not personal and smart is None and entry.get("set") is True,
                created_at=_parse_time(entry.get("created_at")) or now,
                updated_at=now,
            )
            db.add(collection)
            db.flush()
            added += 1
            chosen = _art_ref(entry, "art_still")
            if chosen:
                collection.art_still = _adopt(backup, ctx, chosen, "collection", collection.id, "still")
            for page in wanted:
                pages.append(db, page, collection_id=collection.id)
            for position, (kind, target) in enumerate(items):
                db.add(
                    CollectionItem(
                        collection_id=collection.id,
                        video_id=target if kind == "video" else None,
                        series_id=target if kind == "series" else None,
                        position=position,
                        added_by=account_id,
                        added_at=now,
                    )
                )
            if not personal:
                # Its videos follow its entries into the set.
                sets.settle(db, collection)
    outcome.chip("ok", added, "playlists" if personal else "shelves")
    outcome.chip("skip", dropped, "entries left out: their files or series aren’t here")
    if personal:
        outcome.chip("skip", no_owner, "left out: their owners aren’t in the backup")
    return outcome


def restore_library_collections(backup, ctx):
    outcome = _restore_collections(backup, ctx, "library_collections")
    _restore_pages(backup, outcome)
    return outcome


def _restore_pages(backup, outcome):
    """Genre rows from the backup's `pages.json`, then each page's rows in the backup's order (`_arrange`)."""
    if "library_collections" not in backup.sections:
        return
    try:
        layout = json.loads(backup.zip.read("pages.json"))
    except (KeyError, ValueError):
        return
    if not isinstance(layout, dict):
        return
    added = 0
    with write_transaction() as db:
        genre_field = meta.field_by_key(db, "genre")
        for page in pages.GENRE_PAGES:
            for entry in layout.get(page) or []:
                if not isinstance(entry, dict) or not isinstance(entry.get("genre"), str) or genre_field is None:
                    continue
                value_id = db.scalar(
                    select(FieldValue.id).where(FieldValue.field_id == genre_field.id, FieldValue.value == entry["genre"])
                )
                if value_id is not None and pages.append(db, page, value_id=value_id):
                    added += 1
        db.flush()
        for page in pages.PAGES:
            _arrange(db, page, layout.get(page), genre_field)
    outcome.chip("ok", added, "genre rows")


def _arrange(db, page, entries, genre_field):
    """Put a page's rows in the backup's order: every row it names (built-in, genre by name, shelf by title) in that
    order, with its shown or hidden; any other row goes after them. A built-in row the page has no stored row for
    yet gets one.

    Reads: the page's rows (`ix_page_rows_page`), and the shelves and genre values they name by primary key."""
    if not isinstance(entries, list):
        return
    stored = list(db.scalars(select(PageRow).where(PageRow.page == page).order_by(PageRow.position, PageRow.id)))
    titles = {c.id: c.title.casefold() for c in loaders.load_collections(db, [r.collection_id for r in stored if r.collection_id])}
    values = {v.id: v.value.casefold() for v in loaders.load_values(db, [r.value_id for r in stored if r.value_id])}

    def key_of(row):
        if row.kind == "builtin":
            return ("builtin", row.builtin)
        if row.kind == "genre":
            return ("genre", values.get(row.value_id))
        return ("collection", titles.get(row.collection_id))

    here = {}
    for row in stored:
        here.setdefault(key_of(row), row)
    wanted = []  # (row or None for a built-in to add, key, shown or None to leave it)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        shown = entry["shown"] if isinstance(entry.get("shown"), bool) else None
        if isinstance(entry.get("builtin"), str) and entry["builtin"] in pages.builtins(page, every=True):
            key = ("builtin", entry["builtin"])
        elif isinstance(entry.get("genre"), str) and genre_field is not None and page in pages.GENRE_PAGES:
            key = ("genre", entry["genre"].casefold())
        elif isinstance(entry.get("collection"), str):
            key, shown = ("collection", meta.clean_text(entry["collection"])[:255].casefold()), None
        else:
            continue
        if key in {k for _row, k, _shown in wanted}:
            continue
        if key in here or key[0] == "builtin":
            wanted.append((here.get(key), key, shown))
    named = {key for _row, key, _shown in wanted}
    order = wanted + [(row, key_of(row), None) for row in stored if key_of(row) not in named]
    for position, (row, key, shown) in enumerate(order):
        if row is None:
            row = PageRow(page=page, kind="builtin", builtin=key[1], shown=True)
            db.add(row)
        row.position = position
        if shown is not None:
            row.shown = shown


def restore_personal_collections(backup, ctx):
    return _restore_collections(backup, ctx, "personal_collections")


def _watch_later(db, profile_id):
    """This profile's My List, made if it has none."""
    found = collection_store.watch_later_id(db, profile_id)
    if found is not None:
        return found
    now = utcnow()
    collection = Collection(
        id=public_ids.new_id(db, "collection"),
        title=MY_LIST_TITLE,
        sort_title=MY_LIST_TITLE,
        description="",
        owner_id=profile_id,
        visibility="private",
        purpose=MY_LIST,
        created_at=now,
        updated_at=now,
    )
    db.add(collection)
    db.flush()
    return collection.id


def _my_list_items(person):
    """One person's My List from a backup, in order."""
    items = person.get("my_list")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _times_finished(point, when):
    """`(times, last)` of a backup's progress entry. One from before finished watches were counted says only whether
    it was finished: once, when it was last watched."""
    times = point.get("times_finished")
    if not isinstance(times, int) or isinstance(times, bool) or times < 0:
        times = 1 if point.get("completed") else 0
    return times, (_parse_time(point.get("last_finished_at")) or when) if times else None


def restore_watch_history(backup, ctx):
    outcome = Outcome("watch_history")
    people = [u for u in backup.json("watch_history") if isinstance(u, dict)]
    saved = [_my_list_items(person) for person in people]
    named = [p for u in people for p in u.get("progress") or [] if isinstance(p, dict)]
    named += [item for items in saved for item in items if "fingerprint" in item]
    with write_transaction() as db:
        videos = {id(entry): ids for entry, ids in zip(named, videos_of_entries(db, named))}
    points = missing = queued = no_owner = 0
    for person, items in zip(people, saved):
        with write_transaction() as db:
            found = local_owner(db, person)
            if found is None:
                no_owner += 1
                continue
            account_id, profile_id = found
            touched = set()  # the series whose episodes' progress is restored
            for point in person.get("progress") or []:
                if not isinstance(point, dict):
                    continue
                local = videos[id(point)]
                if not local:
                    missing += 1
                    continue
                when = _parse_time(point.get("updated_at")) or utcnow()
                times, last_finished = _times_finished(point, when)
                position = point.get("position_s") if isinstance(point.get("position_s"), (int, float)) else 0
                for video_id in local:
                    row = db.get(WatchProgress, (profile_id, video_id))
                    video = db.get(Video, video_id)
                    touched.add(video.series_id)
                    fresh_row = row is None
                    if fresh_row:
                        row = WatchProgress(profile_id=profile_id, video_id=video_id, times_finished=0)
                        db.add(row)
                    # Two of the backup's files are one here: the higher count, and the newer point, win.
                    if times > row.times_finished:
                        row.times_finished, row.last_finished_at = times, last_finished
                    if not fresh_row and row.updated_at >= when:
                        continue
                    row.position_s, row.completed, row.updated_at = position, bool(point.get("completed")), when
                    points += 1
                    resume.touch(db, profile_id, video, when, row.completed)
            db.flush()
            for series_id in touched - {None}:
                finished.refresh(db, series_id, profile_id)
            wanted, wanted_sets = [], []
            for item in items:
                if "fingerprint" in item:
                    video_id = next(iter(videos[id(item)]), None)
                    if video_id is not None:
                        wanted.append((video_id, None))
                elif "series" in item:
                    series = meta.series_by_title(db, meta.clean_text(str(item["series"])), create=False)
                    if series is not None:
                        wanted.append((None, series.id))
                elif "set" in item:
                    found_set = collection_store.collection_titled(db, None, meta.clean_text(str(item["set"])))
                    shown = db.get(Collection, found_set) if found_set is not None else None
                    if shown is not None and shown.is_set:
                        wanted_sets.append(shown.id)
            for set_id in dict.fromkeys(wanted_sets):
                collection_store.append_entry(db, _watch_later(db, profile_id), set_id=set_id, added_by=account_id)
                queued += 1
            fresh = list(dict.fromkeys(wanted))
            if fresh:
                collection_store.append_entries(db, _watch_later(db, profile_id), fresh, account_id)
                queued += len(fresh)
    outcome.chip("ok", points, "resume points")
    outcome.chip("ok", queued, "in My List")
    outcome.chip("", missing, "for files not here")
    outcome.chip("skip", no_owner, "people left out: not in the backup’s accounts")
    if any(isinstance(u.get("ratings"), list) and u["ratings"] for u in people):
        # Ratings are the Ratings plugin's part of a backup now: an older server kept them here.
        outcome.note("Ratings an older server kept with the watch history aren’t restored.")
    return outcome


# Loaded before this server's files are attached to the records.
BEFORE_FILES = {
    "settings": restore_settings,
    "users": restore_users,
    "api_keys": restore_api_keys,
    "metadata": restore_metadata,
    "subtitles": restore_subtitles,
    "import_rules": restore_import_rules,
}
# Loaded after: they point at videos.
AFTER_FILES = {
    "thumbnails": restore_thumbnails,
    "library_collections": restore_library_collections,
    "personal_collections": restore_personal_collections,
    "watch_history": restore_watch_history,
}
