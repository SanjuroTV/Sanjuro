"""A collection's entries: adding, prepending and appending them, their positions, which videos and series a
collection holds, and each person's My List. Hand-ordered collections only; smart ones have no stored entries.
"""

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..models import Collection, CollectionItem, Series, Video, utcnow
from . import sets


def next_position(db, collection_id):
    """The position after the last item: max(position) on `(collection_id, position, id)`."""
    last = db.scalar(select(func.max(CollectionItem.position)).where(CollectionItem.collection_id == collection_id))
    return 0 if last is None else last + 1


def first_position(db, collection_id):
    """The first item's position: min(position) on `(collection_id, position, id)`, or None when empty."""
    return db.scalar(select(func.min(CollectionItem.position)).where(CollectionItem.collection_id == collection_id))


def touch_collection(db, collection_id):
    """Move a collection to the front of its recent list. One primary-key write."""
    db.execute(update(Collection).where(Collection.id == collection_id).values(updated_at=utcnow()))


def append_items(db, collection_id, video_ids, added_by):
    """Add videos to the end of a hand-ordered collection, skipping ones already in it."""
    start = next_position(db, collection_id)
    rows = [
        {
            "collection_id": collection_id,
            "video_id": video_id,
            "position": start + offset,
            "added_by": added_by,
            "added_at": utcnow(),
        }
        for offset, video_id in enumerate(video_ids)
    ]
    if not rows:
        return
    result = db.execute(sqlite_insert(CollectionItem).values(rows).on_conflict_do_nothing())
    if result.rowcount:
        touch_collection(db, collection_id)
        sets.settle_id(db, collection_id)


def append_entry(db, collection_id, *, video_id=None, series_id=None, set_id=None, added_by):
    """Append one video, series or set (My List only). Returns whether a new row was written."""
    result = db.execute(
        sqlite_insert(CollectionItem)
        .values(
            collection_id=collection_id,
            video_id=video_id,
            series_id=series_id,
            entry_set_id=set_id,
            position=next_position(db, collection_id),
            added_by=added_by,
            added_at=utcnow(),
        )
        .on_conflict_do_nothing()
    )
    if not result.rowcount:
        return False
    touch_collection(db, collection_id)
    if video_id is not None:
        sets.settle_id(db, collection_id)
    return True


def collection_titled(db, owner_id, title):
    """The hand-ordered collection on this side with this title, or None.

    Equality on `(owner_id, sort_title)`, which is case-insensitive.
    """
    if owner_id is None:
        sql = (
            "SELECT id FROM collections WHERE owner_id IS NULL AND (rules IS NULL OR rules = 'null') "
            "AND sort_title = :title ORDER BY id LIMIT 1"
        )
        params = {"title": title}
    else:
        sql = (
            "SELECT id FROM collections WHERE owner_id = :owner_id AND (rules IS NULL OR rules = 'null') "
            "AND sort_title = :title ORDER BY id LIMIT 1"
        )
        params = {"owner_id": owner_id, "title": title}
    row = db.execute(text(sql), params).first()
    return None if row is None else row[0]


def watch_later_id(db, owner_id):
    """This person's My List collection, or None. (Its `purpose` keeps the list's first name.)

    One seek on `ix_collections_watch_later` (`owner_id` where `purpose = 'watch_later'`).
    """
    row = db.execute(
        text("SELECT id FROM collections WHERE owner_id = :owner_id AND purpose = 'watch_later'"),
        {"owner_id": owner_id},
    ).first()
    return None if row is None else row[0]


def video_ids_in(db, collection_id, video_ids):
    """Which of these videos are entries of this collection.

    One seek per id on `ix_collection_items_video` (`collection_id`, `video_id`).
    """
    video_ids = list(video_ids)
    if not video_ids:
        return set()
    rows = db.scalars(
        select(CollectionItem.video_id).where(
            CollectionItem.collection_id == collection_id,
            CollectionItem.video_id.in_(video_ids),
        )
    )
    return set(rows)


def saved_in(db, collection_id, video_ids=(), series_ids=()):
    """Which of these videos and series are entries of this collection: `(video ids, series ids)`.

    One statement either way: a `UNION ALL` of one seek per video id on
    `ix_collection_items_video` and one per series id on `ix_collection_items_series`.
    """
    videos, series, _sets = saved_with_sets_in(db, collection_id, video_ids, series_ids)
    return videos, series


def saved_with_sets_in(db, collection_id, video_ids=(), series_ids=(), set_ids=()):
    """`saved_in`, and which of these sets are entries too: `(video ids, series ids, set ids)`. The sets add
    one seek per id on `ix_collection_items_set` to the same statement."""
    wanted = {
        "video_id": list(dict.fromkeys(video_ids)),
        "series_id": list(dict.fromkeys(series_ids)),
        "entry_set_id": list(dict.fromkeys(set_ids)),
    }
    found = {column: set() for column in wanted}
    parts, params = [], {"c": collection_id}
    for kind, (column, ids) in enumerate(wanted.items()):
        if not ids:
            continue
        names = [f"p{kind}_{n}" for n in range(len(ids))]
        params.update(zip(names, ids))
        parts.append(
            f"SELECT {kind}, {column} FROM collection_items WHERE collection_id = :c AND {column} IN ("
            + ", ".join(f":{name}" for name in names)
            + ")"
        )
    if parts:
        columns = list(wanted)
        for kind, ident in db.execute(text(" UNION ALL ".join(parts)), params):
            found[columns[kind]].add(ident)
    return found["video_id"], found["series_id"], found["entry_set_id"]


def prepend_entry(db, collection_id, *, video_id=None, series_id=None, set_id=None, added_by):
    """Put one video, series or set (My List only) first, before every other entry. Returns whether a row was
    written.

    The position is `min(position) - 1`: one seek on `(collection_id, position, id)`.
    """
    first = first_position(db, collection_id)
    result = db.execute(
        sqlite_insert(CollectionItem)
        .values(
            collection_id=collection_id,
            video_id=video_id,
            series_id=series_id,
            entry_set_id=set_id,
            position=0 if first is None else first - 1,
            added_by=added_by,
            added_at=utcnow(),
        )
        .on_conflict_do_nothing()
    )
    if not result.rowcount:
        return False
    touch_collection(db, collection_id)
    if video_id is not None:
        sets.settle_id(db, collection_id)
    return True


def append_entries(db, collection_id, entries, added_by):
    """Add `(video_id, series_id)` entries to the end, in order, skipping ones already there."""
    start = next_position(db, collection_id)
    rows = [
        {
            "collection_id": collection_id,
            "video_id": video_id,
            "series_id": series_id,
            "position": start + offset,
            "added_by": added_by,
            "added_at": utcnow(),
        }
        for offset, (video_id, series_id) in enumerate(entries)
    ]
    if not rows:
        return
    result = db.execute(sqlite_insert(CollectionItem).values(rows).on_conflict_do_nothing())
    if result.rowcount:
        touch_collection(db, collection_id)
        sets.settle_id(db, collection_id)


def item_id_for(db, collection_id, *, video_id=None, series_id=None, set_id=None):
    """The entry for this video, series or set, or None. One seek on its unique key."""
    if video_id is not None:
        sql = "SELECT id FROM collection_items WHERE collection_id = :c AND video_id = :target"
        target = video_id
    elif set_id is not None:
        sql = "SELECT id FROM collection_items WHERE collection_id = :c AND entry_set_id = :target"
        target = set_id
    else:
        sql = "SELECT id FROM collection_items WHERE collection_id = :c AND series_id = :target"
        target = series_id
    row = db.execute(text(sql), {"c": collection_id, "target": target}).first()
    return None if row is None else row[0]


def entry_visible(db, video_id, series_id, set_id=None):
    """Whether a collection entry is shown: a visible video, a listed series, or a visible set."""
    if video_id is not None:
        video = db.get(Video, video_id)
        return video is not None and video.visible
    if series_id is not None:
        series = db.get(Series, series_id)
        return series is not None and series.listed
    shown = db.get(Collection, set_id) if set_id is not None else None
    return shown is not None and sets.active(shown)
