"""Where a series or a set resumes: the episode or video each person watched last in it.

`series_resume_points` and `set_resume_points` hold one row per person and series or set, keyed
`(profile_id, series_id)` and `(profile_id, collection_id)`. Saving progress (and restoring watch history) moves them
with `touch`; the series and set pages read them with `series_resume` and `set_resume`, a few seeks each, however
long the person's history is. See docs/plans/2026-12-02-23-32-23-resume-points.md.
"""

from dataclasses import dataclass

from sqlalchemy import delete, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..models import SeriesResumePoint, SetResumePoint, Video
from . import continuing, finished


@dataclass(frozen=True)
class Resume:
    """The video a series or set page should offer.

    `play` is the next one from the start, after the last one watched was finished. Otherwise it is the one
    watched last, at `position_s`.
    """

    video_id: int
    position_s: float
    play: bool


def _upsert(db, model, container_column, profile_id, container_id, video_id, when, completed):
    """Point this person's row at `video_id`, finished or not (`completed`), unless it already points at something
    watched later. Back on Continue watching if it was hidden from it."""
    table = model.__table__
    statement = sqlite_insert(model).values(
        profile_id=profile_id, **{container_column: container_id}, video_id=video_id, updated_at=when, dismissed=False,
        video_completed=completed,
    )
    excluded = statement.excluded
    db.execute(
        statement.on_conflict_do_update(
            index_elements=["profile_id", container_column],
            set_={
                "video_id": excluded.video_id, "updated_at": excluded.updated_at, "dismissed": False,
                "video_completed": excluded.video_completed,
            },
            where=(excluded.updated_at > table.c.updated_at)
            | ((excluded.updated_at == table.c.updated_at) & (excluded.video_id >= table.c.video_id)),
        )
    )


def touch(db, profile_id, video, when, completed):
    """This person watched `video` at `when`, finishing it or not (`completed`, its progress row's): move the pointers
    of its series and its set. One seek each.

    `video` needs `id`, `kind`, `series_id`, `set_id` and `visible`; a hidden video moves nothing."""
    if not video.visible:
        return
    if video.kind == "episode" and video.series_id is not None:
        _upsert(db, SeriesResumePoint, "series_id", profile_id, video.series_id, video.id, when, completed)
    if video.set_id is not None:
        _upsert(db, SetResumePoint, "collection_id", profile_id, video.set_id, video.id, when, completed)


def forget(db, profile_id, video):
    """This person forgot `video` (its progress is gone): drop the pointers of its series and set that point at it, one
    seek each, and work out again how many times they've seen the series."""
    if video.series_id is not None:
        db.execute(
            delete(SeriesResumePoint).where(
                SeriesResumePoint.profile_id == profile_id,
                SeriesResumePoint.series_id == video.series_id,
                SeriesResumePoint.video_id == video.id,
            )
        )
        finished.refresh(db, video.series_id, profile_id)
    if video.set_id is not None:
        db.execute(
            delete(SetResumePoint).where(
                SetResumePoint.profile_id == profile_id,
                SetResumePoint.collection_id == video.set_id,
                SetResumePoint.video_id == video.id,
            )
        )


def dismiss(db, profile_id, video, series_id=None, set_id=None):
    """Hide `video`'s series and set from this person's Continue watching, keeping where they are in it, until `touch`
    moves the point again; and the series or set (`series_id`, `set_id`) whose card it is, which needn't be its own:
    a set's next video can be the first episode of a series the set holds. A primary-key write each."""
    for series in {video.series_id, series_id} - {None}:
        db.execute(
            update(SeriesResumePoint)
            .where(SeriesResumePoint.profile_id == profile_id, SeriesResumePoint.series_id == series)
            .values(dismissed=True)
        )
    for collection in {video.set_id, set_id} - {None}:
        db.execute(
            update(SetResumePoint)
            .where(SetResumePoint.profile_id == profile_id, SetResumePoint.collection_id == collection)
            .values(dismissed=True)
        )


def forget_all(db, profile_id):
    """This person cleared their history: a range on each table's primary key's leading column."""
    db.execute(delete(SeriesResumePoint).where(SeriesResumePoint.profile_id == profile_id))
    db.execute(delete(SetResumePoint).where(SetResumePoint.profile_id == profile_id))


def _watched(db, profile_id, video_id):
    """`(position_s, completed, times_finished)` of this person's progress row, or None. The primary key."""
    return db.execute(
        text(
            "SELECT position_s, completed, times_finished FROM watch_progress WHERE profile_id = :u AND video_id = :v"
        ),
        {"u": profile_id, "v": video_id},
    ).first()


def series_resume(db, profile_id, series_id):
    """The episode to offer on this series page, or None.

    The pointer (a primary-key seek), its video and its progress row (one each). Unfinished resumes at its
    position; finished offers, from the start, the next visible episode they've finished fewer times than that one,
    as Continue watching does (`continuing.next_videos`: `AHEAD` at a time on `ix_videos_series`, and their
    progress, reading on to the series' end if need be, where the row stops at `AHEAD`). So an episode already seen
    this time round is passed over: after the finale and then a skipped episode, nothing is left. A series they
    have not started, or with nothing left, offers nothing.
    """
    point = db.get(SeriesResumePoint, (profile_id, series_id))
    if point is None:
        return None
    video = db.get(Video, point.video_id)
    if video is None or not video.visible or video.series_id != series_id:
        return None
    seen = _watched(db, profile_id, video.id)
    if seen is None:
        return None
    if not seen.completed:
        return Resume(video_id=video.id, position_s=seen.position_s, play=False)
    # As Continue watching offers it: the next one not yet seen this time round.
    following = continuing.next_videos(
        db, profile_id, [("series", series_id, video, seen.times_finished)], to_the_end=True
    )
    after = following.get(("series", series_id))
    return Resume(video_id=after, position_s=0, play=True) if after is not None else None


def series_started(db, profile_id, series_id):
    """Whether this person has a pointer into this series: a primary-key read (the session keeps the one
    `series_resume` made)."""
    return db.get(SeriesResumePoint, (profile_id, series_id)) is not None


def set_started(db, profile_id, collection_id):
    """Whether this person has a pointer into this set: a primary-key read (the session keeps the one
    `set_resume` made)."""
    return db.get(SetResumePoint, (profile_id, collection_id)) is not None


def set_resume(db, profile_id, collection_id):
    """The video to offer on this set's page, or None: as `series_resume`, the next one being the first of the set's
    next entries, as its page plays on (a video, or a series entry's first episode), that they've finished fewer times
    than the one finished last (`continuing.next_videos`, from the entry's place on `ix_collection_items_position`)."""
    point = db.get(SetResumePoint, (profile_id, collection_id))
    if point is None:
        return None
    video = db.get(Video, point.video_id)
    if video is None or not video.visible or video.set_id != collection_id:
        return None
    seen = _watched(db, profile_id, video.id)
    if seen is None:
        return None
    if not seen.completed:
        return Resume(video_id=video.id, position_s=seen.position_s, play=False)
    # As Continue watching offers it: the next entry not yet seen this time round.
    following = continuing.next_videos(
        db, profile_id, [("set", collection_id, video, seen.times_finished)], to_the_end=True
    )
    after = following.get(("set", collection_id))
    return Resume(video_id=after, position_s=0, play=True) if after is not None else None

