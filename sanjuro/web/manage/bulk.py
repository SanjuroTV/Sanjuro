"""Editing several videos at once from Library → Metadata, and Re-suggest from path."""

from flask import abort, flash, redirect, render_template, request, url_for

from ... import public_ids
from ...db import get_db, write_transaction
from ...library import loaders, meta, review
from ...library.suggest import suggest
from ..common import editor_required, manage_bp, video_values, videos_for
from .shared import Invalid, int_or_none


@manage_bp.get("/library/manage")
@editor_required
def manage():
    """The old Edit videos page: its scopes become the Metadata list's filters."""
    scope = request.args.get("scope", "all")
    kind, _, rest = scope.partition(":")
    args = {}
    if kind == "folder" and rest.strip("/"):
        args["folder"] = rest
    elif kind == "series" and rest:
        args["series"] = rest
    elif kind == "review":
        args["view"] = "review"
    elif kind == "field" and ":" in rest:
        args["f"] = rest
    elif kind not in ("all", "collection"):
        abort(404)
    if request.args.get("q"):
        args["q"] = request.args["q"]
    return redirect(url_for("manage.metadata_list", **args))


def bulk_changes(db, form):
    """`changes` for `meta.apply_changes`, or a collection id, from the bulk form."""
    action = form.get("action")
    value = form.get("value", "")
    if action == "set":
        column = form.get("column")
        if column == "kind":
            return {"kind": value.strip()}
        if column == "series":
            # Only episodes are in a series: naming one makes them episodes.
            return {"series": value, "kind": "episode"} if meta.clean_text(value) else {"series": ""}
        if column in ("season_no", "episode_no"):
            return {column: int_or_none(value, "Number") or 0}
        if column == "year":
            return {"year": int_or_none(value, "Year")}
        raise Invalid("Pick what to set.")
    if action in ("field_set", "field_add", "field_remove"):
        field = meta.field_by_key(db, form.get("field", ""))
        if field is None or field.key == meta.KIND_FIELD:
            raise Invalid("Pick a field.")
        return {"field": field, "values": [v for v in value.split(";")]}
    raise Invalid("Pick an action.")


@manage_bp.post("/library/manage")
@editor_required
def manage_apply():
    ids = public_ids.decode_all("video", request.form.getlist("video_id"))
    back = request.form.get("next") or url_for("manage.manage")
    action = request.form.get("action")
    if not ids:
        flash("Tick some videos first.")
        return redirect(back)
    if action == "resuggest":
        return resuggest_preview(ids, back)
    if action == "link":
        return redirect(url_for("manage.link_pick", video=request.form.getlist("video_id"), next=back))
    db = get_db()
    db.rollback()
    try:
        with write_transaction() as db:
            videos = loaders.load_videos(db, ids)
            if action == "reviewed":
                review.clear(db, ids)
            else:
                changes = bulk_changes(db, request.form)
                for video in videos:
                    if "field" in changes:
                        field, values = changes["field"], changes["values"]
                        if request.form["action"] == "field_add":
                            meta.add_values(db, video, field, values)
                        elif request.form["action"] == "field_remove":
                            meta.remove_values(db, video, field, values)
                        else:
                            meta.set_field(db, video, field, values)
                    else:
                        meta.apply_changes(db, video, changes)
    except (Invalid, meta.MetadataError) as error:
        flash(str(error))
        return redirect(back)
    flash(f"Updated {len(ids)} videos.")
    return redirect(back)


def suggested_changes(db, video, values):
    """What re-suggesting from the path would change: `(changes, rows)` with rows for display."""
    suggestion = suggest(db, video.file.path, video.duration_s)
    current = {
        "title": video.title,
        "kind": video.kind,
        "year": video.year,
        "series": video.series.title if video.series else "",
        "season_no": video.season_no,
        "episode_no": video.episode_no,
    }
    wanted = {
        "title": suggestion.title,
        "kind": suggestion.kind,
        "year": suggestion.year,
        "series": suggestion.series or "",
        "season_no": suggestion.season_no,
        "episode_no": suggestion.episode_no,
    }
    changes, rows = {}, []
    for key, new in wanted.items():
        old = current[key]
        if (old.casefold() if isinstance(old, str) else old) != (new.casefold() if isinstance(new, str) else new):
            changes[key] = new
            rows.append((key, old, new))
    for key, new_values in suggestion.values.items():
        old_values = values.get(key, [])
        if sorted(v.casefold() for v in old_values) != sorted(v.casefold() for v in new_values):
            changes[key] = new_values
            rows.append((key, "; ".join(old_values), "; ".join(new_values)))
    return changes, rows, suggestion


def resuggest_preview(ids, back):
    db = get_db()
    videos = videos_for(db, ids)
    values = video_values(db, videos)
    previews = []
    for video in videos:
        _changes, rows, _suggestion = suggested_changes(db, video, values[video.id])
        if rows:
            previews.append((video, rows))
    return render_template("manage/resuggest.html", previews=previews, ids=ids, back=back)


@manage_bp.post("/library/resuggest")
@editor_required
def resuggest_apply():
    ids = public_ids.decode_all("video", request.form.getlist("video_id"))
    back = request.form.get("next") or url_for("manage.manage")
    get_db().rollback()
    try:
        with write_transaction() as db:
            videos = loaders.load_videos(db, ids)
            values = meta.values_of(db, ids)
            for video in videos:
                changes, _rows, suggestion = suggested_changes(db, video, values[video.id])
                meta.apply_changes(db, video, changes)
                # What the new suggestion leaves to decide replaces what the old one left.
                review.clear(db, [video.id], kinds=(review.FOLDER, review.SERIES))
                review.flag_suggestion(db, video, suggestion)
    except meta.MetadataError as error:
        flash(str(error))
        return redirect(back)
    flash(f"Re-suggested {len(ids)} videos.")
    return redirect(back)
