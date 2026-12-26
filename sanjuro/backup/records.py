"""Metadata records in a backup: checking them, and making a video of each.

A restore loads into an empty library, so every readable record becomes a video, whatever its ids or paths were on
the server that made the backup: one on this server's file with its fingerprint (`assign`), or a hidden one on a
missing file, which a scan finds again by its fingerprint.

Section version 1 had records apart from videos: one could have several fingerprints, no path, and be a leftover no
video showed. Of several such records for the same files, the one a video showed wins.
"""

from dataclasses import dataclass, field


from ..library import subtitles
from ..library import meta

# In a record's changes: the backup's chosen still and poster (files in the zip). Never field keys.
ART = "art_still"
POSTER = "art_poster"
# The language spoken (`videos.spoken_language`).
SPOKEN = "spoken_language"
MAX_FINGERPRINT = 64


@dataclass
class Record:
    changes: dict
    fingerprints: list  # its file's; a version 1 record's can be several files'
    path: str | None  # its file's path there; None from version 1
    size: int
    shown: bool
    reviewed: bool | None  # whether it was reviewed there; None for not said


@dataclass
class RecordsPlan:
    created: list = field(default_factory=list)  # `Record`s
    duplicates: int = 0  # leftovers that lost to a record a video showed
    invalid: list = field(default_factory=list)  # records that couldn't be read


def _whole_number(value, label, errors):
    if value is None or value == "":
        return True, None
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append(f"{label} must be a whole number")
        return False, None
    return True, value


def _text(value, label, errors):
    if value is None:
        return ""
    if not isinstance(value, str):
        errors.append(f"{label} must be text")
        return None
    return value


def _field_values(f, raw, errors):
    if raw is None:
        raw = []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        errors.append(f"{f.label} must be a list of text values")
        return None
    try:
        values = meta.clean_values(raw)
    except meta.MetadataError as error:
        errors.append(str(error))
        return None
    if not f.multi and len(values) > 1:
        errors.append(f"{f.label} holds one value")
        return None
    return values


def wanted_changes(record, fields, errors):
    """`{change key: value}` for what a record sets, as `meta.apply_changes` takes it."""
    wanted = {}
    title = _text(record.get("title"), "title", errors)
    if title is not None and meta.clean_text(title):
        wanted["title"] = meta.clean_text(title)
    elif title is not None:
        errors.append("title can't be empty")
    kind = record.get("kind")
    if isinstance(kind, str) and kind in meta.KINDS:
        wanted["kind"] = kind
    else:
        errors.append(f"kind must be one of {', '.join(meta.KINDS)}")
    series = _text(record.get("series"), "series", errors)
    if series is not None:
        wanted["series"] = meta.clean_text(series)
    for column, key in (("season", "season_no"), ("episode", "episode_no")):
        ok, number = _whole_number(record.get(column), column, errors)
        if ok and (number or 0) < 0:
            errors.append(f"{column} can't be negative")
        elif ok:
            wanted[key] = number or 0
    ok, year = _whole_number(record.get("year"), "year", errors)
    if ok and year is not None and not 1800 <= year <= 2200:
        errors.append("year must be between 1800 and 2200")
    elif ok:
        wanted["year"] = year
    description = _text(record.get("description"), "description", errors)
    if description is not None:
        wanted["description"] = description.strip()
    values = record.get("values") or {}
    if not isinstance(values, dict):
        errors.append("values must be an object")
        values = {}
    for key, raw in values.items():
        f = fields.get(key)
        if f is None or key == meta.KIND_FIELD:
            continue  # a field this library doesn't have and the backup doesn't define
        found = _field_values(f, raw, errors)
        if found is not None:
            wanted[key] = found
    return wanted


def plan_records(records, fields):
    """Read every record, and choose among those for the same files. `fields` maps keys to this library's fields."""
    plan = RecordsPlan()
    items = []
    for number, record in enumerate(records, start=1):
        errors = []
        fingerprints = record.get("fingerprints") if isinstance(record, dict) else None
        path = record.get("path") if isinstance(record, dict) and isinstance(record.get("path"), str) else None
        if path and isinstance(record.get("fingerprint"), str):
            fingerprints = [record["fingerprint"]]
        if (
            not isinstance(fingerprints, list)
            or not fingerprints
            or any(not isinstance(f, str) or not f or len(f) > MAX_FINGERPRINT for f in fingerprints)
        ):
            plan.invalid.append(f"Record {number}: no file fingerprints")
            continue
        wanted = wanted_changes(record, fields, errors)
        if isinstance(record.get("art_still"), str) and record["art_still"].startswith("art/"):
            wanted[ART] = record["art_still"]  # the chosen still's files in the zip
        if isinstance(record.get("art_poster"), str) and record["art_poster"].startswith("art/"):
            wanted[POSTER] = record["art_poster"]
        wanted.update(spoken_language(record))
        if errors:
            plan.invalid.append(f"Record {number} ({record.get('title')}): {'; '.join(errors)}")
            continue
        reviewed = record["reviewed"] if isinstance(record.get("reviewed"), bool) else None
        size = record.get("size") if isinstance(record.get("size"), int) and record["size"] >= 0 else 0
        shown = record.get("shown") is not False
        items.append((number, Record(wanted, list(dict.fromkeys(fingerprints)), path or None, size, shown, reviewed)))

    # Version 1's records sharing a file: when one of them was shown, the others are leftovers.
    shown_for = {f for _number, record in items if record.shown for f in record.fingerprints}
    for _number, record in items:
        if record.path is None and not record.shown and any(f in shown_for for f in record.fingerprints):
            plan.duplicates += 1
            continue
        plan.created.append(record)
    return plan


def spoken_language(entry):
    """A record's or a series' spoken language from a backup, when it's readable (`{"spoken_language": code}`)."""
    code = entry.get("spoken_language") if isinstance(entry, dict) else None
    return {"spoken_language": code} if code in subtitles.LANGUAGE_CODES | {subtitles.NO_SPEECH} else {}


def assign(records, files):
    """Which record each of this server's files gets: `{file id: index in records}`. `files` is
    `[(id, path, fingerprint, missing)]`, those with one of the records' fingerprints.

    Among files with the same contents: the record from the same path, then one with the same file name, then in
    order, files that are here before missing ones. Each record goes to one file while there are others; a file left
    over is another copy, and gets the first's.
    """
    waiting = {}
    for index, record in enumerate(records):
        for fingerprint in record.fingerprints:
            waiting.setdefault(fingerprint, []).append(index)
    first = {fingerprint: min(found, key=lambda i: (not records[i].shown, i)) for fingerprint, found in waiting.items()}
    used, given = set(), {}

    def name(path):
        return path.rpartition("/")[2]

    left = sorted(files, key=lambda file: (file[3], file[0]))
    for same in (lambda a, b: a == b, lambda a, b: name(a) == name(b), lambda a, b: True):
        still = []
        for file in left:
            file_id, path, fingerprint, _missing = file
            found = next(
                (
                    i
                    for i in waiting.get(fingerprint, ())
                    # A version 1 record is every one of its files'.
                    if (records[i].path is None and len(waiting[fingerprint]) == 1)
                    or (i not in used and same(records[i].path or "", path))
                ),
                None,
            )
            if found is None:
                still.append(file)
            else:
                used.add(found)
                given[file_id] = found
        left = still
    for file_id, _path, fingerprint, _missing in left:
        if fingerprint in first:
            given[file_id] = first[fingerprint]
    return given


def create(db, media_file, record, **video):
    """A video for a file, with a record's metadata (not its images). `video` is as `meta.create_video` takes."""
    changes = {k: v for k, v in record.changes.items() if k not in (ART, POSTER)}
    spoken = changes.pop(SPOKEN, None)
    kind = changes.get("kind", "movie")
    return meta.create_video(
        db,
        media_file,
        title=changes.get("title", "Untitled"),
        kind=kind,
        year=changes.get("year"),
        # Only episodes are in a series: no series is made for another kind.
        series=meta.series_by_title(db, changes.get("series") or "") if kind == "episode" else None,
        season_no=changes.get("season_no", 0),
        episode_no=changes.get("episode_no", 0),
        description=changes.get("description", ""),
        spoken_language=spoken,
        values={k: v for k, v in changes.items() if k not in meta.COLUMN_KEYS},
        source="restore",
        **video,
    )
