"""Genres: a closed list that admins keep, and the mappings every genre written goes through.

The list is the genre field's own values (`fields.closed`): `meta` keeps them when nothing uses them, and
`field_values.video_count` is their use. A genre arrives as a term (typed, fetched, restored, set by an import
rule); folded (`sanjuro.fold`), it's either a genre, a mapped term (`genre_mappings`, becoming the genres in
`genre_mapping_targets`, or nothing: "leave out"), or unmapped. A person can't write an unmapped term; anything
else puts it in `genre_unmapped`, with the records it came on in `genre_waiting`, until an admin maps it.

Changes that touch many records (merging or removing a genre, mapping a term records wait for) run in the
request when they touch at most `BATCH` records, else as a background edit run (`library.edits.start_job`),
walking the records in keyset batches.

Reads:
- resolving terms: `ix_field_values_fold (field_id, fold)` and the `genre_mappings` primary key, `IN (...)`
- the list, most used first: `ix_field_values_used (field_id, video_count, id)`, backwards, a page at a time
- mappings and unmapped terms: their primary keys, a page at a time; a page's targets by `fold IN (...)`
- a genre's videos: its `video_values` range (`ix_video_values_added`); a term's waiting videos: the `genre_waiting` primary key range
"""

from dataclasses import dataclass, field

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..fold import fold
from ..models import (
    FieldValue,
    GenreMapping,
    GenreMappingTarget,
    GenreUnmapped,
    GenreWaiting,
    Video,
    VideoValue,
    utcnow,
)
from . import meta
from .paging import Listing

FIELD = "genre"
BATCH = 200
PAGE = 100


class GenreError(meta.MetadataError):
    pass


def genre_field(db):
    """The genre field, or None in a library without one."""
    found = meta.field_by_key(db, FIELD)
    return found if found is not None and found.closed else None


# Resolving


@dataclass
class Resolved:
    names: list = field(default_factory=list)  # the genres, in the order the terms came
    unmapped: list = field(default_factory=list)  # (fold, term) of terms that are neither


def resolve(db, terms, field_=None):
    """What these terms are as genres: two statements, whatever their number."""
    found = Resolved()
    target = field_ or genre_field(db)
    terms = meta.clean_values(terms)
    if target is None or not terms:
        found.names = terms if target is None else []
        return found
    folds = {}
    for term in terms:
        key = fold(term)
        if key:
            folds.setdefault(key, term)
    if not folds:
        return found
    genres = {
        row.fold: row.value
        for row in db.execute(
            select(FieldValue.fold, FieldValue.value).where(
                FieldValue.field_id == target.id, FieldValue.fold.in_(list(folds))
            )
        )
    }
    rest = [key for key in folds if key not in genres]
    mapped = {}
    if rest:
        for key in db.scalars(select(GenreMapping.fold).where(GenreMapping.fold.in_(rest))):
            mapped[key] = []
        if mapped:
            rows = db.execute(
                select(GenreMappingTarget.fold, FieldValue.value)
                .join(FieldValue, FieldValue.id == GenreMappingTarget.value_id)
                .where(GenreMappingTarget.fold.in_(list(mapped)))
                .order_by(GenreMappingTarget.fold, FieldValue.value)
            )
            for key, value in rows:
                mapped[key].append(value)
    seen = set()
    for key, term in folds.items():
        names = [genres[key]] if key in genres else mapped.get(key)
        if names is None:
            found.unmapped.append((key, term))
            continue
        for name in names:
            if name.casefold() not in seen:
                seen.add(name.casefold())
                found.names.append(name)
    return found


def note_unmapped(db, unmapped, video_id, source, field_=None):
    """Remember terms that came on a video and couldn't be placed, so mapping them later gives it their genres."""
    now = utcnow()
    field_id = (field_ or genre_field(db)).id
    for key, term in unmapped:
        row = db.get(GenreUnmapped, key)
        if row is None:
            row = GenreUnmapped(fold=key, field_id=field_id, term=term, sources=[source], waiting=0, first_seen_at=now)
            db.add(row)
            db.flush()
        elif source not in (row.sources or []):
            row.sources = [*(row.sources or []), source]
        added = db.execute(
            sqlite_insert(GenreWaiting).values(fold=key, video_id=video_id).on_conflict_do_nothing()
        ).rowcount
        row.waiting += added


def forget_waiting(db, video_id):
    """A person set this video's genres: terms it came with no longer apply to it. `ix_genre_waiting_video`."""
    folds = list(db.scalars(select(GenreWaiting.fold).where(GenreWaiting.video_id == video_id)))
    if not folds:
        return
    db.execute(delete(GenreWaiting).where(GenreWaiting.video_id == video_id))
    db.execute(
        update(GenreUnmapped).where(GenreUnmapped.fold.in_(folds)).values(waiting=func.max(GenreUnmapped.waiting - 1, 0))
    )


# Reading the list, the mappings and the unmapped terms


def most_used(field_id):
    """The genres, most used first: `ix_field_values_used`, read backwards."""
    return Listing(
        from_="field_values d",
        where=("d.field_id = :field_id",),
        keys=("d.video_count", "d.id"),
        select=("d.id", "d.value", "d.video_count", "d.link_count"),
        params={"field_id": field_id},
        descending=True,
    )


def mappings(field_id):
    """Mappings by term (folded): `ix_genre_mappings_field (field_id, fold)`."""
    return Listing(
        from_="genre_mappings m", where=("m.field_id = :field_id",), keys=("m.fold",), select=("m.fold", "m.term"),
        params={"field_id": field_id},
    )  # fmt: skip


def unmapped(field_id):
    """Unmapped terms by term (folded): `ix_genre_unmapped_field (field_id, fold)`."""
    return Listing(
        from_="genre_unmapped u", where=("u.field_id = :field_id",), keys=("u.fold",),
        select=("u.fold", "u.term", "u.sources", "u.waiting"), params={"field_id": field_id},
    )  # fmt: skip


def targets_of(db, folds):
    """`{fold: [(value_id, genre)]}` for these mappings: one `fold IN (...)` range of the targets' primary key."""
    found = {key: [] for key in folds}
    if not folds:
        return found
    rows = db.execute(
        select(GenreMappingTarget.fold, FieldValue.id, FieldValue.value)
        .join(FieldValue, FieldValue.id == GenreMappingTarget.value_id)
        .where(GenreMappingTarget.fold.in_(list(folds)))
    )
    for key, value_id, value in rows:
        found[key].append((value_id, value))
    for pairs in found.values():
        pairs.sort(key=lambda pair: pair[1].casefold())
    return found


def has_unmapped(db, field_id):
    """Whether any term waits: one seek on `ix_genre_unmapped_field`."""
    return db.scalar(text("SELECT 1 FROM genre_unmapped WHERE field_id = :f LIMIT 1"), {"f": field_id}) is not None


def genres_by_id(db, field_id, value_ids):
    """`{value_id: FieldValue}` for these ids, if they're genres: primary key `IN (...)`."""
    ids = [i for i in dict.fromkeys(value_ids) if isinstance(i, int)]
    if not ids:
        return {}
    return {
        row.id: row
        for row in db.scalars(select(FieldValue).where(FieldValue.id.in_(ids), FieldValue.field_id == field_id))
    }


# Changing the list and the mappings. Each runs in the caller's write transaction.


def _clean_name(name):
    name = meta.clean_text(name or "")
    if not name or not fold(name):
        raise GenreError("Give the genre a name.")
    if len(name) > meta.MAX_VALUE_LENGTH:
        raise GenreError(f"Names can be at most {meta.MAX_VALUE_LENGTH} characters.")
    return name


def _genre_by_fold(db, field_id, key):
    return db.scalar(select(FieldValue).where(FieldValue.field_id == field_id, FieldValue.fold == key).limit(1))


def add_genre(db, name):
    """Add a genre. A mapping of the same term goes (the genre is what it means now); records waiting for the
    term are returned to give it, as `(fold or None)`. Returns `(FieldValue, waiting fold or None)`."""
    target = genre_field(db)
    name = _clean_name(name)
    key = fold(name)
    if _genre_by_fold(db, target.id, key) is not None:
        raise GenreError(f"“{name}” is already a genre.")
    row = FieldValue(field_id=target.id, value=name, video_count=0, link_count=0)
    db.add(row)
    db.flush()
    db.execute(delete(GenreMapping).where(GenreMapping.fold == key))
    waiting = db.get(GenreUnmapped, key)
    return row, (key if waiting is not None else None)


def set_mapping(db, term, value_ids, user_id=None):
    """Map a term to these genres (none: leave it out). Returns the mapping's fold."""
    target = genre_field(db)
    term = _clean_name(term)
    key = fold(term)
    if _genre_by_fold(db, target.id, key) is not None:
        raise GenreError(f"“{term}” is a genre, so it already means itself.")
    genres = genres_by_id(db, target.id, value_ids)
    if len(genres) != len(set(value_ids)):
        raise GenreError("Pick genres from the list.")
    row = db.get(GenreMapping, key)
    if row is None:
        db.add(GenreMapping(fold=key, field_id=target.id, term=term, updated_at=utcnow(), updated_by=user_id))
        db.flush()
    else:
        row.term, row.updated_at, row.updated_by = term, utcnow(), user_id
        db.execute(delete(GenreMappingTarget).where(GenreMappingTarget.fold == key))
    for value_id in genres:
        db.execute(insert(GenreMappingTarget).values(fold=key, value_id=value_id))
    return key


def delete_mapping(db, key):
    db.execute(delete(GenreMapping).where(GenreMapping.fold == key))


def rename_genre(db, row, name, user_id=None):
    """Rename a genre; the old name becomes a mapping to it. Renaming onto another genre is a merge: returns
    that genre (for `merge`) instead of renaming."""
    name = _clean_name(name)
    if name == row.value:
        return None
    key = fold(name)
    other = _genre_by_fold(db, row.field_id, key)
    if other is not None and other.id != row.id:
        return other
    old = row.value
    row.value = name  # the fold follows (an ORM event)
    db.flush()
    db.execute(delete(GenreMapping).where(GenreMapping.fold == key))
    if fold(old) != key:
        set_mapping(db, old, [row.id], user_id)
    return None


def leave_out(db, key, user_id=None):
    """An unmapped term is left out from now on; the records waiting for it stop waiting."""
    row = db.get(GenreUnmapped, key)
    if row is None:
        raise GenreError("That term isn’t waiting any more.")
    set_mapping(db, row.term, [], user_id)
    db.delete(row)


# Changes to many records: a plan, applied a batch at a time.
#   {"op": "merge", "from": value_id, "into": value_id}  every video with `from` gets `into` instead
#   {"op": "remove", "value": value_id}                   every video loses it, then it goes
#   {"op": "map", "fold": fold}                           records waiting for the term get its genres


def plan_merge(db, row, into, user_id=None):
    """Merge `row` into `into`; its name then maps to `into`. Returns `(plan, records)`."""
    if row.id == into.id:
        raise GenreError("Pick another genre to merge into.")
    # Its name maps to `into` once it's gone (`_finish`); until then it's still a genre.
    return {"op": "merge", "from": row.id, "into": into.id, "name": row.value, "by": user_id}, row.link_count


def plan_remove(db, row):
    return {"op": "remove", "value": row.id, "name": row.value}, row.link_count


def plan_map(db, key, value_ids, user_id=None):
    """Map an unmapped term to these genres and give them to the records waiting for it."""
    row = db.get(GenreUnmapped, key)
    if row is None:
        raise GenreError("That term isn’t waiting any more.")
    set_mapping(db, row.term, value_ids, user_id)
    return {"op": "map", "fold": key, "name": row.term}, row.waiting


def plan_adopt(db, key):
    """Records waiting for a term that's just become a genre get it."""
    row = db.get(GenreUnmapped, key)
    return {"op": "map", "fold": key, "name": row.term}, row.waiting


def _retarget(db, old_id, new_id):
    """Mappings to `old_id` point at `new_id`: `ix_genre_mapping_targets_value`."""
    db.execute(
        text("UPDATE OR IGNORE genre_mapping_targets SET value_id = :new WHERE value_id = :old"),
        {"new": new_id, "old": old_id},
    )
    db.execute(delete(GenreMappingTarget).where(GenreMappingTarget.value_id == old_id))


def describe(plan):
    return {
        "merge": f"Merging the genre “{plan.get('name', '')}”",
        "remove": f"Removing the genre “{plan.get('name', '')}”",
        "map": f"Giving records the genres of “{plan.get('name', '')}”",
    }[plan["op"]]


def apply_batch(db, plan, limit=BATCH):
    """Apply up to `limit` records of a plan. Returns `(records done, records changed, finished)`.

    Each video's genres change through `meta` (counters stay right); a video whose genres a person
    set since keeps them.
    """
    target = genre_field(db)
    op = plan["op"]
    if op == "map":
        key = plan["fold"]
        video_ids = list(
            db.scalars(select(GenreWaiting.video_id).where(GenreWaiting.fold == key).order_by(GenreWaiting.video_id).limit(limit))
        )
        add = [value for _id, value in targets_of(db, [key])[key]]
        if not add and db.get(GenreMapping, key) is None:
            # The term has become a genre itself (Add as a genre).
            adopted = _genre_by_fold(db, target.id, key)
            add = [adopted.value] if adopted is not None else []
    else:
        value_id = plan["from"] if op == "merge" else plan["value"]
        video_ids = list(
            db.scalars(
                select(VideoValue.video_id)
                .where(VideoValue.value_id == value_id)
                .order_by(VideoValue.visible, VideoValue.video_id)
                .limit(limit)
            )
        )
        gone = db.get(FieldValue, value_id)
        into = db.get(FieldValue, plan["into"]) if op == "merge" else None
    changed = 0
    if video_ids:
        current = meta.values_of(db, video_ids)
        videos = {v.id: v for v in db.scalars(select(Video).where(Video.id.in_(video_ids)))}
        for video_id in video_ids:
            video = videos.get(video_id)
            if video is None:
                continue
            have = current[video_id].get(target.key, [])
            if op == "map":
                wanted = have + [name for name in add if name.casefold() not in {h.casefold() for h in have}]
            else:
                wanted = [name for name in have if name.casefold() != gone.value.casefold()]
                if into is not None and into.value.casefold() not in {w.casefold() for w in wanted}:
                    wanted.append(into.value)
            changed += bool(meta.apply_changes(db, video, {target.key: wanted}, source="genres"))
        if op == "map":
            db.execute(delete(GenreWaiting).where(GenreWaiting.fold == key, GenreWaiting.video_id.in_(video_ids)))
            db.execute(
                update(GenreUnmapped)
                .where(GenreUnmapped.fold == key)
                .values(waiting=func.max(GenreUnmapped.waiting - len(video_ids), 0))
            )
    if len(video_ids) < limit:
        _finish(db, plan)
        return len(video_ids), changed, True
    return len(video_ids), changed, False


def _finish(db, plan):
    op = plan["op"]
    if op == "map":
        db.execute(delete(GenreUnmapped).where(GenreUnmapped.fold == plan["fold"]))
        return
    value_id = plan["from"] if op == "merge" else plan["value"]
    if op == "remove":
        # Mappings left with no genre go, so a provider's term comes back to Unmapped for someone to decide.
        folds = list(db.scalars(select(GenreMappingTarget.fold).where(GenreMappingTarget.value_id == value_id)))
        db.execute(delete(GenreMappingTarget).where(GenreMappingTarget.value_id == value_id))
        if folds:
            left = set(
                db.scalars(select(GenreMappingTarget.fold).where(GenreMappingTarget.fold.in_(folds)))
            )
            orphans = [key for key in folds if key not in left]
            if orphans:
                db.execute(delete(GenreMapping).where(GenreMapping.fold.in_(orphans)))
    else:
        _retarget(db, value_id, plan["into"])
    db.execute(delete(FieldValue).where(FieldValue.id == value_id))
    if op == "merge":
        into = db.get(FieldValue, plan["into"])
        if into is not None and fold(plan["name"]) != into.fold:
            set_mapping(db, plan["name"], [into.id], plan.get("by"))


def run(app, user_id, plan, records, back):
    """Apply a plan: in this request when it touches at most `BATCH` records, else in the background.

    Returns `(changed, None)` when it ran here, `(None, run id)` when it was started. Raises `edits.EditBusy`.
    """
    from . import edits  # edits reads metadata through meta, which imports this module

    if records <= BATCH:
        from ..db import write_transaction

        with write_transaction() as db:
            done, changed, finished = apply_batch(db, plan, BATCH + 1)
            while not finished:
                _done, more, finished = apply_batch(db, plan, BATCH + 1)
                changed += more
        return changed, None
    run_id = edits.start_job("genre", user_id, describe(plan), {"genre": plan}, records, back)
    return None, run_id


# The chips a genre picker shows


@dataclass
class Chips:
    rows: list  # (value_id, name, video_count), most used first
    next_cursor: str | None
    extra: list  # (value_id, name) of chosen genres not among `rows`


def chips(db, field_, *, after=None, chosen_names=(), chosen_ids=(), limit=None):
    """A page of genres for a picker, most used first, plus the chosen ones that page doesn't show.

    One range of `ix_field_values_used`; the chosen ones not on it by `(field_id, value) IN (...)` or by
    primary key."""
    from .paging import fetch_page

    page = fetch_page(db, most_used(field_.id), after=after, limit=limit or PAGE)
    rows = [(value_id, name, count) for value_id, name, count, _links in page.rows]
    shown_ids = {row[0] for row in rows}
    shown_names = {row[1].casefold() for row in rows}
    extra = []
    names = [name for name in chosen_names if name.casefold() not in shown_names]
    if names:
        extra += db.execute(
            select(FieldValue.id, FieldValue.value).where(FieldValue.field_id == field_.id, FieldValue.value.in_(names))
        ).all()
    ids = [i for i in chosen_ids if i not in shown_ids]
    if ids:
        extra += [(row.id, row.value) for row in genres_by_id(db, field_.id, ids).values()]
    extra.sort(key=lambda pair: pair[1].casefold())
    return Chips(rows=rows, next_cursor=page.next_cursor, extra=[tuple(pair) for pair in extra])
