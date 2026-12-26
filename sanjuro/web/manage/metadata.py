"""Metadata: the list of videos to fix, the editor for several at once, and value suggestions.

Library editors (`library.edit`) only. The list's filters are in `finder`.
"""

import re
from urllib.parse import urlencode

from flask import abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select
from werkzeug.datastructures import MultiDict

from ... import public_ids
from ...db import get_db, write_transaction
from ...models import FieldValue, LibraryStats, MediaFile, ReviewGroup, Series
from ..util import safe_next
from ...library import edits, finder, genres, lists, meta, review
from ...library import search_index
from ...library.paging import encode_cursor, fetch_page
from ..common import editor_required, manage_bp, page_of, videos_for

LIST_PAGE = 50
# Up to this many videos an edit applies in the request; more run in the background, in batches.
QUICK_LIMIT = 200
MAX_EDIT = 20000
CHUNK = 500
TITLE_ROWS = 200
RAIL_VALUES = 8
RAIL_MORE = 100
SUGGESTIONS = 10
SUGGEST_READ = 40
FILTER_KEYS = ("view", "f", "year", "noyear", "folder", "series", "season", "q", "sort", "scan", "review")


# The list


def rail(db, filters):
    """The filter rail: view totals, the most-used genres, and search boxes for the other fields.

    Totals are counters (`field_values.video_count`, `library_stats`). Every total counts playable videos. Genres are the most used first, a page of
    `ix_field_values_used`, as the Movies page reads them.
    """
    fields = meta.browsable_fields(db)
    kinds = {}
    kind_field = meta.field_by_key(db, meta.KIND_FIELD)
    if kind_field is not None:
        meta.remember_values(db, kind_field.id, meta.KINDS + (meta.IN_SET,))
        for kind in meta.KINDS + (meta.IN_SET,):
            found = meta.find_value(db, kind_field.id, kind)
            kinds[kind] = found.video_count if found is not None else 0
    totals = {
        "all": db.scalar(select(LibraryStats.visible_videos).where(LibraryStats.id == 1)) or 0,
        "movies": kinds.get("movie", 0),
        "episodes": kinds.get("episode", 0),
        "other": kinds.get("video", 0),
        "sets": kinds.get(meta.IN_SET, 0),
    }
    genre = next((f for f in fields if f.key == "genre"), None)
    shown, following = [], None
    if genre is not None:
        # The most used first, a page of `ix_field_values_used`; "More genres" pages on from its cursor.
        after = request.args.get("genres_after")
        page = fetch_page(
            db, genres.most_used(genre.id).also("d.video_count > 0"), after=after, limit=RAIL_VALUES if after is None else RAIL_MORE
        )
        shown = [(value, n) for _id, value, n, _links in page.rows]
        following = page.next_cursor
        # Chosen genres the page doesn't show, by `(field_id, value)`.
        listed = {value.casefold() for value, _n in shown}
        missing = [value for key, value in filters.values if key == "genre" and value.casefold() not in listed]
        meta.remember_values(db, genre.id, missing)
        for value in missing:
            found = meta.find_value(db, genre.id, value)
            if found is not None:
                shown.append((found.value, found.video_count))
    searchable = [f for f in fields if f.key not in (meta.KIND_FIELD, "genre")]
    return {
        "totals": totals,
        "genre": genre,
        "genres": shown,
        "genres_next": following,
        "genres_paged": request.args.get("genres_after") is not None,
        "searchable": searchable,
        "fields": {f.key: f for f in fields},
        "columns": meta.table_fields(fields),
    }


@manage_bp.get("/library/metadata")
@editor_required
def metadata_list():
    db = get_db()
    if request.args.get("view") == "review":
        # Needs review was a view of this list; it's a page of its own now.
        return redirect(url_for("manage.review"))
    filters = finder.parse(db, request.args)
    if request.args.get("field") or "year_from" in request.args or "year_to" in request.args or "series_title" in request.args:
        # A rail search box: fold its value into the canonical URL. Words that name one value ("kurosawa") mean it.
        typed = (request.args.get("field", ""), meta.clean_text(request.args.get("value", "")))
        if typed in filters.values:
            matches = _near_values(db, *typed, limit=2)
            if len(matches) == 1:
                return redirect(url_for("manage.metadata_list", **_replaced(filters, typed, matches[0].value)))
        return redirect(url_for("manage.metadata_list", **filters.args()))
    found = finder.compile_filters(db, filters)
    page = page_of(db, found.listing, limit=LIST_PAGE)
    ids = [row[0] for row in page.rows]
    videos = videos_for(db, ids)
    side = rail(db, filters)
    return render_template(
        "manage/metadata.html",
        review_note=_review_note(db, filters),
        needing=review.needing(db, ids),
        filters=filters,
        page=page,
        videos=videos,
        values=meta.values_of(db, ids),
        total=finder.count(db, found),
        sort_label=finder.sort_label(found, filters),
        fixed_order=found.fixed_order,
        chips=filters.chips(side["fields"]),
        near=_near(db, filters),
        rail=side,
        views=finder.VIEWS,
        sorts=[(name, finder.ORDERS[name].label) for name in finder.SORTS],
        list_query=urlencode(filters.args(), doseq=True),
        last_edit=edits.latest_for(db, g.user.id),
    )


def _review_note(db, filters):
    """What the Needs review group the list is filtered to is, and what to check: the group `finder.parse`
    already read (the session's identity map), and nothing for a folder name, which is decided on its page."""
    if filters.review_id is None:
        return None
    group = db.get(ReviewGroup, filters.review_id)
    if group is None or group.kind == review.FOLDER:
        return None
    heading, hint = review.NOTES[group.kind]
    return {"group": group, "kind": heading, "title": filters.review_label, "hint": hint}


NEAR_VALUES = 8


def _near_values(db, key, value, limit=NEAR_VALUES):
    """Values of the field `key` that the words of `value` find, when no value is exactly `value`."""
    field = meta.fields_by_key(db, [key]).get(key)
    if field is None or meta.find_value(db, field.id, value) is not None:
        return []
    return search_index.field_values_matching(db, field, value, limit)


def _replaced(filters, pair, value):
    return filters.args(f=[f"{k}:{value if (k, v) == pair else v}" for k, v in filters.values])


def _near(db, filters):
    """`[(field, typed, [(value, args)])]` for value filters that name no value: the values their words find."""
    found = []
    for key, typed in filters.values:
        matches = _near_values(db, key, typed)
        if matches:
            found.append((matches[0].field, typed, [(v, _replaced(filters, (key, typed), v.value)) for v in matches]))
    return found


def list_args(query_string):
    """The list's filters from a `list=` query string, as the editor pages carry it."""
    from urllib.parse import parse_qsl

    return MultiDict(parse_qsl(query_string or "", keep_blank_values=False))


def neighbours(db, query_string, video_id):
    """`(previous id, next id)` in the list a video was opened from: its key, then one row each way."""
    if not query_string:
        return None, None
    filters = finder.parse(db, list_args(query_string))
    found = finder.compile_filters(db, filters)
    key = finder.key_of(db, found, video_id)
    if key is None:
        return None, None
    cursor = encode_cursor(key)
    after = fetch_page(db, found.listing, after=cursor, limit=1).rows
    before = fetch_page(db, found.listing, before=cursor, limit=1).rows
    return (before[0][0] if before else None), (after[0][0] if after else None)


# Editing several


class TooMany(Exception):
    pass


def _filter_args(form):
    return MultiDict([(k, v) for k in FILTER_KEYS for v in form.getlist(k)])


def _selected_ids(db, form):
    """The ticked videos, or every video the list's filters match when `all` is set.

    "All" walks the list's index range a page at a time, the same reads as paging through it.
    """
    if form.get("all") == "1":
        found = finder.compile_filters(db, finder.parse(db, _filter_args(form)))
        ids, cursor = [], None
        while True:
            page = fetch_page(db, found.listing, after=cursor, limit=1000)
            ids.extend(row[0] for row in page.rows)
            if len(ids) > MAX_EDIT:
                raise TooMany()
            if page.next_cursor is None:
                return ids
            cursor = page.next_cursor
    ids = list(dict.fromkeys(public_ids.decode_all("video", form.getlist("video_id"))))
    if len(ids) > MAX_EDIT:
        raise TooMany()
    return ids


def values_in_chunks(db, ids):
    """`meta.values_of` for many videos, `CHUNK` primary keys per statement."""
    found = {}
    for start in range(0, len(ids), CHUNK):
        found.update(meta.values_of(db, ids[start : start + CHUNK]))
    return found


def videos_in_chunks(db, ids):
    found = []
    for start in range(0, len(ids), CHUNK):
        found.extend(videos_for(db, ids[start : start + CHUNK]))
    return found


def summarize(db, videos, values):
    """What the selected videos have now, field by field, for the editor."""
    n = len(videos)
    fields = [f for f in meta.all_fields(db) if f.key != meta.KIND_FIELD]
    summary = []
    for f in fields:
        counts = {}
        spelled = {}
        for video in videos:
            for value in values[video.id].get(f.key, []):
                key = value.casefold()
                spelled.setdefault(key, value)
                counts[key] = counts.get(key, 0) + 1
        items = sorted(((spelled[k], c) for k, c in counts.items()), key=lambda p: (-p[1], p[0].casefold()))
        without = sum(1 for video in videos if not values[video.id].get(f.key))
        summary.append({"field": f, "values": items, "without": without, "all": n})
    columns = {
        "kind": _distinct(v.kind for v in videos),
        "year": _distinct(v.year for v in videos),
        "series": _distinct(v.series.title if v.series else None for v in videos),
        "description": _distinct(v.description or None for v in videos),
        "review": len(review.needing(db, [v.id for v in videos])),
    }
    return summary, columns


def _distinct(items):
    found = []
    for item in items:
        if item not in found:
            found.append(item)
    return found


def _split(raw):
    return meta.clean_values((raw or "").split(";"))


TITLE_MODES = {"text": "Find text", "regex": "Find a pattern", "strip_number": "Strip a number at the start"}


def read_change(db, form):
    """The editor's form as a `Change`. Raises `meta.MetadataError` for a bad year, season or pattern."""
    fields = [f for f in meta.all_fields(db) if f.key != meta.KIND_FIELD]
    change = edits.Change()
    for f in fields:
        if f.multi:
            add = meta.clean_values(form.getlist(f"add.{f.key}") + _split(form.get(f"new.{f.key}")))
            removing = meta.clean_values(form.getlist(f"remove.{f.key}"))
            if f.closed:
                # Terms as the list has them: "Sci-Fi" adds Science Fiction; one that's neither is refused.
                found = genres.resolve(db, add, f)
                if found.unmapped:
                    raise meta.MetadataError(
                        f"Not a {f.label.lower()}: {', '.join(term for _key, term in found.unmapped)}. Pick from the list."
                    )
                add = found.names
                removing = genres.resolve(db, removing, f).names
            remove = {v.casefold() for v in removing}
            add = [v for v in add if v.casefold() not in remove]
            if add or remove:
                change.ops[f.key] = {"add": add, "remove": sorted(remove)}
        elif form.get(f"clear.{f.key}"):
            change.ops[f.key] = {"set": []}
        elif meta.clean_text(form.get(f"set.{f.key}", "")):
            change.ops[f.key] = {"set": [meta.clean_text(form.get(f"set.{f.key}"))]}
    kind = form.get("set.kind", "")
    if kind in meta.KINDS:
        change.columns["kind"] = kind
    if form.get("clear.year"):
        change.columns["year"] = None
    elif (form.get("set.year") or "").strip():
        raw = form.get("set.year").strip()
        if not raw.isdigit():
            raise meta.MetadataError("Year must be a whole number.")
        change.columns["year"] = int(raw)
    if form.get("clear.series"):
        change.columns["series"] = ""
    elif meta.clean_text(form.get("set.series", "")):
        # Only episodes are in a series: naming one makes them episodes, unless Kind says otherwise.
        if change.columns.get("kind", "episode") != "episode":
            raise meta.MetadataError("Only episodes are in a series: set Kind to Episode, or leave Series empty.")
        change.columns["series"] = meta.clean_text(form.get("set.series"))
        change.columns["kind"] = "episode"
    if (form.get("set.season_no") or "").strip():
        raw = form.get("set.season_no").strip()
        if not raw.isdigit():
            raise meta.MetadataError("Season must be a whole number.")
        change.columns["season_no"] = int(raw)
    if form.get("replace.description"):
        change.columns["description"] = (form.get("set.description") or "").strip()
    change.reviewed = bool(form.get("reviewed"))
    mode = form.get("title.mode", "")
    find = form.get("title.find", "")
    if mode == "strip_number" or (mode in ("text", "regex") and find):
        if mode == "regex":
            try:
                re.compile(find)
            except re.error as error:
                raise meta.MetadataError(f"That pattern doesn’t work: {error}.") from None
        change.title = {"mode": mode, "find": find, "replace": form.get("title.replace", "")}
    shown = public_ids.decode_all("video", form.getlist("title_rows"))
    kept = set(public_ids.decode_all("video", form.getlist("title_ok")))
    change.skip_titles = [i for i in shown if i not in kept]
    return change


def preview(db, ids, change):
    """What a change would do, without writing: totals per field and each title change."""
    seen = {"videos": 0, "title": [], "columns": {}, "add": {}, "remove": {}, "set": {}, "reviewed": 0, "alike": alike(db, change)}
    for start in range(0, len(ids), CHUNK):
        chunk = ids[start : start + CHUNK]
        videos = videos_for(db, chunk)
        values = meta.values_of(db, chunk)
        needing = review.needing(db, chunk) if change.reviewed else set()
        for video in videos:
            have = values[video.id]
            changes = change.changes_for(video, have)
            reviewing = video.id in needing
            if changes or reviewing:
                seen["videos"] += 1
            seen["reviewed"] += bool(reviewing)
            for key, value in changes.items():
                if key == "title":
                    seen["title"].append((video, video.title, value))
                elif key in meta.COLUMN_KEYS:
                    seen["columns"][key] = seen["columns"].get(key, 0) + 1
                elif "set" in change.ops[key]:
                    seen["set"][key] = seen["set"].get(key, 0) + 1
                else:
                    before = {v.casefold() for v in have.get(key, [])}
                    after = {v.casefold(): v for v in value}
                    for v in after:
                        if v not in before:
                            seen["add"].setdefault(key, {}).setdefault(after[v], 0)
                            seen["add"][key][after[v]] += 1
                    for v in have.get(key, []):
                        if v.casefold() not in after:
                            seen["remove"].setdefault(key, {}).setdefault(v, 0)
                            seen["remove"][key][v] += 1
    return seen


def alike(db, change):
    """New values that look like existing ones spelled differently: `[(field, typed, existing)]`.

    One seek each on `(field_id, value)` and on `ix_field_values_fold`.
    """
    from .values import look_alike

    fields = meta.fields_by_key(db, change.ops)
    found = []
    for key, op in change.ops.items():
        for value in op.get("add", []) + op.get("set", []):
            if key in fields and meta.find_value(db, fields[key].id, value) is None:
                existing = look_alike(db, fields[key], value)
                if existing is not None:
                    found.append((fields[key], value, existing))
    return found


def describe(db, change, n):
    """A change in a few words, for the list's "last edit" note and the progress page."""
    labels = {f.key: f.label for f in meta.all_fields(db)}
    names = {"kind": "kind", "year": "year", "series": "series", "season_no": "season", "description": "description"}
    parts = []
    for key, op in change.ops.items():
        label = labels.get(key, key)
        if "set" in op:
            parts.append(f"{label}: {', '.join(op['set']) or 'cleared'}")
        else:
            bits = [f"+{v}" for v in op.get("add", [])] + [f"−{v}" for v in op.get("remove", [])]
            parts.append(f"{label} {' '.join(bits)}")
    for key, value in change.columns.items():
        parts.append(f"{names[key]}: {value if value not in (None, '') else 'cleared'}" if key != "description" else "description")
    if change.title:
        parts.append("titles")
    if change.reviewed:
        parts.append("reviewed")
    text_ = "; ".join(parts) or "no changes"
    if len(text_) > 160:
        text_ = text_[:157] + "…"
    return f"{text_} · {n:,} video{'' if n == 1 else 's'}"


def _carried(form):
    """The editor's fields, to post again from the review page."""
    skip = {"csrf_token", "action", "title_rows", "title_ok"}
    return [(key, value) for key in form.keys() if key not in skip for value in form.getlist(key)]


@manage_bp.post("/library/metadata/edit")
@editor_required
def metadata_edit():
    """Edit the ticked videos (or all that match): show what they have, review, then apply.

    Up to `QUICK_LIMIT` videos apply in the request; more run in the background (`edits`).
    """
    db = get_db()
    form = request.form
    back = safe_next(form.get("next")) or url_for("manage.metadata_list")
    try:
        ids = _selected_ids(db, form)
    except TooMany:
        flash(f"That’s more than {MAX_EDIT:,} videos. Narrow the list first.")
        return redirect(back)
    if not ids:
        flash("Tick some videos first.")
        return redirect(back)
    errors = []
    action = form.get("action")
    if action in ("apply", "review"):
        try:
            change = read_change(db, form)
            if not change:
                errors.append("Nothing to change yet: add or remove a value, or fill in a field.")
            elif action == "review":
                return render_template(
                    "manage/metadata_review.html",
                    n=len(ids),
                    seen=preview(db, ids, change),
                    change=change,
                    fields={f.key: f for f in meta.all_fields(db)},
                    carried=_carried(form),
                    back=back,
                    title_limit=TITLE_ROWS,
                    quick=len(ids) <= QUICK_LIMIT,
                )
            elif len(ids) > QUICK_LIMIT:
                try:
                    run_id = edits.start(
                        current_app._get_current_object(), g.user.id, ids, change, back, describe(db, change, len(ids))
                    )
                except edits.EditBusy as error:
                    errors.append(str(error))
                else:
                    return redirect(url_for("manage.metadata_run", run_id=run_id))
            else:
                db.rollback()
                with write_transaction() as writing:
                    run_id = edits.record(writing, g.user.id, ids, change, back, describe(writing, change, len(ids)))
                    changed = edits.apply_bulk(writing, ids, change, run_id)
                    edits.finished(writing, run_id, changed)
                flash(f"Updated {changed} of {len(ids)} video{'' if len(ids) == 1 else 's'}. You can undo this from the list.")
                return redirect(back)
        except meta.MetadataError as error:
            errors.append(str(error))
        db = get_db()
    videos = videos_in_chunks(db, ids)
    values = values_in_chunks(db, ids)
    summary, columns = summarize(db, videos, values)
    every = form.get("all") == "1"
    return render_template(
        "manage/metadata_edit.html",
        videos=videos,
        # A whole list is carried by its filters, not by thousands of ids.
        selection=[("all", "1")] + list(_filter_args(form).items(multi=True)) if every else [("video_id", public_ids.encode("video", i)) for i in ids],
        summary=summary,
        columns=columns,
        kinds=meta.KINDS,
        title_modes=TITLE_MODES,
        quick=len(ids) <= QUICK_LIMIT,
        back=back,
        heading=form.get("heading"),
        errors=errors,
        # Back from the review page, or after an error, the editor shows what was entered.
        form=form,
    ), (400 if errors else 200)


@manage_bp.get("/library/metadata/runs/<int:run_id>")
@editor_required
def metadata_run(run_id):
    """A background edit's progress, then its result."""
    run = edits.get(run_id)
    if run is None:
        abort(404)
    return render_template("manage/metadata_run.html", run=run)


@manage_bp.post("/library/metadata/runs/<int:run_id>/undo")
@editor_required
def metadata_undo(run_id):
    """Put back what an edit changed. Later edits to the same fields of those videos are replaced too."""
    get_db().rollback()
    try:
        new_id, background = edits.undo(current_app._get_current_object(), g.user.id, run_id, QUICK_LIMIT)
    except (edits.CannotUndo, edits.EditBusy) as error:
        flash(str(error))
        return redirect(url_for("manage.metadata_run", run_id=run_id))
    if background:
        return redirect(url_for("manage.metadata_run", run_id=new_id))
    run = edits.get(new_id)
    flash(f"Undone: {run.changed} video{'' if run.changed == 1 else 's'} put back.")
    return redirect(safe_next(run.back) or url_for("manage.metadata_list"))


# Suggestions


FOLDER_SEEKS = 200


def subfolders(db, typed):
    """Folders under the part of `typed` up to its last "/", whose name starts with the rest (any case).

    Folders aren't stored, so this walks the unique `media_files.path` index by skipping: each step is one
    seek for the first path after the previous folder, so it reads one row per folder (or per file sitting
    directly in that folder), never every file underneath. At most `FOLDER_SEEKS` steps.
    """
    parent, _, partial = typed.rpartition("/")
    parent = f"{parent}/" if parent else ""
    upper = parent[:-1] + chr(ord("/") + 1) if parent else None
    wanted = partial.casefold()
    found, cursor = [], parent
    for _ in range(FOLDER_SEEKS):
        query = select(MediaFile.path).where(MediaFile.path >= cursor)
        if upper is not None:
            query = query.where(MediaFile.path < upper)
        path = db.scalar(query.order_by(MediaFile.path).limit(1))
        if path is None:
            break
        rest = path[len(parent):]
        name, slash, _file = rest.partition("/")
        if not slash:
            cursor = path + "\x00"  # a file in this folder: step past it
            continue
        if name.casefold().startswith(wanted):
            found.append(f"{parent}{name}/")
            if len(found) >= SUGGESTIONS:
                break
        cursor = f"{parent}{name}" + chr(ord("/") + 1)  # past everything in that folder
    return found


@manage_bp.get("/library/metadata/values")
@editor_required
def metadata_values():
    """Values starting with `q`, most-used first: a prefix range on the unique `(field_id, value)` index, and for
    a field, its values with a word starting with each typed word (the search index); or a prefix range on
    `series.title` for `field=series`. `field=folder` lists subfolders (see `subfolders`)."""
    db = get_db()
    if request.args.get("field") == "folder":
        typed = (request.args.get("q") or "").lstrip("/")
        return jsonify([{"value": folder, "count": None} for folder in subfolders(db, typed)])
    bounds = lists.title_bounds(meta.clean_text(request.args.get("q", "")))
    if not bounds:
        return jsonify([])
    low, high = bounds
    key = request.args.get("field", "")
    if key == "series":
        rows = db.execute(
            select(Series.title, Series.visible_episodes)
            .where(Series.title >= low, Series.title < high)
            .order_by(Series.title)
            .limit(SUGGEST_READ)
        ).all()
    else:
        field = meta.field_by_key(db, key)
        if field is None:
            abort(404)
        rows = db.execute(
            select(FieldValue.value, FieldValue.video_count)
            .where(FieldValue.field_id == field.id, FieldValue.value >= low, FieldValue.value < high)
            .order_by(FieldValue.value)
            .limit(SUGGEST_READ)
        ).all()
        # And values with a word starting with what's typed ("coen" → "Joel and Ethan Coen").
        seen = {value for value, _count in rows}
        rows += [(v.value, v.video_count) for v in search_index.field_values_matching(db, field, low, SUGGEST_READ) if v.value not in seen]
        if key == meta.KIND_FIELD:
            rows = [row for row in rows if row[0] not in meta.INTERNAL_KINDS]
    rows = sorted(rows, key=lambda row: (-row[1], row[0].casefold()))[:SUGGESTIONS]
    return jsonify([{"value": value, "count": count} for value, count in rows])
