"""Needs review: what a scan (or a restore) couldn't decide, kept as groups of videos with their counts.

A group is a folder name to decide (`folder`), a guessed series (`series`, by the series), or one of the checks
`changed` (a different file at a known path), `ambiguous` (a file matching several records) and `restored` (not
reviewed on the server a backup came from). A video needs review while it's in any group.

Counts are kept here, in the caller's transaction, so Needs review never counts: `review_groups.videos` is how many
of a group's videos are visible, and `library_stats.review_videos` how many visible videos are in any group. A group
left without videos (hidden ones included) is deleted. Every change to `review_items` goes through this module.

Reads are seeks: a group by its unique key or `series_id`, a video's groups by `ix_review_items_video`, a group's
videos by the primary key `(group_id, video_id)`.
"""

from sqlalchemy import delete, select, text, update

from ..models import LibraryStats, ReviewGroup, ReviewItem, Series, Video

FOLDER = "folder"
SERIES = "series"
CHANGED = "changed"
AMBIGUOUS = "ambiguous"
RESTORED = "restored"
CHECKS = (CHANGED, AMBIGUOUS, RESTORED)
KINDS = (FOLDER, SERIES) + CHECKS
CHUNK = 500

# What each group that isn't a folder name is, and what to check: its heading and its note in Metadata.
NOTES = {
    SERIES: ("Guessed series", "Numbered files without a season pattern. Check the seasons and episode numbers, fix them here, then mark them reviewed."),
    CHANGED: ("Changed files", "A different file now sits at a known path. If it's a different video, fix its metadata, then mark it reviewed."),
    AMBIGUOUS: (
        "Matches several records",
        "These files matched more than one metadata record, so they got new metadata from their paths. Check them, then mark them reviewed.",
    ),
    RESTORED: (
        "Restored, not reviewed",
        "These came from a backup in which they hadn't been reviewed yet. Check them, then mark them reviewed.",
    ),
}


def _add_total(db, delta):
    if delta:
        db.execute(update(LibraryStats).where(LibraryStats.id == 1).values(review_videos=LibraryStats.review_videos + delta))


def _add_videos(db, group_id, delta):
    if delta:
        db.execute(update(ReviewGroup).where(ReviewGroup.id == group_id).values(videos=ReviewGroup.videos + delta))


def total(db):
    """How many visible videos need review: `library_stats`, one row."""
    return db.scalar(select(LibraryStats.review_videos).where(LibraryStats.id == 1)) or 0


def find(db, kind, *, name="", folder="", series_id=None):
    """The group for this key, or None: one seek on `ux_review_groups_key`. A guessed series' group is keyed by the
    series' id, as its `name`."""
    if kind == SERIES:
        name, folder = str(series_id), ""
    return db.scalar(select(ReviewGroup).where(ReviewGroup.kind == kind, ReviewGroup.name == name, ReviewGroup.folder == folder))


def _has_any(db, video_id):
    return db.scalar(select(ReviewItem.group_id).where(ReviewItem.video_id == video_id).limit(1)) is not None


def flag(db, video, kind, *, name="", folder="", series_id=None):
    """Put a video in a group, making the group if it's new. Returns True if it wasn't there yet."""
    if kind == SERIES and series_id is None:
        return False
    group = find(db, kind, name=name, folder=folder, series_id=series_id)
    if group is None:
        if kind == SERIES:
            name, folder = str(series_id), ""
        group = ReviewGroup(kind=kind, name=name, folder=folder, series_id=series_id if kind == SERIES else None, videos=0)
        db.add(group)
        db.flush()
    elif db.get(ReviewItem, (group.id, video.id)) is not None:
        return False
    had = _has_any(db, video.id)
    db.add(ReviewItem(group_id=group.id, video_id=video.id))
    db.flush()
    if video.visible:
        _add_videos(db, group.id, 1)
        if not had:
            _add_total(db, 1)
    return True


def flag_suggestion(db, video, suggestion):
    """What a path suggestion leaves to decide: its folder names, and a series guessed from numbers alone."""
    for hint in suggestion.path_hints:
        flag(db, video, FOLDER, name=hint["name"], folder=hint["folder"])
    if suggestion.numbered_only and video.series_id is not None:
        flag(db, video, SERIES, series_id=video.series_id)


def _chunks(items):
    items = list(items)
    for start in range(0, len(items), CHUNK):
        yield items[start : start + CHUNK]


def groups_of(db, video_ids):
    """`{video_id: [group, ...]}` for these videos: `ix_review_items_video`, then the groups by primary key."""
    found = {}
    for chunk in _chunks(dict.fromkeys(video_ids)):
        rows = db.execute(
            select(ReviewItem.video_id, ReviewGroup).join(ReviewGroup, ReviewGroup.id == ReviewItem.group_id).where(
                ReviewItem.video_id.in_(chunk)
            )
        ).all()
        for video_id, group in rows:
            found.setdefault(video_id, []).append(group)
    return found


def needing(db, video_ids):
    """Which of these videos are in any group: one `ix_review_items_video` read per chunk."""
    found = set()
    for chunk in _chunks(dict.fromkeys(video_ids)):
        found.update(db.scalars(select(ReviewItem.video_id).where(ReviewItem.video_id.in_(chunk)).distinct()))
    return found


def key_of(group):
    """What `restore` needs to put a video back in a group: plain data, for undo."""
    return {"kind": group.kind, "name": group.name, "folder": group.folder, "series_id": group.series_id}


def _drop_empty(db, group_ids):
    """Delete the groups left without a video: a seek on the primary key's `group_id` each."""
    for group_id in group_ids:
        if db.scalar(select(ReviewItem.video_id).where(ReviewItem.group_id == group_id).limit(1)) is None:
            db.execute(delete(ReviewGroup).where(ReviewGroup.id == group_id))


def clear(db, video_ids, kinds=None):
    """Take videos out of every group (Mark reviewed), or out of those of `kinds` only. Returns
    `{video_id: [key, ...]}` of the groups they left."""
    removed = {}
    touched = set()
    for chunk in _chunks(dict.fromkeys(video_ids)):
        found = groups_of(db, chunk)
        if not found:
            continue
        visible = set(db.scalars(select(Video.id).where(Video.id.in_(list(found)), Video.visible.is_(True))))
        left = 0
        for video_id, groups in found.items():
            going = [g for g in groups if kinds is None or g.kind in kinds]
            if not going:
                continue
            removed[video_id] = [key_of(g) for g in going]
            for group in going:
                touched.add(group.id)
                if video_id in visible:
                    _add_videos(db, group.id, -1)
                db.execute(delete(ReviewItem).where(ReviewItem.group_id == group.id, ReviewItem.video_id == video_id))
            left += video_id in visible and len(going) == len(groups)
        _add_total(db, -left)
    db.flush()
    _drop_empty(db, touched)
    return removed


def clear_group(db, group_id):
    """Take every video out of one group and delete it (a folder name decided, or a group marked reviewed). Reads
    the group's videos by the primary key, in chunks; a video in another group too still needs review."""
    video_ids = list(db.scalars(select(ReviewItem.video_id).where(ReviewItem.group_id == group_id).order_by(ReviewItem.video_id)))
    for chunk in _chunks(video_ids):
        visible = set(db.scalars(select(Video.id).where(Video.id.in_(chunk), Video.visible.is_(True))))
        elsewhere = set(
            db.scalars(select(ReviewItem.video_id).where(ReviewItem.video_id.in_(chunk), ReviewItem.group_id != group_id))
        )
        _add_total(db, -len(visible - elsewhere))
    db.execute(delete(ReviewItem).where(ReviewItem.group_id == group_id))
    db.execute(delete(ReviewGroup).where(ReviewGroup.id == group_id))
    db.flush()
    return video_ids


def restore(db, video, keys):
    """Put a video back in the groups `clear` took it out of (undo)."""
    for key in keys or []:
        if key.get("kind") in KINDS:
            flag(db, video, key["kind"], name=key.get("name") or "", folder=key.get("folder") or "", series_id=key.get("series_id"))


def visibility(db, video, delta):
    """A video was hidden (-1) or shown again (+1): its groups' counts and the total follow."""
    group_ids = list(db.scalars(select(ReviewItem.group_id).where(ReviewItem.video_id == video.id)))
    for group_id in group_ids:
        _add_videos(db, group_id, delta)
    if group_ids:
        _add_total(db, delta)


def forget_video(db, video):
    """A video is being deleted: out of its groups, before its row goes."""
    group_ids = list(db.scalars(select(ReviewItem.group_id).where(ReviewItem.video_id == video.id)))
    if not group_ids:
        return
    if video.visible:
        for group_id in group_ids:
            _add_videos(db, group_id, -1)
        _add_total(db, -1)
    db.execute(delete(ReviewItem).where(ReviewItem.video_id == video.id))
    _drop_empty(db, group_ids)


def forget_series(db, series_id):
    """A series is being deleted: its guessed-series group goes, with the counts settled first."""
    group = find(db, SERIES, series_id=series_id)
    if group is not None:
        clear_group(db, group.id)


# Needs review's page


def section(db, kind, *, after=None, limit=None):
    """A section's groups that have visible videos, largest first: `ix_review_groups_list (kind, videos, id)` read
    backwards from an equality on `kind`. `after` is the last row's `(videos, id)`, for the next page."""
    sql = "SELECT * FROM review_groups WHERE kind = :kind AND videos > 0"
    params = {"kind": kind}
    if after is not None:
        sql += " AND (videos, id) < (:videos, :id)"
        params.update(videos=after[0], id=after[1])
    sql += " ORDER BY videos DESC, id DESC"
    if limit is not None:
        sql += " LIMIT :limit"
        params["limit"] = limit
    return list(db.scalars(select(ReviewGroup).from_statement(text(sql).bindparams(**params))))


def section_size(db, kind, cap):
    """How many groups a section has, up to `cap`: the same range, stopped at `cap`."""
    return db.scalar(
        text(f"SELECT count(*) FROM (SELECT 1 FROM review_groups WHERE kind = :kind AND videos > 0 LIMIT {int(cap)})"),
        {"kind": kind},
    )


def series_titles(db, groups):
    """`{series_id: title}` for guessed-series groups: the series by primary key, in one read."""
    ids = [g.series_id for g in groups if g.series_id is not None]
    if not ids:
        return {}
    return dict(db.execute(select(Series.id, Series.title).where(Series.id.in_(ids))).all())


def label(group, titles=None):
    """A group in a few words, for a chip: “Anime” in Movies/Anime/, a series' title, or a check's heading."""
    if group.kind == FOLDER:
        return f"“{group.name}” in {group.folder}"
    if group.kind == SERIES:
        return (titles or {}).get(group.series_id) or "A guessed series"
    return NOTES[group.kind][0]


def recount(db):
    """Every group's count and the total, from the items; a group without items goes. Reads every review group
    and item: for `meta.recount` (`flask library recount` and `check`) only, never a page."""
    db.execute(text("DELETE FROM review_groups WHERE NOT EXISTS (SELECT 1 FROM review_items i WHERE i.group_id = review_groups.id)"))
    db.execute(
        text(
            "UPDATE review_groups SET videos = (SELECT count(*) FROM review_items i JOIN videos v ON v.id = i.video_id "
            "WHERE i.group_id = review_groups.id AND v.visible = 1)"
        )
    )
    shown = db.scalar(
        text("SELECT count(DISTINCT i.video_id) FROM review_items i JOIN videos v ON v.id = i.video_id WHERE v.visible = 1")
    )
    db.execute(update(LibraryStats).where(LibraryStats.id == 1).values(review_videos=shown))
