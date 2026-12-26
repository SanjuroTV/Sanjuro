"""How many times each person has seen a whole series: `series_resume_points.times_finished`.

It's the lowest `watch_progress.times_finished` among the series' visible episodes, an episode without a row being 0;
above 0, the series' cards say Watched. It's always worked out from the episodes, never added to, by `refresh`, which
everything that can change it calls: saving progress, forgetting a video and restoring history (`library/resume.py`,
`web/pages/writes.py`, `backup/restore.py`), and an episode coming, going, or being hidden or shown (`meta`). See
docs/plans/2026-12-20-09-42-10-series-watched-badge.md.
"""

from sqlalchemy import text

_EPISODES = (
    "FROM videos v LEFT JOIN watch_progress d ON d.profile_id = series_resume_points.profile_id AND d.video_id = v.id "
    "WHERE v.series_id = series_resume_points.series_id AND v.visible = 1"
)
# The newest unfinished episode first, where someone partway through a series usually has one: it ends the search.
# Only a series with none has all its episodes compared. No visible episodes: 0.
_REFRESH = (
    "UPDATE series_resume_points SET times_finished = CASE WHEN ("
    f"SELECT v.id {_EPISODES} AND coalesce(d.times_finished, 0) = 0 "
    "ORDER BY v.season_no DESC, v.episode_no DESC, v.id DESC LIMIT 1"
    f") IS NOT NULL THEN 0 ELSE coalesce((SELECT min(d.times_finished) {_EPISODES}), 0) END"
)
ONE_PROFILE = f"{_REFRESH} WHERE profile_id = :profile_id AND series_id = :series_id"
EVERYONE = f"{_REFRESH} WHERE series_id = :series_id"


def refresh(db, series_id, profile_id=None):
    """Work it out again for this series: for one person, or for everyone who has a resume point in it.

    The rows by primary key, or on `ix_series_resume_points_series`; the episodes on `ix_videos_series`; each one's
    progress by primary key. Flush what changed first."""
    if series_id is None:
        return
    if profile_id is None:
        db.execute(text(EVERYONE), {"series_id": series_id})
    else:
        db.execute(text(ONE_PROFILE), {"profile_id": profile_id, "series_id": series_id})


def recount(db):
    """Every row, from its sources: `flask library recount` only (an approved scan)."""
    db.execute(text(_REFRESH))
