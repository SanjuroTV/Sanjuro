"""Sets: hand-ordered library collections whose videos leave Browse → Videos and Home's Videos row.

A video is in at most one set. While a set is visible, each of its videos has `videos.set_id` pointing at it,
and `meta.set_video_set` moves the video's `video` kind link to the internal `in_set` value, so the Videos
list (an index range on the `video` value) leaves it out with no filter. Movies and episodes in a set keep
their kind links; `set_id` is still set, and nothing else reads it for them.

`settle` brings one collection's videos in line with its entries, whatever changed: entries added or removed,
the collection made a set or not, hidden or shown, or about to be deleted. It reads two ranges bounded by the
collection (its entries on `ix_collection_items_video`, its videos on `ix_videos_set`), plus one seek on
`ix_collection_items_by_video` per entry to find the same video in another set. Adding a video to a set takes
it out of any other set (the other set's entry is deleted).
"""

from dataclasses import dataclass, field

from sqlalchemy import delete, select, text

from ..models import Collection, CollectionItem, Video
from . import meta

CHUNK = 500


def can_be_set(collection):
    """Only hand-ordered library collections can be sets."""
    return collection.owner_id is None and not collection.is_smart and not collection.is_my_list


def active(collection):
    """A set takes its videos out of Videos while it's visible."""
    return bool(collection.is_set) and can_be_set(collection) and collection.visibility == "public"


@dataclass
class Settled:
    added: int = 0
    removed: int = 0
    # Titles of other sets that lost videos to this one, with how many.
    moved_from: dict = field(default_factory=dict)

    def message(self):
        if not self.moved_from:
            return None
        parts = [f"{n} from “{title}”" for title, n in sorted(self.moved_from.items())]
        return "Moved " + ", ".join(parts) + " (a video is in one set at a time)."


def settle(db, collection, *, deleting=False):
    """Bring `videos.set_id` (and kind links) in line with this collection's entries. Returns a `Settled`."""
    db.flush()
    result = Settled()
    is_set = bool(collection.is_set) and can_be_set(collection) and not deleting
    if is_set:
        result.moved_from = _claim(db, collection.id)
    wanted = set()
    if is_set and active(collection):
        wanted = set(
            db.scalars(
                select(CollectionItem.video_id).where(
                    CollectionItem.collection_id == collection.id, CollectionItem.video_id.is_not(None)
                )
            )
        )
    current = set(db.scalars(select(Video.id).where(Video.set_id == collection.id)))
    adding, removing = sorted(wanted - current), sorted(current - wanted)
    for ids, target in ((removing, None), (adding, collection.id)):
        for start in range(0, len(ids), CHUNK):
            chunk = ids[start : start + CHUNK]
            videos = list(db.scalars(select(Video).where(Video.id.in_(chunk))))
            meta.set_video_set(db, videos, target)
    result.added, result.removed = len(adding), len(removing)
    return result


def settle_id(db, collection_id):
    """`settle` for a collection id, when it's a set or holds set videos; otherwise nothing is read but its row."""
    collection = db.get(Collection, collection_id)
    if collection is None:
        return Settled()
    if not collection.is_set and db.scalar(select(Video.id).where(Video.set_id == collection_id).limit(1)) is None:
        return Settled()
    return settle(db, collection)


def _claim(db, collection_id):
    """Delete other sets' entries for this collection's videos, and settle those sets. `{title: count}`.

    One seek on `ix_collection_items_by_video` per entry of this collection (named, so tiny tables don't tempt SQLite
    into a scan), then each match's collection by primary key.
    """
    rows = db.execute(
        text(
            "SELECT o.id, o.collection_id FROM collection_items o INDEXED BY ix_collection_items_by_video"
            " WHERE o.video_id IN (SELECT video_id FROM collection_items WHERE collection_id = :c AND video_id IS NOT NULL)"
            " AND o.collection_id != :c"
            " AND (SELECT c.is_set FROM collections c WHERE c.id = o.collection_id) = 1"
        ),
        {"c": collection_id},
    ).all()
    if not rows:
        return {}
    db.execute(delete(CollectionItem).where(CollectionItem.id.in_([row[0] for row in rows])))
    counts = {}
    for _item_id, other_id in rows:
        counts[other_id] = counts.get(other_id, 0) + 1
    moved = {}
    for other_id, n in counts.items():
        other = db.get(Collection, other_id)
        settle(db, other)
        moved[other.title] = n
    return moved


STRIP = 48


def visible_sets(db, limit=STRIP):
    """Visible sets, A–Z: the Sets strip. A range on `ix_collections_sets`; hidden ones are a residual."""
    return list(
        db.scalars(
            text(
                "SELECT id FROM collections WHERE is_set = 1 AND owner_id IS NULL AND visibility = 'public'"
                " ORDER BY sort_title, id LIMIT :limit"
            ),
            {"limit": limit},
        )
    )


def sets_of(db, video_ids):
    """`{video_id: set Collection}` for these videos that are in a visible set: primary-key reads."""
    ids = list(dict.fromkeys(video_ids))
    if not ids:
        return {}
    pairs = db.execute(select(Video.id, Video.set_id).where(Video.id.in_(ids), Video.set_id.is_not(None))).all()
    if not pairs:
        return {}
    collections = {c.id: c for c in db.scalars(select(Collection).where(Collection.id.in_({p[1] for p in pairs})))}
    return {video_id: collections[set_id] for video_id, set_id in pairs if set_id in collections}
