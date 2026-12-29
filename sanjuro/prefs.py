"""Profile preferences: one store for the core's and plugins', read and written through one interface
(docs/plans/2026-12-11-18-35-04-profile-preferences.md).

A preference is declared once (`Pref`): the core's here, a plugin's in its manifest (`Plugin.prefs`). Its value is
kept in `profile_prefs` as JSON under its key, `core.<name>` or `<plugin>.<name>`, only while it differs from the
default. Everything that changes one goes through `save`, for the profile that's watching: the web's
`POST /preferences` (the Preferences page and the player's switches) and the API's `PATCH /me/preferences`.

Reads: a profile's rows, `WHERE profile_id = ?` (the primary key's leading column), once per request (`of`).
"""

import json
from dataclasses import dataclass, replace

from flask import g, has_request_context
from sqlalchemy import select

from .library.subtitles import LANGUAGE_CHOICES, LANGUAGE_CODES
from .models import ProfilePref

CORE = "core"
SWITCH = "switch"
LANGUAGE = "language"
CHOICE = "choice"
# A subtitle language that follows the device: the request's `Accept-Language`.
DEVICE = "device"


@dataclass(frozen=True)
class Pref:
    """One preference. `name` is without its owner's prefix. `kind`: `switch` (true or false), `choice`
    (one of `choices`, `((value, label), ...)`) or `language` (a two-letter code from `subtitles.LANGUAGE_CHOICES`, or
    one of `choices`). `page`: shown
    on the Preferences page; the others are set where they're used (the watch page)."""

    name: str
    kind: str
    default: object
    label: str
    hint: str = ""
    choices: tuple = ()
    page: bool = False
    # Set by the core: whose it is ("core" or the plugin's name) and the plugin's label.
    owner: str = CORE
    owner_label: str = ""

    @property
    def key(self):
        return f"{self.owner}.{self.name}"

    def options(self):
        """`[(value, label)]` for a `language`: its own choices first, then the languages A–Z."""
        return list(self.choices) + list(LANGUAGE_CHOICES) if self.kind == LANGUAGE else list(self.choices)

    def check(self, value):
        """The value as stored, or ValueError with why, as a person would read it."""
        if self.kind == SWITCH:
            if isinstance(value, bool):
                return value
            raise ValueError(f"{self.label} is on or off.")
        if self.kind == LANGUAGE:
            if isinstance(value, str) and (value in LANGUAGE_CODES or value in dict(self.choices)):
                return value
            raise ValueError(f"{self.label}: pick one of the languages offered.")
        if self.kind == CHOICE:
            if isinstance(value, str) and value in dict(self.choices):
                return value
            raise ValueError(f"{self.label}: pick one of the choices offered.")
        raise ValueError(f"{self.label} can’t be changed.")

    def from_form(self, raw):
        """A posted form's text as a value: a switch is "1", "true" or "on" for on."""
        if self.kind == SWITCH:
            return str(raw).strip().lower() in ("1", "true", "on")
        return raw


SUBTITLE_LANGUAGE = Pref(
    "subtitle_language", LANGUAGE, DEVICE, "Subtitle language",
    "The track that comes on when subtitles are on.",
    choices=((DEVICE, "My device’s language"),), page=True,
)  # fmt: skip
SUBTITLES = Pref("subtitles", SWITCH, True, "Subtitles", "Whether subtitles come on: CC on the watch page.")
AUTOPLAY_NEXT = Pref("autoplay_next", SWITCH, True, "Autoplay next", "Play the next one when this ends.")
SKIP_INTROS = Pref("skip_intros", SWITCH, False, "Skip intros", "Jump past an episode’s opening titles by itself.")
HISTORY_PAUSED = Pref("history_paused", SWITCH, False, "Pause watch history", "Watching records nothing.")
POSTERS = Pref(
    "posters", SWITCH, True, "Posters for movies and series",
    "Show movies and series as posters instead of stills. One without a poster gets one made from its still.",
    page=True,
)  # fmt: skip
THEME = Pref(
    "theme", CHOICE, "system", "Theme", "System follows each device’s own light or dark setting.",
    choices=(("system", "System"), ("light", "Light"), ("dark", "Dark")), page=True,
)  # fmt: skip
CORE_PREFS = (SUBTITLE_LANGUAGE, SUBTITLES, AUTOPLAY_NEXT, SKIP_INTROS, HISTORY_PAUSED, POSTERS, THEME)


def definitions():
    """`{key: Pref}`: the core's, then each enabled plugin's, in name order."""
    from .plugin_host import state

    found = {pref.key: pref for pref in CORE_PREFS}
    for plugin in state.enabled_plugins():
        for pref in plugin.prefs:
            if isinstance(pref, Pref):
                bound = replace(pref, owner=plugin.name, owner_label=plugin.label)
                found[bound.key] = bound
    return found


def _decode(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def stored(db, profile_id):
    """`{key: value}` of a profile's rows, whatever they are (a disabled plugin's too). One statement."""
    rows = db.execute(select(ProfilePref.key, ProfilePref.value).where(ProfilePref.profile_id == profile_id))
    return {key: _decode(value) for key, value in rows}


def of(db, profile_id):
    """`{key: value}` for every preference there is now, each its stored value or its default. Read once per
    request; `save` forgets it."""
    cache = g.setdefault("_prefs", {}) if has_request_context() else {}
    if profile_id not in cache:
        rows = stored(db, profile_id) if profile_id is not None else {}
        values = {}
        for key, pref in definitions().items():
            value = rows.get(key, pref.default)
            try:
                values[key] = pref.check(value)
            except ValueError:
                values[key] = pref.default
        cache[profile_id] = values
    return cache[profile_id]


def value(db, profile_id, key):
    """One preference's value: `of`'s, or None for one there isn't (a disabled plugin's)."""
    return of(db, profile_id).get(key)


def save(db, profile_id, values):
    """Save `{key: value}` for a profile, in the caller's write transaction. Returns `(saved, errors)`: the values
    as stored, and `{key: why}` for those refused (an unknown key, a disabled plugin's, a value that doesn't fit).
    A value equal to its default deletes the row."""
    known = definitions()
    saved, errors = {}, {}
    for key, raw in values.items():
        pref = known.get(key)
        if pref is None:
            errors[key] = "There’s no such preference."
            continue
        try:
            checked = pref.check(raw)
        except ValueError as why:
            errors[key] = str(why)
            continue
        row = db.get(ProfilePref, (profile_id, key))
        if checked == pref.default:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(ProfilePref(profile_id=profile_id, key=key, value=json.dumps(checked)))
        else:
            row.value = json.dumps(checked)
        saved[key] = checked
    db.flush()
    if has_request_context():
        g.pop("_prefs", None)
    return saved, errors


def describe(prefs, values):
    """The API's and the page's view of preferences: `[{"key", "label", "hint", "kind", "choices", "default",
    "value", "page", "plugin"}]`."""
    return [
        {
            "key": pref.key,
            "label": pref.label,
            "hint": pref.hint,
            "kind": pref.kind,
            "choices": [{"value": v, "label": label} for v, label in pref.options()],
            "default": pref.default,
            "value": values.get(pref.key, pref.default),
            "page": pref.page,
            "plugin": None if pref.owner == CORE else pref.owner,
        }
        for pref in prefs
    ]


def device_languages(header):
    """The two-letter languages a request's `Accept-Language` names, best first, those we know."""
    found = []
    for tag in header.values() if header is not None else ():
        code = str(tag).split("-")[0].split("_")[0].lower()
        if code in LANGUAGE_CODES and code not in found:
            found.append(code)
    return found


def start_subtitle(values, tracks, languages):
    """The subtitle track a video starts with, by name, or None (docs/plans/…-profile-preferences.md).

    None while subtitles are off. Otherwise the first track in the default subtitle language, a real one before an
    auto-generated one; with `device`, the first of `languages` that has one. Tracks in other languages never come
    on by themselves. `tracks`: `[{"name", "srclang", "auto"}]`, real ones first (`subtitles.tracks_for`).
    """
    if not values.get(SUBTITLES.key, SUBTITLES.default):
        return None
    return default_subtitle(values, tracks, languages)


def default_subtitle(values, tracks, languages):
    """The track in the default subtitle language, whether or not subtitles are on: the player marks it Default."""
    chosen = values.get(SUBTITLE_LANGUAGE.key, SUBTITLE_LANGUAGE.default)
    wanted = list(languages) if chosen == DEVICE else [chosen]
    for language in wanted:
        for auto in (False, True):
            for track in tracks:
                if track.get("srclang") == language and bool(track.get("auto")) == auto:
                    return track["name"]
    return None
