"""Listings for every page that shows a list.

Each function returns a `paging.Listing` whose WHERE starts with an equality on the leading columns of one
index, so a page is an index range read in display order (see the library plan's "Indexes"), or reads a
page-sized set of rows the same way. Shelves are in `showcases`, a collection's entries in `collection_store`,
watch contexts in `contexts`, and rows by id in `loaders`.
"""

from dataclasses import replace

from sqlalchemy import func, select, text

from ..models import CollectionItem, FieldValue, Video
from . import meta, rules
from .paging import Listing, order_named
from .loaders import load_series, load_videos


PICK_LIMIT = 10


# The form stores a hand-ordered collection's rules as JSON null, which is the text 'null', not SQL NULL.
_HAND_ORDERED = "(d.rules IS NULL OR d.rules = 'null')"


def collection_entries(collection_id):
    """Hand-ordered entries in list order: `(collection_id, position, id)`, as `(id, video_id, series_id, position,
    entry_set_id)` rows.

    Each row is a video, a series or (in My List) a set. The caller reads that row and skips a hidden
    video, an unlisted series or a set this person can't see.
    """
    return Listing(
        from_="collection_items d",
        where=("d.collection_id = :collection_id",),
        keys=("d.position", "d.id"),
        select=("d.id", "d.video_id", "d.series_id", "d.position", "d.entry_set_id"),
        params={"collection_id": collection_id},
    )


def collection_videos(collection_id):
    """Visible videos in a hand-ordered collection, for bulk edit.

    `(collection_id, position, id)`, then the video's primary key. Series entries are not videos.
    """
    return Listing(
        from_="collection_items d JOIN videos v ON v.id = d.video_id",
        where=("d.collection_id = :collection_id", "v.visible = 1"),
        keys=("d.position", "d.id"),
        select=("d.video_id",),
        params={"collection_id": collection_id},
    )


def series_episodes(series_id, season_no=None):
    """A series' visible episodes by season and episode: `(series_id, visible, season_no, episode_no, id)`."""
    listing = Listing(
        from_="videos d",
        where=("d.series_id = :series_id", "d.visible = 1"),
        keys=("d.season_no", "d.episode_no", "d.id"),
        select=("d.id",),
        params={"series_id": series_id},
    )
    if season_no is not None:
        listing = listing.also("d.season_no = :season_no", season_no=season_no)
    return listing


def season_episode_count(db, series_id, season_no):
    """How many visible episodes this season has.

    Equality on `(series_id, visible, season_no)` of `ix_videos_series`.
    """
    return db.scalar(
        text(
            "SELECT count(*) FROM videos "
            "WHERE series_id = :series_id AND visible = 1 AND season_no = :season_no"
        ),
        {"series_id": series_id, "season_no": season_no},
    )


def continue_watching(profile_id):
    """This person's unfinished videos that aren't part of a series or a set, newest first:
    `(video_id, position_s, context, updated_at)`. Series and sets come from their resume points
    (`continued_series`, `continued_sets`; merged in `continuing`).

    Equality on `(profile_id, completed)` of `ix_watch_progress_recent`, read backwards by `(updated_at, video_id)`.
    The video is one primary-key seek: a hidden one, an episode of a series and a video in a set (those `resume.touch`
    gives a point) are left out.
    """
    check = "v.visible = 1 AND v.set_id IS NULL AND NOT (v.kind = 'episode' AND v.series_id IS NOT NULL)"
    listing = history(profile_id, "progress", video_check=check)
    return replace(listing, select=("d.video_id", "d.position_s", "d.context", "d.updated_at"))


def continued_series(profile_id, completed):
    """The series this person watched lately and hasn't hidden from Continue watching, whose last video they finished
    or not (`completed`), newest first: `(series_id, video_id, updated_at)`. Equality on
    `(profile_id, dismissed, video_completed)` of `ix_series_resume_points_recent`, read backwards by
    `(updated_at, series_id)`."""
    return Listing(
        from_="series_resume_points d",
        where=("d.profile_id = :profile_id", "d.dismissed = 0", f"d.video_completed = {1 if completed else 0}"),
        keys=("d.updated_at", "d.series_id"),
        select=("d.series_id", "d.video_id", "d.updated_at"),
        params={"profile_id": profile_id},
        descending=True,
    )


def continued_sets(profile_id, completed):
    """As `continued_series`, for sets: `(collection_id, video_id, updated_at)` on `ix_set_resume_points_recent`."""
    return Listing(
        from_="set_resume_points d",
        where=("d.profile_id = :profile_id", "d.dismissed = 0", f"d.video_completed = {1 if completed else 0}"),
        keys=("d.updated_at", "d.collection_id"),
        select=("d.collection_id", "d.video_id", "d.updated_at"),
        params={"profile_id": profile_id},
        descending=True,
    )


HISTORY_SHOWS = ("all", "progress", "done")


def history(profile_id, show="all", *, video_check="v.visible = 1"):
    """What this person has watched, newest first:
    `(video_id, position_s, completed, context, updated_at, times_finished)`.

    All reads `ix_watch_progress_history (profile_id, updated_at, video_id)` backwards; In progress and
    Watched add `completed` and read `ix_watch_progress_recent (profile_id, completed, updated_at, video_id)`.
    A hidden video is one primary-key seek and is left out: `video_check` is what the video (`v`) must be.
    """
    where = ["d.profile_id = :profile_id"]
    if show in ("progress", "done"):
        where.append("d.completed = " + ("1" if show == "done" else "0"))
    where.append(f"EXISTS (SELECT 1 FROM videos v WHERE v.id = d.video_id AND {video_check})")
    return Listing(
        from_="watch_progress d",
        where=tuple(where),
        keys=("d.updated_at", "d.video_id"),
        select=("d.video_id", "d.position_s", "d.completed", "d.context", "d.updated_at", "d.times_finished"),
        params={"profile_id": profile_id},
        descending=True,
    )


def field_values(field_id):
    """A field's values with counts, by value: the unique `(field_id, value)` index. (The unary `+` keeps
    SQLite from reading `ix_field_values_used` instead and sorting.)"""
    return Listing(
        from_="field_values d",
        where=("d.field_id = :field_id", "+d.video_count > 0"),
        keys=("d.value", "d.id"),
        select=("d.id", "d.value", "d.video_count"),
        params={"field_id": field_id},
    )


def episode_thumbs(db, series_ids):
    """The first visible episode of each series, for a card when it has no poster.

    One statement for all of them, returning one row: a column per series, each a
    `LIMIT 1` seek on `(series_id, visible, season_no, episode_no, id)`. It never
    reads `series`, so it stays a seek however small the table is.
    """
    ids = list(dict.fromkeys(series_ids))
    if not ids:
        return {}
    firsts = [
        select(Video.id)
        .where(Video.series_id == series_id, Video.visible.is_(True))
        .order_by(Video.season_no, Video.episode_no, Video.id)
        .limit(1)
        .scalar_subquery()
        for series_id in ids
    ]
    row = db.execute(select(*firsts)).one()
    return {series_id: video_id for series_id, video_id in zip(ids, row) if video_id is not None}


def season_counts(db, series_ids):
    """`{series_id: numbered seasons with a visible episode}` (season 0, specials, isn't one).

    One statement for all of them, a column per series. Each walks that series' seasons with a seek per season
    on `ix_videos_series` (`series_id, visible, season_no >`), so it reads one index entry per season, not one per
    episode. The plan's `SCAN` lines are the walk's own queue, not a table.
    """
    ids = list(dict.fromkeys(series_ids))
    if not ids:
        return {}
    step = "SELECT min(season_no) FROM videos WHERE series_id = :s{i} AND visible = 1 AND season_no > {after}"
    columns = [
        f"(WITH RECURSIVE q(n) AS (SELECT ({step.format(i=i, after='0')}) UNION ALL"
        f" SELECT ({step.format(i=i, after='q.n')}) FROM q WHERE q.n IS NOT NULL) SELECT count(n) FROM q)"
        for i in range(len(ids))
    ]
    row = db.execute(text("SELECT " + ", ".join(columns)), {f"s{i}": series_id for i, series_id in enumerate(ids)}).one()
    return dict(zip(ids, row))


def series_ends(db, series_id):
    """`((first id, its year), (last id, its year))` of a series' visible episodes in episode order, or None when
    it has none.

    Two `LIMIT 1` seeks, one each way along `(series_id, visible, season_no, episode_no, id)` of
    `ix_videos_series`.
    """
    def end(descending):
        order = (Video.season_no.desc(), Video.episode_no.desc(), Video.id.desc()) if descending else (Video.season_no, Video.episode_no, Video.id)
        return select(Video.id, Video.year).where(Video.series_id == series_id, Video.visible.is_(True)).order_by(*order).limit(1)

    first = db.execute(end(False)).first()
    if first is None:
        return None
    last = db.execute(end(True)).first()
    return (first.id, first.year), (last.id, last.year)


def season_numbers(db, series_id):
    """Visible season numbers, lowest first.

    Equality on `(series_id, visible)` of `ix_videos_series`, ordered by `season_no`.
    """
    return list(
        db.scalars(
            text(
                "SELECT DISTINCT season_no FROM videos "
                "WHERE series_id = :series_id AND visible = 1 ORDER BY season_no"
            ),
            {"series_id": series_id},
        )
    )


def listed_series_count(db):
    """How many series have a visible episode.

    Equality on `listed` of `ix_series_added`, which covers the count.
    """
    return db.scalar(text("SELECT count(*) FROM series WHERE listed = 1"))


def series_list(*, descending=False):
    """Listed series by title: `(listed, sort_title, id)` on `ix_series_listed`.

    Descending reads that index backwards, Z to A.
    """
    return Listing(
        from_="series d",
        where=("d.listed = 1",),
        keys=("d.sort_title", "d.id"),
        select=("d.id",),
        descending=descending,
    )


def series_added():
    """Listed series, newest first: `(listed, id)` on `ix_series_added`, read backwards.

    A series id is assigned when the series is created, so this is the order movies
    call "recently added".
    """
    return Listing(
        from_="series d",
        where=("d.listed = 1",),
        keys=("d.id",),
        select=("d.id",),
        descending=True,
    )


def series_genre(db, genre):
    """`(value id, series count)` of the genre with this name, or None: a seek on `field_values (field_id, value)`."""
    field = meta.field_by_key(db, "genre")
    if field is None:
        return None
    row = db.execute(
        select(FieldValue.id, FieldValue.series_count).where(FieldValue.field_id == field.id, FieldValue.value == genre)
    ).first()
    return None if row is None else (row[0], row[1])


def series_in_genre(value_id):
    """Listed series with a genre (`library.series_genres`), newest first: `series_genres`' primary key
    `(value_id, series_id)`, read backwards."""
    return Listing(
        from_="series_genres d",
        where=("d.value_id = :value_id",),
        keys=("d.series_id",),
        select=("d.series_id",),
        params={"value_id": value_id},
        descending=True,
    )


def series_without_genre():
    """Listed series with no genre (Series' Everything else), newest first: `(listed, no_genre, id)` on
    `ix_series_no_genre`, read backwards."""
    return Listing(
        from_="series d",
        where=("d.listed = 1", "d.no_genre = 1"),
        keys=("d.id",),
        select=("d.id",),
        descending=True,
    )


def series_without_genre_count(db):
    """How many listed series have no genre: the range of `ix_series_no_genre`, which covers the count."""
    return db.scalar(text("SELECT count(*) FROM series WHERE listed = 1 AND no_genre = 1"))


def series_genres_used(field_id):
    """The genres listed series have, most series first: `ix_field_values_series (field_id, series_count, id)`,
    read backwards."""
    return Listing(
        from_="field_values d",
        where=("d.field_id = :field_id", "d.series_count > 0"),
        keys=("d.series_count", "d.id"),
        select=("d.id", "d.value", "d.series_count"),
        params={"field_id": field_id},
        descending=True,
    )


def collection_movies(collection_id):
    """Visible movies in one collection, in list order: `(collection_id, position, id)`."""
    return Listing(
        from_="collection_items d",
        where=(
            "d.collection_id = :collection_id",
            "EXISTS (SELECT 1 FROM videos v WHERE v.id = d.video_id AND v.visible = 1 AND v.kind = 'movie')",
        ),
        keys=("d.position", "d.id"),
        select=("d.video_id",),
        params={"collection_id": collection_id},
    )


def collection_series(collection_id):
    """Listed series in one collection, in list order: `(collection_id, position, id)`."""
    return Listing(
        from_="collection_items d",
        where=(
            "d.collection_id = :collection_id",
            "EXISTS (SELECT 1 FROM series s WHERE s.id = d.series_id AND s.listed = 1)",
        ),
        keys=("d.position", "d.id"),
        select=("d.series_id",),
        params={"collection_id": collection_id},
    )


def movies(db, order_name=None):
    """Visible movies: the kind field's "movie" value.

    That is an equality on `(value_id, visible, <order columns>, video_id)`.
    None when no video has ever been a movie, so the caller doesn't read the library.
    """
    return of_kind(db, "movie", order_name)


def of_kind(db, kind, order_name=None):
    """Visible videos of one kind (`movie`, `episode` or `video`), as `movies`. None when there have been none."""
    order = order_named(order_name)
    query = rules.compile_rules(db, rules.field_rules(meta.KIND_FIELD, False, kind, order.name))
    return None if query.driver is None else query


def kind_counts(db):
    """`{kind: visible videos}` from the kind field's counters: one read of its values, no videos. Videos in sets
    count as videos (their kind link is on the internal `in_set` value, `library.sets`)."""
    field = meta.field_by_key(db, meta.KIND_FIELD)
    if field is None:
        return {}
    rows = db.execute(
        select(FieldValue.value, FieldValue.video_count).where(
            FieldValue.field_id == field.id, FieldValue.value.in_((*meta.KINDS, meta.IN_SET))
        )
    )
    counts = {value: count for value, count in rows}
    in_sets = counts.pop(meta.IN_SET, 0)
    if in_sets:
        counts["video"] = counts.get("video", 0) + in_sets
    return counts


def videos_in_sets(db):
    """Visible videos (kind `video`) in visible sets: the `in_set` kind value's counter, one seek."""
    field = meta.field_by_key(db, meta.KIND_FIELD)
    if field is None:
        return 0
    return db.scalar(
        select(FieldValue.video_count).where(FieldValue.field_id == field.id, FieldValue.value == meta.IN_SET)
    ) or 0


def movies_in_genre(db, genre, order_name="newest"):
    """Visible movies of one genre.

    The rules compiler drives from whichever of the kind value and the genre
    value has fewer videos, and probes the other on `video_values`' primary key.
    None when that combination matches nothing.
    """
    query = rules.compile_rules(
        db,
        {
            "match": [
                {"field": meta.KIND_FIELD, "op": "is", "value": "movie"},
                {"field": "genre", "op": "has", "value": genre},
            ],
            "sort": order_name,
        },
    )
    return None if query.empty or query.driver is None else query


def movies_without_genre(db, order_name=None):
    """Visible movies with no genre (Movies' Everything else): the internal `no_genre` kind value's range, which
    `meta` keeps. None when there has never been one."""
    return of_kind(db, meta.NO_GENRE, order_name)


def collections_of(owner_id):
    """One owner's collections, or library collections when `owner_id` is None: `(owner_id, sort_title, id)`."""
    if owner_id is None:
        where, params = ("d.owner_id IS NULL",), {}
    else:
        where, params = ("d.owner_id = :owner_id",), {"owner_id": owner_id}
    return Listing(
        from_="collections d",
        where=where,
        keys=("d.sort_title", "d.id"),
        select=("d.id",),
        params=params,
    )


def personal_collections(owner_id, sort="recent"):
    """One person's own collections, without their My List.

    `recent` reads `ix_collections_recent (owner_id, updated_at, id)` backwards; `title` reads
    `ix_collections_owner (owner_id, sort_title, id)`. My List (`purpose`) is a residual
    filter inside that one person's range.
    """
    recent = sort != "title"
    return Listing(
        from_="collections d",
        where=("d.owner_id = :owner_id", "d.purpose IS NULL"),
        keys=("d.updated_at", "d.id") if recent else ("d.sort_title", "d.id"),
        select=("d.id",),
        params={"owner_id": owner_id},
        descending=recent,
    )


def public_collections(viewer_id=None):
    """Other people's public collections, most recently changed first.

    `ix_collections_public (visibility, updated_at, id)` read backwards from `visibility = 'public'`;
    library collections and the viewer's own are a residual filter.
    """
    where = ["d.visibility = 'public'", "d.owner_id IS NOT NULL"]
    params = {}
    if viewer_id is not None:
        where.append("d.owner_id != :viewer_id")
        params["viewer_id"] = viewer_id
    return Listing(
        from_="collections d",
        where=tuple(where),
        keys=("d.updated_at", "d.id"),
        select=("d.id",),
        params=params,
        descending=True,
    )


COVER_TILES = 4


def collection_covers(db, collections, per=8):
    """The first pictures of each hand-ordered collection: `{collection_id: [("video", id) | ("series", id), …]}`.

    One statement for all of them: a `UNION ALL` of `ix_collection_items_position` ranges, `per`
    items each. Then one primary-key read each for their videos and series, and one
    `episode_thumbs` for the series. Hidden videos and unlisted series are left out, so up to
    `COVER_TILES` pictures remain per collection. A series' picture is its first episode's.
    """
    ids = [c.id for c in collections if not c.is_smart]
    if not ids:
        return {}
    parts, params = [], {}
    for n, collection_id in enumerate(ids):
        params[f"c{n}"] = collection_id
        parts.append(
            "SELECT * FROM (SELECT collection_id, video_id, series_id FROM collection_items "
            f"WHERE collection_id = :c{n} ORDER BY position, id LIMIT {int(per)})"
        )
    rows = db.execute(text(" UNION ALL ".join(parts)), params).all()
    videos = {v.id: v for v in load_videos(db, [r[1] for r in rows if r[1]])}
    shows = {s.id: s for s in load_series(db, [r[2] for r in rows if r[2]])}
    firsts = episode_thumbs(db, [sid for sid, show in shows.items() if show.listed])
    covers = {collection_id: [] for collection_id in ids}
    for collection_id, video_id, series_id in rows:
        tiles = covers[collection_id]
        if len(tiles) >= COVER_TILES:
            continue
        if video_id and video_id in videos and videos[video_id].visible:
            tiles.append(video_id)
        elif series_id and series_id in firsts:
            tiles.append(firsts[series_id])
    return covers


def collection_counts(db, collections):
    """Entries in each hand-ordered collection: one statement, a `count(*)` of each one's
    `ix_collection_items_position` range. Smart collections are left out."""
    ids = [c.id for c in collections if not c.is_smart]
    if not ids:
        return {}
    counts = [
        select(func.count()).select_from(CollectionItem).where(CollectionItem.collection_id == collection_id).scalar_subquery()
        for collection_id in ids
    ]
    return dict(zip(ids, db.execute(select(*counts)).one()))


def review_group(group_id):
    """A Needs review group's playable videos, oldest first: the `review_items` primary-key range `(group_id,
    video_id)`, then each video by primary key, checking `visible`."""
    return Listing(
        from_="review_items r JOIN videos d ON d.id = r.video_id",
        where=("r.group_id = :review_group", "+d.visible = 1"),
        keys=("r.video_id",),
        select=("d.id",),
        params={"review_group": group_id},
    )


def added_between(after_id, upto_id):
    """Playable videos with ids in `(after_id, upto_id]`, newest first: a range on `ix_videos_added (visible, id)`.

    Ids only grow, so this is what a scan added (`ScanRun.video_id_before`, `video_id_after`).
    """
    return Listing(
        from_="videos d",
        where=("d.visible = 1", "d.id > :added_lo", "d.id <= :added_hi"),
        keys=("d.id",),
        select=("d.id",),
        params={"added_lo": after_id, "added_hi": upto_id},
        descending=True,
    )


def videos_titled(low, high):
    """Visible videos whose titles start with a prefix: an `ix_videos_title (visible, sort_title, id)` range."""
    return Listing(
        from_="videos d",
        where=("d.visible = 1", "d.sort_title >= :low", "d.sort_title < :high"),
        keys=("d.sort_title", "d.id"),
        select=("d.id",),
        params={"low": low, "high": high},
    )


def folder_bounds(prefix):
    """`[low, high)` covering every path under a folder prefix such as `Anime/`."""
    prefix = prefix.strip().strip("/") + "/"
    return prefix, prefix[:-1] + chr(ord("/") + 1)


def folder(prefix):
    """Videos whose file lives under a folder: a range on the unique `media_files.path` index."""
    low, high = folder_bounds(prefix)
    return Listing(
        from_="media_files f JOIN videos d ON d.file_id = f.id",
        where=("f.path >= :path_lo", "f.path < :path_hi"),
        keys=("f.path", "d.id"),
        select=("d.id",),
        params={"path_lo": low, "path_hi": high},
    )


def unplayable():
    """Files that can't play, by path: `(status, path)`."""
    return Listing(
        from_="media_files d",
        where=("d.status = 'unplayable'",),
        keys=("d.path", "d.id"),
        select=("d.id",),
    )


def title_bounds(title):
    """The `(owner_id, sort_title)` range for titles starting with `title`.

    None when `title` is empty, so the caller lists recent collections instead.
    False when the title cannot be a prefix range.
    """
    if not title:
        return None
    if len(title) > 255 or ord(title[-1]) >= 0x10FFFF:
        return False
    return title, title[:-1] + chr(ord(title[-1]) + 1)


def recent_collections(owner_id):
    """Hand-ordered collections on one side, newest first: `(owner_id, updated_at, id)`.

    `owner_id` None is the library side (`owner_id IS NULL`).
    """
    if owner_id is None:
        where, params = ("d.owner_id IS NULL", _HAND_ORDERED), {}
    else:
        where, params = ("d.owner_id = :owner_id", _HAND_ORDERED), {"owner_id": owner_id}
    return Listing(
        from_="collections d",
        where=where,
        keys=("d.updated_at", "d.id"),
        select=("d.id",),
        params=params,
        descending=True,
    )


def collections_prefixed(owner_id, prefix, upper):
    """Hand-ordered collections on one side whose title starts with `prefix`.

    The range is `(owner_id, sort_title, id)`. `sort_title` is NOCASE, so the match ignores case.
    """
    where = [_HAND_ORDERED, "d.sort_title >= :prefix", "d.sort_title < :upper"]
    params = {"prefix": prefix, "upper": upper}
    if owner_id is None:
        where.insert(0, "d.owner_id IS NULL")
    else:
        where.insert(0, "d.owner_id = :owner_id")
        params["owner_id"] = owner_id
    return Listing(
        from_="collections d",
        where=tuple(where),
        keys=("d.sort_title", "d.id"),
        select=("d.id",),
        params=params,
    )


MY_LIST_SHOWS = ("all", "movies", "series")


def my_list_entries(collection_id, show="all"):
    """My List in list order, `(collection_id, position, id)`, as `collection_entries`.

    Movies keeps video entries that aren't episodes; Series keeps series and episodes. Each is
    a residual filter on the same range (a primary-key seek on the video), so it reads only
    this person's list.
    """
    listing = collection_entries(collection_id)
    if show == "movies":
        return listing.also("EXISTS (SELECT 1 FROM videos v WHERE v.id = d.video_id AND v.kind <> 'episode')")
    if show == "series":
        return listing.also(
            "(d.series_id IS NOT NULL"
            " OR EXISTS (SELECT 1 FROM videos v WHERE v.id = d.video_id AND v.kind = 'episode'))"
        )
    return listing
