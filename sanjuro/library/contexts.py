"""Watch contexts: the series or collection a video was opened from, which decides Up next and Previous.

Where a series or set resumes is `resume`."""

from dataclasses import dataclass

from sqlalchemy import text

from .. import public_ids
from ..models import Collection, Series, Video
from . import rules
from .paging import Listing, before, fetch_page, following, key_of, last
from .collection_store import entry_visible
from .lists import collection_entries, series_episodes
from .loaders import load_series, load_videos


@dataclass
class Context:
    """The series or collection a video was opened from; decides "Up next".

    Movies opened from anywhere else (a genre row, All movies, a browse page) have none and play on their own.
    """

    kind: str
    label: str
    url: str
    param: str
    listing: Listing
    id_column: str
    collection: Collection | None = None
    series: Series | None = None

    def up_next(self, db, video_id, limit=10):
        if self.collection is not None and not self.collection.is_smart:
            return collection_follow(db, self.collection.id, video_id, limit)
        key = key_of(db, self.listing, self.id_column, video_id)
        if key is None:
            return None
        return [row[0] for row in following(db, self.listing, key, limit)]

    def previous(self, db, video_id):
        """The video before this one in the context, or None: what Previous plays."""
        if self.collection is not None and not self.collection.is_smart:
            return collection_precede(db, self.collection.id, video_id)
        key = key_of(db, self.listing, self.id_column, video_id)
        if key is None:
            return None
        rows = before(db, self.listing, key, 1)
        return rows[0][0] if rows else None


def context_param(kind, number):
    """`?in=` for a series or collection: `series:<public id>`."""
    return f"{kind}:{public_ids.encode(kind, number)}"


def parse_context(db, param, *, url_for):
    """Build a Context from `?in=` (`series:<id>` or `collection:<id>`), or None if it doesn't resolve.

    The caller checks the principal may see a collection context.
    """
    if not param:
        return None
    kind, _, rest = param.partition(":")
    number = public_ids.decode(kind, rest) if kind in ("series", "collection") else None
    if kind == "series" and number is not None:
        series = db.get(Series, number)
        if series is None:
            return None
        return Context(
            kind="series",
            label=series.title,
            url=url_for("browse.series_page", series_id=series.id),
            param=param,
            listing=series_episodes(series.id),
            id_column="d.id",
            series=series,
        )
    if kind == "collection" and number is not None:
        collection = db.get(Collection, number)
        if collection is None:
            return None
        if collection.is_smart:
            query = rules.compile_rules(db, collection.rules)
            listing, id_column = query.listing(), query.id_column()
        else:
            listing, id_column = collection_entries(collection.id), "d.id"
        return Context(
            kind="collection",
            label=collection.title,
            url=url_for("browse.collection_page", collection_id=collection.id),
            param=param,
            listing=listing,
            id_column=id_column,
            collection=collection,
        )
    return None


def default_context(db, video, url_for):
    """Where a video opened from no list plays: its series, or the visible set it's in (`library.sets`)."""
    if video.set_id is not None and video.kind == "video":
        return parse_context(db, context_param("collection", video.set_id), url_for=url_for)
    if video.series_id is not None:
        return parse_context(db, context_param("series", video.series_id), url_for=url_for)
    return None


def collection_follow_first(db, row):
    """What one `collection_entries` row plays first, or None: a visible video, or a listed series' first visible
    episode. A set entry plays nothing."""
    picked = _expand_entry(db, row[1], row[2], 1, None)
    return picked[0] if picked else None


def collection_follow(db, collection_id, video_id, limit):
    """Videos to play after `video_id` in a hand-ordered collection.

    A direct entry wins. Otherwise a series entry plays the remaining episodes of
    that series, then the entries after it. None when this video is in neither.
    """
    if limit <= 0:
        return []
    video = db.get(Video, video_id)
    if video is None:
        return None
    direct = _entry_at(db, collection_id, video_id=video_id)
    if direct is not None:
        return _entries_after(db, collection_id, direct, limit, video_id)
    if video.series_id is not None:
        series_entry = _entry_at(db, collection_id, series_id=video.series_id)
        if series_entry is not None:
            episodes = _episodes_after(db, video, limit)
            if len(episodes) >= limit:
                return episodes[:limit]
            return episodes + _entries_after(db, collection_id, series_entry, limit - len(episodes), video_id)
    return None


def collection_precede(db, collection_id, video_id):
    """The video to play before `video_id` in a hand-ordered collection, or None.

    The mirror of `collection_follow`: inside a series entry, the episode before; at an
    entry's start, the entry before it (a series entry gives its last visible episode).
    """
    video = db.get(Video, video_id)
    if video is None:
        return None
    direct = _entry_at(db, collection_id, video_id=video_id)
    if direct is not None:
        return _entry_before(db, collection_id, direct, video_id)
    if video.series_id is not None:
        series_entry = _entry_at(db, collection_id, series_id=video.series_id)
        if series_entry is not None:
            episode = _episode_before(db, video)
            if episode is not None:
                return episode
            return _entry_before(db, collection_id, series_entry, video_id)
    return None


def _episode_before(db, video):
    """The visible episode of this video's series just before it: one seek each way on `ix_videos_series`."""
    listing = series_episodes(video.series_id)
    key = key_of(db, listing, "d.id", video.id)
    if key is None:
        return None
    rows = before(db, listing, key, 1)
    return rows[0][0] if rows else None


def _entry_before(db, collection_id, entry, skip_video, batch=8):
    """The nearest video before the entry `(id, position)`, skipping hidden ones; a series gives its last episode."""
    listing = collection_entries(collection_id)
    key = [entry[1], entry[0]]
    while True:
        rows = before(db, listing, key, batch)
        if not rows:
            return None
        held = load_videos(db, [row[1] for row in rows if row[1] is not None])
        held += load_series(db, [row[2] for row in rows if row[2] is not None])
        for item_id, video_id, series_id, position, _set_id in rows:
            key = [position, item_id]
            if video_id is not None:
                if video_id != skip_video and entry_visible(db, video_id, None):
                    return video_id
            elif series_id is not None and entry_visible(db, None, series_id):
                found = last(db, series_episodes(series_id))
                if found is not None and found[0] != skip_video:
                    return found[0]
        if len(rows) < batch:
            return None


def _entry_at(db, collection_id, *, video_id=None, series_id=None):
    """`(id, position)` of one entry, from its unique key."""
    if video_id is not None:
        sql = "SELECT id, position FROM collection_items WHERE collection_id = :c AND video_id = :target"
        target = video_id
    else:
        sql = "SELECT id, position FROM collection_items WHERE collection_id = :c AND series_id = :target"
        target = series_id
    row = db.execute(text(sql), {"c": collection_id, "target": target}).first()
    return None if row is None else (row[0], row[1])


def _episodes_after(db, video, limit):
    """Visible episodes of this video's series that come after it."""
    listing = series_episodes(video.series_id)
    key = key_of(db, listing, "d.id", video.id)
    if key is None:
        return []
    return [row[0] for row in following(db, listing, key, limit)]


def _entries_after(db, collection_id, entry, limit, skip_video):
    """Videos from the entries after `(id, position)`, skipping hidden ones."""
    found = []
    listing = collection_entries(collection_id)
    key = [entry[1], entry[0]]
    while len(found) < limit:
        rows = following(db, listing, key, limit)
        if not rows:
            break
        # One read each for this batch's videos and series; the visibility checks then hit the session.
        held = load_videos(db, [row[1] for row in rows if row[1] is not None])
        held += load_series(db, [row[2] for row in rows if row[2] is not None])
        for item_id, video_id, series_id, position, _set_id in rows:
            key = [position, item_id]
            found.extend(_expand_entry(db, video_id, series_id, limit - len(found), skip_video))
            if len(found) >= limit:
                return found[:limit]
        if len(rows) < limit:
            break
    return found


def _expand_entry(db, video_id, series_id, room, skip_video):
    if room <= 0 or (video_id is None and series_id is None):
        return []  # a set entry (My List): a card, not something that plays
    if video_id is not None:
        if video_id == skip_video or not entry_visible(db, video_id, None):
            return []
        return [video_id]
    if not entry_visible(db, None, series_id):
        return []
    page = fetch_page(db, series_episodes(series_id), limit=room + 1)
    return [row[0] for row in page.rows if row[0] != skip_video][:room]
