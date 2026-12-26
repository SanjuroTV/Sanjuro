"""Editing a series: its own details, what its episodes share, and the episodes themselves.

Library editors (`library.edit`) only. Changes to every episode, or to ticked ones, go through the editor for
several videos (`metadata`), which shows what they have, reviews and applies.

Reads, all on `ix_videos_series (series_id, visible, season_no, episode_no, id)`:
- the seasons with their episode counts: one grouped range
- a season's episodes, a page at a time
- every episode's id, for the shared values: the series range, then values by primary key in chunks
- the series' genres (`series_genres`, read-only: they're worked out from the episodes): `ix_series_genres_series`
"""

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import select, text

from ... import public_ids
from ...db import get_db, write_transaction
from ...models import CollectionItem, Series, Video
from ...library import lists, loaders, meta, series_genres
from . import metadata
from ...fold import fold
from ...library.paging import fetch_page
from ..common import editor_required, manage_bp, page_of, videos_for

EPISODE_PAGE = 100
SHARED_VALUES = 12


def seasons_of(db, series_id):
    """`[(season, episodes)]`: one grouped read of the series' range, in season order."""
    rows = db.execute(
        text(
            "SELECT season_no, count(*) FROM videos WHERE series_id = :series_id AND visible = 1 "
            "GROUP BY season_no ORDER BY season_no"
        ),
        {"series_id": series_id},
    )
    return [(season, n) for season, n in rows]


def episode_ids(db, series_id, season=None):
    """Every visible episode's id, in order, read a page at a time."""
    ids, cursor = [], None
    while True:
        page = fetch_page(db, lists.series_episodes(series_id, season), after=cursor, limit=1000)
        ids.extend(row[0] for row in page.rows)
        if page.next_cursor is None:
            return ids
        cursor = page.next_cursor


def shared_values(db, ids):
    """Each field's values across these episodes, most common first: `[(field, [(value, count)], total)]`."""
    values = metadata.values_in_chunks(db, ids)
    found = []
    for f in meta.all_fields(db):
        if f.key == meta.KIND_FIELD:
            continue
        counts, spelled = {}, {}
        for video_id in ids:
            for value in values[video_id].get(f.key, []):
                spelled.setdefault(value.casefold(), value)
                counts[value.casefold()] = counts.get(value.casefold(), 0) + 1
        items = sorted(((spelled[k], n) for k, n in counts.items()), key=lambda p: (-p[1], p[0].casefold()))
        found.append((f, items, len(ids)))
    return found


def _number(raw, label):
    raw = (raw or "").strip()
    if not raw:
        return 0
    if not raw.isdigit():
        raise meta.MetadataError(f"{label} must be a whole number.")
    return int(raw)


class TitleTaken(meta.MetadataError):
    """The title belongs to another series that's in use; the page offers to merge it in under that name."""

    def __init__(self, other):
        if other.visible_episodes:
            held = f"{other.visible_episodes:,} episode{'' if other.visible_episodes == 1 else 's'}"
        else:
            held = "no episodes here, but records waiting for their files use it"
        super().__init__(f"There’s already a series called “{other.title}”, with {held}.")
        self.other_id, self.other_title = other.id, other.title


def _save_details(db, series, form):
    """Save the title, sort title and description. A series nothing uses that has the title is deleted first;
    one that's in use raises `TitleTaken`. The title check is a seek on the unique `series.title`."""
    title = meta.clean_text(form.get("title", ""))
    if not title:
        raise meta.MetadataError("Give the series a title.")
    other = db.scalar(select(Series).where(Series.title == title, Series.id != series.id))
    if other is not None and not meta.release_series(db, other.id):
        raise TitleTaken(other)
    series.title = title
    series.sort_title = meta.clean_text(form.get("sort_title", "")) or title
    series.description = (form.get("description") or "").strip()


MIN_FOLD = 4


def lookalike_series(db, series):
    """Other series whose folded title starts with this one's, or that this one's starts with.

    Two reads on `ix_series_fold`: a prefix range, and `fold IN` this title's own prefixes.
    """
    mine = series.fold or fold(series.title)
    if len(mine) < MIN_FOLD:
        return []
    found = {}
    upper = mine[:-1] + chr(ord(mine[-1]) + 1)
    for other in db.scalars(select(Series).where(Series.fold >= mine, Series.fold < upper, Series.id != series.id).limit(20)):
        found[other.id] = other
    prefixes = [mine[:n] for n in range(MIN_FOLD, len(mine))]
    if prefixes:
        for other in db.scalars(select(Series).where(Series.fold.in_(prefixes), Series.id != series.id)):
            found[other.id] = other
    return sorted(found.values(), key=lambda s: s.title.casefold())


def _merge(db, series, name):
    """Move another series into this one: its collection entries, its videos and its other records. Then the
    emptied series is deleted, and its chosen images once the transaction commits (`meta.release_series`).
    Returns `(its title, videos moved)`."""
    name = meta.clean_text(name or "")
    other = db.scalar(select(Series).where(Series.title == name)) if name else None
    if other is None:
        raise meta.MetadataError(f"There’s no series called “{name}”." if name else "Pick a series to merge.")
    if other.id == series.id:
        raise meta.MetadataError("That’s this series.")
    title, other_id = other.title, other.id
    # Collection entries first, so they aren't lost with the series once its last video moves:
    # `ix_collection_items_by_series`; a collection that has both keeps one.
    for item in db.scalars(select(CollectionItem).where(CollectionItem.series_id == other_id)):
        held = db.scalar(
            select(CollectionItem.id).where(CollectionItem.collection_id == item.collection_id, CollectionItem.series_id == series.id)
        )
        if held is not None:
            db.delete(item)
        else:
            item.series_id = series.id
    db.flush()
    # Every video of the other series, missing ones too: equality on the index's leading column.
    ids = list(db.scalars(select(Video.id).where(Video.series_id == other_id)))
    for start in range(0, len(ids), metadata.CHUNK):
        for video in loaders.load_videos(db, ids[start : start + metadata.CHUNK]):
            meta.apply_changes(db, video, {"series": series.title})
    meta.release_series(db, other_id)
    return title, len(ids)


def _save_episodes(db, form):
    """The episode table's edits: only rows whose values differ are written."""
    ids = public_ids.decode_all("video", form.getlist("row"))
    changed = 0
    for video in loaders.load_videos(db, ids):
        pid = public_ids.encode("video", video.id)
        wanted = {
            "season_no": _number(form.get(f"season.{pid}"), "Season"),
            "episode_no": _number(form.get(f"episode.{pid}"), "Episode"),
            "title": meta.clean_text(form.get(f"title.{pid}", "")) or video.title,
        }
        year = (form.get(f"year.{pid}") or "").strip()
        wanted["year"] = _number(year, "Year") if year else None
        changes = {key: value for key, value in wanted.items() if getattr(video, key) != value}
        if changes and meta.apply_changes(db, video, changes):
            changed += 1
    return changed


def _renumber(db, series_id, season):
    """Number a season's episodes 1, 2, 3… in their current order."""
    changed = 0
    ids = episode_ids(db, series_id, season)
    for start in range(0, len(ids), metadata.CHUNK):
        for offset, video in enumerate(loaders.load_videos(db, ids[start : start + metadata.CHUNK])):
            number = start + offset + 1
            if video.episode_no != number and meta.apply_changes(db, video, {"episode_no": number}):
                changed += 1
    return changed


@manage_bp.route("/series/<series:series_id>/edit", methods=["GET", "POST"])
@editor_required
def series_edit(series_id):
    db = get_db()
    series = db.get(Series, series_id)
    if series is None:
        abort(404)
    seasons = seasons_of(db, series.id)
    season = request.values.get("season", type=int)
    if season is None or season not in {s for s, _n in seasons}:
        season = seasons[0][0] if seasons else 0
    here = url_for("manage.series_edit", series_id=series.id, season=season)
    errors = []
    taken = None
    if request.method == "POST":
        action = request.form.get("action")
        db.rollback()
        try:
            with write_transaction() as writing:
                editing = writing.get(Series, series_id)
                if action == "details":
                    _save_details(writing, editing, request.form)
                    message = "Saved the series."
                elif action == "merge":
                    name, moved = _merge(writing, editing, request.form.get("other"))
                    message = f"Moved {moved} video{'' if moved == 1 else 's'} from “{name}” into this series."
                elif action == "merge_rename":
                    # The rename's offer: merge the series that has the title, then take its title.
                    name, moved = _merge(writing, editing, request.form.get("title"))
                    _save_details(writing, editing, request.form)
                    message = f"Moved {moved} video{'' if moved == 1 else 's'} from “{name}” into this series and named it “{editing.title}”."
                elif action == "episodes":
                    changed = _save_episodes(writing, request.form)
                    message = f"Saved {changed} episode{'' if changed == 1 else 's'}."
                elif action == "renumber":
                    changed = _renumber(writing, series_id, season)
                    message = f"Renumbered season {season}: {changed} episode{'' if changed == 1 else 's'} changed."
                else:
                    abort(400)
        except meta.MetadataError as error:
            errors.append(str(error))
            if isinstance(error, TitleTaken):
                taken = error
        else:
            flash(message)
            return redirect(here)
        db = get_db()
        series = db.get(Series, series_id)
        seasons = seasons_of(db, series.id)
    page = page_of(db, lists.series_episodes(series.id, season), limit=EPISODE_PAGE)
    ids = [row[0] for row in page.rows]
    episodes = videos_for(db, ids)
    numbers = {}
    for video in episodes:
        if video.episode_no:
            numbers[video.episode_no] = numbers.get(video.episode_no, 0) + 1
    every = episode_ids(db, series.id)
    shared = shared_values(db, every)
    return render_template(
        "manage/series_edit.html",
        series=series,
        seasons=seasons,
        season=season,
        page=page,
        episodes=episodes,
        values=meta.values_of(db, ids),
        duplicates={n for n, count in numbers.items() if count > 1},
        shared=shared,
        genres=series_genres.names_of(db, series.id),
        columns=meta.table_fields(f for f, _items, _total in shared),
        lookalikes=lookalike_series(db, series),
        total=len(every),
        shared_limit=SHARED_VALUES,
        here=here,
        errors=errors,
        taken=taken,
        form=request.form if errors else None,
    ), (400 if errors else 200)
