from sqlalchemy import func, select

from sanjuro.library import meta
from sanjuro.models import Collection, FieldValue, LibraryStats, MediaFile, Series, Video, VideoValue


def add_video(db, path, title, *, year=None, kind="movie", values=None, series=None, season=0, episode=0):
    media_file = MediaFile(path=path, size=1, mtime=0.0, fingerprint=path, status="ok", probe={"duration": 600})
    db.add(media_file)
    db.flush()
    series_row = meta.series_by_title(db, series) if series else None
    return meta.create_video(
        db,
        media_file,
        title=title,
        kind=kind,
        year=year,
        series=series_row,
        season_no=season,
        episode_no=episode,
        values=values,
        duration_s=600,
    )


def counters(db):
    """Every counter and copied column, for comparing against a recount."""
    return {
        "values": sorted(db.execute(select(FieldValue.id, FieldValue.value, FieldValue.video_count, FieldValue.link_count)).all()),
        "links": sorted(
            db.execute(
                select(
                    VideoValue.video_id,
                    VideoValue.value_id,
                    VideoValue.visible,
                    VideoValue.sort_title,
                    VideoValue.year_missing,
                    VideoValue.year_asc,
                    VideoValue.year_desc,
                )
            ).all()
        ),
        "series": sorted(db.execute(select(Series.id, Series.visible_episodes, Series.visible_seconds, Series.listed)).all()),
        "sets": sorted(db.execute(select(Collection.id, Collection.set_seconds)).all()),
        "videos": sorted(
            db.execute(
                select(
                    Video.id,
                    Video.title,
                    Video.sort_title,
                    Video.kind,
                    Video.series_id,
                    Video.season_no,
                    Video.episode_no,
                    Video.year,
                    Video.year_missing,
                    Video.year_asc,
                    Video.year_desc,
                    Video.description,
                    Video.poster_path,
                    Video.art_still,
                    Video.art_poster,
                    Video.spoken_language,
                )
            ).all()
        ),
        "total": db.scalar(select(LibraryStats.visible_videos)),
        "visible": db.scalar(select(func.count()).select_from(Video).where(Video.visible.is_(True))),
    }


def assert_counters_match_recount(db):
    """What `flask library check` checks, in the caller's write transaction: every copy, counter, search index
    row, folded name and id high-water mark matches its source."""
    from sanjuro.library.check import check

    found = check(db)
    assert found == {}, found
    after = counters(db)
    assert after["total"] == after["visible"]


def review_kinds(db, video_id):
    """The kinds of Needs review group a video is in, sorted: `[]` when it needs no review."""
    from sanjuro.library import review

    return sorted(g.kind for g in review.groups_of(db, [video_id]).get(video_id, []))


def flag_for_review(db, video, kind="restored", **key):
    """Put a video in a Needs review group (a restored one, unless another kind is given)."""
    from sanjuro.library import review

    review.flag(db, video, kind, **key)
