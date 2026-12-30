"""What watching changes, for the web's forms and the API alike: My List, where you are in a video, preferences.

Each runs its own write transaction, after the caller's reads (the read session is rolled back first).
"""

from datetime import timedelta
from types import SimpleNamespace

from flask import g, url_for
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ... import activity, plugin_host, prefs, public_ids
from ...db import get_db, write_transaction
from ...library import collection_store, contexts, finished, resume
from ...models import MY_LIST, MY_LIST_TITLE, Collection, CollectionItem, Series, SeriesResumePoint, Video, WatchProgress, utcnow
from ..common import can_see_collection

COMPLETED_AT = 0.92  # this far into a video counts as watched
AGAIN_AFTER = 0.5  # a finish counts again once this much of the running time has passed since the last one counted


def ensure_watch_later(db):
    """This person's My List collection, creating it inside the open write transaction."""
    found = collection_store.watch_later_id(db, g.profile.id)
    if found is not None:
        return db.get(Collection, found)
    now = utcnow()
    collection = Collection(
        id=public_ids.new_id(db, "collection"),
        title=MY_LIST_TITLE,
        sort_title=MY_LIST_TITLE,
        description="",
        owner_id=g.profile.id,
        visibility="private",
        purpose=MY_LIST,
        created_at=now,
        updated_at=now,
    )
    db.add(collection)
    db.flush()
    return collection


def set_my_list(video_id=None, series_id=None, saved=None, set_id=None):
    """Put this video, series or set first in My List, or take it out: `saved` says which, None turns it over.

    Returns `(saved, collection_id)`, what it is now. The caller checks the video, series or set may be seen.
    """
    get_db().rollback()
    with write_transaction() as writing:
        collection = ensure_watch_later(writing)
        existing = collection_store.item_id_for(writing, collection.id, video_id=video_id, series_id=series_id, set_id=set_id)
        want = existing is None if saved is None else saved
        if want and existing is None:
            collection_store.prepend_entry(
                writing, collection.id, video_id=video_id, series_id=series_id, set_id=set_id, added_by=g.user.id
            )
            if set_id is None:
                plugin_host.emit(writing, "my_list.added", video_id=video_id, series_id=series_id)
        elif not want and existing is not None:
            item = writing.get(CollectionItem, existing)
            if item is not None:
                writing.delete(item)
        return want, collection.id


def _progress_context(db, param):
    """The watch page's `?in=`, kept with progress when it names a series or a collection this person can see."""
    if not param or len(param) > 64:
        return None
    context = contexts.parse_context(db, param, url_for=url_for)
    if context is None or (context.collection is not None and not can_see_collection(context.collection)):
        return None
    return param


def finished_at(db, video):
    """Where a video counts as watched: its credits' start if a plugin knows it (`segments`), or `COMPLETED_AT` of
    the way through, whichever comes first (maintainer, 2026-12-07)."""
    at = video.duration_s * COMPLETED_AT
    credits = [s["start"] for s in plugin_host.segments(db, [video]).get(video.id, ()) if s["kind"] == "credits"]
    return min(at, *credits) if credits else at


def _counts(before, duration_s, now):
    """Whether reaching the end at `now` is another finished watch, not the same one: someone who reaches the credits,
    skips back and reaches them again has watched it once."""
    last = before.last_finished_at if before is not None else None
    return last is None or now - last >= timedelta(seconds=duration_s * AGAIN_AFTER)


def save_progress(video, position, param=None):
    """Record where this person is in `video` (seconds), and the series or collection it's watched in. Nothing
    while their history is paused. From `finished_at`, it counts as watched, and as one more
    finished watch when it wasn't already there (`_counts`)."""
    db = get_db()
    activity.touch(g.profile.id)  # someone's watching, also when it isn't recorded
    if prefs.value(db, g.profile.id, prefs.HISTORY_PAUSED.key):
        return
    completed = bool(video.duration_s) and position >= finished_at(db, video)
    context = _progress_context(db, param)
    video_id, duration_s = video.id, video.duration_s
    # What plugins hear of, taken before the rollback expires the row.
    episode = SimpleNamespace(
        id=video.id, series_id=video.series_id, season_no=video.season_no, episode_no=video.episode_no
    )
    # And what moves its series' and set's resume points.
    point = SimpleNamespace(
        id=video.id, kind=video.kind, series_id=video.series_id, set_id=video.set_id, visible=video.visible
    )
    db.rollback()
    with write_transaction() as writing:
        before = writing.get(WatchProgress, (g.profile.id, video_id))
        was_completed = before is not None and before.completed
        first = before is None
        now = utcnow()
        counted = completed and not was_completed and _counts(before, duration_s, now)
        times = before.times_finished if before is not None else 0
        tally = {"times_finished": times + 1, "last_finished_at": now} if counted else {}
        seen = None
        if episode.series_id is not None:
            seen = writing.scalar(
                select(SeriesResumePoint.times_finished).where(
                    SeriesResumePoint.profile_id == g.profile.id, SeriesResumePoint.series_id == episode.series_id
                )
            )
        writing.execute(
            sqlite_insert(WatchProgress)
            .values(
                profile_id=g.profile.id, video_id=video_id, position_s=position, completed=completed,
                updated_at=now, context=context, **tally,
            )
            .on_conflict_do_update(
                index_elements=["profile_id", "video_id"],
                set_={"position_s": position, "completed": completed, "updated_at": now, "context": context, **tally},
            )
        )
        resume.touch(writing, g.profile.id, point, now, completed)
        # How many times they've seen the whole series: for a series new to them, or when an episode seen no more often
        # than the series was counts again. The lowest count can't change otherwise.
        if episode.series_id is not None and (seen is None or (counted and times <= seen)):
            finished.refresh(writing, episode.series_id, g.profile.id)
        if (first or (completed and not was_completed)) and episode.series_id is not None:
            # When a series was last started or finished: lookups and plugins rank their work by it.
            writing.query(Series).filter(Series.id == episode.series_id).update({Series.last_watched_at: now})
        plugin_host.emit(writing, "progress.saved", video=episode, first=first, completed=completed and not was_completed)


def dismiss_continuing(video_id, context=None):
    """Hide this video's series and set from the profile's Continue watching, keeping their history
    (`resume.dismiss`), and the series or set its card was for (`context`, the card's `in`: `series:<id>` or
    `collection:<id>`). Returns whether the video is there to see."""
    kind, _, ref = (context or "").partition(":")
    series_id = public_ids.decode("series", ref) if kind == "series" else None
    set_id = public_ids.decode("collection", ref) if kind == "collection" else None
    get_db().rollback()
    with write_transaction() as writing:
        video = writing.get(Video, video_id)
        if video is None or not video.visible:
            return False
        resume.dismiss(writing, g.profile.id, video, series_id=series_id, set_id=set_id)
        return True


def save_prefs(values):
    """Save preferences for the profile watching, `{key: value}` (`prefs.save`): `(saved, errors)`."""
    get_db().rollback()
    with write_transaction() as writing:
        return prefs.save(writing, g.profile.id, values)
