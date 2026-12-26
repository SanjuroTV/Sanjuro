"""Continue watching: what each person is partway through, newest first.

Three ranges, merged by when each was last watched: unfinished videos that aren't part of a series or a set
(`lists.continue_watching`), and the series and sets they watched lately (`lists.continued_series`,
`lists.continued_sets`), one card each. A series' card is the episode watched last while it's unfinished, else the
next visible episode not yet seen this time round, as the series page's Play (`resume.series_resume`); a set's the
same. A series whose last episode is finished has no card. See docs/plans/2026-12-20-12-01-50-continue-next-episode.md.

Each read is bounded, however long the person's history is. A series or set whose video is unfinished always has a
card, so those are read apart from the finished ones, at most a row's worth, and none is pushed out by finished
series. Of the finished ones only the newest `FINISHED` are looked at for a next video: one finished before that many
others drops off the row (its page still offers the next one). The points' videos, their progress and their next
videos are each read in one statement.
"""

from dataclasses import dataclass

from sqlalchemy import select, text

from .. import public_ids
from ..models import WatchProgress
from . import lists
from .loaders import load_videos
from .paging import fetch_page

# Finished series, and sets, looked at for a next video: the newest this many.
FINISHED = 60
# Videos looked at after a finished one for the next not yet seen this time round.
AHEAD = 50


@dataclass(frozen=True)
class Continuing:
    """One card: the video, the `in` it opens in, and `next` (`"episode"` or `"set"`) when it's the one after a
    finished one, to start from the beginning."""

    video_id: int
    context: str | None
    next: str | None = None


def continuing(db, profile_id, limit):
    """`(items, more)`: at most `limit` `Continuing`, newest first, and whether there's more (in Watch history)."""
    videos = fetch_page(db, lists.continue_watching(profile_id), limit=limit)

    # (when, video_id, Continuing): the newest first.
    found = [(when, video_id, Continuing(video_id, context)) for video_id, _position, context, when in videos.rows]
    more = videos.next_cursor is not None
    for kind, listing in (("series", lists.continued_series), ("set", lists.continued_sets)):
        partway = fetch_page(db, listing(profile_id, False), limit=limit)
        done = fetch_page(db, listing(profile_id, True), limit=FINISHED)
        found += _from_points(db, profile_id, kind, partway.rows + done.rows)
        more = more or partway.next_cursor is not None
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    items, seen = [], set()
    for _when, video_id, item in found:
        if video_id not in seen:
            seen.add(video_id)
            items.append(item)
    return items[:limit], more or len(items) > limit


def _from_points(db, profile_id, kind, rows):
    """`(when, video_id, Continuing)` for series' or sets' points (`(container_id, video_id, updated_at)` rows)."""
    held = {video.id: video for video in load_videos(db, [row[1] for row in rows])}
    column = "series_id" if kind == "series" else "set_id"
    points = [(kind, row) for row in rows if _in(held.get(row[1]), column, row[0])]
    if not points:
        return []
    ids = list({row[1] for _kind, row in points})
    progress = {
        p.video_id: p
        for p in db.scalars(
            select(WatchProgress).where(WatchProgress.profile_id == profile_id, WatchProgress.video_id.in_(ids))
        )
    }
    finished = [(kind, row) for kind, row in points if row[1] in progress and progress[row[1]].completed]
    following = next_videos(
        db, profile_id, [(kind, row[0], held[row[1]], progress[row[1]].times_finished) for kind, row in finished]
    )

    found = []
    for kind, (container_id, video_id, when) in points:
        seen = progress.get(video_id)
        if seen is None:
            continue
        param = ("series:" if kind == "series" else "collection:") + public_ids.encode(
            "series" if kind == "series" else "collection", container_id
        )
        if not seen.completed:
            found.append((when, video_id, Continuing(video_id, seen.context or param)))
        elif (after := following.get((kind, container_id))) is not None:
            found.append((when, after, Continuing(after, param, next="episode" if kind == "series" else "set")))
    return found


def _in(video, column, container_id):
    """Whether a point's video still counts: there, visible, and still in that series or set."""
    return video is not None and video.visible and getattr(video, column) == container_id


def next_videos(db, profile_id, finished, *, to_the_end=False):
    """`{(kind, container_id): video_id}`: the visible video after each finished one, in its series (by season and
    episode) or set (by its place), that they've finished fewer times than that one (`times`). So one already seen
    this time round isn't offered again: finishing a skipped episode after the last one leaves nothing to continue,
    while someone watching a series again is offered each next one.

    At most `AHEAD` are looked at for each, so Continue watching's reads stay bounded however many series it shows.
    With `to_the_end` (a series' or set's own page, one of them), it reads on, `AHEAD` at a time, until one is found or
    the series or set ends: bounded by its length.

    Two statements a round, however many there are. The candidates: a `UNION ALL` of a range per series or set, each
    read in its index's order and returned with its order keys, so nothing is sorted in SQL (an `ORDER BY` over the
    ranges would sort them in a temp B-tree on older SQLite): a range of `ix_videos_series`, or of
    `ix_collection_items_position` from the entry's place on `ix_collection_items_video`. Then their progress, on its
    primary key; the first not seen enough is picked here."""
    following = {}
    # i: (kind, container_id, times, where the range starts: the finished video, then the last row read).
    pending = {i: (kind, container_id, times, video) for i, (kind, container_id, video, times) in enumerate(finished)}
    while pending:
        rows = _candidates(db, pending)
        ids = {video_id for found in rows.values() for _sort, _keys, video_id in found if video_id is not None}
        seen = dict(
            db.execute(
                select(WatchProgress.video_id, WatchProgress.times_finished).where(
                    WatchProgress.profile_id == profile_id, WatchProgress.video_id.in_(ids)
                )
            ).all()
        ) if ids else {}
        further = {}
        for i, (kind, container_id, times, _start) in pending.items():
            wanted = max(times or 0, 1)
            found = rows.get(i, [])
            after = next(
                (v for _sort, _keys, v in found if v is not None and (seen.get(v) or 0) < wanted),
                None,
            )
            if after is not None:
                following[(kind, container_id)] = after
            elif to_the_end and len(found) == AHEAD:
                further[i] = (kind, container_id, times, found[-1][1])
        pending = further
    return following


def _candidates(db, pending):
    """`{i: [(sort key, order keys, video_id or None)]}`: up to `AHEAD` entries after each range's start, in order, in
    one statement. A start is the finished video, or the order keys of the last row a round before read."""
    arms, params = [], {}
    for i, (kind, container_id, _times, start) in pending.items():
        params[f"c{i}"] = container_id
        resumed = isinstance(start, tuple)
        if kind == "series":
            if resumed:
                params.update({f"s{i}": start[0], f"e{i}": start[1], f"v{i}": start[2]})
            else:
                params.update({f"s{i}": start.season_no, f"e{i}": start.episode_no, f"v{i}": start.id})
            arms.append(
                f"SELECT * FROM (SELECT {i} AS i, n.id AS id, n.season_no AS a, n.episode_no AS b, n.id AS c"
                f" FROM videos n WHERE n.series_id = :c{i} AND n.visible = 1"
                f" AND (n.season_no, n.episode_no, n.id) > (:s{i}, :e{i}, :v{i})"
                f" ORDER BY n.season_no, n.episode_no, n.id LIMIT {AHEAD})"
            )
        else:
            if resumed:
                params.update({f"p{i}": start[0], f"n{i}": start[1]})
                place = f"(:p{i}, :n{i})"
            else:
                params[f"v{i}"] = start.id
                place = (
                    f"(SELECT p.position, p.id FROM collection_items p"
                    f" WHERE p.collection_id = :c{i} AND p.video_id = :v{i})"
                )
            # As the set's page plays on (`contexts.collection_follow`): a visible video entry, or a listed series
            # entry's first visible episode (a seek on `ix_videos_series`). A set entry plays nothing.
            arms.append(
                f"SELECT * FROM (SELECT {i} AS i, coalesce(n.video_id, (SELECT e.id FROM videos e"
                " WHERE e.series_id = n.series_id AND e.visible = 1"
                " ORDER BY e.season_no, e.episode_no, e.id LIMIT 1)) AS id,"
                " n.position AS a, n.id AS b, 0 AS c"
                f" FROM collection_items n WHERE n.collection_id = :c{i} AND (n.position, n.id) > {place}"
                " AND (EXISTS (SELECT 1 FROM videos v WHERE v.id = n.video_id AND v.visible = 1)"
                " OR EXISTS (SELECT 1 FROM series s WHERE s.id = n.series_id AND s.listed = 1))"
                f" ORDER BY n.position, n.id LIMIT {AHEAD})"
            )
    rows = {}
    for i, video_id, *order in db.execute(text(" UNION ALL ".join(arms)), params):
        # Sorted as SQLite orders them, NULL first; the keys as they came, to start the next round from.
        rows.setdefault(i, []).append((tuple((v is not None, v or 0) for v in order), tuple(order), video_id))
    for found in rows.values():
        found.sort(key=lambda row: row[0])
    return rows

