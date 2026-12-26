"""Adding many cards at once (select mode, static/js/select.js): to a collection or to My List, and Undo.

A selection is either ids (`item` = `v:<public id>` or `s:<public id>`, at most `MAX_IDS`) or a whole list: `all=1`,
`rules` (the list's rules as JSON, as Save as smart collection posts them) and up to `MAX_IDS` unticked `except`
ids. A list of up to `QUICK` videos is added in the request; a longer one runs in the background as an edit run
(`library.edits.start_job`), walking the list's own index range in keyset batches.

Undo takes back the entries this person added from the first new position on, since the add started: a range on
`ix_collection_items_position`. Entries someone else added meanwhile, or this person added elsewhere, stay.
"""

import json
from datetime import datetime

from flask import abort, g, jsonify, request, url_for
from sqlalchemy import delete
from sqlalchemy.orm import Session

from ... import plugin_host, public_ids
from ...auth.permissions import can
from ...db import engine, get_db, write_transaction
from ...library import collection_store, edits, lists, loaders, meta, rules, sets
from ...library.paging import fetch_page
from ...models import Collection, CollectionItem, EditRun, utcnow
from ..common import browse_bp, can_create_collections, can_edit_collection, is_editor, viewer_required
from ..pages.writes import ensure_watch_later

MAX_IDS = 500
QUICK = 500
BATCH = 200


def _sides():
    can_personal = can(g.principal, "playlist.edit.own") or can(g.principal, "playlist.edit.any")
    return can_personal, is_editor()


@browse_bp.get("/collections/choices")
@viewer_required
def collection_choices():
    """The collections Add to collection offers for many cards: `{side, sides, choices, exact}` as JSON.

    The ten newest on that side, or the ten whose titles start with `q`: as the one-card picker reads them.
    """
    can_personal, can_library = _sides()
    side = request.args.get("side") or ("personal" if can_personal else "library")
    if side not in ("personal", "library") or not (can_personal if side == "personal" else can_library):
        abort(403)
    db = get_db()
    owner_id = None if side == "library" else g.profile.id
    q = meta.clean_text(request.args.get("q", ""))
    bounds = lists.title_bounds(q)
    if bounds is False:
        ids = []
    else:
        listing = lists.recent_collections(owner_id) if bounds is None else lists.collections_prefixed(owner_id, *bounds)
        ids = [row[0] for row in fetch_page(db, listing, limit=lists.PICK_LIMIT).rows]
    choices = [
        {"id": public_ids.encode("collection", c.id), "title": c.title, "set": bool(c.is_set)}
        for c in loaders.load_collections(db, ids)
        if not c.is_my_list
    ]
    exact = collection_store.collection_titled(db, owner_id, q) is not None if q else False
    return jsonify(
        side=side,
        sides=[s for s, ok in (("personal", can_personal), ("library", can_library)) if ok],
        choices=choices,
        exact=exact,
    )


class _Refused(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _target(db, form):
    """The collection to add to, made if it's new: `(collection, created)`. In the caller's write transaction."""
    if form.get("my_list") == "1":
        if not can_create_collections():
            raise _Refused("You can’t save to My List.", 403)
        return ensure_watch_later(db), False
    can_personal, can_library = _sides()
    side = form.get("side")
    if side not in ("personal", "library") or not (can_personal if side == "personal" else can_library):
        raise _Refused("You can’t add to those.", 403)
    owner_id = None if side == "library" else g.profile.id
    if form.get("collection_id"):
        collection = db.get(Collection, public_ids.decode("collection", form["collection_id"]) or 0)
        if collection is None or collection.owner_id != owner_id or collection.is_smart or collection.is_my_list:
            raise _Refused("Pick a hand-ordered playlist or shelf.")
        return collection, False
    title = meta.clean_text(form.get("title", ""))
    if not title or len(title) > 255:
        raise _Refused("Give it a title.")
    found = collection_store.collection_titled(db, owner_id, title)
    if found is not None:
        return db.get(Collection, found), False
    now = utcnow()
    collection = Collection(
        id=public_ids.new_id(db, "collection"), title=title, sort_title=title, description="", owner_id=owner_id,
        visibility="public" if owner_id is None else "private", is_set=owner_id is None and form.get("is_set") == "1",
        created_at=now, updated_at=now,
    )  # fmt: skip
    db.add(collection)
    db.flush()
    return collection, True


def _items(db, form):
    """The posted ids as `(video_id, series_id)` entries, in order: visible videos and listed series only."""
    raw = form.getlist("item")
    if len(raw) > MAX_IDS:
        raise _Refused(f"That’s more than {MAX_IDS:,}. Use Select all matching instead.")
    wanted = []
    for value in raw:
        kind, _, ref = value.partition(":")
        if kind == "v" and (number := public_ids.decode("video", ref)) is not None:
            wanted.append(("v", number))
        elif kind == "s" and (number := public_ids.decode("series", ref)) is not None:
            wanted.append(("s", number))
    videos = {v.id: v for v in loaders.load_videos(db, [n for k, n in wanted if k == "v"])}
    shows = {s.id: s for s in loaders.load_series(db, [n for k, n in wanted if k == "s"])}
    entries = []
    for kind, number in dict.fromkeys(wanted):
        if kind == "v" and number in videos and videos[number].visible:
            entries.append((number, None))
        elif kind == "s" and number in shows and shows[number].listed:
            entries.append((None, number))
    return entries


def _list_query(db, form):
    """The posted list's compiled rules and the unticked video ids."""
    try:
        posted = json.loads(form.get("rules") or "")
        query = rules.compile_rules(db, rules.validate(db, posted))
    except (ValueError, TypeError, rules.RuleError, meta.MetadataError):
        raise _Refused("That list can’t be added as a whole. Tick the cards instead.") from None
    unticked = public_ids.decode_all("video", form.getlist("except")[:MAX_IDS])
    return query, set(unticked)


def _walk(db, query, unticked, after=None, limit=BATCH):
    """The next batch of a list's video ids, skipping unticked ones: `(ids, cursor)`."""
    page = fetch_page(db, query.listing(), after=after, limit=limit)
    return [row[0] for row in page.rows if row[0] not in unticked], page.next_cursor


def _append(db, collection, entries, user_id):
    """Add entries to the end, skipping ones already in. Returns how many were new."""
    if collection.is_my_list:
        # My List puts the newest first; a batch goes first in its own order.
        before = collection_store.saved_in(db, collection.id, [v for v, _ in entries if v], [s for _, s in entries if s])
        fresh = [(v, s) for v, s in entries if not (v in before[0] if v else s in before[1])]
        for video_id, series_id in reversed(fresh):
            collection_store.prepend_entry(db, collection.id, video_id=video_id, series_id=series_id, added_by=user_id)
        return len(fresh)
    before = collection_store.saved_in(db, collection.id, [v for v, _ in entries if v], [s for _, s in entries if s])
    collection_store.append_entries(db, collection.id, entries, user_id)
    return sum(1 for v, s in entries if not (v in before[0] if v else s in before[1]))


@browse_bp.post("/collections/add-many")
@viewer_required
def collection_add_many():
    """Add a selection to a collection or My List. JSON: `{message, collection, undo}` or `{error}`."""
    form = request.form
    db = get_db()
    every = form.get("all") == "1"
    try:
        if every:
            query, unticked = _list_query(db, form)
            total = query.count(db)
        else:
            entries = _items(db, form)
            if not entries:
                raise _Refused("Nothing to add: pick some cards first.")
    except _Refused as refused:
        return jsonify(error=str(refused)), refused.status
    started = utcnow()
    db.rollback()
    try:
        with write_transaction() as writing:
            collection, _created = _target(writing, form)
            if collection.is_my_list:
                # My List puts new entries first: Undo takes back what's above the old first entry.
                top = collection_store.first_position(writing, collection.id)
                first = 1 if top is None else top
            else:
                first = collection_store.next_position(writing, collection.id)
            if every and total - len(unticked) <= QUICK:
                entries, cursor = [], None
                while True:
                    ids, cursor = _walk(writing, query, unticked, cursor)
                    entries.extend((i, None) for i in ids)
                    if cursor is None or len(entries) > QUICK:
                        break
                every = False
            if not every:
                added = _append(writing, collection, entries, g.user.id)
                plugin_host.emit(writing, "my_list.added", video_ids=[v for v, _ in entries if v])
                settled = sets.settle(writing, collection) if collection.is_set else None
            collection_id, title, is_my_list = collection.id, collection.title, collection.is_my_list
            is_set = collection.is_set
            created_ref = public_ids.encode("collection", collection_id)
    except _Refused as refused:
        return jsonify(error=str(refused)), refused.status
    undo = {
        "url": url_for("browse.collection_undo_add", collection_id=collection_id),
        "fields": {"from": first, "since": started.isoformat()},
    }
    link = url_for("browse.my_list") if is_my_list else url_for("browse.collection_page", collection_id=collection_id)
    if every:
        try:
            run_id = _start_run(collection_id, title, form, total, link)
        except edits.EditBusy as busy:
            return jsonify(error=str(busy)), 409
        more = {"run": url_for("manage.metadata_run", run_id=run_id) if is_editor() else None}
        return jsonify(
            message=f"Adding {total - len(unticked):,} to “{title}” in the background.",
            collection={"id": created_ref, "title": title, "url": link}, undo=undo, **more,
        )  # fmt: skip
    skipped = len(entries) - added
    message = f"Added {added:,} to “{title}”." if added else f"They’re all in “{title}” already."
    if added and skipped:
        message += f" {skipped:,} {'was' if skipped == 1 else 'were'} already in it."
    if settled is not None and settled.message():
        message += " " + settled.message()
    # Videos that moved into a set leave Browse → Videos and gain "In <set>" elsewhere: the page reloads to show it.
    return jsonify(
        message=message, collection={"id": created_ref, "title": title, "url": link}, undo=undo if added else None,
        refresh=bool(is_set and added),
    )  # fmt: skip


def _start_run(collection_id, title, form, total, back):
    """Add a whole list in the background: an edit run walking the list in keyset batches."""
    plan = {
        "collection_add": {
            "collection_id": collection_id,
            "rules": json.loads(form["rules"]),
            "except": form.getlist("except")[:MAX_IDS],
            "user_id": g.user.id,
        }
    }
    return edits.start_job("collection_add", g.user.id, f"Add to “{title}”", plan, total, back)


@edits.job("collection_add")
def _run_job(run_id):
    """The background add: one write transaction per batch, its progress in the same transaction."""
    with Session(engine()) as read:
        plan = read.get(EditRun, run_id).plan["collection_add"]
    collection_id, user_id = plan["collection_id"], plan["user_id"]
    with Session(engine()) as read:
        query = rules.compile_rules(read, rules.validate(read, plan["rules"]))
        unticked = set(public_ids.decode_all("video", plan["except"]))
    cursor = None
    while True:
        with Session(engine()) as read:
            ids, cursor = _walk(read, query, unticked, cursor)
        with write_transaction() as db:
            collection = db.get(Collection, collection_id)
            if collection is None:
                return
            added = _append(db, collection, [(i, None) for i in ids], user_id) if ids else 0
            if collection.is_set:
                sets.settle(db, collection)
            if not edits.progress(db, run_id, len(ids), added):
                return
        if cursor is None:
            return


@browse_bp.post("/c/<collection:collection_id>/undo-add")
@viewer_required
def collection_undo_add(collection_id):
    """Take back what this person just added: their entries from position `from` on, added since `since`."""
    try:
        first = int(request.form.get("from", ""))
        since = datetime.fromisoformat(request.form.get("since", ""))
    except ValueError:
        abort(400)
    db = get_db()
    collection = db.get(Collection, collection_id)
    if collection is None or collection.is_smart:
        abort(404)
    if not can_edit_collection(collection):
        abort(403)
    db.rollback()
    with write_transaction() as writing:
        collection = writing.get(Collection, collection_id)
        position = CollectionItem.position >= first
        if collection.is_my_list:
            # My List puts new entries first, below the old first position.
            position = CollectionItem.position < first
        found = writing.execute(
            delete(CollectionItem).where(
                CollectionItem.collection_id == collection_id,
                position,
                CollectionItem.added_by == g.user.id,
                CollectionItem.added_at >= since,
            )
        ).rowcount
        sets.settle_id(writing, collection_id)
        is_set = collection.is_set
    return jsonify(message=f"Took {found:,} back out of “{collection.title}”.", refresh=bool(is_set and found))

