"""Series' genres, worked out from their episodes: `series_genres`, `field_values.series_count`, `series.no_genre`.

A series has the genres at least half its visible episodes have; when none reaches half, those the most have (all
of them if several tie). A series without visible episodes isn't listed and has none. Genres are only ever set on
episodes: this keeps the series' copy.

`meta` calls `note` whenever something that decides a series' genres changes (an episode's genres, an episode
coming, going, shown, hidden or deleted). Just before the transaction commits, each noted series is worked out
again (`settle`), once however many of its episodes changed, in the core's scope, so a change a plugin asked for is
kept too. `meta.release_series` works a series out at once before deleting it, so its genres' counts drop. See
docs/plans/2026-12-23-13-14-07-series-genres.md.

Reads, for a batch of series: `series` by primary key; their visible episodes on `ix_videos_series`, and each one's
genres on `video_values`' primary key; their stored genres on `ix_series_genres_series`. Writes by primary key.
"""

from sqlalchemy import bindparam, event, text
from sqlalchemy.orm import Session

NOTED = "series_genres"  # `session.info` key: series to work out again before this transaction commits
BATCH = 500


def chosen(counts, episodes):
    """The value ids a series has, from `{value_id: episodes with it}` and how many visible episodes it has."""
    if not counts or episodes <= 0:
        return set()
    half = {value_id for value_id, n in counts.items() if 2 * n >= episodes}
    if half:
        return half
    top = max(counts.values())
    return {value_id for value_id, n in counts.items() if n == top}


def note(db, series_id):
    """Work this series' genres out again before the transaction commits."""
    if series_id is not None:
        db.info.setdefault(NOTED, set()).add(series_id)


def _genre_field_id(db):
    from . import meta  # meta builds on this module

    field = meta.field_by_key(db, "genre")
    return field.id if field is not None else None


def refresh(db, series_ids):
    """Work these series' genres out again now, writing only what changed. Flushes first."""
    ids = sorted({i for i in series_ids if i is not None})
    if not ids:
        return
    db.flush()
    genre = _genre_field_id(db)
    for start in range(0, len(ids), BATCH):
        _refresh_batch(db, ids[start : start + BATCH], genre)


def _in(sql):
    return text(sql).bindparams(bindparam("ids", expanding=True))


def _refresh_batch(db, ids, genre):
    series = {row[0]: (row[1], bool(row[2])) for row in db.execute(
        _in("SELECT id, visible_episodes, no_genre FROM series WHERE id IN :ids"), {"ids": ids}
    )}  # fmt: skip
    counts = {}
    if genre is not None:
        rows = db.execute(
            _in(
                "SELECT v.series_id, vv.value_id, count(*) FROM videos v"
                " JOIN video_values vv ON vv.video_id = v.id"
                " JOIN field_values fv ON fv.id = vv.value_id AND fv.field_id = :genre"
                " WHERE v.series_id IN :ids AND v.visible = 1 GROUP BY v.series_id, vv.value_id"
            ),
            {"ids": ids, "genre": genre},
        )
        for series_id, value_id, n in rows:
            counts.setdefault(series_id, {})[value_id] = n
    stored = {}
    for series_id, value_id in db.execute(_in("SELECT series_id, value_id FROM series_genres WHERE series_id IN :ids"), {"ids": ids}):
        stored.setdefault(series_id, set()).add(value_id)
    deltas = {}
    for series_id in ids:
        have = stored.get(series_id, set())
        if series_id in series:
            episodes, no_genre = series[series_id]
            wanted = chosen(counts.get(series_id, {}), episodes)
        else:  # gone: nothing should point at it
            wanted, no_genre = set(), None
        for value_id in have - wanted:
            db.execute(text("DELETE FROM series_genres WHERE value_id = :v AND series_id = :s"), {"v": value_id, "s": series_id})
            deltas[value_id] = deltas.get(value_id, 0) - 1
        for value_id in wanted - have:
            db.execute(text("INSERT INTO series_genres (value_id, series_id) VALUES (:v, :s)"), {"v": value_id, "s": series_id})
            deltas[value_id] = deltas.get(value_id, 0) + 1
        if no_genre is not None and no_genre != (not wanted):
            db.execute(text("UPDATE series SET no_genre = :flag WHERE id = :s"), {"flag": not wanted, "s": series_id})
    for value_id, delta in sorted(deltas.items()):
        if delta:
            db.execute(text("UPDATE field_values SET series_count = series_count + :d WHERE id = :v"), {"d": delta, "v": value_id})


def names_of(db, series_id):
    """A series' genres by name, A to Z: its range of `ix_series_genres_series`, each genre by primary key."""
    names = db.scalars(
        text(
            "SELECT fv.value FROM series_genres g JOIN field_values fv ON fv.id = g.value_id WHERE g.series_id = :s"
        ),
        {"s": series_id},
    )
    return sorted(names, key=str.casefold)


def settle(db):
    """Work out the series noted in this transaction, now. `before_commit` does it for every session."""
    noted = db.info.pop(NOTED, None)
    if not noted:
        return
    from ..plugin_host import access

    with access.scope(None):
        refresh(db, noted)


def recount(db):
    """Every series' genres, from their episodes: `flask library recount` only (an approved scan)."""
    db.info.pop(NOTED, None)
    db.execute(text("DELETE FROM series_genres"))
    db.execute(text("UPDATE field_values SET series_count = 0 WHERE series_count != 0"))
    db.execute(text("UPDATE series SET no_genre = 1 WHERE no_genre = 0"))
    last = 0
    while True:
        ids = list(db.scalars(text("SELECT id FROM series WHERE listed = 1 AND id > :last ORDER BY id LIMIT :n"), {"last": last, "n": BATCH}))
        if not ids:
            return
        refresh(db, ids)
        last = ids[-1]


@event.listens_for(Session, "before_commit")
def _before_commit(session):
    # SQLAlchemy calls this when a savepoint is released too (each plugin event has one): only the transaction's own
    # commit settles, so a scan's episodes are worked out once per series, not once per event.
    if not session.in_nested_transaction():
        settle(session)


@event.listens_for(Session, "after_rollback")
def _after_rollback(session):
    # A savepoint's rollback fires this too (a plugin's hook or event that failed, leaving the core's write to
    # commit): the noted series wait for the transaction's own end.
    if not session.in_nested_transaction():
        session.info.pop(NOTED, None)
