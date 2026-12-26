"""Import rules: values a scan gives the videos under a folder, and applying a rule to the videos already there."""

import hashlib

from flask import abort, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

from ...db import get_db, write_transaction
from ...library import lists, meta
from ...library.paging import fetch_page
from ...library.suggest import glob_matches, glob_prefix, validate_sets
from ...models import ImportRule
from ..common import editor_required, manage_bp, video_values, videos_for
from .shared import RANGE_PAGE, Invalid, int_or_none


@manage_bp.get("/library/rules")
@editor_required
def import_rules():
    db = get_db()
    found = sorted(db.scalars(select(ImportRule)), key=lambda r: (r.prefix, r.priority, r.id))
    return render_template("manage/rules.html", rules=found)


def _rule_form(rule, errors=()):
    db = get_db()
    return render_template(
        "manage/rule_form.html",
        rule=rule,
        fields=[f for f in meta.all_fields(db) if f.key != meta.KIND_FIELD],
        kinds=meta.KINDS,
        errors=errors,
        form=request.form if errors else None,
    ), (400 if errors else 200)


def _rule_from_form(db, rule, form):
    errors = []
    glob = (form.get("glob") or "").strip()
    prefix = glob_prefix(glob)
    if prefix is None:
        errors.append("The pattern must start with a folder name, like Anime/** or Shows/*/Season*/**.")
    sets = {}
    if form.get("kind"):
        sets["kind"] = form["kind"]
    if meta.clean_text(form.get("series", "")):
        sets["series"] = form["series"]
    try:
        if form.get("year", "").strip():
            sets["year"] = int_or_none(form["year"], "Year")
        if form.get("season_no", "").strip():
            sets["season_no"] = int_or_none(form["season_no"], "Season")
    except Invalid as invalid:
        errors.extend(invalid.errors)
    for key, raw in form.items():
        if key.startswith("field_") and raw.strip():
            sets[key.removeprefix("field_")] = raw.split(";")
    try:
        sets = validate_sets(db, sets)
    except meta.MetadataError as error:
        errors.append(str(error))
    rule.glob = glob
    rule.prefix = prefix or ""
    rule.sets = sets
    rule.priority = form.get("priority", type=int) or 0
    return errors


@manage_bp.route("/library/rules/new", methods=["GET", "POST"])
@manage_bp.route("/library/rules/<int:rule_id>", methods=["GET", "POST"])
@editor_required
def import_rule_edit(rule_id=None):
    db = get_db()
    rule = db.get(ImportRule, rule_id) if rule_id else None
    if rule_id and rule is None:
        abort(404)
    if request.method == "GET":
        return _rule_form(rule)
    db.rollback()
    try:
        with write_transaction() as db:
            target = db.get(ImportRule, rule_id) if rule_id else ImportRule(created_by=g.user.id)
            errors = _rule_from_form(db, target, request.form)
            if errors:
                raise Invalid(errors)
            if rule_id is None:
                db.add(target)
            db.flush()
            saved_id = target.id
    except Invalid as invalid:
        return _rule_form(rule, invalid.errors)
    flash("Saved the import rule. It applies to new files; use “Apply to existing” for files already imported.")
    return redirect(url_for("manage.import_rule_apply", rule_id=saved_id))


@manage_bp.post("/library/rules/<int:rule_id>/delete")
@editor_required
def import_rule_delete(rule_id):
    get_db().rollback()
    with write_transaction() as db:
        rule = db.get(ImportRule, rule_id)
        if rule is None:
            abort(404)
        db.delete(rule)
    flash("Deleted the import rule.")
    return redirect(url_for("manage.import_rules"))


def rule_changes(db, rule):
    """`[(video, changes, rows)]` for imported videos the rule matches: one `path` range read."""
    listing = lists.folder(rule.prefix)
    ids, cursor = [], None
    while True:
        page = fetch_page(db, listing, after=cursor, limit=RANGE_PAGE)
        ids += [row[0] for row in page.rows]
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    videos = [v for v in videos_for(db, ids) if glob_matches(rule.glob, v.file.path)]
    values = video_values(db, videos)
    multi = {k for k, f in meta.fields_by_key(db, rule.sets).items() if f.multi}
    result = []
    for video in videos:
        changes, rows = {}, []
        for key, wanted in rule.sets.items():
            if key in ("kind", "year", "season_no"):
                old = getattr(video, key)
                if old != wanted:
                    changes[key] = wanted
                    rows.append((key, old, wanted))
            elif key == "series":
                old = video.series.title if video.series else ""
                if old.casefold() != wanted.casefold():
                    changes["series"] = wanted
                    if video.kind != "episode":
                        changes["kind"] = "episode"
                    rows.append((key, old, wanted))
            else:
                old_values = values[video.id].get(key, [])
                new_values = meta.clean_values(old_values + wanted) if key in multi else wanted[:1]
                if sorted(v.casefold() for v in old_values) != sorted(v.casefold() for v in new_values):
                    changes[key] = new_values
                    rows.append((key, "; ".join(old_values), "; ".join(new_values)))
        if changes:
            result.append((video, changes, rows))
    return result


def _digest(changes):
    return hashlib.sha256(repr([(v.id, sorted(c.items(), key=str)) for v, c, _r in changes]).encode()).hexdigest()


@manage_bp.route("/library/rules/<int:rule_id>/apply", methods=["GET", "POST"])
@editor_required
def import_rule_apply(rule_id):
    db = get_db()
    rule = db.get(ImportRule, rule_id)
    if rule is None:
        abort(404)
    if request.method == "GET":
        changes = rule_changes(db, rule)
        return render_template("manage/rule_apply.html", rule=rule, changes=changes, digest=_digest(changes))
    db.rollback()
    with write_transaction() as db:
        rule = db.get(ImportRule, rule_id)
        changes = rule_changes(db, rule)
        if _digest(changes) != request.form.get("digest"):
            stale = True
        else:
            stale = False
            for video, wanted, _rows in changes:
                meta.apply_changes(db, video, wanted, source="rule")
    if stale:
        flash("The library changed since the preview. Check the changes again.")
        return redirect(url_for("manage.import_rule_apply", rule_id=rule_id))
    flash(f"Applied the rule to {len(changes)} videos.")
    return redirect(url_for("manage.import_rules"))
