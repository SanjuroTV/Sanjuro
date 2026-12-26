"""Fields: adding, changing and deleting the fields videos can have. A field's values are in `values`."""

import re

from flask import abort, flash, redirect, render_template, request, url_for

from ...db import get_db, write_transaction
from ...library import meta
from ...models import Field
from ..common import editor_required, manage_bp
from .shared import Invalid


FIELD_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")


@manage_bp.get("/library/fields")
@editor_required
def fields():
    return _page(get_db())


def _page(db, errors=(), form=None):
    return render_template(
        "manage/fields.html", fields=meta.all_fields(db), table_columns=meta.TABLE_COLUMNS, can_delete=meta.can_delete_field,
        errors=list(errors), form=form,
    )  # fmt: skip


def _field_from_form(field, form, *, creating):
    errors = []
    label = meta.clean_text(form.get("label", ""))
    if not label or len(label) > 64:
        errors.append("Labels need 1 to 64 characters.")
    if creating:
        key = (form.get("key") or "").strip().lower()
        if not FIELD_KEY.match(key):
            errors.append("Keys start with a letter and use only a–z, 0–9 and _ (up to 32).")
        elif key in meta.RESERVED_KEYS:
            errors.append(f"“{key}” is reserved.")
        field.key = key
        field.multi = bool(form.get("multi"))
        field.system = False
    field.label = label
    field.browsable = bool(form.get("browsable"))
    return errors


@manage_bp.post("/library/fields")
@editor_required
def field_create():
    db = get_db()
    db.rollback()
    try:
        with write_transaction() as db:
            field = Field()
            errors = _field_from_form(field, request.form, creating=True)
            if not errors and meta.field_by_key(db, field.key) is not None:
                errors.append(f"There's already a field “{field.key}”.")
            if errors:
                raise Invalid(errors)
            # At the end of the list. Reading every field is approved for admin screens (see meta.all_fields).
            field.position = max((f.position for f in meta.all_fields(db)), default=-1) + 1
            db.add(field)
    except Invalid as invalid:
        db = get_db()
        return _page(db, invalid.errors, request.form), 400
    flash(f"Added {field.label}.")
    return redirect(url_for("manage.fields"))


@manage_bp.post("/library/fields/<int:field_id>")
@editor_required
def field_update(field_id):
    get_db().rollback()
    try:
        with write_transaction() as db:
            field = db.get(Field, field_id)
            if field is None:
                abort(404)
            errors = _field_from_form(field, request.form, creating=False)
            if errors:
                raise Invalid(errors)
    except Invalid as invalid:
        flash(" ".join(invalid.errors))
    return redirect(url_for("manage.fields"))


@manage_bp.post("/library/fields/order")
@editor_required
def field_order():
    """Number the fields 0, 1, 2... in the order given (fields.js sends every id after a drag).

    The ids must be exactly the fields there are; if one was added or deleted since the page loaded,
    it answers 409 and the page reloads.
    """
    try:
        ids = [int(i) for i in request.form.getlist("id")]
    except ValueError:
        abort(400)
    get_db().rollback()
    with write_transaction() as db:
        fields = {f.id: f for f in meta.all_fields(db)}
        if len(ids) != len(fields) or set(ids) != set(fields):
            abort(409)
        for position, field_id in enumerate(ids):
            if fields[field_id].position != position:
                fields[field_id].position = position
    return "", 204


@manage_bp.route("/library/fields/<int:field_id>/delete", methods=["GET", "POST"])
@editor_required
def field_delete(field_id):
    db = get_db()
    field = db.get(Field, field_id)
    if field is None:
        abort(404)
    if request.method == "GET" and meta.can_delete_field(field):
        return render_template("manage/field_delete.html", field=field, usage=meta.field_usage(db, field))
    label = field.label
    db.rollback()
    try:
        with write_transaction() as db:
            meta.delete_field(db, db.get(Field, field_id))
    except meta.MetadataError as error:
        flash(str(error))
        return redirect(url_for("manage.fields"))
    flash(f"Deleted {label}.")
    return redirect(url_for("manage.fields"))
