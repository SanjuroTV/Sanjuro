"""A field's values: list them, spot look-alikes and combined names, and rename, merge, split or remove them.

Library editors only, from Fields → a field's values. Every change goes through each video that has
the value, hidden ones too (its `video_values` range), so the counters stay right.

Reads:
- a field's values in order: the unique `(field_id, value)` index, a page at a time
- look-alikes: `ix_field_values_fold (field_id, fold)`, grouped in index order, then the groups' rows
- combined names: the field's values read once, a page at a time, and checked here
"""

import re

from flask import abort, flash, make_response, redirect, render_template, request, url_for
from sqlalchemy import func, select, text

from ...db import get_db, write_transaction
from ...models import Field, FieldValue, VideoValue
from ...library import genres, lists, loaders, meta
from ...fold import fold
from ...library.paging import Listing, decode_cursor, fetch_page
from ..common import editor_required, fragment_page, fragment_response, manage_bp, page_of, wants_fragment

VALUES_PAGE = 100
LOOKALIKE_GROUPS = 50
SPLIT_CANDIDATES = 50
# "A & B", "A and B", "A, B", "A / B", "A; B": a name that's probably several.
SEPARATORS = re.compile(r"\s*(?:&|,|;|/|\band\b)\s*", re.IGNORECASE)


def field_values(field_id, prefix=None):
    """A field's values by name: the unique `(field_id, value)` index, optionally from a prefix."""
    listing = Listing(
        from_="field_values d",
        where=("d.field_id = :field_id",),
        keys=("d.value", "d.id"),
        select=("d.id", "d.value", "d.video_count", "d.link_count"),
        params={"field_id": field_id},
    )
    bounds = lists.title_bounds(prefix) if prefix else None
    if bounds:
        listing = listing.also("d.value >= :lo AND d.value < :hi", lo=bounds[0], hi=bounds[1])
    return listing


def lookalikes(db, field_id):
    """`[[FieldValue, …]]`: groups of values that fold to the same name, biggest first."""
    folds = [
        f
        for (f,) in db.execute(
            text(
                "SELECT fold FROM field_values WHERE field_id = :field_id "
                "GROUP BY fold HAVING count(*) > 1 ORDER BY fold LIMIT :limit"
            ),
            {"field_id": field_id, "limit": LOOKALIKE_GROUPS},
        )
    ]
    if not folds:
        return []
    groups = {}
    for row in db.scalars(select(FieldValue).where(FieldValue.field_id == field_id, FieldValue.fold.in_(folds))):
        groups.setdefault(row.fold, []).append(row)
    found = [sorted(rows, key=lambda r: (-r.video_count, r.value.casefold())) for rows in groups.values()]
    return sorted(found, key=lambda rows: -sum(r.video_count for r in rows))


def split_parts(value):
    parts = meta.clean_values(SEPARATORS.split(value))
    return parts if len(parts) > 1 else None


def combined(db, field_id):
    """`[(FieldValue, [parts])]`: values that look like several names, most used first."""
    found, cursor = [], None
    while True:
        page = fetch_page(db, field_values(field_id), after=cursor, limit=500)
        for value_id, value, count, _links in page.rows:
            parts = split_parts(value)
            if parts:
                found.append((value_id, value, count, parts))
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    found.sort(key=lambda row: (-row[2], row[1].casefold()))
    return found[:SPLIT_CANDIDATES]


def look_alike(db, field, value):
    """An existing value of the field that folds like `value` but is spelled differently, or None."""
    folded = fold(value)
    if not folded:
        return None
    row = db.scalar(select(FieldValue).where(FieldValue.field_id == field.id, FieldValue.fold == folded).limit(1))
    return row if row is not None and row.value != value else None


def replace_value(db, field, row, new_values):
    """Put `new_values` where `row` is, on every video that has it. Returns how many videos changed."""
    video_ids = list(db.scalars(select(VideoValue.video_id).where(VideoValue.value_id == row.id)))
    old = row.value.casefold()
    changed = 0
    for start in range(0, len(video_ids), 500):
        chunk = video_ids[start : start + 500]
        current = meta.values_of(db, chunk)
        for video in loaders.load_videos(db, chunk):
            have = current[video.id].get(field.key, [])
            wanted = []
            for value in have:
                wanted.extend(new_values if value.casefold() == old else [value])
            if meta.apply_changes(db, video, {field.key: wanted}):
                changed += 1
    return changed


def rename(db, field, row, name):
    """Rename a value; if another value already has that name, merge into it."""
    name = meta.clean_text(name)
    if not name:
        raise meta.MetadataError("Give the value a name.")
    if name == row.value:
        return "same", 0
    other = db.scalar(select(FieldValue).where(FieldValue.field_id == field.id, FieldValue.value == name, FieldValue.id != row.id))
    if other is None:
        row.value = name  # the fold follows (an ORM event)
        return "renamed", row.link_count
    return "merged", replace_value(db, field, row, [other.value])


def _field_or_404(db, field_id):
    field = db.get(Field, field_id)
    if field is None or field.key == meta.KIND_FIELD:
        abort(404)
    return field


@manage_bp.route("/library/fields/<int:field_id>/values", methods=["GET", "POST"])
@editor_required
def field_values_page(field_id):
    db = get_db()
    field = _field_or_404(db, field_id)
    if field.closed:
        # Genres are a list kept, with their mappings, in Library → Fields → Genres.
        return redirect(url_for("manage.genres_page"))
    q = meta.clean_text(request.args.get("q", ""))
    if request.method == "POST":
        form = request.form
        action = form.get("action")
        back = url_for("manage.field_values_page", field_id=field_id, q=q or None)
        db.rollback()
        try:
            with write_transaction() as writing:
                editing = writing.get(Field, field_id)
                if action == "several":
                    editing.multi = True
                    message = f"{editing.label} can hold several values now."
                else:
                    row = writing.get(FieldValue, form.get("value_id", type=int) or 0)
                    if row is None or row.field_id != field_id:
                        abort(404)
                    name = row.value
                    if action == "rename":
                        how, count = rename(writing, editing, row, form.get("name", ""))
                        message = {
                            "same": "Nothing changed.",
                            "renamed": f"Renamed “{name}” to “{meta.clean_text(form.get('name', ''))}”.",
                            "merged": f"Merged “{name}” into “{meta.clean_text(form.get('name', ''))}” on {count} record{'' if count == 1 else 's'}.",
                        }[how]
                    elif action == "split":
                        if not editing.multi:
                            raise meta.MetadataError(f"{editing.label} holds one value; allow several first.")
                        parts = meta.clean_values((form.get("parts") or "").split(";"))
                        if len(parts) < 2:
                            raise meta.MetadataError("Split into at least two names, separated by “;”.")
                        count = replace_value(writing, editing, row, parts)
                        message = f"Split “{name}” into {', '.join(parts)} on {count} record{'' if count == 1 else 's'}."
                    elif action == "remove":
                        count = replace_value(writing, editing, row, [])
                        message = f"Removed “{name}” from {count} record{'' if count == 1 else 's'}."
                    else:
                        abort(400)
        except meta.MetadataError as error:
            flash(str(error))
        else:
            flash(message)
        return redirect(back)
    listing = field_values(field.id, q or None)
    if wants_fragment():
        page = fragment_page(db, listing, limit=VALUES_PAGE)
        return fragment_response(render_template("manage/_field_value_rows.html", field=field, rows=page.rows), page)
    page = page_of(db, listing, limit=VALUES_PAGE)
    return render_template(
        "manage/field_values.html",
        field=field,
        q=q,
        page=page,
        rows=[(value_id, value, count, links) for value_id, value, count, links in page.rows],
        lookalikes=lookalikes(db, field.id) if not q and not request.args.get("after") and not request.args.get("before") else [],
        combined=combined(db, field.id) if field.multi and not q and not request.args.get("after") and not request.args.get("before") else [],
        total=db.scalar(select(func.count()).select_from(FieldValue).where(FieldValue.field_id == field.id)),
    )


@manage_bp.get("/library/genres/chips")
@editor_required
def genre_chips():
    """The next page of a genre picker's chips (genres.js), most used first: `ix_field_values_used`."""
    db = get_db()
    field = genres.genre_field(db)
    by = "id" if request.args.get("by") == "id" else "name"
    name = request.args.get("name", "")
    if field is None or not name or decode_cursor(request.args.get("after"), 2) is None:
        abort(404)
    found = genres.chips(db, field, after=request.args.get("after"))
    response = make_response(render_template("manage/_more_genre_chips.html", rows=found.rows, name=name, by=by))
    if found.next_cursor:
        response.headers["X-Next-Cursor"] = found.next_cursor
    return response
