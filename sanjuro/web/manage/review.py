"""Needs review: what scans couldn't decide, as groups (`library.review`). Folder names are decided here; every
other group is checked in Metadata, filtered to it, and marked reviewed there or here."""

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

from ...db import get_db, write_transaction
from ...library import loaders, meta, review as groups
from ...library.suggest import validate_sets
from ...models import ImportRule, ReviewGroup
from ..common import editor_required, manage_bp, wants_fragment
from ..util import safe_next
from .shared import Invalid


# Groups a section lists at a time; Show more adds as many again.
PAGE = 10
# Sections' sizes are counted up to this many, then shown as "100+".
COUNT_CAP = 100
SECTIONS = {"folders": groups.FOLDER, "series": groups.SERIES}


def _cursor(raw):
    """`videos.group_id` from the URL: the last group's `(videos, id)`, for the next page. None when absent or malformed."""
    videos, _, group_id = (raw or "").partition(".")
    return (int(videos), int(group_id)) if videos.isdigit() and group_id.isdigit() else None


def _section(db, part, size=None):
    """A section's groups from the URL's cursor for it: `{groups, next, shown, size}`. `shown` counts the groups
    listed before these and these, for Show more's "10 of 23". `size` is how many: a page, or one to take the
    place of a row just settled."""
    kind = SECTIONS[part]
    size = size or PAGE
    found = groups.section(db, kind, after=_cursor(request.args.get(part)), limit=size + 1)
    following = f"{found[size - 1].videos}.{found[size - 1].id}" if len(found) > size else None
    found = found[:size]
    before = (request.args.get("shown", type=int) or 0) if request.args.get(part) else 0
    return {
        "part": part,
        "groups": found,
        "next": following,
        "shown": before + len(found),
        "size": groups.section_size(db, kind, COUNT_CAP),
    }


def _folders(section):
    section["rows"] = [{"group": f} for f in section["groups"]]
    return section


@manage_bp.get("/library/review")
@editor_required
def review():
    db = get_db()
    fields = [f for f in meta.all_fields(db) if f.key != meta.KIND_FIELD]
    part = request.args.get("part")
    if wants_fragment() and part in SECTIONS:
        # Show more: the section's next rows, and the next Show more. `?one=1`: the next row alone, for the one
        # the page just settled.
        section = _section(db, part, 1 if request.args.get("one") else None)
        if part == "folders":
            return render_template("manage/_review_folders.html", section=_folders(section), fields=fields, cap=COUNT_CAP)
        return render_template(
            "manage/_review_series.html", section=section, titles=groups.series_titles(db, section["groups"]), cap=COUNT_CAP
        )
    folders = _folders(_section(db, "folders"))
    series = _section(db, "series")
    return render_template(
        "manage/review.html",
        folders=folders,
        series=series,
        titles=groups.series_titles(db, series["groups"]),
        checks=[found for kind in groups.CHECKS for found in groups.section(db, kind, limit=1)],
        notes=groups.NOTES,
        cap=COUNT_CAP,
        fields=fields,
    )


def _group(db, group_id):
    group = db.get(ReviewGroup, group_id)
    if group is None:
        abort(404)
    return group


@manage_bp.post("/library/review/<int:group_id>/decide")
@editor_required
def review_decide(group_id):
    """A folder name decided: its field value or series goes on every video of the group, the group goes, and
    with Do the same for new files an import rule is made for the folder."""
    # Ignore and Apply are `action`. The choice is its own field, so a selected radio is not submitted as the
    # button: Ignore stays Ignore even when a choice is selected.
    action = request.form.get("action", "")
    if action == "ignore":
        kind, target = "ignore", ""
    else:
        kind, _, target = request.form.get("choice", "").partition(":")
    make_rule = bool(request.form.get("make_rule"))
    back = url_for("manage.review")
    get_db().rollback()
    try:
        with write_transaction() as db:
            group = _group(db, group_id)
            if group.kind != groups.FOLDER:
                abort(400)
            name, folder = group.name, group.folder
            # Every video of the group, hidden ones too: the primary-key range, then the videos by primary key.
            video_ids = groups.clear_group(db, group.id)
            sets = None
            if kind == "field":
                field = meta.field_by_key(db, target)
                if field is None or field.key == meta.KIND_FIELD:
                    raise Invalid("Pick a field.")
                for start in range(0, len(video_ids), groups.CHUNK):
                    for video in loaders.load_videos(db, video_ids[start : start + groups.CHUNK]):
                        meta.add_values(db, video, field, [name])
                sets = {field.key: [name]}
            elif kind == "series":
                for start in range(0, len(video_ids), groups.CHUNK):
                    for video in loaders.load_videos(db, video_ids[start : start + groups.CHUNK]):
                        meta.apply_changes(db, video, {"series": name, "kind": "episode", "season_no": video.season_no or 1})
                sets = {"series": name}
            elif kind != "ignore":
                raise Invalid("Pick what it is.")
            if make_rule and sets is not None:
                db.add(
                    ImportRule(
                        glob=folder + "**", prefix=folder, sets=validate_sets(db, sets), priority=0, created_by=g.user.id
                    )
                )
    except (Invalid, meta.MetadataError) as error:
        return _done(back, str(error), failed=True)
    return _done(back, f"Updated {len(video_ids):,} video{'' if len(video_ids) == 1 else 's'} for “{name}”.")


@manage_bp.post("/library/review/<int:group_id>/reviewed")
@editor_required
def review_done(group_id):
    """Mark a whole group reviewed: its videos leave it, and it goes."""
    back = safe_next(request.form.get("next")) or url_for("manage.review")
    get_db().rollback()
    with write_transaction() as db:
        group = _group(db, group_id)
        what = groups.label(group, groups.series_titles(db, [group]))
        video_ids = groups.clear_group(db, group.id)
    return _done(back, f"Marked {len(video_ids):,} video{'' if len(video_ids) == 1 else 's'} reviewed: {what}.")


def _done(back, message, failed=False):
    """The page's script (`X-Fragment`) takes the outcome as JSON and folds the row away; a plain post goes back
    with the message flashed."""
    if wants_fragment():
        return jsonify({"message": message}), (400 if failed else 200)
    flash(message)
    return redirect(back)
