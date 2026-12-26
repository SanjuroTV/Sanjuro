"""Subtitles a browser can show: files beside a video, and text tracks inside it, kept as WebVTT.

Every file lives in `$DATA_DIR/subtitles/`, named `<fingerprint>.<name>` (`en.vtt`, `en.auto.vtt`, `en.forced.vtt`,
`en.2.vtt`, `und.vtt`), so a moved or renamed video keeps its subtitles. Which tracks a video has is a row in
`subtitle_tracks`, read by the fingerprint; the file is opened only to send one track. A row in `subtitle_extracted`
means the scan has already pulled that file's text streams. See
docs/plans/2026-12-09-18-37-00-subtitle-catalog.md.

Image tracks (DVD, Blu-ray) can't become text and are left out.
"""

import codecs
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from flask import current_app

from .probe import run_tool

# Codecs ffmpeg can turn into WebVTT.
TEXT_CODECS = {"mov_text", "subrip", "srt", "ass", "ssa", "webvtt", "text"}
# Subtitle files beside a video that the scan imports.
SIDECAR_EXTENSIONS = (".vtt", ".srt", ".ass", ".ssa")
FOLDER = "subtitles"
# The per-video folders this replaced. A start moves whatever is still there (`move_legacy`).
SIDE = "side"
AUTO = "auto"
MARKER = ".extracted"
NOTHING = "none"
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
# Larger than any subtitle file; something else with a subtitle's name.
MAX_SIDECAR_BYTES = 10 * 1024 * 1024
SIDECAR_TIMEOUT_S = 60
EMBEDDED_NAME = re.compile(r"\d+\.vtt\Z")
# Reading a whole large file (an MKV) can take a while; this is per file, once.
EXTRACT_TIMEOUT_S = 15 * 60

LANGUAGES = {
    "en": "English", "eng": "English", "es": "Spanish", "spa": "Spanish", "fr": "French", "fre": "French",
    "fra": "French", "de": "German", "ger": "German", "deu": "German", "it": "Italian", "ita": "Italian",
    "pt": "Portuguese", "por": "Portuguese", "ru": "Russian", "rus": "Russian", "ja": "Japanese", "jpn": "Japanese",
    "zh": "Chinese", "chi": "Chinese", "zho": "Chinese", "ko": "Korean", "kor": "Korean", "nl": "Dutch",
    "dut": "Dutch", "nld": "Dutch", "sv": "Swedish", "swe": "Swedish", "no": "Norwegian", "nor": "Norwegian",
    "da": "Danish", "dan": "Danish", "fi": "Finnish", "fin": "Finnish", "pl": "Polish", "pol": "Polish",
    "hy": "Armenian", "arm": "Armenian", "hye": "Armenian", "ar": "Arabic", "ara": "Arabic", "he": "Hebrew",
    "heb": "Hebrew", "hi": "Hindi", "hin": "Hindi", "tr": "Turkish", "tur": "Turkish", "el": "Greek",
    "gre": "Greek", "ell": "Greek", "cs": "Czech", "cze": "Czech", "ces": "Czech", "hu": "Hungarian",
    "hun": "Hungarian", "uk": "Ukrainian", "ukr": "Ukrainian",
}  # fmt: skip
TWO_LETTER = {name: code for code, name in LANGUAGES.items() if len(code) == 2}
# The languages a video can be said to speak (`videos.spoken_language`): those known here by name, A–Z by name.
LANGUAGE_CHOICES = sorted(((code, name) for name, code in TWO_LETTER.items()), key=lambda pair: pair[1])
LANGUAGE_CODES = {code for code, _name in LANGUAGE_CHOICES}
# A video with no speech (`videos.spoken_language`).
NO_SPEECH = "none"


def iso1(tag):
    """A language tag as a two-letter code (`eng`, `en`, `en.forced`, `EN` -> `en`), or None when there's none or
    it isn't one we know."""
    if not tag:
        return None
    name = LANGUAGES.get(str(tag).partition(".")[0].lower())
    return TWO_LETTER.get(name)


def label(language):
    """A track's name in the menu: "English" for `en`/`eng`/`en.forced`, "Subtitles" when there is no language."""
    if not language or str(language).lower().startswith("und"):
        return "Subtitles"
    head, _, rest = language.partition(".")
    name = LANGUAGES.get(head.lower())
    if name is None:
        return language
    return f"{name} ({rest})" if rest else name


def srclang(language):
    """The two-letter code for `<track srclang>`, or None."""
    if not language or str(language).lower().startswith("und"):
        return None
    name = LANGUAGES.get(language.partition(".")[0].lower())
    return TWO_LETTER.get(name)


def text_tracks(probe):
    """`[(n, language)]` for the text subtitle streams a scan recorded, `n` counting all subtitle streams."""
    tracks = (probe or {}).get("subtitle_tracks") or []
    return [(n, t.get("language")) for n, t in enumerate(tracks) if t.get("codec") in TEXT_CODECS]


def directory(data_dir):
    return Path(data_dir) / FOLDER


def path_of(data_dir, fingerprint, name):
    """The WebVTT for one track: `subtitles/<fingerprint>.<name>`."""
    return directory(data_dir) / f"{fingerprint}.{name}"


def extracted(db, fingerprint):
    """Whether a scan has already handled this file's text tracks (made them, or found it couldn't)."""
    from ..models import SubtitleExtracted

    return db.get(SubtitleExtracted, fingerprint) is not None


# Files beside a video


def stem_of(name):
    """A video's name without its extension: what its subtitle files' names start with."""
    return name.rsplit(".", 1)[0]


def is_sidecar(name):
    return not name.startswith(".") and name.lower().endswith(SIDECAR_EXTENSIONS)


def sidecars_of(video_name, subtitle_names, video_names):
    """`{suffix: file name}` for the subtitle files that belong to a video, among names in its folder.

    A subtitle file belongs to the video with the longest name it starts with, so in a folder with `Movie.mkv`
    and `Movie.Part2.mkv`, `Movie.Part2.en.srt` is only the second's.
    """
    stem = stem_of(video_name)
    stems = sorted({stem_of(v) for v in video_names}, key=len, reverse=True)
    found = {}
    for name in subtitle_names:
        if not name.startswith(stem + "."):
            continue
        owner = next((s for s in stems if name.startswith(s + ".")), stem)
        if owner == stem:
            found[name[len(stem) + 1 :]] = name
    return found


def language_of(suffix):
    """`en.forced.srt` -> `en.forced`; `srt` -> None."""
    return suffix.rsplit(".", 1)[0] if "." in suffix else None


def decode(data):
    """Subtitle text: UTF-8 (with or without a BOM), UTF-16 with a BOM, else cp1252. Also says which."""
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8) :].decode("utf-8", "replace"), "UTF-8"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace"), "UTF-16"
    try:
        return data.decode("utf-8"), "UTF-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), "CP1252"


def srt_to_vtt(text):
    """Convert SubRip to WebVTT: header plus `,` -> `.` in timestamps."""
    lines = ["WEBVTT", ""]
    for line in text.replace("\r\n", "\n").split("\n"):
        if "-->" in line:
            line = line.replace(",", ".")
        lines.append(line)
    return "\n".join(lines)


def to_vtt(source):
    """A subtitle file's text as WebVTT, or None when it can't be converted."""
    data = source.read_bytes()
    text, encoding = decode(data)
    text = text.lstrip("\ufeff")
    extension = source.suffix.lower()
    if extension == ".srt":
        return srt_to_vtt(text)
    if extension == ".vtt":
        text = text.replace("\r\n", "\n")
        return text if text.startswith("WEBVTT") else "WEBVTT\n\n" + text
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return None
    result = run_tool(
        [ffmpeg, "-v", "error", "-sub_charenc", encoding, "-i", str(source), "-f", "webvtt", "-"], timeout=SIDECAR_TIMEOUT_S
    )
    if result is None:
        return None
    out = result.stdout.decode("utf-8", "replace")
    return out if result.returncode == 0 and out.startswith("WEBVTT") else None


def stored_language(tag):
    """The language in a track's name: `eng` and `en` are `en`, `en.forced` stays, and none or `und` is `und`."""
    if tag is None or str(tag).strip() == "":
        return "und"
    text = str(tag).strip().lower()
    if text == "und" or text.startswith("und.") or text.startswith("undetermined"):
        return "und"
    head, _, rest = text.partition(".")
    code = iso1(head)
    base = code if code is not None else (re.sub(r"[^a-z0-9]+", "", head)[:16] or "und")
    extra = re.sub(r"[^a-z0-9]+", "", rest)
    return f"{base}.{extra}" if extra else base


def _rows(db, fingerprint):
    """One video's tracks: `WHERE fingerprint = ?`, the leading column of the primary key."""
    from sqlalchemy import select

    from ..models import SubtitleTrack

    return list(db.scalars(select(SubtitleTrack).where(SubtitleTrack.fingerprint == fingerprint)))


def rows_for_many(db, fingerprints):
    """`{fingerprint: [row]}` for these fingerprints: `WHERE fingerprint IN (...)`, that same leading column."""
    from sqlalchemy import select

    from ..models import SubtitleTrack

    found = {fp: [] for fp in fingerprints if fp}
    if not found:
        return {}
    rows = db.scalars(select(SubtitleTrack).where(SubtitleTrack.fingerprint.in_(list(found))))
    for row in rows:
        found[row.fingerprint].append(row)
    return found


def _undetermined(language):
    return language is None or language == "und" or str(language).startswith("und.")


def _replaces(language, row):
    """Whether a real track in `language` takes the place of this auto-generated row.

    A language removes the auto-generated track in that language. No language (`und`) removes the one whose note
    says it was spoken in the language it was made in.
    """
    if not row.generated:
        return False
    if _undetermined(language):
        spoken = (row.note or {}).get("spoken")
        return spoken is not None and spoken == (iso1(row.language) or row.language)
    code = iso1(language)
    return code is not None and iso1(row.language) == code


def _write_vtt(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".", suffix=".part", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(name, path)
    except BaseException:
        try:
            os.unlink(name)
        except OSError:
            pass
        raise


def _allocate(language, taken):
    """`(language, name)` for a new real track. The first is `en.vtt`; the next that would share it is `en.2.vtt`."""
    if f"{language}.vtt" not in taken:
        return language, f"{language}.vtt"
    number = 2
    while f"{language}.{number}.vtt" in taken:
        number += 1
    language = f"{language}.{number}"
    return language, f"{language}.vtt"


def _drop_generated(db, data_dir, fingerprint, language, rows):
    """Remove auto-generated tracks a new real track in `language` replaces. The row goes, then the file."""
    gone = [row for row in rows if _replaces(language, row)]
    for row in gone:
        db.delete(row)
    if gone:
        db.flush()
    for row in gone:
        try:
            path_of(data_dir, fingerprint, row.name).unlink()
        except FileNotFoundError:
            pass
    return [row.language for row in gone]


def add_track(db, data_dir, fingerprint, language, vtt, *, generated, note=None, origin=None, source_mtime_ns=None):
    """Store one track. The file is written first, then the row. Returns its name (`en.vtt`, `en.auto.vtt`).

    A scan passes `origin` (a sidecar suffix or a stream index); the same origin keeps its name. A plugin doesn't.
    `generated=False` is a real track and removes the auto-generated track in that language.
    """
    from ..models import SubtitleTrack

    language = stored_language(language)
    if generated:
        language = iso1(language) or language
    rows = _rows(db, fingerprint)
    origin = None if origin is None else str(origin)
    existing = None
    if generated:
        name = f"{language}.auto.vtt"
        existing = next((row for row in rows if row.name == name), None)
    elif origin is not None:
        existing = next((row for row in rows if not row.generated and row.origin == origin), None)
        if existing is None:
            language, name = _allocate(language, {row.name for row in rows})
        else:
            name = existing.name
            language = existing.language
    else:
        language, name = _allocate(language, {row.name for row in rows})
    if not generated:
        _drop_generated(db, data_dir, fingerprint, language, rows)
    _write_vtt(path_of(data_dir, fingerprint, name), vtt)
    if existing is None:
        db.add(
            SubtitleTrack(
                fingerprint=fingerprint, name=name, language=language, generated=bool(generated),
                note=note if generated else None, origin=origin, source_mtime_ns=source_mtime_ns,
            )
        )
    else:
        existing.generated = bool(generated)
        existing.note = note if generated else None
        existing.origin = origin
        existing.source_mtime_ns = source_mtime_ns
    db.flush()
    return name


def remove_track(db, data_dir, fingerprint, language, *, generated):
    """Remove the track in `language` (the row, then the file). Returns the languages removed."""
    language = stored_language(language)
    if generated:
        language = iso1(language) or language
    gone = [
        row for row in _rows(db, fingerprint)
        if row.generated == bool(generated) and (row.language == language or (generated and iso1(row.language) == language))
    ]
    for row in gone:
        db.delete(row)
    if gone:
        db.flush()
    for row in gone:
        try:
            path_of(data_dir, fingerprint, row.name).unlink()
        except FileNotFoundError:
            pass
    return [row.language for row in gone]


def track_info(db, fingerprint, language):
    """How the auto-generated track in `language` was made, or {}."""
    language = iso1(language) or stored_language(language)
    for row in _rows(db, fingerprint):
        if row.generated and (row.language == language or iso1(row.language) == language):
            return dict(row.note or {})
    return {}


def track_path(db, data_dir, fingerprint, name):
    """The file for one track, or None. `WHERE fingerprint = ? AND name = ?`, the whole primary key."""
    from ..models import SubtitleTrack

    if not name or "/" in name or "\\" in name or db.get(SubtitleTrack, (fingerprint, name)) is None:
        return None
    path = path_of(data_dir, fingerprint, name)
    return path if path.is_file() else None


def _describe(data_dir, row):
    text = label(row.language)
    return {
        "name": row.name,
        "label": f"{text} (auto-generated)" if row.generated else text,
        "srclang": srclang(row.language),
        "language": row.language,
        "path": path_of(data_dir, row.fingerprint, row.name),
        "auto": row.generated,
        "note": dict(row.note or {}),
    }


def tracks_for(db, data_dir, media_file, rows=None):
    """Every subtitle track for a file, real ones by name, then auto-generated.

    Each is `{"name", "label", "srclang", "language", "path", "auto", "note"}`. `name` is `en.vtt` or
    `en.auto.vtt`. Reads `subtitle_tracks` for this fingerprint, not the directory.
    """
    rows = _rows(db, media_file.fingerprint) if rows is None else rows
    real = sorted((row for row in rows if not row.generated), key=lambda row: row.name)
    made = sorted((row for row in rows if row.generated), key=lambda row: row.name)
    return [_describe(data_dir, row) for row in real + made]


def real_languages(media_file, rows):
    """The languages of a file's real tracks, as two-letter codes; None stands for a track with no language.

    Text tracks inside the file count even before a scan has extracted them.
    """
    found = set()
    for row in rows:
        if not row.generated:
            found.add(None if _undetermined(row.language) else iso1(row.language))
    for _n, language in text_tracks(media_file.probe):
        found.add(iso1(language) if language else None)
    return found


def _mark_extracted(db, fingerprint):
    from ..models import SubtitleExtracted

    if db.get(SubtitleExtracted, fingerprint) is None:
        db.add(SubtitleExtracted(fingerprint=fingerprint))
        db.flush()


def extract(source, data_dir, fingerprint, probe):
    """Write each text track of `source` as WebVTT, reading the file once. Returns how many were written.

    The file is marked done last, including when it had no text tracks or the read failed, so a half-done
    extraction is tried again and a finished one is not.
    """
    from ..db import Session, engine, write_transaction

    with Session(engine()) as read:
        if extracted(read, fingerprint):
            return 0
    tracks = text_tracks(probe)
    made = []
    partial = None
    ffmpeg = shutil.which("ffmpeg")
    try:
        if tracks and ffmpeg is not None:
            base = directory(data_dir)
            base.mkdir(parents=True, exist_ok=True)
            partial = Path(tempfile.mkdtemp(prefix=".", dir=base))
            command = [ffmpeg, "-v", "error", "-y", "-i", str(source)]
            for n, _language in tracks:
                command += ["-map", f"0:s:{n}", "-c:s", "webvtt", "-f", "webvtt", str(partial / f"{n}.vtt")]
            run_tool(command, timeout=EXTRACT_TIMEOUT_S)
            for n, language in tracks:
                path = partial / f"{n}.vtt"
                if path.is_file() and path.stat().st_size > len("WEBVTT\n"):
                    made.append((n, language, path.read_text(encoding="utf-8")))
    except OSError:
        made = []
    finally:
        if partial is not None:
            shutil.rmtree(partial, ignore_errors=True)
    with write_transaction() as db:
        if extracted(db, fingerprint):
            return 0
        for n, language, text in made:
            add_track(db, data_dir, fingerprint, language, text, generated=False, origin=str(n))
        _mark_extracted(db, fingerprint)
    return len(made)


def import_sidecars(data_dir, fingerprint, video_folder, found):
    """Copy a video's subtitle files (`{suffix: file name}` in `video_folder`) in as WebVTT, unless the row
    already has the source's mtime. Never removes one. Returns `(imported, errors)`, errors as `(file name, reason)`.
    """
    from ..db import write_transaction

    if not found:
        return 0, []
    imported, errors = 0, []
    with write_transaction() as db:
        rows = _rows(db, fingerprint)
        for suffix, name in sorted(found.items()):
            source = Path(video_folder) / name
            try:
                stat = source.stat()
                have = next((row for row in rows if not row.generated and row.origin == suffix), None)
                if have is not None and have.source_mtime_ns == stat.st_mtime_ns:
                    continue
                if stat.st_size > MAX_SIDECAR_BYTES:
                    errors.append((name, "too large for a subtitle file"))
                    continue
                text = to_vtt(source)
                if text is None:
                    errors.append((name, "couldn’t be converted to WebVTT"))
                    continue
                add_track(
                    db, data_dir, fingerprint, language_of(suffix), text, generated=False, origin=suffix,
                    source_mtime_ns=stat.st_mtime_ns,
                )
                imported += 1
            except OSError as error:
                errors.append((name, str(error)))
    return imported, errors


def _probe_of(db, fingerprint):
    """The probe of one file with this fingerprint: `WHERE fingerprint = ?` on `ix_media_files_fingerprint`."""
    from sqlalchemy import select

    from ..models import MediaFile

    return db.scalars(select(MediaFile.probe).where(MediaFile.fingerprint == fingerprint).limit(1)).first()


def _legacy_files(folder):
    """`{relative path: (bytes, mtime_ns)}` for a per-video folder, skipping a generation still in progress."""
    found = {}
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(folder).as_posix()
        parts = rel.split("/")
        if any(part == ".partial" or (part.startswith(".") and part != MARKER) for part in parts):
            continue
        found[rel] = (path.read_bytes(), path.stat().st_mtime_ns)
    return found


def adopt(db, data_dir, fingerprint, files, probe=None):
    """Turn one old per-video folder's files into flat names and rows. `files` is `{relative: (bytes, mtime_ns)}`."""
    if probe is None:
        probe = _probe_of(db, fingerprint)
    streams = dict(text_tracks(probe))
    reals = []
    autos = {}
    notes = {}
    done = False
    for rel, (data, mtime) in files.items():
        if rel in (MARKER, NOTHING):
            done = True
            continue
        parts = rel.split("/")
        if len(parts) == 2 and parts[0] == SIDE and parts[1].endswith(".vtt") and not parts[1].startswith("."):
            suffix = parts[1][: -len(".vtt")]
            reals.append((language_of(suffix), data, suffix, mtime))
        elif len(parts) == 1 and EMBEDDED_NAME.match(parts[0]):
            done = True
            number = int(parts[0][: -len(".vtt")])
            reals.append((streams.get(number), data, str(number), None))
        elif len(parts) == 2 and parts[0] == AUTO and parts[1].endswith(".vtt"):
            autos[parts[1][: -len(".vtt")]] = data
        elif len(parts) == 2 and parts[0] == AUTO and parts[1].endswith(".json"):
            try:
                notes[parts[1][: -len(".json")]] = json.loads(data)
            except ValueError:
                notes[parts[1][: -len(".json")]] = {}
    for language, data, origin, mtime in reals:
        text = data.decode("utf-8", "replace")
        add_track(db, data_dir, fingerprint, language, text, generated=False, origin=origin, source_mtime_ns=mtime)
    rows = _rows(db, fingerprint)
    for language, data in autos.items():
        note = notes.get(language) if isinstance(notes.get(language), dict) else {}
        coming = type("Row", (), {"generated": True, "language": stored_language(language), "note": note})()
        if any(_replaces(row.language, coming) for row in rows if not row.generated):
            continue
        add_track(
            db, data_dir, fingerprint, language, data.decode("utf-8", "replace"), generated=True, note=note or None,
        )
    if done:
        _mark_extracted(db, fingerprint)


def move_legacy(data_dir=None):
    """Move per-video folders into the flat directory, once. A later start finds none and does nothing."""
    from sqlalchemy import inspect

    from ..db import engine, write_transaction

    data_dir = Path(data_dir or current_app.config["DATA_DIR"])
    base = directory(data_dir)
    if not base.is_dir():
        return 0
    try:
        ready = inspect(engine()).has_table("subtitle_tracks")
    except Exception:
        return 0
    if not ready:
        return 0
    moved = 0
    for folder in sorted(path for path in base.iterdir() if path.is_dir() and FINGERPRINT.fullmatch(path.name)):
        files = _legacy_files(folder)
        with write_transaction() as db:
            adopt(db, data_dir, folder.name, files)
        shutil.rmtree(folder, ignore_errors=True)
        moved += 1
    return moved


