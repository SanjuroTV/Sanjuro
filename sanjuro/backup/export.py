"""Writing a backup zip: every section, always.

Every section is a whole-table copy (approved in the plan's "Table scans and
approvals"): big tables are read in primary-key ranges, so no read holds a
transaction open for long. Thumbnails are named by the fingerprint of the file
they were made from, so another server can put them on its own videos.
Subtitles are files named by fingerprint, and a catalog of the rows that list them.

`backup.json` says what the file is and whether it's encrypted, and is never
encrypted itself. With a password, everything after it is (AES-256).
`manifest.json` versions each layer: the zip, the app, the database schema and
each section, with each file's size and SHA-256 so a reader can check them
before replacing anything.
"""

import hashlib
import json
import os
import time
from pathlib import Path

import pyzipper
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import licenses, migrate, schedule
from ..db import engine
from ..library import art, genres, meta, review, subtitles
from ..library.paging import fetch_page
from ..library.thumbs import thumb_path, wide_path
from ..models import (
    MY_LIST,
    Collection,
    CollectionItem,
    FieldValue,
    ImportRule,
    MediaFile,
    PageRow,
    Profile,
    ProfilePref,
    Role,
    Series,
    SubtitleExtracted,
    SubtitleTrack,
    User,
    UserPermission,
    Video,
    WatchProgress,
    utcnow,
)
from ..auth import avatars
from ..plugin_host import backups as plugin_backups
from ..settings import DEFAULT_SIGNUP_ROLE, SIGNUP_ENABLED, get_setting
from . import FORMAT, NAMES, VERSION, VERSIONS

CHUNK = 1000
ROOT = Path(__file__).resolve().parent.parent.parent


def app_commit():
    """The commit the code came from: `SANJURO_COMMIT`, else the checkout's HEAD, else None (a copied tree)."""
    if os.environ.get("SANJURO_COMMIT"):
        return os.environ["SANJURO_COMMIT"][:40]
    try:
        head = (ROOT / ".git" / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            head = (ROOT / ".git" / head[5:]).read_text().strip()
        return head[:12] or None
    except OSError:
        return None


def time_zone():
    """The server's zone, as `TZ` names it, else its abbreviation."""
    return os.environ.get("TZ") or time.tzname[0]


def stamp(value):
    return value.isoformat(timespec="seconds") + "Z" if value is not None else None


def _walk(db, model, query=None, chunk=CHUNK):
    """Every row of a table in primary-key order, `chunk` rows per statement."""
    last = 0
    query = query if query is not None else select(model)
    while True:
        rows = list(db.scalars(query.where(model.id > last).order_by(model.id).limit(chunk)))
        if not rows:
            return
        yield rows
        last = rows[-1].id


def fingerprints_of_videos(db, video_ids):
    """`{video id: file fingerprint}`: primary-key reads, in chunks."""
    ids = list(dict.fromkeys(video_ids))
    found = {}
    for start in range(0, len(ids), CHUNK):
        chunk = ids[start : start + CHUNK]
        rows = db.execute(
            select(Video.id, MediaFile.fingerprint)
            .join(MediaFile, MediaFile.id == Video.file_id)
            .where(Video.id.in_(chunk))
        )
        found.update((video_id, fingerprint) for video_id, fingerprint in rows)
    return found


def files_of_videos(db, video_ids):
    """`{video id: (its file's fingerprint, path)}`: primary-key reads, in chunks."""
    ids = list(dict.fromkeys(video_ids))
    found = {}
    for start in range(0, len(ids), CHUNK):
        rows = db.execute(
            select(Video.id, MediaFile.fingerprint, MediaFile.path)
            .join(MediaFile, MediaFile.id == Video.file_id)
            .where(Video.id.in_(ids[start : start + CHUNK]))
        )
        found.update((video_id, (fingerprint, path)) for video_id, fingerprint, path in rows)
    return found


def file_entry(file):
    """How a backup names a video's file: its fingerprint, and its path to tell files with the same contents apart
    (`restore.videos_of_entries`)."""
    fingerprint, path = file
    return {"fingerprint": fingerprint, "path": path}


def _owner(owners, profile_id):
    """Whose a playlist, My List or history is: the profile's name (unique across a server), the account's email, and
    whether it's the account's first."""
    found = owners.get(profile_id)
    if found is None:
        return None
    user, profile, first = found
    return {"email": user.email, "profile": profile.name, "first": first}


class _Writer:
    """The zip, and what each section put in it: `files[section]` is `{name: {"bytes", "sha256"}}` for its JSON
    files and `{"folder/": {"entries", "bytes"}}` for the images and subtitles under a folder."""

    def __init__(self, path, data_dir=None, password=None):
        self.zip = pyzipper.AESZipFile(path, "w", compression=pyzipper.ZIP_DEFLATED)
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.section = None
        self.files = {}
        self.zip.writestr("backup.json", json.dumps({"format": FORMAT, "version": VERSION, "encrypted": bool(password)}) + "\n")
        if password:
            self.zip.setpassword(password.encode())
            self.zip.setencryption(pyzipper.WZ_AES, nbits=256)

    def _mine(self):
        return self.files.setdefault(self.section, {})

    def json(self, name, data):
        body = (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode()
        self.zip.writestr(name, body)
        if self.section is not None:
            self._mine()[name] = {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}

    def _count(self, name, size):
        if self.section is not None:
            folder = self._mine().setdefault(name.split("/", 1)[0] + "/", {"entries": 0, "bytes": 0})
            folder["entries"] += 1
            folder["bytes"] += size

    def file(self, source, name, *, compress=False):
        # Stills are JPEGs already; compressing them again only costs time.
        self.zip.write(source, name, compress_type=pyzipper.ZIP_DEFLATED if compress else pyzipper.ZIP_STORED)
        self._count(name, Path(source).stat().st_size)

    def empty(self, name):
        self.zip.writestr(name, b"")
        self._count(name, 0)

    def art(self, value, name):
        """Add a chosen image's files as `art/<name>[-sm].jpg`. Returns `art/<name>`, or None when they're missing."""
        found = art.parts(self.data_dir, value) if value and self.data_dir is not None else None
        if found is None or not all(path.is_file() for _suffix, path in found[1]):
            return None
        for suffix, path in found[1]:
            self.file(path, f"art/{name}{suffix}.jpg")
        return f"art/{name}"

    def close(self):
        self.zip.close()


def _metadata(db, out, report):
    fields = [
        {"key": f.key, "label": f.label, "multi": f.multi, "browsable": f.browsable, "position": f.position}
        for f in meta.all_fields(db)
        if f.key != meta.KIND_FIELD
    ]
    series = list(db.scalars(select(Series).order_by(Series.id)))
    series_titles = {s.id: s.title for s in series}
    records = []
    for videos in _walk(db, Video):
        ids = [v.id for v in videos]
        values = meta.values_of(db, ids)
        # Videos in a review group: `ix_review_items_video` for these videos. One reviewed here is reviewed there too.
        needing = review.needing(db, ids)
        for video in videos:
            record_art = out.art(video.art_still, f"records/{len(records)}/still")
            record_poster = out.art(video.art_poster, f"records/{len(records)}/poster")
            records.append(
                {
                    "title": video.title,
                    "kind": video.kind,
                    "series": series_titles.get(video.series_id, ""),
                    "season": video.season_no or None,
                    "episode": video.episode_no or None,
                    "year": video.year,
                    "description": video.description,
                    "values": {k: v for k, v in values[video.id].items() if k != meta.KIND_FIELD},
                    **file_entry((video.file.fingerprint, video.file.path)),
                    "size": video.file.size,
                    "shown": video.visible,
                    "reviewed": video.id not in needing,
                    **_spoken(video),
                    **({"art_still": record_art} if record_art else {}),
                    **({"art_poster": record_poster} if record_poster else {}),
                }
            )
        report(f"{len(records):,} records")
    genre_list = _genres(db)
    out.json(
        "metadata.json",
        {
            "fields": fields,
            "series": [_series_entry(out, i, s) for i, s in enumerate(series)],
            "records": records,
            **({"genres": genre_list} if genre_list else {}),
        },
    )
    counts = {"records": len(records), "fields": len(fields), "series": len(series)}
    return counts


def _genres(db):
    """The genre list and its mappings (`library.genres`), a page at a time, or None without a genre field."""
    field = genres.genre_field(db)
    if field is None:
        return None
    names, mappings = [], []
    for listing, rows in ((genres.most_used(field.id), names), (genres.mappings(field.id), mappings)):
        cursor = None
        while True:
            page = fetch_page(db, listing, after=cursor, limit=500)
            rows.extend(page.rows)
            if page.next_cursor is None:
                break
            cursor = page.next_cursor
    targets = {}
    for start in range(0, len(mappings), 500):
        targets.update(genres.targets_of(db, [key for key, _term in mappings[start : start + 500]]))
    return {
        "list": sorted((name for _id, name, _count, _links in names), key=str.casefold),
        "mappings": [{"term": term, "genres": [name for _id, name in targets[key]]} for key, term in mappings],
    }


def _spoken(owner):
    """A record's or a series' spoken language, when it's set."""
    return {"spoken_language": owner.spoken_language} if owner.spoken_language else {}


def _series_entry(out, number, series):
    entry = {"title": series.title, "description": series.description, "poster_path": series.poster_path}
    if series.sort_title and series.sort_title != series.title:
        entry["sort_title"] = series.sort_title
    entry.update(_spoken(series))
    for column in ("art_still", "art_poster"):
        found = out.art(getattr(series, column), f"series/{number}/{column[4:]}")
        if found:
            entry[column] = found
    return entry


def _thumbnails(db, out, report, data_dir):
    written, stills = set(), 0
    query = select(Video.id, MediaFile.fingerprint).join(MediaFile, MediaFile.id == Video.file_id)
    last = 0
    while True:
        rows = db.execute(query.where(Video.id > last).order_by(Video.id).limit(CHUNK)).all()
        if not rows:
            break
        for video_id, fingerprint in rows:
            for path, name in (
                (thumb_path(data_dir, video_id), f"thumbs/{fingerprint}.jpg"),
                (wide_path(data_dir, video_id), f"thumbs/wide/{fingerprint}.jpg"),
            ):
                if name not in written and path.is_file():
                    out.file(path, name)
                    written.add(name)
                    stills += 1
        last = rows[-1][0]
        report(f"{stills:,} stills")
    return {"stills": stills}


def _catalog(db):
    """The subtitle rows, in primary-key batches. A backup reads every row of these two tables."""
    tracks = []
    last_fp, last_name = "", ""
    while True:
        rows = list(
            db.scalars(
                select(SubtitleTrack)
                .where(or_(SubtitleTrack.fingerprint > last_fp, (SubtitleTrack.fingerprint == last_fp) & (SubtitleTrack.name > last_name)))
                .order_by(SubtitleTrack.fingerprint, SubtitleTrack.name)
                .limit(CHUNK)
            )
        )
        if not rows:
            break
        for row in rows:
            tracks.append(
                {
                    "fingerprint": row.fingerprint,
                    "name": row.name,
                    "language": row.language,
                    "generated": row.generated,
                    "note": row.note,
                    "origin": row.origin,
                    "source_mtime_ns": row.source_mtime_ns,
                }
            )
        last_fp, last_name = rows[-1].fingerprint, rows[-1].name
    extracted = []
    last = ""
    while True:
        rows = list(
            db.scalars(
                select(SubtitleExtracted.fingerprint).where(SubtitleExtracted.fingerprint > last).order_by(SubtitleExtracted.fingerprint).limit(CHUNK)
            )
        )
        if not rows:
            break
        extracted.extend(rows)
        last = rows[-1]
    return {"tracks": tracks, "extracted": extracted}


def _subtitles(db, out, report):
    """Every subtitle file (`subtitles/<fingerprint>.<name>`), and `subtitles/catalog.json` listing the rows,
    including a file whose streams were pulled and which has no tracks. Files kept after their video was deleted
    travel too."""
    base = out.data_dir / subtitles.FOLDER if out.data_dir is not None else None
    tracks = 0
    if base is not None and base.is_dir():
        for path in sorted(p for p in base.iterdir() if p.is_file() and not p.name.startswith(".")):
            out.file(path, f"{subtitles.FOLDER}/{path.name}", compress=True)
            if path.suffix == ".vtt":
                tracks += 1
            report(f"{tracks:,} tracks")
    catalog = _catalog(db)
    out.json(f"{subtitles.FOLDER}/catalog.json", catalog)
    recorded = out.files.get("subtitles", {}).get(f"{subtitles.FOLDER}/catalog.json")
    if recorded is not None:
        # The catalog sits in the subtitle folder, so it counts in that folder's size as well as its own hash.
        out._count(f"{subtitles.FOLDER}/catalog.json", recorded["bytes"])
    files = len({row["fingerprint"] for row in catalog["tracks"]} | set(catalog["extracted"]))
    return {"tracks": tracks, "files": files}


def _collections(db, collections, users, out=None, prefix="", places=None):
    """Collections with their items in order: videos by file fingerprint, series by title.

    Library collections also carry `places`, the pages that show them as rows.
    """
    items = {}
    for collection in collections:
        items[collection.id] = list(
            db.scalars(
                select(CollectionItem)
                .where(CollectionItem.collection_id == collection.id)
                .order_by(CollectionItem.position, CollectionItem.id)
            )
        )
    video_ids = [i.video_id for rows in items.values() for i in rows if i.video_id]
    series_ids = {i.series_id for rows in items.values() for i in rows if i.series_id}
    files = files_of_videos(db, video_ids)
    series = {s.id: s.title for s in db.scalars(select(Series).where(Series.id.in_(series_ids)))} if series_ids else {}
    found = []
    for collection in collections:
        entries = []
        for item in items[collection.id]:
            if item.video_id and item.video_id in files:
                entries.append(file_entry(files[item.video_id]))
            elif item.series_id and item.series_id in series:
                entries.append({"series": series[item.series_id]})
        found.append(
            {
                "title": collection.title,
                "description": collection.description,
                "visibility": collection.visibility,
                "rules": collection.rules,
                "owner": _owner(users, collection.owner_id),
                "created_at": stamp(collection.created_at),
                "items": entries,
            }
        )
        if collection.owner_id is None:
            found[-1]["places"] = sorted((places or {}).get(collection.id, ()))
            # Older backups have no "visible": there, a library collection was visible while it had pages.
            found[-1]["visible"] = collection.visibility == "public"
            if collection.is_set:
                found[-1]["set"] = True
        chosen = out.art(collection.art_still, f"{prefix}/{len(found) - 1}/still") if out is not None else None
        if chosen:
            found[-1]["art_still"] = chosen
    return found


def _all_collections(db):
    return [c for rows in _walk(db, Collection) for c in rows]


def _users_by_id(db):
    return {u.id: u for rows in _walk(db, User) for u in rows}


def _owners_by_profile(db):
    """`{profile id: (account, profile, first)}`: every profile, and every account, read once in id order."""
    users = _users_by_id(db)
    found, seen = {}, set()
    for rows in _walk(db, Profile):
        for p in rows:
            if p.account_id in users:
                found[p.id] = (users[p.account_id], p, p.account_id not in seen)
                seen.add(p.account_id)
    return found


def _library_collections(db, out, report):
    """Library collections, and each page's rows (`pages.json`): built-in rows, genres by name and
    collections by title, in order. Reads every page row (approved: a small table copied whole)."""
    collections = [c for c in _all_collections(db) if c.owner_id is None]
    rows = [r for chunk in _walk(db, PageRow) for r in chunk]
    places = {}
    for row in rows:
        if row.collection_id is not None:
            places.setdefault(row.collection_id, set()).add(row.page)
    data = _collections(db, collections, {}, out, "library_collections", places)
    out.json("library_collections.json", data)
    titles = {c.id: c.title for c in collections}
    value_ids = [r.value_id for r in rows if r.value_id]
    values = {v.id: v.value for v in db.scalars(select(FieldValue).where(FieldValue.id.in_(value_ids)))} if value_ids else {}
    layout = {}
    for row in sorted(rows, key=lambda r: (r.page, r.position, r.id)):
        if row.kind == "builtin":
            entry = {"builtin": row.builtin, "shown": bool(row.shown)}
        elif row.kind == "genre" and row.value_id in values:
            entry = {"genre": values[row.value_id], "shown": bool(row.shown)}
        elif row.kind == "collection" and row.collection_id in titles:
            entry = {"collection": titles[row.collection_id]}
        else:
            continue
        layout.setdefault(row.page, []).append(entry)
    out.json("pages.json", layout)
    return {"collections": len(data), "entries": sum(len(c["items"]) for c in data), "page_rows": sum(len(v) for v in layout.values())}


def _personal_collections(db, out, report):
    users = _owners_by_profile(db)
    collections = [c for c in _all_collections(db) if c.owner_id is not None and c.purpose is None]
    data = [c for c in _collections(db, collections, users, out, "personal_collections") if c["owner"] is not None]
    out.json("personal_collections.json", data)
    return {"collections": len(data), "users": len({c["owner"]["email"] for c in data})}


def _watch_history(db, out, report):
    users = _owners_by_profile(db)
    progress = {}
    last = (0, 0)
    while True:
        rows = list(
            db.scalars(
                select(WatchProgress)
                .where((WatchProgress.profile_id > last[0]) | ((WatchProgress.profile_id == last[0]) & (WatchProgress.video_id > last[1])))
                .order_by(WatchProgress.profile_id, WatchProgress.video_id)
                .limit(CHUNK)
            )
        )
        if not rows:
            break
        for row in rows:
            progress.setdefault(row.profile_id, []).append(row)
        last = (rows[-1].profile_id, rows[-1].video_id)
    # Each person's My List (stored as `purpose = 'watch_later'`): videos, series and sets, in list order.
    collections_by_id = {c.id: c for c in _all_collections(db)}
    later = {c.owner_id: c for c in collections_by_id.values() if c.purpose == MY_LIST}
    later_items = {
        owner_id: list(
            db.execute(
                select(CollectionItem.video_id, CollectionItem.series_id, CollectionItem.entry_set_id)
                .where(CollectionItem.collection_id == c.id)
                .order_by(CollectionItem.position, CollectionItem.id)
            )
        )
        for owner_id, c in later.items()
    }
    files = files_of_videos(
        db,
        [p.video_id for rows in progress.values() for p in rows]
        + [v for items in later_items.values() for v, _s, _c in items if v is not None],
    )
    series_ids = {s for items in later_items.values() for _v, s, _c in items if s is not None}
    series_titles = (
        {s.id: s.title for s in db.scalars(select(Series).where(Series.id.in_(series_ids)))} if series_ids else {}
    )
    data, points, saved = [], 0, 0
    for user_id in sorted(set(progress) | set(later_items)):
        if user_id not in users:
            continue
        entries = [
            {
                **file_entry(files[p.video_id]),
                "position_s": p.position_s,
                "completed": p.completed,
                "times_finished": p.times_finished,
                "last_finished_at": stamp(p.last_finished_at),
                "updated_at": stamp(p.updated_at),
            }
            for p in progress.get(user_id, [])
            if p.video_id in files
        ]
        my_list = []
        for video_id, series_id, set_id in later_items.get(user_id, []):
            if video_id is not None and video_id in files:
                my_list.append(file_entry(files[video_id]))
            elif series_id is not None and series_id in series_titles:
                my_list.append({"series": series_titles[series_id]})
            elif set_id is not None and set_id in collections_by_id:
                # A library set, by title: a restore matches it among the sets it has (or brings).
                my_list.append({"set": collections_by_id[set_id].title})
        # `watch_later` (videos only) is what servers from before My List read.
        queue = list(dict.fromkeys(item["fingerprint"] for item in my_list if "fingerprint" in item))
        data.append({**_owner(users, user_id), "progress": entries, "watch_later": queue, "my_list": my_list})
        points += len(entries)
        saved += len(my_list)
    out.json("watch_history.json", data)
    return {"progress": points, "watch_later": saved, "users": len({person["email"] for person in data})}


def _import_rules(db, out, report):
    rules = [{"glob": r.glob, "sets": r.sets, "priority": r.priority} for rows in _walk(db, ImportRule) for r in rows]
    out.json("import_rules.json", rules)
    return {"rules": len(rules)}


def _settings(db, out, report):
    roles = [
        {"name": role.name, "is_superuser": role.is_superuser, "permissions": sorted(p.code for p in role.permissions)}
        for rows in _walk(db, Role)
        for role in rows
    ]
    out.json(
        "settings.json",
        {
            "signup_enabled": get_setting(db, SIGNUP_ENABLED, "false") == "true",
            "default_signup_role": get_setting(db, DEFAULT_SIGNUP_ROLE, None),
            "roles": roles,
            # When background work runs: the nightly window, and whether it also runs while nobody's watching.
            "schedule": schedule.export(db),
        },
    )
    return {"roles": len(roles)}


def _api_keys(db, out, report):
    """Kept for the backup's format: keys are now in their plugins' parts (Lookups' providers'), so this is empty."""
    out.json("api_keys.json", {"providers": {}})
    return {"keys": 0}


def _users(db, out, report):
    granted = {}
    for rows in _walk(db, User):
        ids = [u.id for u in rows]
        for user_id, code in db.execute(
            select(UserPermission.user_id, UserPermission.permission_code).where(UserPermission.user_id.in_(ids))
        ):
            granted.setdefault(user_id, []).append(code)
        for user in rows:
            granted.setdefault(user.id, [])
    users = _users_by_id(db)
    profiles, prefs = {}, {}
    for rows in _walk(db, Profile):
        for p in rows:
            profiles.setdefault(p.account_id, []).append(p)
        for profile_id, key, value in db.execute(
            select(ProfilePref.profile_id, ProfilePref.key, ProfilePref.value).where(
                ProfilePref.profile_id.in_([p.id for p in rows])
            )
        ):
            prefs.setdefault(profile_id, {})[key] = value
    data = []
    for u in users.values():
        theirs = profiles.get(u.id, [])
        data.append(
            {
                "email": u.email,
                "password_hash": u.password_hash,
                "role": u.role.name,
                "is_active": u.is_active,
                "created_at": stamp(u.created_at),
                "permissions": sorted(granted[u.id]),
                # In the order they were made; the first is the account's own.
                "profiles": [_profile_entry(out, p, prefs.get(p.id)) for p in theirs],
            }
        )
    out.json("users.json", data)
    return {"accounts": len(data), "profiles": sum(len(v) for v in profiles.values())}


def _profile_entry(out, profile, prefs=None):
    entry = {
        "name": profile.name,
        "color": profile.color,
        "kind": profile.kind,
        "created_at": stamp(profile.created_at),
        # Its preferences (`profile_prefs`, `sanjuro.prefs`): the core's and plugins', by key, as stored (JSON).
        **({"prefs": prefs} if prefs else {}),
    }
    path = avatars.path_for(out.data_dir, profile.picture, profile.id) if profile.picture and out.data_dir else None
    if path is not None and path.is_file():
        entry["picture"] = f"profiles/{profile.id}.jpg"
        out.file(path, entry["picture"])
    return entry


WRITERS = {
    "settings": _settings,
    "users": _users,
    "api_keys": _api_keys,
    "metadata": _metadata,
    "subtitles": _subtitles,
    "import_rules": _import_rules,
    "library_collections": _library_collections,
    "personal_collections": _personal_collections,
    "watch_history": _watch_history,
}


def export_order():
    """The sections in the order they're written: thumbnails last, since they're the bulk."""
    return [n for n in NAMES if n != "thumbnails"] + ["thumbnails"]


def write_backup(path, *, data_dir, source=None, progress=None, password=None):
    """Write a backup of everything to `path`, encrypted when there's a password. Returns its manifest.

    `progress(section, detail)` is called as each section goes; the section is
    None once the file is complete.
    """
    progress = progress or (lambda section, detail: None)
    path = Path(path)
    partial = path.with_name(f".{path.name}.part")
    counts = {}
    out = _Writer(partial, data_dir, password)
    try:
        with Session(engine()) as db:
            for name in export_order():
                progress(name, "")

                def report(detail, name=name):
                    progress(name, detail)

                out.section = name
                if name == "thumbnails":
                    counts[name] = _thumbnails(db, out, report, Path(data_dir))
                else:
                    counts[name] = WRITERS[name](db, out, report)
                db.rollback()  # end the read; the next section starts fresh
            progress("plugins", "")
            plugins = plugin_backups.export(db, out)
            db.rollback()
        out.section = None
        manifest = {
            "format": FORMAT,
            "version": VERSION,
            "created_at": stamp(utcnow()),
            "source": {"host": source, "time_zone": time_zone()},
            "app": {"version": licenses.version(), "commit": app_commit()},
            "schema": {"core": migrate.current(engine())},
            "sections": {
                name: {"version": VERSIONS[name], "files": out.files.get(name, {}), "counts": counts[name]}
                for name in NAMES
            },
            # Each installed plugin's version, schema revision, state and section, by name.
            "plugins": plugins,
        }
        out.json("manifest.json", manifest)
        out.close()
        os.replace(partial, path)
    except BaseException:
        out.close()
        partial.unlink(missing_ok=True)
        raise
    progress(None, "")
    return manifest
