"""Starting metadata for a newly imported file, guessed from its path.

Runs once per new video (and on an explicit "Re-suggest from path"). Folder
names the scanner can't place become path hints for the review queue; they are
never turned into field values on their own, because a folder name like
`Anime` and one like `AkiraKurosawa` look the same from here.
"""

import re
from dataclasses import dataclass, field

from guessit import guessit
from sqlalchemy import select

from ..models import ImportRule
from . import meta

SHORT_VIDEO_SECONDS = 40 * 60
SEASON_FOLDER = re.compile(r"^(?:season|series|s)[\s._-]*0*(\d{1,3})$", re.IGNORECASE)
# guessit reads "01. Title" and "12. Title" as an episode index, and misses "1. Title".
LEADING_EPISODE = re.compile(r"^([1-9])\.\s+(.+)$")
TIMECODE_TITLE = re.compile(r"^(\d{1,2})_(\d{2})_(\d{2})$")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
BUILTIN_SETS = {"kind", "series", "year", "season_no"}


@dataclass
class Suggestion:
    title: str
    kind: str
    year: int | None = None
    series: str | None = None
    season_no: int = 0
    episode_no: int = 0
    values: dict = field(default_factory=dict)
    path_hints: list = field(default_factory=list)
    # Numbered files with no season pattern: a guessed series that someone should confirm.
    numbered_only: bool = False

    @property
    def needs_review(self):
        return bool(self.path_hints) or self.numbered_only


def humanize(name):
    """`BreakingBad` -> `Breaking Bad`, `The.Wire_HD` -> `The Wire HD`."""
    name = re.sub(r"[._]+", " ", name)
    name = _CAMEL.sub(" ", name)
    return " ".join(name.split())


def ancestors(path):
    """Folder prefixes of a relative path, outermost first: `a/b/c.mp4` -> `a/`, `a/b/`."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[: i + 1]) + "/" for i in range(len(parts))]


def _first_int(value):
    if isinstance(value, list):
        value = value[0] if value else None
    return value if isinstance(value, int) else None


def _full_title(info, fallback):
    """guessit's title with what it split off at " - ": `Alien - Romulus` -> `Alien: Romulus`."""
    rest = info.get("alternative_title") or []
    names = []
    for name in [info.get("title") or fallback, *(rest if isinstance(rest, list) else [rest])]:
        name = humanize(str(name))
        if name.casefold() not in (known.casefold() for known in names):
            names.append(name)
    return ": ".join(names)


def _indexed_title(text):
    """Title after a leading `N.`. A filename can't hold `:`, so `1_23_45` is `1:23:45`."""
    timecode = TIMECODE_TITLE.match(text)
    if timecode:
        return f"{int(timecode.group(1))}:{timecode.group(2)}:{timecode.group(3)}"
    return humanize(text)


def guess(path, duration_s=None):
    """Suggestions from the path alone, before import rules."""
    parts = path.split("/")
    folders = parts[:-1]
    info = guessit(path)
    season_folder_at = None
    season_from_folder = None
    for index in range(len(folders) - 1, -1, -1):
        match = SEASON_FOLDER.match(folders[index])
        if match:
            season_folder_at = index
            season_from_folder = int(match.group(1))
            break

    season = _first_int(info.get("season"))
    episode = _first_int(info.get("episode"))
    hint_folders = []
    # A leading "1. Title" is the episode index. Leave "1. S01E02" and "8. Mile (2002)" alone:
    # an explicit season, a season folder, or a year already explains the name.
    stem = parts[-1].rsplit(".", 1)[0]
    leading = LEADING_EPISODE.match(stem)
    forced_title = None
    if (
        leading
        and folders
        and season is None
        and season_folder_at is None
        and _first_int(info.get("year")) is None
    ):
        episode = int(leading.group(1))
        forced_title = _indexed_title(leading.group(2))

    if season is not None or season_folder_at is not None or episode is not None:
        series_index = (season_folder_at if season_folder_at is not None else len(folders)) - 1
        if series_index >= 0:
            series = humanize(folders[series_index])
            hint_folders = list(range(series_index))
        else:
            series = humanize(str(info.get("title", ""))) or "Untitled series"
        numbered_only = season is None and season_folder_at is None
        episode_title = info.get("episode_title")
        if forced_title:
            title = forced_title
        elif episode_title:
            title = humanize(str(episode_title))
        elif episode is not None:
            title = f"Episode {episode}"
        else:
            title = humanize(parts[-1].rsplit(".", 1)[0])
        suggestion = Suggestion(
            title=title,
            kind="episode",
            year=_first_int(info.get("year")),
            series=series,
            season_no=season_from_folder or season or 1,
            episode_no=episode or 0,
            numbered_only=numbered_only,
        )
    else:
        title = _full_title(info, stem)
        short = duration_s is not None and duration_s < SHORT_VIDEO_SECONDS
        suggestion = Suggestion(title=title, kind="video" if short else "movie", year=_first_int(info.get("year")))
        hint_folders = list(range(len(folders)))

    for index in hint_folders:
        if SEASON_FOLDER.match(folders[index]):
            continue
        suggestion.path_hints.append(
            {"name": humanize(folders[index]), "folder": "/".join(folders[: index + 1]) + "/"}
        )
    return suggestion


def glob_prefix(glob):
    """The literal leading folders of a glob, such as `Shows/` for `Shows/*/Season*/**`, or None."""
    glob = glob.strip()
    if not glob or glob.startswith("/"):
        return None
    parts = glob.split("/")
    literal = []
    for part in parts[:-1]:
        if any(ch in part for ch in "*?["):
            break
        literal.append(part)
    if not literal or any(part in ("", ".", "..") for part in literal):
        return None
    return "/".join(literal) + "/"


def glob_regex(glob):
    """`**` matches across folders, `*` and `?` within one."""
    out = []
    i = 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def glob_matches(glob, path):
    return glob_regex(glob).match(path) is not None


def validate_sets(db, sets):
    """Check an import rule's `sets`; returns cleaned sets or raises MetadataError."""
    if not isinstance(sets, dict) or not sets:
        raise meta.MetadataError("A rule needs at least one value to set.")
    cleaned = {}
    field_keys = [key for key in sets if key not in BUILTIN_SETS]
    fields = meta.fields_by_key(db, field_keys)
    for key, value in sets.items():
        if key == "kind":
            if value not in meta.KINDS:
                raise meta.MetadataError(f"Kind must be one of {', '.join(meta.KINDS)}.")
            cleaned[key] = value
        elif key == "series":
            title = meta.clean_text(value or "")
            if not title:
                raise meta.MetadataError("Series needs a title.")
            cleaned[key] = title
        elif key in ("year", "season_no"):
            if not isinstance(value, int) or isinstance(value, bool):
                raise meta.MetadataError(f"{key} must be a number.")
            cleaned[key] = value
        elif key in fields:
            values = meta.clean_values(value)
            if fields[key].closed:
                # A genre as the list has it; one that's neither on it nor mapped is refused.
                from . import genres

                found = genres.resolve(db, values, fields[key])
                if found.unmapped:
                    terms = ", ".join(f"“{term}”" for _key, term in found.unmapped)
                    raise meta.MetadataError(f"Not a {fields[key].label.lower()}: {terms}. Pick from the list.")
                values = found.names
            if not values:
                raise meta.MetadataError(f"{fields[key].label} needs a value.")
            if not fields[key].multi and len(values) > 1:
                raise meta.MetadataError(f"{fields[key].label} holds one value.")
            cleaned[key] = values
        else:
            raise meta.MetadataError(f"Unknown field {key!r}.")
    return cleaned


def matching_rules(db, path):
    """Import rules for a path: looked up by its ancestor folders in the `prefix` index."""
    prefixes = ancestors(path)
    if not prefixes:
        return []
    candidates = db.scalars(select(ImportRule).where(ImportRule.prefix.in_(prefixes))).all()
    matched = [rule for rule in candidates if glob_matches(rule.glob, path)]
    return sorted(matched, key=lambda rule: (rule.priority, rule.id))


def apply_rule(suggestion, rule, multi_keys):
    """Apply one rule: multi-value fields accumulate, everything else is replaced."""
    for key, value in rule.sets.items():
        if key == "kind":
            suggestion.kind = value
        elif key == "series":
            suggestion.series = value
            suggestion.numbered_only = False
            if suggestion.kind != "episode":
                suggestion.kind = "episode"
                suggestion.season_no = suggestion.season_no or 1
        elif key == "year":
            suggestion.year = value
        elif key == "season_no":
            suggestion.season_no = value
        elif key in multi_keys:
            suggestion.values[key] = meta.clean_values(list(suggestion.values.get(key, [])) + list(value))
        else:
            suggestion.values[key] = meta.clean_values(value)[:1]
    suggestion.path_hints = [hint for hint in suggestion.path_hints if not hint["folder"].startswith(rule.prefix)]


def suggest(db, path, duration_s=None, guessed=None):
    """Suggestions from the path, then matching import rules in priority order.

    Pass `guessed` (from `guess`) to keep the slow parsing outside a write transaction.
    """
    suggestion = guessed if guessed is not None else guess(path, duration_s)
    rules = matching_rules(db, path)
    keys = {key for rule in rules for key in rule.sets} - BUILTIN_SETS
    multi_keys = {key for key, f in meta.fields_by_key(db, keys).items() if f.multi}
    for rule in rules:
        apply_rule(suggestion, rule, multi_keys)
    # A rule may name a field that was deleted after the rule was saved.
    known = set(meta.fields_by_key(db, suggestion.values))
    suggestion.values = {key: values for key, values in suggestion.values.items() if key in known}
    return suggestion
