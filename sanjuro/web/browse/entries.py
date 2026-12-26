"""A hand-ordered collection's entries: adding, removing and moving one, and saving the editor's order."""

from flask import abort, flash, g, jsonify, redirect, request, url_for

from ... import plugin_host
from ...auth.permissions import deny_item
from ...db import get_db, write_transaction
from ...library import collection_store, lists, meta, paging, sets
from ...library.paging import fetch_page
from ...models import Collection, CollectionItem, utcnow
from ..common import (
    browse_bp,
    can_edit_collection,
    public_arg,
    viewer_required,
    visible_collection_or_404,
    visible_video_or_404,
    wants_fragment,
)
from ..util import local_next
from .collections import page_cursor, render_collection


def _form_ids(form, name):
    found = []
    seen = set()
    for raw in form.getlist(name):
        try:
            item_id = int(raw)
        except (TypeError, ValueError):
            continue
        if item_id not in seen:
            seen.add(item_id)
            found.append(item_id)
    return found


def _load_own_item(db, collection_id, item_id):
    item = db.get(CollectionItem, item_id)
    return item if item is not None and item.collection_id == collection_id else None


def _renumber_entries(db, collection_id):
    """Give every entry a distinct position in its current order.

    Reads `(collection_id, position, id)` and writes each row by primary key.
    """
    listing = lists.collection_entries(collection_id)
    found, cursor = [], None
    while True:
        page = fetch_page(db, listing, after=cursor, limit=500)
        found.extend(row[0] for row in page.rows)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    for position, item_id in enumerate(found):
        item = db.get(CollectionItem, item_id)
        if item is not None:
            item.position = position


def _apply_arrangement(db, collection_id, form):
    """Remove, reorder this page, and send tiles to the front or back of the collection."""
    ordered = _form_ids(form, "item")
    remove = set(_form_ids(form, "remove"))
    front, back, placed = [], [], set()
    for item_id in _form_ids(form, "front"):
        if item_id in remove or item_id in placed:
            continue
        placed.add(item_id)
        front.append(item_id)
    for item_id in _form_ids(form, "back"):
        if item_id in remove or item_id in placed:
            continue
        placed.add(item_id)
        back.append(item_id)
    for item_id in ordered:
        if item_id in remove or item_id in placed:
            continue
        place = form.get(f"place_{item_id}")
        if place == "front":
            placed.add(item_id)
            front.append(item_id)
        elif place == "back":
            placed.add(item_id)
            back.append(item_id)
    for item_id in remove:
        item = _load_own_item(db, collection_id, item_id)
        if item is not None:
            db.delete(item)
    db.flush()

    stay = []
    for item_id in ordered:
        if item_id in remove or item_id in placed:
            continue
        item = _load_own_item(db, collection_id, item_id)
        if item is not None:
            stay.append(item)
    if len({item.position for item in stay}) < len(stay):
        _renumber_entries(db, collection_id)
        db.flush()
    positions = sorted(item.position for item in stay)
    for item, position in zip(stay, positions):
        item.position = position

    front_items = [item for item_id in front if (item := _load_own_item(db, collection_id, item_id)) is not None]
    if front_items:
        first = collection_store.first_position(db, collection_id)
        start = 0 if first is None else first - len(front_items)
        for offset, item in enumerate(front_items):
            item.position = start + offset
    back_items = [item for item_id in back if (item := _load_own_item(db, collection_id, item_id)) is not None]
    if back_items:
        start = collection_store.next_position(db, collection_id)
        for offset, item in enumerate(back_items):
            item.position = start + offset


@browse_bp.post("/c/<collection:collection_id>/save")
@viewer_required
def collection_save(collection_id):
    """Save the title, description, and this page's new order. One transaction."""
    db = get_db()
    collection = visible_collection_or_404(db, collection_id)
    if not can_edit_collection(collection) or collection.is_smart:
        return deny_item()
    if collection.is_my_list:
        db.rollback()
        with write_transaction() as writing:
            writing.get(Collection, collection_id).updated_at = utcnow()
            _apply_arrangement(writing, collection_id, request.form)
        return redirect(url_for("browse.my_list"))
    title = meta.clean_text(request.form.get("title", ""))
    description = (request.form.get("description") or "").strip()
    errors = []
    if not title:
        errors.append("Give it a title.")
    elif len(title) > 255:
        errors.append("Titles can be at most 255 characters.")
    if errors:
        body, status = render_collection(
            collection_id, editing=True, title=title, description=description, errors=errors, status=400
        )
        return body, status
    db.rollback()
    with write_transaction() as writing:
        row = writing.get(Collection, collection_id)
        row.title = title
        row.sort_title = title
        row.description = description
        if request.form.get("visibility") in ("private", "public"):
            row.visibility = request.form["visibility"]
        if request.form.get("set_sent") and sets.can_be_set(row):
            row.is_set = request.form.get("is_set") == "1"
        row.updated_at = utcnow()
        _apply_arrangement(writing, collection_id, request.form)
        settled = sets.settle(writing, row) if sets.can_be_set(row) else None
    if settled is not None and settled.message():
        flash(settled.message())
    return redirect(url_for("browse.collection_page", collection_id=collection_id, **page_cursor()))


@browse_bp.post("/c/<collection:collection_id>/items")
@viewer_required
def collection_items(collection_id):
    """Add, remove or move one entry in a hand-ordered collection."""
    db = get_db()
    collection = visible_collection_or_404(db, collection_id)
    if not can_edit_collection(collection) or collection.is_smart:
        return deny_item()
    action = request.form.get("action")
    video_id = public_arg(request.form, "video_id", "video")
    item_id = request.form.get("item_id", type=int)
    if action not in ("add", "remove", "up", "down"):
        abort(400)
    if action == "add":
        if video_id is None:
            abort(400)
        visible_video_or_404(db, video_id)
    elif item_id is None and video_id is None:
        abort(400)
    db.rollback()
    with write_transaction() as db:
        if action == "add":
            collection_store.append_items(db, collection_id, [video_id], g.user.id)
            plugin_host.emit(db, "my_list.added", video_id=video_id)
        elif action == "remove":
            item = _collection_item(db, collection_id, item_id, video_id)
            if item is not None:
                db.delete(item)
                sets.settle_id(db, collection_id)
        else:
            _move(db, collection_id, item_id, video_id, up=action == "up")
    title = collection.title
    message = {"add": f"Added to “{title}”.", "remove": f"Removed from “{title}”."}.get(action)
    if wants_fragment():
        return jsonify(message=message or "Saved.", effect=action)
    if message and action in ("add", "remove"):
        flash(message)
    return redirect(local_next(url_for("browse.collection_page", collection_id=collection_id)))


def _collection_item(db, collection_id, item_id, video_id):
    """The named entry, looked up by its primary key or by `(collection_id, video_id)`."""
    if item_id is not None:
        item = db.get(CollectionItem, item_id)
        return item if item is not None and item.collection_id == collection_id else None
    found = collection_store.item_id_for(db, collection_id, video_id=video_id)
    return None if found is None else db.get(CollectionItem, found)


def _move(db, collection_id, item_id, video_id, *, up):
    """Swap an entry with the nearest shown neighbour along `(collection_id, position, id)`."""
    item = _collection_item(db, collection_id, item_id, video_id)
    if item is None:
        return
    other = _shown_neighbor(db, collection_id, item, up=up)
    if other is None:
        return
    if other.position == item.position:
        other.position += -1 if up else 1
    item.position, other.position = other.position, item.position


def _shown_neighbor(db, collection_id, item, *, up):
    listing = lists.collection_entries(collection_id)
    key = [item.position, item.id]
    while True:
        rows = paging.preceding(db, listing, key, 8) if up else paging.following(db, listing, key, 8)
        if not rows:
            return None
        for row_id, video_id, series_id, position, set_id in rows:
            key = [position, row_id]
            if collection_store.entry_visible(db, video_id, series_id, set_id):
                return db.get(CollectionItem, row_id)
        if len(rows) < 8:
            return None
