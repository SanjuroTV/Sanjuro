"""The only code that writes library metadata.

A video's metadata is its own row in `videos` and its field values: rows in `field_values`, linked to it through
`video_values`. Each link carries copies of the video's `visible` flag and sort columns so one index can both find
a value's videos and return them in display order. This module keeps those copies, and the counters
(`field_values.video_count`/`link_count`, `series.visible_episodes`/`visible_seconds`/`listed`,
`collections.set_seconds`, `library_stats.visible_videos`), correct in the caller's transaction, and has
`finished` work out again who has seen a whole series when its visible episodes change, and `series_genres` a
series' genres before the transaction commits.
"""

from flask import current_app, has_app_context
from sqlalchemy import bindparam, case, delete, event, func, insert, select, text, update
from sqlalchemy.orm import Session

from .. import public_ids
from ..models import (
    Collection,
    Field,
    FieldValue,
    LibraryStats,
    Series,
    Video,
    VideoValue,
    MediaFile,
    utcnow,
)
from . import art, finished, review, series_genres
from ..fold import fold

KINDS = ("movie", "episode", "video")
KIND_FIELD = "kind"
# The fields Sanjuro comes with. Lookups, recommendations and the featured picks find them by key, so they can't be
# deleted; their labels can be changed, and they can be left out of browsing.
BUILT_IN_FIELDS = frozenset({KIND_FIELD, "genre", "director", "cast", "writer", "country", "rated"})
# The kind link of a video in a visible set (`library.sets`, `videos.set_id`) is on this value instead of
# `video`, so the Videos list's index range leaves it out. Never a video's own kind; not offered anywhere.
IN_SET = "in_set"
# A movie without a genre also has a link on this kind value (`_mark_no_genre`), so Movies' Everything else is an
# index range of its own. Never a video's own kind; not offered anywhere.
NO_GENRE = "no_genre"
INTERNAL_KINDS = (IN_SET, NO_GENRE)
MAX_VALUE_LENGTH = 255


class MetadataError(ValueError):
    pass


def year_columns(year):
    """`(year_missing, year_asc, year_desc)`; missing years sort last in both directions."""
    if year is None:
        return 1, 0, 0
    return 0, year, -year


def clean_text(value):
    return " ".join(str(value).split())


def clean_values(values):
    """Trim values and drop empties and case-insensitive duplicates, keeping the first spelling."""
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    seen = {}
    for raw in values:
        value = clean_text(raw)
        if not value:
            continue
        if len(value) > MAX_VALUE_LENGTH:
            raise MetadataError(f"Values can be at most {MAX_VALUE_LENGTH} characters.")
        seen.setdefault(value.casefold(), value)
    return list(seen.values())


# Reading fields. `all_fields` reads the whole table and is only for admin
# screens (approved in the plan's "Table scans and approvals").


def _reads(db):
    """The request's cache of found rows, or None in a write session (which must always read fresh)."""
    return db.info.get("reads")


def fields_by_key(db, keys):
    """`{key: Field}` for these keys. A request's read session reads each key once."""
    keys = list(dict.fromkeys(keys))
    if not keys:
        return {}
    cache = _reads(db)
    if cache is None:
        return {f.key: f for f in db.scalars(select(Field).where(Field.key.in_(keys)))}
    missing = [key for key in keys if ("field", key) not in cache]
    if missing:
        for field in db.scalars(select(Field).where(Field.key.in_(missing))):
            cache[("field", field.key)] = field
    return {key: cache[("field", key)] for key in keys if ("field", key) in cache}


def field_by_key(db, key):
    return fields_by_key(db, [key]).get(key)


def browsable_fields(db):
    return list(db.scalars(select(Field).where(Field.browsable.is_(True)).order_by(Field.position)))


def all_fields(db):
    return sorted(db.scalars(select(Field)), key=lambda f: (f.position, f.id))


TABLE_COLUMNS = 2


def table_fields(fields):
    """The fields a list of videos shows as columns: the first browsable ones by position (kind aside).

    Takes fields already read, so it costs no statement.
    """
    shown = sorted((f for f in fields if f.browsable and f.key != KIND_FIELD), key=lambda f: (f.position, f.id))
    return shown[:TABLE_COLUMNS]


def remember_values(db, field_id, values):
    """Read these values of one field in one statement, so later `find_value` calls are cache hits.

    `field_id = ? AND value IN (...)` on the unique `(field_id, value)` index. Does nothing in a write session.
    """
    cache = _reads(db)
    values = [value for value in dict.fromkeys(values) if ("value", field_id, value) not in (cache or {})]
    if cache is None or not values:
        return
    for row in db.scalars(select(FieldValue).where(FieldValue.field_id == field_id, FieldValue.value.in_(values))):
        cache[("value", field_id, row.value)] = row


def find_value(db, field_id, value):
    """One value by `(field_id, value)`. A request's read session remembers the ones it found."""
    cache = _reads(db)
    key = ("value", field_id, value)
    if cache is not None and key in cache:
        return cache[key]
    found = db.scalar(select(FieldValue).where(FieldValue.field_id == field_id, FieldValue.value == value))
    if cache is not None and found is not None:
        cache[key] = found
    return found


def genres_of(db, video_ids):
    """`{video_id: [genres]}` for these videos, each list in display order.

    One statement for all of them: `video_id IN (...)` on the `video_values`
    primary key `(video_id, value_id)`, then each value by its primary key.
    CROSS JOIN keeps `video_values` first; joining from `field_values` makes
    SQLite walk the whole value table.
    """
    ids = list(dict.fromkeys(video_ids))
    found = {video_id: [] for video_id in ids}
    field = field_by_key(db, "genre")
    if field is None or not ids:
        return found
    rows = db.execute(
        text(
            "SELECT vv.video_id, fv.value FROM video_values vv "
            "CROSS JOIN field_values fv ON fv.id = vv.value_id "
            "WHERE vv.video_id IN :video_ids AND fv.field_id = :field_id"
        ).bindparams(bindparam("video_ids", expanding=True)),
        {"video_ids": ids, "field_id": field.id},
    )
    for video_id, value in rows:
        found[video_id].append(value)
    for values in found.values():
        values.sort(key=str.casefold)
    return found


def values_of(db, video_ids):
    """`{video_id: {field_key: [values]}}` for the given videos, by primary-key reads."""
    ids = list(video_ids)
    result = {video_id: {} for video_id in ids}
    if not ids:
        return result
    rows = db.execute(
        select(VideoValue.video_id, Field.key, FieldValue.value)
        .join(FieldValue, FieldValue.id == VideoValue.value_id)
        .join(Field, Field.id == FieldValue.field_id)
        .where(VideoValue.video_id.in_(ids))
    )
    for video_id, key, value in rows:
        result[video_id].setdefault(key, []).append(value)
    for values in result.values():
        for key in values:
            values[key].sort(key=str.casefold)
    return result


# Counters


def _add_visible_total(db, delta):
    db.execute(
        update(LibraryStats).where(LibraryStats.id == 1).values(visible_videos=LibraryStats.visible_videos + delta)
    )


def episode_seconds(duration_s):
    """What one episode adds to its series' `visible_seconds`: its length in whole seconds, rounded half up (as
    `CAST(duration_s + 0.5 AS INTEGER)` in `recount`), or nothing when it has none."""
    return int(duration_s + 0.5) if duration_s and duration_s > 0 else 0


def _add_series_episodes(db, series_id, video, delta):
    """One episode (`video`) came into a series (`delta` 1) or left it (-1): its count and running time."""
    if series_id is None or delta == 0:
        return
    db.execute(
        update(Series)
        .where(Series.id == series_id)
        .values(
            visible_episodes=Series.visible_episodes + delta,
            visible_seconds=Series.visible_seconds + delta * episode_seconds(video.duration_s),
            listed=(Series.visible_episodes + delta) > 0,
        )
    )


def _add_set_seconds(db, set_id, video, delta):
    """A visible video came into a set (`delta` 1) or left it (-1): the set's running time."""
    if set_id is None or delta == 0:
        return
    seconds = episode_seconds(video.duration_s)
    if seconds:
        db.execute(update(Collection).where(Collection.id == set_id).values(set_seconds=Collection.set_seconds + delta * seconds))


# Series nothing uses. A series is used while a video (shown, hidden or missing) points at it; once none does,
# it's deleted, so it can't keep a name hidden from browsing (it's unlisted) yet blocking renames.

RELEASED = "released_series"  # `session.info` key: ids deleted in this transaction, whose images go after commit


def series_in_use(db, series_id):
    """Whether a video points at a series: a seek on `ix_videos_series`."""
    return db.scalar(select(Video.id).where(Video.series_id == series_id).limit(1)) is not None


def release_series(db, series_id):
    """Delete a series if nothing uses it. Its collection entries and featured picks go with it (ON DELETE
    CASCADE); its chosen images are removed once the transaction commits. Returns True if it was deleted."""
    if series_id is None:
        return False
    db.flush()
    if series_in_use(db, series_id):
        return False
    series = db.get(Series, series_id)
    if series is None:
        return False
    review.forget_series(db, series_id)
    # Its genres go with it (ON DELETE CASCADE): work them out now, with no episodes, so their counts drop.
    db.info.get(series_genres.NOTED, set()).discard(series_id)
    series_genres.refresh(db, [series_id])
    db.delete(series)
    db.flush()
    db.info.setdefault(RELEASED, set()).add(series_id)
    return True


RELEASED_VIDEOS = "released_videos"  # ids of videos deleted in this transaction, whose images go after commit
REPLACED_ART = "replaced_art"  # images (`art` values) replaced in this transaction, whose files go after commit


def _drop_art(db, *values):
    """These images' files go once the transaction commits."""
    db.info.setdefault(REPLACED_ART, set()).update(value for value in values if value)


@event.listens_for(Session, "after_commit")
def _remove_released_art(session):
    released = {owner: session.info.pop(key, None) for key, owner in ((RELEASED, "series"), (RELEASED_VIDEOS, "video"))}
    values = session.info.pop(REPLACED_ART, None)
    if not has_app_context():
        return
    for owner, ids in released.items():
        for owner_id in ids or ():
            art.remove_owner(current_app.config["DATA_DIR"], owner, owner_id)
    for value in values or ():
        art.remove(current_app.config["DATA_DIR"], value)


@event.listens_for(Session, "after_rollback")
def _forget_released(session):
    for key in (RELEASED, RELEASED_VIDEOS, REPLACED_ART):
        session.info.pop(key, None)


# Writing a video's columns and values


def _value_id(db, field, value):
    existing = db.scalar(
        select(FieldValue.id).where(FieldValue.field_id == field.id, FieldValue.value == value)
    )
    if existing is not None:
        return existing
    return db.execute(
        insert(FieldValue).values(field_id=field.id, value=value, fold=fold(value))
    ).inserted_primary_key[0]


# A value nothing links to goes, unless its field is closed (a closed field's values are its vocabulary).
# Nor do the internal kinds (`INTERNAL_KINDS`).
_OPEN_FIELD = text(
    "NOT EXISTS (SELECT 1 FROM fields WHERE fields.id = field_values.field_id"
    " AND (fields.closed OR (fields.key = 'kind' AND field_values.value IN ('in_set', 'no_genre'))))"
)


def _kind_value_ids(db):
    """`(id of kind "video", id of kind "in_set")`, either None when missing. Two seeks on `(field_id, value)`."""
    field = field_by_key(db, KIND_FIELD)
    if field is None:
        return None, None
    ids = dict(
        db.execute(
            select(FieldValue.value, FieldValue.id).where(
                FieldValue.field_id == field.id, FieldValue.value.in_(("video", IN_SET))
            )
        ).all()
    )
    return ids.get("video"), ids.get(IN_SET)


def _in_set_value_id(db):
    """The `in_set` kind value's id, made the first time a video goes into a set."""
    return _value_id(db, field_by_key(db, KIND_FIELD), IN_SET)


def _link_target(db, video, value_id):
    """The value a video's link is stored on: a video in a set keeps its `video` kind link on `in_set`."""
    if video.set_id is None:
        return value_id
    video_kind, _in_set = _kind_value_ids(db)
    return _in_set_value_id(db) if value_id == video_kind else value_id


def _add_links(db, value_id, links, shown):
    """A value's counters: `links` more videos have it, `shown` of them visible."""
    db.execute(
        update(FieldValue)
        .where(FieldValue.id == value_id)
        .values(link_count=FieldValue.link_count + links, video_count=FieldValue.video_count + shown)
    )


def _video_link(db, video, value_id):
    value_id = _link_target(db, video, value_id)
    db.execute(
        insert(VideoValue).values(
            video_id=video.id,
            value_id=value_id,
            visible=video.visible,
            sort_title=video.sort_title,
            year_missing=video.year_missing,
            year_asc=video.year_asc,
            year_desc=video.year_desc,
        )
    )
    _add_links(db, value_id, 1, int(video.visible))


def _video_unlink(db, video, value_id):
    value_id = _link_target(db, video, value_id)
    db.execute(delete(VideoValue).where(VideoValue.video_id == video.id, VideoValue.value_id == value_id))
    _add_links(db, value_id, -1, -int(video.visible))
    db.execute(delete(FieldValue).where(FieldValue.id == value_id, FieldValue.link_count <= 0, _OPEN_FIELD))


def _no_genre_value_id(db):
    """The `no_genre` kind value's id, or None before any movie has needed it: a seek on `(field_id, value)`."""
    field = field_by_key(db, KIND_FIELD)
    if field is None:
        return None
    return db.scalar(select(FieldValue.id).where(FieldValue.field_id == field.id, FieldValue.value == NO_GENRE))


def _mark_no_genre(db, video):
    """Keep a video's `no_genre` link: there while it's a movie without a genre. Called whenever its kind or genres
    change."""
    genre = field_by_key(db, "genre")
    on = video.kind == "movie" and not (genre is not None and _current_values(db, video, genre))
    value_id = _no_genre_value_id(db)
    if value_id is None:
        if not on:
            return
        value_id = _value_id(db, field_by_key(db, KIND_FIELD), NO_GENRE)
    have = db.scalar(select(VideoValue.video_id).where(VideoValue.video_id == video.id, VideoValue.value_id == value_id)) is not None
    if on and not have:
        _video_link(db, video, value_id)
    elif have and not on:
        _video_unlink(db, video, value_id)


def _current_values(db, video, field):
    """`{casefolded value: (value_id, value)}` for one field on one video."""
    rows = db.execute(
        select(FieldValue.id, FieldValue.value)
        .join(VideoValue, VideoValue.value_id == FieldValue.id)
        .where(VideoValue.video_id == video.id, FieldValue.field_id == field.id)
    )
    return {value.casefold(): (value_id, value) for value_id, value in rows}


def _closed_values(db, video, field, values, source):
    """A closed field's values as its vocabulary has them. A term that's neither on it nor mapped is refused
    when a person wrote it (`source` None), else noted for later (`genres.note_unmapped`) and left out."""
    from . import genres  # genres builds on this module

    found = genres.resolve(db, values, field)
    if found.unmapped:
        if source is None:
            terms = ", ".join(f"“{term}”" for _key, term in found.unmapped)
            raise MetadataError(f"Not a {field.label.lower()}: {terms}. Pick from the list.")
        genres.note_unmapped(db, found.unmapped, video.id, source)
    return found.names


def _set_field(db, video, field, values, source=None):
    wanted = clean_values(values)
    if field.closed:
        wanted = _closed_values(db, video, field, wanted, source)
    if not field.multi and len(wanted) > 1:
        raise MetadataError(f"{field.label} holds one value.")
    current = _current_values(db, video, field)
    wanted_by_key = {value.casefold(): value for value in wanted}
    changed = False
    for key, (value_id, _value) in current.items():
        if key not in wanted_by_key:
            _video_unlink(db, video, value_id)
            changed = True
    for key, value in wanted_by_key.items():
        if key not in current:
            value_id = _value_id(db, field, value)
            _video_link(db, video, value_id)
            changed = True
    if changed and field.key == "genre":
        _mark_no_genre(db, video)
        series_genres.note(db, video.series_id)
    if field.closed and source is None:
        from . import genres

        genres.forget_waiting(db, video.id)
    return changed


def _set_values(db, video, changes, source=None):
    fields = fields_by_key(db, changes)
    unknown = set(changes) - set(fields)
    if unknown:
        raise MetadataError(f"Unknown field: {', '.join(sorted(unknown))}.")
    changed = False
    for key, values in changes.items():
        if key == KIND_FIELD:
            values = clean_values(values)
            changed |= _set_kind(db, video, values[0] if values else "")
        else:
            changed |= _set_field(db, video, fields[key], values, source)
    return changed


def _set_kind(db, video, kind):
    if kind not in KINDS:
        raise MetadataError(f"Kind must be one of {', '.join(KINDS)}.")
    changed = video.kind != kind
    video.kind = kind
    db.flush()
    changed |= _link_kind(db, video)
    if kind != "episode":
        changed |= _leave_series(db, video)
    return changed


def _link_kind(db, video):
    """Link a video to its kind's value (`_link_target`), and to no other kind's."""
    field = field_by_key(db, KIND_FIELD)
    wanted = _link_target(db, video, _value_id(db, field, video.kind))
    current = {value_id for value, (value_id, _v) in _current_values(db, video, field).items() if value != NO_GENRE}
    if current == {wanted}:
        return False
    for value_id in current - {wanted}:
        _video_unlink(db, video, value_id)
    if wanted not in current:
        _video_link(db, video, wanted)
    _mark_no_genre(db, video)
    return True


def _leave_series(db, video):
    """Only episodes are in a series: a video of another kind has no series, season or episode number."""
    changed = _set_series(db, video, None)
    for key in ("season_no", "episode_no"):
        changed |= _set_column(video, key, 0)
    return changed


def _set_title_year(db, video, title, year):
    new_title = video.title if title is None else clean_text(title)
    if not new_title:
        raise MetadataError("Title can't be empty.")
    new_year = video.year if year is ... else year
    if new_year is not None and not 1800 <= new_year <= 2200:
        raise MetadataError("Year must be between 1800 and 2200.")
    if new_title == video.title and new_year == video.year:
        return False
    video.title = video.sort_title = new_title
    video.year = new_year
    video.year_missing, video.year_asc, video.year_desc = year_columns(new_year)
    db.flush()
    db.execute(
        update(VideoValue)
        .where(VideoValue.video_id == video.id)
        .values(sort_title=new_title, year_missing=video.year_missing, year_asc=video.year_asc, year_desc=video.year_desc)
    )
    return True


def _set_series(db, video, series):
    series_id = series.id if series is not None else None
    old = video.series_id
    if old == series_id:
        return False
    if video.visible:
        _add_series_episodes(db, old, video, -1)
        _add_series_episodes(db, series_id, video, 1)
    video.series_id = series_id
    db.flush()
    if video.visible:
        finished.refresh(db, old)
        finished.refresh(db, series_id)
    series_genres.note(db, old)
    series_genres.note(db, series_id)
    release_series(db, old)
    return True


def _set_column(video, key, value):
    if getattr(video, key) == value:
        return False
    setattr(video, key, value)
    return True


# Writing metadata


def set_field(db, video, field, values):
    """Replace one field's values. Returns True if anything changed."""
    if field.key == KIND_FIELD:
        return _set_values(db, video, {KIND_FIELD: values})
    return _set_field(db, video, field, values)


def add_values(db, video, field, values):
    current = [value for _id, value in _current_values(db, video, field).values()]
    if not field.multi:
        return set_field(db, video, field, clean_values(values)[:1] or current)
    return set_field(db, video, field, current + clean_values(values))


def remove_values(db, video, field, values):
    drop = clean_values(values)
    if field.closed:
        from . import genres

        drop = genres.resolve(db, drop, field).names
    drop = {value.casefold() for value in drop}
    current = [value for _id, value in _current_values(db, video, field).values()]
    return set_field(db, video, field, [value for value in current if value.casefold() not in drop])


def set_values(db, video, changes):
    """Apply `{field_key: value or list or None}`; None or [] clears the field."""
    return _set_values(db, video, changes)


def set_kind(db, video, kind):
    return _set_kind(db, video, kind)


def set_title_year(db, video, title=None, year=...):
    """Change title and/or year, updating the copies on every value link."""
    return _set_title_year(db, video, title, year)


def set_series(db, video, series):
    """Put a video in a series, or take it out (None). Only an episode can be in one: for any other kind,
    a series is ignored."""
    if series is not None and video.kind != "episode":
        return False
    return _set_series(db, video, series)


def series_by_title(db, title, *, create=True):
    title = clean_text(title)
    if not title:
        return None
    series = db.scalar(select(Series).where(Series.title == title))
    if series is None and create:
        series = Series(id=public_ids.new_id(db, "series"), title=title, sort_title=title, description="", visible_episodes=0, listed=False)
        db.add(series)
        db.flush()
    return series


def set_visible(db, video, visible):
    """Show or hide one video everywhere: links, value counts, series and library totals."""
    if video.visible == visible:
        return False
    delta = 1 if visible else -1
    video.visible = visible
    db.flush()
    db.execute(update(VideoValue).where(VideoValue.video_id == video.id).values(visible=visible))
    db.execute(
        update(FieldValue)
        .where(FieldValue.id.in_(select(VideoValue.value_id).where(VideoValue.video_id == video.id)))
        .values(video_count=FieldValue.video_count + delta)
    )
    _add_series_episodes(db, video.series_id, video, delta)
    _add_set_seconds(db, video.set_id, video, delta)
    _add_visible_total(db, delta)
    finished.refresh(db, video.series_id)
    series_genres.note(db, video.series_id)
    review.visibility(db, video, delta)
    return True


def set_video_set(db, videos, set_id):
    """Put videos in a visible set (`set_id`) or take them out of one (None), moving each one's `video` kind link
    to `in_set` or back, with the two values' counts. Primary-key writes on `video_values` for these ids only."""
    moving = [video for video in videos if (video.set_id is None) != (set_id is None)]
    for video in videos:
        if video.visible and video.set_id != set_id:
            _add_set_seconds(db, video.set_id, video, -1)
            _add_set_seconds(db, set_id, video, 1)
        video.set_id = set_id
    db.flush()
    if not moving:
        return 0
    video_kind, in_set = _kind_value_ids(db)
    if video_kind is None:
        return 0
    if in_set is None:
        in_set = _in_set_value_id(db)
    source, target = (video_kind, in_set) if set_id is not None else (in_set, video_kind)
    moved = 0
    for start in range(0, len(moving), 500):
        ids = [video.id for video in moving[start : start + 500]]
        shown = db.scalar(
            select(func.count())
            .select_from(VideoValue)
            .where(VideoValue.video_id.in_(ids), VideoValue.value_id == source, VideoValue.visible.is_(True))
        )
        count = db.execute(
            update(VideoValue)
            .where(VideoValue.video_id.in_(ids), VideoValue.value_id == source)
            .values(value_id=target)
            .execution_options(synchronize_session=False)
        ).rowcount
        moved += count
        _add_links(db, source, -count, -shown)
        _add_links(db, target, count, shown)
    return moved


COLUMN_KEYS = ("title", "year", "kind", "series", "season_no", "episode_no", "description")
# Names a field can't take: the columns above, and names that already mean something else where field
# keys are used: "video_id" and "path" (metadata JSON), "text" and "year" (collection rules),
# "art_still" and "art_poster" (a restore's planned changes, `backup.records.ART` and `POSTER`).
RESERVED_KEYS = frozenset(COLUMN_KEYS) | {"video_id", "path", "text", "art_still", "art_poster"}


def apply_changes(db, video, changes, source=None):
    """Apply a dict of column and field changes to a video. Returns whether anything changed.

    Columns: title, year (int or None), kind, series (title or "" for none),
    season_no, episode_no, description. Any other key is a field and takes a
    list of values (or a string for single-value fields).

    `source` None means a person wrote it: a closed field's unknown value is refused. Otherwise it names where
    the values came from ("scan", "restore", "lookup:omdb"…), and unknown ones wait for an admin.
    """
    changed = False
    if "title" in changes or "year" in changes:
        changed |= _set_title_year(db, video, changes.get("title"), changes.get("year", ...))
    if "kind" in changes:
        changed |= _set_kind(db, video, changes["kind"])
    # Only episodes are in a series (`_leave_series`): for any other kind, whoever sent them (a person, a lookup,
    # a restore, an import rule), a series and its numbers are left out, so no series is made for nothing.
    episode = video.kind == "episode"
    if "series" in changes and episode:
        changed |= _set_series(db, video, series_by_title(db, changes["series"] or ""))
    for key in ("season_no", "episode_no"):
        if key in changes and episode:
            number = changes[key] or 0
            if not isinstance(number, int) or number < 0:
                raise MetadataError("Season and episode numbers must be 0 or more.")
            changed |= _set_column(video, key, number)
    if "description" in changes:
        changed |= _set_column(video, "description", changes["description"] or "")
    field_changes = {k: v for k, v in changes.items() if k not in COLUMN_KEYS}
    if field_changes:
        changed |= _set_values(db, video, field_changes, source)
    db.flush()
    return changed


# Creating, copying and deleting


def create_video(
    db,
    media_file,
    *,
    title,
    kind,
    year=None,
    series=None,
    season_no=0,
    episode_no=0,
    description="",
    poster_path=None,
    spoken_language=None,
    values=None,
    source="scan",
    duration_s=None,
    video_id=None,
    added_at=None,
    visible=True,
):
    """A file's video. A restore passes the id (and date) the file's video had, so its URLs and stills stay; any
    other id comes from `public_ids.new_id`. `source` as `apply_changes`."""
    title = clean_text(title) or "Untitled"
    if year is not None and not 1800 <= year <= 2200:
        raise MetadataError("Year must be between 1800 and 2200.")
    if kind not in KINDS:
        raise MetadataError(f"Kind must be one of {', '.join(KINDS)}.")
    if kind != "episode":
        # Only episodes are in a series (`_leave_series`); one made just for this video goes again.
        if series is not None:
            release_series(db, series.id)
        series, season_no, episode_no = None, 0, 0
    year_missing, year_asc, year_desc = year_columns(year)
    video = Video(
        id=video_id if video_id is not None else public_ids.new_id(db, "video"),
        added_at=added_at or utcnow(),
        file_id=media_file.id,
        title=title,
        sort_title=title,
        kind=kind,
        year=year,
        year_missing=year_missing,
        year_asc=year_asc,
        year_desc=year_desc,
        series_id=series.id if series is not None else None,
        season_no=season_no or 0,
        episode_no=episode_no or 0,
        description=description or "",
        poster_path=poster_path,
        spoken_language=spoken_language,
        duration_s=duration_s,
        visible=visible,
    )
    db.add(video)
    db.flush()
    if visible:
        _add_visible_total(db, 1)
        _add_series_episodes(db, video.series_id, video, 1)
        finished.refresh(db, video.series_id)
        series_genres.note(db, video.series_id)
    _link_kind(db, video)
    if values:
        _set_values(db, video, values, source)
    return video


def copy_metadata(db, video, other):
    """Give a video a copy of another's metadata and chosen images, in place of its own. Each is edited on its own
    from then on. What plugins keep about the other is theirs to copy (the event `videos.copied`, which the caller
    sends). Returns whether there was anything to copy."""
    if video.id == other.id:
        return False
    _set_title_year(db, video, other.title, other.year)
    _set_kind(db, video, other.kind)
    if other.kind == "episode":
        _set_series(db, video, db.get(Series, other.series_id) if other.series_id else None)
    for key in ("season_no", "episode_no", "description", "poster_path", "spoken_language"):
        _set_column(video, key, getattr(other, key))
    links = _links_by_video(db, (video.id, other.id), field_by_key(db, KIND_FIELD).id)
    wanted, have = links.get(other.id, set()), links.get(video.id, set())
    for value_id in have - wanted:
        _video_unlink(db, video, value_id)
    for value_id in wanted - have:
        _video_link(db, video, value_id)
    _mark_no_genre(db, video)
    series_genres.note(db, video.series_id)
    for key in ("art_still", "art_poster"):
        _drop_art(db, getattr(video, key))
        value = getattr(other, key)
        # Images belong to one owner, so the copy gets its own files.
        setattr(video, key, art.duplicate(current_app.config["DATA_DIR"], value, "video", video.id) if value and has_app_context() else None)
    db.flush()
    return True


def _links_by_video(db, video_ids, without_field):
    """`{video_id: {value_id}}`, leaving one field out: `video_values` primary-key ranges."""
    found = {}
    rows = db.execute(
        select(VideoValue.video_id, VideoValue.value_id)
        .join(FieldValue, FieldValue.id == VideoValue.value_id)
        .where(VideoValue.video_id.in_(video_ids), FieldValue.field_id != without_field)
    )
    for video_id, value_id in rows:
        found.setdefault(video_id, set()).add(value_id)
    return found


def video_with_contents(db, fingerprint):
    """The video of another file with the same contents, to copy a new file's metadata from: a visible one first,
    then the lowest id. The `media_files.fingerprint` index, then `videos.file_id` (unique)."""
    return db.scalar(
        select(Video)
        .join(MediaFile, MediaFile.id == Video.file_id)
        .where(MediaFile.fingerprint == fingerprint)
        .order_by(Video.visible.desc(), Video.id)
        .limit(1)
    )


def set_art(db, video, value):
    """Set or clear a video's chosen still. Returns the old value, whose files the caller removes."""
    old, video.art_still = video.art_still, value
    return old


def set_poster(db, video, value):
    """Set or clear a video's poster. Returns the old value, whose files the caller removes."""
    old, video.art_poster = video.art_poster, value
    return old


def delete_video(db, video):
    """Delete a video with its metadata, and its series if nothing else uses it. Its images go once the transaction
    commits. What points at it (progress, entries, lookup matches) goes by ON DELETE CASCADE."""
    from . import genres

    review.forget_video(db, video)
    genres.forget_waiting(db, video.id)  # so the unmapped terms' waiting counts drop
    for value_id in db.scalars(select(VideoValue.value_id).where(VideoValue.video_id == video.id)).all():
        _video_unlink(db, video, value_id)
    if video.visible:
        _add_series_episodes(db, video.series_id, video, -1)
        _add_set_seconds(db, video.set_id, video, -1)
        _add_visible_total(db, -1)
    _drop_art(db, video.art_still, video.art_poster)
    video_id, series_id, was_visible = video.id, video.series_id, video.visible
    db.delete(video)
    db.flush()
    if was_visible:
        finished.refresh(db, series_id)
    series_genres.note(db, series_id)
    release_series(db, series_id)
    db.info.setdefault(RELEASED_VIDEOS, set()).add(video_id)


def can_delete_field(field):
    return not (field.system or field.closed or field.key in BUILT_IN_FIELDS)


def delete_field(db, field):
    """Remove a field someone added, and all its values. Reads only that field's value range."""
    if not can_delete_field(field):
        raise MetadataError(f"{field.label} is built in and can't be deleted.")
    value_ids = select(FieldValue.id).where(FieldValue.field_id == field.id).scalar_subquery()
    db.execute(delete(VideoValue).where(VideoValue.value_id.in_(value_ids)))
    db.execute(delete(FieldValue).where(FieldValue.field_id == field.id))
    db.delete(field)
    db.flush()


def field_usage(db, field):
    """How many videos have a value for this field, read from that field's value ranges."""
    value_ids = select(FieldValue.id).where(FieldValue.field_id == field.id).scalar_subquery()
    return db.scalar(
        select(func.count(func.distinct(VideoValue.video_id))).where(VideoValue.value_id.in_(value_ids))
    )


def recount(db):
    """Recompute every counter and copied column from the videos, the folded names, and the id high-water marks.

    Reads every video, link, value and series; approved as a recovery command (`flask library recount`)
    and for `flask library check`, which runs it to learn what everything should be.
    """
    db.execute(
        update(Video).values(
            sort_title=Video.title,
            year_missing=case((Video.year.is_(None), 1), else_=0),
            year_asc=func.coalesce(Video.year, 0),
            year_desc=-func.coalesce(Video.year, 0),
        )
    )
    # Each video's kind link: on its kind's value, or on `in_set` for another video in a set (`set_video_set`).
    field = field_by_key(db, KIND_FIELD)
    for kind in KINDS:
        if db.scalar(select(Video.id).where(Video.kind == kind).limit(1)) is not None:
            _value_id(db, field, kind)
    if db.scalar(select(Video.id).where(Video.kind == "video", Video.set_id.is_not(None)).limit(1)) is not None:
        _in_set_value_id(db)
    kinds = {"kind": field.id, "in_set": IN_SET, "no_genre": NO_GENRE}
    linked = (
        "(SELECT k.id FROM field_values k WHERE k.field_id = :kind AND k.value ="
        " CASE WHEN v.kind = 'video' AND v.set_id IS NOT NULL THEN :in_set ELSE v.kind END)"
    )
    db.execute(
        text(
            "DELETE FROM video_values WHERE value_id IN"
            " (SELECT id FROM field_values WHERE field_id = :kind AND value != :no_genre)"
            f" AND value_id != (SELECT {linked} FROM videos v WHERE v.id = video_values.video_id)"
        ),
        kinds,
    )
    columns = "(video_id, value_id, visible, sort_title, year_missing, year_asc, year_desc)"
    sort = "v.visible, v.sort_title, v.year_missing, v.year_asc, v.year_desc"
    db.execute(
        text(
            f"INSERT INTO video_values {columns} SELECT v.id, {linked}, {sort} FROM videos v"
            f" WHERE NOT EXISTS (SELECT 1 FROM video_values vv WHERE vv.video_id = v.id AND vv.value_id = {linked})"
        ),
        kinds,
    )
    # `no_genre`'s links (`_mark_no_genre`): a movie's without a genre.
    genre = field_by_key(db, "genre")
    due = (
        "v.kind = 'movie' AND NOT EXISTS (SELECT 1 FROM video_values g"
        " JOIN field_values fv ON fv.id = g.value_id WHERE g.video_id = v.id AND fv.field_id = :genre)"
    )
    no_genre, genre_id = _no_genre_value_id(db), genre.id if genre is not None else -1
    if no_genre is None and db.scalar(text(f"SELECT 1 FROM videos v WHERE {due} LIMIT 1"), {"genre": genre_id}):
        no_genre = _value_id(db, field, NO_GENRE)
    if no_genre is not None:
        marks = {"no_genre": no_genre, "genre": genre_id}
        db.execute(
            text(
                "DELETE FROM video_values WHERE value_id = :no_genre AND NOT EXISTS"
                f" (SELECT 1 FROM videos v WHERE v.id = video_values.video_id AND {due})"
            ),
            marks,
        )
        db.execute(
            text(
                f"INSERT INTO video_values {columns} SELECT v.id, :no_genre, {sort} FROM videos v WHERE {due}"
                " AND NOT EXISTS (SELECT 1 FROM video_values n WHERE n.video_id = v.id AND n.value_id = :no_genre)"
            ),
            marks,
        )
    db.execute(
        update(VideoValue).values(
            visible=select(Video.visible).where(Video.id == VideoValue.video_id).scalar_subquery(),
            sort_title=select(Video.sort_title).where(Video.id == VideoValue.video_id).scalar_subquery(),
            year_missing=select(Video.year_missing).where(Video.id == VideoValue.video_id).scalar_subquery(),
            year_asc=select(Video.year_asc).where(Video.id == VideoValue.video_id).scalar_subquery(),
            year_desc=select(Video.year_desc).where(Video.id == VideoValue.video_id).scalar_subquery(),
        )
    )
    db.execute(
        update(FieldValue).values(
            link_count=select(func.count())
            .select_from(VideoValue)
            .where(VideoValue.value_id == FieldValue.id)
            .scalar_subquery(),
            video_count=select(func.count())
            .select_from(VideoValue)
            .where(VideoValue.value_id == FieldValue.id, VideoValue.visible.is_(True))
            .scalar_subquery(),
        )
    )
    db.execute(delete(FieldValue).where(FieldValue.link_count == 0, _OPEN_FIELD))
    episodes = (
        select(func.count())
        .select_from(Video)
        .where(Video.series_id == Series.id, Video.visible.is_(True))
        .scalar_subquery()
    )
    seconds = (
        select(func.coalesce(func.sum(text("CAST(max(duration_s, 0) + 0.5 AS INTEGER)")), 0))
        .select_from(Video)
        .where(Video.series_id == Series.id, Video.visible.is_(True), Video.duration_s.is_not(None))
        .scalar_subquery()
    )
    db.execute(update(Series).values(visible_episodes=episodes, visible_seconds=seconds, listed=episodes > 0))
    set_seconds = (
        select(func.coalesce(func.sum(text("CAST(max(duration_s, 0) + 0.5 AS INTEGER)")), 0))
        .select_from(Video)
        .where(Video.set_id == Collection.id, Video.visible.is_(True), Video.duration_s.is_not(None))
        .scalar_subquery()
    )
    db.execute(update(Collection).values(set_seconds=set_seconds))
    total = db.scalar(select(func.count()).select_from(Video).where(Video.visible.is_(True)))
    db.execute(update(LibraryStats).where(LibraryStats.id == 1).values(visible_videos=total))
    review.recount(db)
    finished.recount(db)
    series_genres.recount(db)
    # Folded names, which ORM events keep (only the ones that differ are written).
    for model, column in ((FieldValue, FieldValue.value), (Series, Series.title)):
        for row_id, name, stored in db.execute(select(model.id, column, model.fold)).all():
            if stored != fold(name):
                db.execute(update(model).where(model.id == row_id).values(fold=fold(name)))
    # The highest ids given out (`public_ids.new_id`) are never below an id in use: three `max(id)` seeks.
    db.execute(
        update(LibraryStats)
        .where(LibraryStats.id == 1)
        .values(
            {
                mark: func.max(mark, select(func.coalesce(func.max(model.id), 0)).scalar_subquery())
                for model, mark in (
                    (Video, LibraryStats.last_video_id),
                    (Series, LibraryStats.last_series_id),
                    (Collection, LibraryStats.last_collection_id),
                )
            }
        )
    )
