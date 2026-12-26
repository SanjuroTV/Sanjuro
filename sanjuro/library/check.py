"""Whether the library's copies and counters are what their sources say (`flask library check`).

The library keeps denormalised state so each list reads one index in display order (see `meta`). Every piece of
it, what keeps it, and how to fix it is in `INVARIANTS`. `check` compares all of them with their sources and
returns the differences; it changes nothing that survives, because the caller rolls its transaction back.

Reads every row of videos, video_values, field_values, series, collections, review groups and items and
search_index, and of series_resume_points and series_genres: approved for this command and the tests
(docs/plans/2026-11-26-23-34-36-library-check.md, docs/plans/2026-12-20-09-42-10-series-watched-badge.md,
docs/plans/2026-12-23-13-14-07-series-genres.md). Never from a page.
"""

from dataclasses import dataclass

from sqlalchemy import func, select

from ..fold import fold
from ..models import (
    Collection,
    FieldValue,
    LibraryStats,
    ReviewGroup,
    Series,
    SeriesGenre,
    SeriesResumePoint,
    Video,
    VideoValue,
)
from . import meta, search_index, series_genres

# How many differences of each kind are listed; the rest are counted.
SHOWN = 20


@dataclass(frozen=True)
class Invariant:
    key: str
    label: str
    kept_by: str
    fix: str


INVARIANTS = (
    Invariant("copies", "Videos' sort columns", "meta (in each write)", "flask library recount"),
    Invariant("links", "Value links and their sort columns (video_values)", "meta (in each write)", "flask library recount"),
    Invariant("counts", "Counters (values' video and link counts, series' episodes, review groups' videos, the library's totals)",
              "meta (in each write)", "flask library recount"),
    Invariant("finished", "Times each person has seen a whole series", "finished.refresh (in each write)", "flask library recount"),
    Invariant("genres", "Series' genres, from their episodes, and each genre's series count",
              "series_genres (before each commit)", "flask library recount"),
    Invariant("search", "Search index", "triggers", "flask search rebuild"),
    Invariant("folds", "Folded names, for spotting look-alikes", "ORM events (models)", "flask library recount"),
    Invariant("ids", "Highest ids given out, so public ids are never reused", "public_ids.new_id", "flask library recount"),
)
BY_KEY = {invariant.key: invariant for invariant in INVARIANTS}

VIDEO_COPIES = ("sort_title", "year_missing", "year_asc", "year_desc")
LINK_COPIES = ("visible", "sort_title", "year_missing", "year_asc", "year_desc")


def _rows(db, key_columns, columns):
    """`{key: {column: value}}` for every row: one read of the table."""
    found = {}
    for row in db.execute(select(*key_columns, *columns)):
        key = tuple(row[: len(key_columns)])
        found[key if len(key) > 1 else key[0]] = dict(zip((c.key for c in columns), row[len(key_columns) :]))
    return found


def _counters(db):
    """Every copied column and counter `meta.recount` recomputes, by table and row."""
    return {
        "copies": {("video", k): v for k, v in _rows(db, [Video.id], [getattr(Video, c) for c in VIDEO_COPIES]).items()},
        "links": {
            ("video", video_id, "value", value_id): v
            for (video_id, value_id), v in _rows(
                db, [VideoValue.video_id, VideoValue.value_id], [getattr(VideoValue, c) for c in LINK_COPIES]
            ).items()
        },
        "counts": {
            **{("value", k): v for k, v in _rows(db, [FieldValue.id], [FieldValue.value, FieldValue.video_count, FieldValue.link_count]).items()},
            **{("series", k): v for k, v in _rows(db, [Series.id], [Series.visible_episodes, Series.visible_seconds, Series.listed]).items()},
            **{("set", k): v for k, v in _rows(db, [Collection.id], [Collection.set_seconds]).items()},
            **{("review group", k): v for k, v in _rows(db, [ReviewGroup.id], [ReviewGroup.videos]).items()},
            ("library", 1): {
                "visible_videos": db.scalar(select(LibraryStats.visible_videos)),
                "review_videos": db.scalar(select(LibraryStats.review_videos)),
            },
        },
        "finished": {
            ("profile", profile_id, "series", series_id): v
            for (profile_id, series_id), v in _rows(
                db, [SeriesResumePoint.profile_id, SeriesResumePoint.series_id], [SeriesResumePoint.times_finished]
            ).items()
        },
        "genres": {
            **{("series", series_id, "genre", value_id): {} for series_id, value_id in db.execute(select(SeriesGenre.series_id, SeriesGenre.value_id))},
            **{("series", k): v for k, v in _rows(db, [Series.id], [Series.no_genre]).items()},
            **{("value", k): v for k, v in _rows(db, [FieldValue.id], [FieldValue.series_count]).items()},
        },
    }


def _compare(stored, expected):
    """Readable differences between two `{row: {column: value}}` maps."""
    found = []
    for row in sorted(set(stored) | set(expected), key=repr):
        name = " ".join(str(part) for part in row)
        if row not in expected:
            found.append(f"{name}: shouldn't exist")
        elif row not in stored:
            shown = expected[row].get("name")
            found.append(f"{name} ({shown!r}): missing" if shown else f"{name}: missing")
        else:
            for column, value in expected[row].items():
                if stored[row].get(column) != value:
                    found.append(f"{name}: {column} is {stored[row].get(column)!r}, should be {value!r}")
    return found


def _search(db):
    stored, expected = search_index.stored_rows(db), search_index.expected_rows(db)
    def by_entry(rows):  # `search series 3`: the index row for series 3
        return {("search", kind, ref): {"name": name, "rowid": rowid} for rowid, (name, kind, ref) in rows.items()}

    return _compare(by_entry(stored), by_entry(expected))


def _folds(db):
    found = []
    for model, column, label in ((FieldValue, FieldValue.value, "value"), (Series, Series.title, "series")):
        for row_id, name, stored in db.execute(select(model.id, column, model.fold)):
            if stored != fold(name):
                found.append(f"{label} {row_id} ({name!r}): fold is {stored!r}, should be {fold(name)!r}")
    return found


def _ids(db):
    """Each high-water mark against `max(id)` of its table: three seeks."""
    stats = db.get(LibraryStats, 1)
    found = []
    for model, column in ((Video, "last_video_id"), (Series, "last_series_id"), (Collection, "last_collection_id")):
        highest = db.scalar(select(func.max(model.id))) or 0
        mark = getattr(stats, column) if stats is not None else 0
        if mark < highest:
            found.append(f"library_stats.{column} is {mark}, below the highest id there, {highest}")
    return found


def check(db):
    """`{invariant key: [differences]}` for the invariants that don't hold; `{}` when everything does.

    Runs `meta.recount` to learn what the counters should be, so `db` must be a write session whose
    transaction the caller rolls back (as `flask library check` does) unless it means to keep the fixes.
    """
    series_genres.settle(db)  # what this transaction would commit
    found = {"search": _search(db), "folds": _folds(db), "ids": _ids(db)}
    stored = _counters(db)
    meta.recount(db)
    db.flush()
    expected = _counters(db)
    for key in ("copies", "links", "counts", "finished", "genres"):
        found[key] = _compare(stored[key], expected[key])
    return {key: found[key] for key in BY_KEY if found.get(key)}
