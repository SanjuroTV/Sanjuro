"""Where library collections appear: Manage → Library collections, and Arrange rows on Home, Movies and Series.

Library editors (`library.edit`) only. Placement lives in `page_rows` (see `pages`).
"""

from flask import abort, flash, redirect, render_template, request, url_for

from ... import public_ids
from ...db import get_db, write_transaction
from ...models import Collection
from ..util import local_next
from ...library import lists, loaders, pages, paging, sets
from ..common import editor_required, fragment_page, fragment_response, manage_bp, page_of, wants_fragment

PAGE_URLS = {"home": "browse.home", "movies": "browse.movies", "series": "browse.series_list"}
CHOICE_LIMIT = 500




@manage_bp.get("/library/collections")
@editor_required
def library_collections():
    """Every library collection: which pages show it, and links to open or change it."""
    db = get_db()
    listing = lists.collections_of(None)
    page = fragment_page(db, listing) if wants_fragment() else page_of(db, listing)
    found = loaders.load_collections(db, [row[0] for row in page.rows])
    rows = {
        "collections": found,
        "places": pages.placements(db, [c.id for c in found]),
        "covers": lists.collection_covers(db, found),
        "counts": lists.collection_counts(db, found),
        "page_labels": pages.PAGE_LABELS,
        "allowed": {c.id: pages.allowed_pages(c) for c in found},
    }
    if wants_fragment():
        return fragment_response(render_template("manage/_library_collection_rows.html", **rows), page)
    return render_template("manage/library_collections.html", page=page, **rows)


def _library_collection_or_404(db, collection_id):
    collection = db.get(Collection, collection_id)
    if collection is None or collection.owner_id is not None:
        abort(404)
    return collection


@manage_bp.post("/library/collections/<collection:collection_id>/place")
@editor_required
def library_collection_place(collection_id):
    """Put a library collection on a page, or take it off."""
    page = request.form.get("page")
    if page not in pages.PAGES:
        abort(400)
    on = request.form.get("on") == "1"
    db = get_db()
    db.rollback()
    with write_transaction() as db:
        collection = _library_collection_or_404(db, collection_id)
        if on and page not in pages.allowed_pages(collection):
            abort(400)
        if not pages.is_visible(collection):
            abort(409)  # its pills are locked while it's hidden
        pages.place(db, collection, page, on)
        title = collection.title
    label = pages.PAGE_LABELS[page]
    flash(f"“{title}” is a row on {label}." if on else f"“{title}” is off {label}.")
    return redirect(local_next(url_for("manage.library_collections")))


@manage_bp.post("/library/collections/<collection:collection_id>/visibility")
@editor_required
def library_collection_visibility(collection_id):
    """Show a library collection to everyone, or hide it from all but library editors. Its rows stay put."""
    visible = request.form.get("visible") == "1"
    db = get_db()
    db.rollback()
    with write_transaction() as db:
        collection = _library_collection_or_404(db, collection_id)
        collection.visibility = "public" if visible else "private"
        sets.settle(db, collection)
        title = collection.title
    flash(f"“{title}” is visible to everyone." if visible else f"“{title}” is hidden: only library editors can see it.")
    return redirect(local_next(url_for("manage.library_collections")))


def _choices(db, page, rows):
    """What Add a row offers: library collections not on the page and, on Movies and Series, genres not placed."""
    on_page = {r.collection.id for r in rows if r.kind == "collection"}
    found = paging.fetch_page(db, lists.collections_of(None), limit=CHOICE_LIMIT)
    collections = [
        c
        for c in loaders.load_collections(db, [row[0] for row in found.rows])
        if c.id not in on_page and page in pages.allowed_pages(c) and pages.is_visible(c)
    ]
    genres = []
    if page in pages.GENRE_PAGES:
        placed = {r.value_id for r in rows if r.kind == "genre"}
        genres = [(value_id, value) for value_id, value in pages.genre_choices(db, page) if value_id not in placed]
    return collections, genres


def _form_rows(db, page):
    """The rows as the form has them, in its order. Without JavaScript, position numbers set the order."""
    keys = request.form.getlist("row")
    positions = {}
    for index, key in enumerate(keys):
        raw = (request.form.get(f"pos-{key}") or "").strip()
        positions[key] = (int(raw) if raw.lstrip("-").isdigit() else index + 1, index)
    keys.sort(key=lambda key: positions[key])
    shown = set(request.form.getlist("shown"))
    rows = pages.read_form(db, page, keys, shown)
    return rows, keys, shown


@manage_bp.route("/arrange/<page>", methods=["GET", "POST"])
@editor_required
def arrange(page):
    """Arrange a page's rows: order them, take them off the page, add collections or genres."""
    if page not in pages.PAGES:
        abort(404)
    db = get_db()
    dirty = False
    if request.method == "GET":
        rows = pages.rows_of(db, page)
    else:
        action = request.form.get("action", "save")
        if action.startswith(("up:", "down:")):
            # Without JavaScript, the arrows post the form; move that row one place and show it again.
            direction, _, key = action.partition(":")
            rows, _keys, _shown = _form_rows(db, page)
            ordered = [row.key for row in rows]
            if key in ordered:
                i = ordered.index(key)
                j = i - 1 if direction == "up" else i + 1
                if 0 <= j < len(rows):
                    rows[i], rows[j] = rows[j], rows[i]
            dirty = True
        elif action == "add":
            # Keep any positions typed so far, then add the new row last.
            added = request.form.get("add", "")
            ordered, _keys, _shown = _form_rows(db, page)
            if added.startswith("c:"):
                # A hidden collection waits to be placed until it's visible (Add a row doesn't offer it).
                chosen = db.get(Collection, public_ids.decode("collection", added[2:]) or 0)
                if chosen is None or not pages.is_visible(chosen):
                    added = ""
            keys = [row.key for row in ordered] + ([added] if added else [])
            shown = {row.key for row in ordered if row.shown} | {added}
            rows = pages.read_form(db, page, keys, shown)
            dirty = True
        else:
            rows, _keys, _shown = _form_rows(db, page)
            db.rollback()
            with write_transaction() as writing:
                pages.save(writing, page, rows)
            flash(f"Saved the {pages.PAGE_LABELS[page]} page’s rows.")
            return redirect(url_for("manage.arrange", page=page))
    collections, genres = _choices(db, page, rows)
    return render_template(
        "manage/arrange.html",
        page=page,
        label=pages.PAGE_LABELS[page],
        rows=rows,
        hints=pages.hints(page),
        collections=collections,
        genres=genres,
        dirty=dirty,
        page_url=url_for(PAGE_URLS[page]),
        public_ids=public_ids,
    )
