"""Library → Fields → Genres: the list of genres, the mappings every genre written goes through, and the terms
waiting for a mapping (`library.genres`).

Library editors. Reads, each a fixed number of statements however long the lists are:
- unmapped terms, the list (most used first) and the mappings: 100 at a time, each one index range
  (`genre_unmapped` and `genre_mappings` primary keys, `ix_field_values_used`), the mappings' genres by
  `fold IN (...)`
- an open panel's genre chips: one range of `ix_field_values_used`, plus its chosen ones by primary key

A row's panel (choosing genres for a term, editing a mapping or a genre) is filled when it opens: genres.js
fetches `/library/genres/panel`; without JavaScript the row's link reloads the page with `open=` and the panel
filled in.
"""

import json

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for
from ...db import get_db, write_transaction
from ...library import edits, genres
from ...library.paging import fetch_page
from ...models import FieldValue, GenreMapping, GenreUnmapped
from ...plugin_host import registry
from ..common import editor_required, manage_bp

SOURCE_LABELS = {
    "existing": "Already in the library",
    "restore": "A restored backup",
    "scan": "An import rule",
    "rule": "An import rule",
    "undo": "An undone edit",
}


def source_label(source):
    """Where a genre came from, in words: the core's, else what the plugin it's from calls it (`Plugin.sources`), on or off.
    Without that plugin, its last part ("site" of "example:site")."""
    if source in SOURCE_LABELS:
        return SOURCE_LABELS[source]
    named = (plugin.sources[source] for plugin in registry.available().values() if source in plugin.sources)
    return next(named, source.rpartition(":")[2])


def _field_or_404(db):
    found = genres.genre_field(db)
    if found is None:
        abort(404)
    return found


def _panel(db, field, opened):
    """What an open panel shows: `{"kind", "key", ...}`, or None when `opened` names nothing that's there."""
    kind, _, key = (opened or "").partition(":")
    after = request.args.get("chips_after")
    if kind == "unmapped":
        row = db.get(GenreUnmapped, key)
        if row is None:
            return None
        return {"kind": kind, "key": key, "term": row.term, "chips": genres.chips(db, field, after=after), "chosen": set()}
    if kind == "mapping":
        row = db.get(GenreMapping, key) if key else None
        if key and row is None:
            return None
        chosen = {value_id for value_id, _name in genres.targets_of(db, [key])[key]} if row else set()
        return {
            "kind": kind,
            "key": key,
            "term": row.term if row else "",
            "chips": genres.chips(db, field, after=after, chosen_ids=chosen),
            "chosen": chosen,
        }
    if kind == "genre" and key.isdigit():
        row = db.get(FieldValue, int(key))
        if row is None or row.field_id != field.id:
            return None
        return {"kind": kind, "key": key, "row": row}
    return None


@manage_bp.get("/library/genres")
@editor_required
def genres_page():
    db = get_db()
    field = _field_or_404(db)
    unmapped = fetch_page(db, genres.unmapped(field.id), after=request.args.get("u_after"), limit=genres.PAGE)
    listed = fetch_page(db, genres.most_used(field.id), after=request.args.get("after"), limit=genres.PAGE)
    mapped = fetch_page(db, genres.mappings(field.id), after=request.args.get("m_after"), limit=genres.PAGE)
    targets = genres.targets_of(db, [row[0] for row in mapped.rows])
    # `sources` comes back as JSON text from a plain SELECT.
    unmapped.rows = [(key, term, json.loads(sources or "[]"), waiting) for key, term, sources, waiting in unmapped.rows]
    return render_template(
        "manage/genres.html",
        unmapped=unmapped,
        listed=listed,
        mapped=mapped,
        targets=targets,
        panel=_panel(db, field, request.args.get("open")),
        opened=request.args.get("open", ""),
        source_label=source_label,
    )


@manage_bp.get("/library/genres/panel")
@editor_required
def genres_panel():
    """One row's panel, for genres.js to put in place when it opens."""
    db = get_db()
    panel = _panel(db, _field_or_404(db), request.args.get("open"))
    if panel is None:
        abort(404)
    return render_template("manage/_genre_panel.html", panel=panel, opened=request.args.get("open", ""))


def _ids(form):
    return [int(v) for v in form.getlist("genre") if v.isdigit()]


def _ran(changed, run_id, done):
    """Where to go after a plan: its run's page when it went to the background, else back here with `done`."""
    if run_id is not None:
        return redirect(url_for("manage.metadata_run", run_id=run_id))
    flash(done(changed))
    return redirect(url_for("manage.genres_page"))


def _records(count):
    return f"{count:,} record{'' if count == 1 else 's'}"


@manage_bp.post("/library/genres")
@editor_required
def genres_change():
    form = request.form
    action = form.get("action", "")
    app = current_app._get_current_object()
    back = url_for("manage.genres_page")
    get_db().rollback()
    try:
        plan = records = None
        with write_transaction() as db:
            field = _field_or_404(db)
            if action == "add":
                row, waiting = genres.add_genre(db, form.get("name", ""))
                message = f"Added “{row.value}”."
                if waiting:
                    plan, records = genres.plan_adopt(db, waiting)
            elif action in ("rename", "remove"):
                row = db.get(FieldValue, form.get("value_id", type=int) or 0)
                if row is None or row.field_id != field.id:
                    abort(404)
                if action == "remove":
                    plan, records = genres.plan_remove(db, row)
                    message = f"Removed “{row.value}”."
                else:
                    old = row.value
                    into = genres.rename_genre(db, row, form.get("name", ""), g.user.id)
                    if into is not None:
                        plan, records = genres.plan_merge(db, row, into, g.user.id)
                        message = f"Merged “{old}” into “{into.value}”."
                    else:
                        message = f"Renamed “{old}” to “{row.value}”." if row.value != old else "Nothing changed."
            elif action == "map":
                key = form.get("fold", "")
                ids = _ids(form)
                if not ids:
                    raise genres.GenreError("Pick at least one genre, or leave the term out.")
                plan, records = genres.plan_map(db, key, ids, g.user.id)
                message = f"“{plan['name']}” is mapped."
            elif action == "leave_out":
                row = db.get(GenreUnmapped, form.get("fold", ""))
                term = row.term if row else ""
                genres.leave_out(db, form.get("fold", ""), g.user.id)
                message = f"“{term}” is left out from now on."
            elif action == "adopt":
                row = db.get(GenreUnmapped, form.get("fold", ""))
                if row is None:
                    raise genres.GenreError("That term isn’t waiting any more.")
                added, waiting = genres.add_genre(db, row.term)
                plan, records = genres.plan_adopt(db, waiting)
                message = f"Added “{added.value}” as a genre."
            elif action == "mapping":
                term = form.get("term", "")
                key = genres.set_mapping(db, term, _ids(form), g.user.id)
                if form.get("fold") and form.get("fold") != key:
                    genres.delete_mapping(db, form.get("fold"))
                message = f"Saved the mapping for “{genres.meta.clean_text(term)}”."
                if db.get(GenreUnmapped, key) is not None:
                    plan, records = genres.plan_adopt(db, key)
            elif action == "delete_mapping":
                genres.delete_mapping(db, form.get("fold", ""))
                message = "Deleted the mapping."
            else:
                abort(400)
    except genres.GenreError as error:
        flash(str(error))
        return redirect(back)
    if plan is None:
        flash(message)
        return redirect(back)
    try:
        changed, run_id = genres.run(app, g.user.id, plan, records, back)
    except edits.EditBusy as error:
        flash(f"{message} {error}")
        return redirect(back)
    return _ran(changed, run_id, lambda n: f"{message} {_records(n)} changed.")

