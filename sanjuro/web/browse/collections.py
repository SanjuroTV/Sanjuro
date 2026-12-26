"""Collections: the list, My List, a collection's page, and making, editing and deleting one.

Adding to a collection is in `pick`; changing a collection's entries is in `entries`.
"""

import json
import re

from flask import abort, current_app, flash, g, make_response, redirect, render_template, request, url_for
from sqlalchemy import delete

from ... import plugin_host, public_ids
from ...auth.permissions import can, deny, deny_item
from ...db import get_db, write_transaction
from ...library import art, collection_store, lists, meta, pages, rules, sets
from ...library.paging import Page
from ...models import Collection, Video, utcnow
from ..common import (
    browse_bp,
    can_create_collections,
    can_edit_collection,
    can_see_collection,
    fragment_response,
    is_editor,
    viewer_required,
    visible_collection_or_404,
    wants_fragment,
)
from ..pages import collection as collection_data
from ..pages import collections as collections_data
from .shared import RULE_ROWS, orders


COLLECTION_SORTS = (("recent", "Recently changed"), ("title", "A–Z"))


@browse_bp.get("/collections")
@viewer_required
def collections():
    """Your collections (A2): your own collections, then other people's public ones. My List has its own page.

    Library collections aren't listed here; they're rows on Home, Movies and Series, and
    library editors manage them from Manage → Library collections.
    """
    if request.args.get("tab") == "library":
        return redirect(url_for("manage.library_collections") if is_editor() else url_for("browse.collections"))
    db = get_db()
    sort = request.args.get("sort", "recent")
    if sort not in dict(COLLECTION_SORTS):
        sort = "recent"
    mine = can_create_collections()
    if wants_fragment():
        found = collections_data.mine_more(db, sort, request.args.get("after")) if mine else None
        if found is None:
            abort(404)
        cards, page = found
        return fragment_response(render_template("browse/_collection_cards.html", cards=cards), page)
    found = collections_data.collections(db, sort, request.args.get("after"), request.args.get("before"))
    return render_template(
        "browse/collections.html",
        cards=found["mine"]["cards"] if found["mine"] else [],
        page=found["mine"]["page"] if found["mine"] else Page(rows=[], next_cursor=None, prev_cursor=None),
        public=found["public"],
        sort=sort,
        sorts=COLLECTION_SORTS,
        can_create=mine,
    )


@browse_bp.get("/my-list")
@viewer_required
def my_list():
    """This person's My List: movies, episodes and series, newest saves first unless they've arranged it.

    `show` keeps movies or series (`lists.my_list_entries`). One range on `(collection_id, position, id)`,
    then the page's videos and series by primary key.
    """
    if not can_create_collections():
        return deny()
    db = get_db()
    show = request.args.get("show", "all")
    if show not in lists.MY_LIST_SHOWS:
        show = "all"
    after, before = request.args.get("after"), request.args.get("before")
    if wants_fragment():
        found = collections_data.my_list(db, show, after, scrolling=True)
        if found is None:
            abort(404)
        return fragment_response(
            render_template("browse/_my_list_items.html", collection=found["collection"], entries=found["entries"]),
            found["page"],
        )
    found = collections_data.my_list(db, show, after, before)
    return render_template(
        "browse/my_list.html", page=found["page"], show=show, collection=found["collection"], entries=found["entries"]
    )


def _origin_shelf(value):
    """A page this one was opened from: home, movies, series, or the watch page `w<video public id>`."""
    if value in ("home", "movies", "series"):
        return value
    if value and value.startswith("w") and public_ids.decode("video", value[1:]) is not None:
        return value
    return None


def _request_source():
    return request.form if request.method == "POST" else request.args


def page_cursor():
    """The cursor that brought this page up, so Save and Cancel return to it.

    `from` is kept too, so the arrow still returns to the shelf after paging or editing.
    """
    source = _request_source()
    cursor = {}
    if source.get("after"):
        cursor["after"] = source.get("after")
    elif source.get("before"):
        cursor["before"] = source.get("before")
    shelf = _origin_shelf(source.get("from"))
    if shelf:
        cursor["from"] = shelf
    return cursor


def _watch_back(db, video_id):
    """The player this page was opened from, or None when that video is not visible."""
    video = db.get(Video, video_id)
    if video is None or (not video.visible and not is_editor()):
        return None
    source = _request_source()
    kwargs = {}
    if source.get("in"):
        kwargs["in"] = source.get("in")
    return url_for("browse.watch", video_id=video.id, **kwargs), video.title


def _collection_back(db, collection):
    """Where this collection's arrow goes.

    A shelf passes `from`. Anything else, including a direct visit, returns to Collections.
    """
    shelf = _origin_shelf(_request_source().get("from"))
    if shelf == "home":
        return url_for("browse.home"), "Home"
    if shelf == "movies":
        return url_for("browse.movies"), "Movies"
    if shelf == "series":
        return url_for("browse.series_list"), "Series"
    if shelf and shelf.startswith("w"):
        found = _watch_back(db, public_ids.decode("video", shelf[1:]))
        if found:
            return found
    tab = "library" if collection.owner_id is None else "mine"
    return url_for("browse.collections", tab=tab), "Collections"


def series_back(db):
    """Where a series page's arrow goes.

    Home, All series, a genre's page, Everything else, a collection, and the player each pass `from`. Anything
    else returns to Series.
    """
    origin = _request_source().get("from") or ""
    if origin == "home":
        return url_for("browse.home"), "Home"
    if origin == "all" or origin.startswith("all."):
        order = origin[4:] if origin.startswith("all.") else ""
        if order in ("title_desc", "added"):
            return url_for("browse.series_all", order=order), "All series"
        return url_for("browse.series_all"), "All series"
    if origin == "no-genre":
        return url_for("browse.series_no_genre"), "Everything else"
    if origin.startswith("genre.") and origin[6:]:
        return url_for("browse.series_genre", genre=origin[6:]), origin[6:]
    if origin.startswith("c"):
        ident, _, shelf = origin[1:].partition(".")
        collection_id = public_ids.decode("collection", ident)
        if collection_id is not None:
            collection = db.get(Collection, collection_id)
            if collection is not None and can_see_collection(collection):
                kwargs = {}
                remembered = _origin_shelf(shelf)
                if remembered:
                    kwargs["from"] = remembered
                return url_for("browse.collection_page", collection_id=collection.id, **kwargs), collection.title
    if origin.startswith("w") and public_ids.decode("video", origin[1:]) is not None:
        found = _watch_back(db, public_ids.decode("video", origin[1:]))
        if found:
            return found
    return url_for("browse.series_list"), "Series"


def render_collection(collection_id, *, editing=None, title=None, description=None, errors=(), status=200):
    db = get_db()
    collection = visible_collection_or_404(db, collection_id)
    editable = can_edit_collection(collection)
    if editing is None:
        editing = request.args.get("edit") == "1" and editable and not collection.is_smart
    if wants_fragment():
        return _collection_fragment(db, collection, editing), 200
    places = pages.placements(db, [collection.id])[collection.id] if collection.owner_id is None else set()
    if not editing and collection.is_set and sets.can_be_set(collection):
        return _set_page(db, collection, editable, places), status
    if collection.is_smart:
        found = collection_data.collection(db, collection, request.args.get("after"), request.args.get("before"))
        shelf = _origin_shelf(_request_source().get("from"))
        body = render_template(
            "browse/collection.html",
            collection=collection,
            data=found["collection"],
            page=found["page"],
            places=places,
            cards=found["cards"],
            count=found["count"],
            unit=found["unit"],
            summary=found["summary"],
            editable=editable,
            editing=False,
            errors=(),
            cursor={},
            back=_collection_back(db, collection),
            shelf=shelf,
            series_origin=None,
            resume=None,
        )
        return body, 200
    cursor = page_cursor()
    shelf = cursor.get("from")
    found = collection_data.collection(db, collection, cursor.get("after"), cursor.get("before"), editing=editing)
    page = found["page"]
    body = render_template(
        "browse/collection.html",
        collection=collection,
        data=found["collection"],
        page=page,
        places=places,
        page_labels=pages.PAGE_LABELS,
        entries=found["entries"],
        count=None,
        summary=None,
        editable=editable,
        editing=editing,
        errors=errors,
        title_value=collection.title if title is None else title,
        description_value=collection.description if description is None else description,
        cursor=cursor,
        first_page=page.prev_cursor is None,
        last_page=page.next_cursor is None,
        back=_collection_back(db, collection),
        shelf=shelf,
        series_origin=_collection_origin(collection, shelf),
        resume=found["resume"],
    )
    return body, status


def _set_page(db, collection, editable, places):
    """A set's page, laid out like a series' (docs/plans/2026-12-07-10-00-00-set-page.md)."""
    found = collection_data.set_page(db, collection)
    shelf = _origin_shelf(_request_source().get("from"))
    return render_template(
        "browse/set.html",
        collection=collection,
        data=found["collection"],
        info=found["set"],
        resume=found["resume"],
        entries=found["entries"],
        more=found["next"],
        context="collection:" + found["collection"]["id"],
        places=places,
        editable=editable,
        back=_collection_back(db, collection),
        series_origin=_collection_origin(collection, shelf),
    )


@browse_bp.get("/c/<collection:collection_id>/entries")
@viewer_required
def set_entries_more(collection_id):
    """A set's next 25 entries for its page's list (`after`). The same index range as the list."""
    db = get_db()
    collection = visible_collection_or_404(db, collection_id)
    after = request.args.get("after")
    if collection.is_smart or not after:
        abort(404)
    found = collection_data.set_entries(db, collection, after)
    if found is None:
        abort(404)
    ref = public_ids.encode("collection", collection.id)
    response = make_response(
        render_template(
            "browse/_set_entries.html",
            entries=found["entries"],
            context="collection:" + ref,
            highlight=None,
            start=max(request.args.get("start", 0, type=int) or 0, 0),
            series_origin=_collection_origin(collection, None),
        )
    )
    if found["next"]:
        response.headers["X-Next-Cursor"] = found["next"]
    return response


def _collection_origin(collection, shelf):
    """Where a series opened from this collection goes back to: the collection, and the shelf it came from."""
    public = "c" + public_ids.encode("collection", collection.id)
    return f"{public}.{shelf}" if shelf else public


def _collection_fragment(db, collection, editing):
    """The next page of a collection's cards, or of its editor tiles, for pager.js. The same reads as the page."""
    found = collection_data.collection_more(db, collection, request.args.get("after"), editing=editing)
    if found is None:
        abort(404)
    page = found["page"]
    if collection.is_smart:
        body = render_template("browse/_collection_items.html", data=collection_data.header(collection), cards=found["cards"])
        return fragment_response(body, page)
    body = render_template(
        "browse/_collection_items.html",
        collection=collection,
        data=collection_data.header(collection),
        entries=found["entries"],
        editing=editing,
        series_origin=_collection_origin(collection, page_cursor().get("from")),
        first_page=False,
        last_page=page.next_cursor is None,
    )
    return fragment_response(body, page)


@browse_bp.get("/c/<collection:collection_id>")
@viewer_required
def collection_page(collection_id):
    if request.args.get("edit") != "1":
        collection = get_db().get(Collection, collection_id)
        profile = g.get("profile")
        if collection is not None and collection.is_my_list and profile is not None and collection.owner_id == profile.id:
            return redirect(url_for("browse.my_list"))
    body, status = render_collection(collection_id)
    return body, status


def _rule_rows(db, collection_rules):
    rows = []
    for condition in (collection_rules or {}).get("match", []):
        value = condition["value"]
        if condition["field"] == rules.YEAR:
            value = "-".join(str(year) for year in value)
        rows.append(
            {
                "field": condition["field"],
                "negate": condition["op"] in ("is_not", "has_not"),
                "value": value,
            }
        )
    while len(rows) < RULE_ROWS:
        rows.append({"field": "", "negate": False, "value": ""})
    return rows


def _rule_fields(db, collection_rules):
    """Fields offered in the rules editor: browsable ones, plus any the rules already use."""
    offered = {f.key: f for f in meta.browsable_fields(db)}
    used = {c["field"] for c in (collection_rules or {}).get("match", [])} - {rules.YEAR, rules.TEXT} - set(offered)
    offered.update(meta.fields_by_key(db, used))
    return list(offered.values())


def rules_from_form(db, form):
    match = []
    keys = {form.get(f"c{i}_field", "") for i in range(RULE_ROWS)} - {"", rules.YEAR, rules.TEXT}
    fields = meta.fields_by_key(db, keys)
    for i in range(RULE_ROWS):
        key = form.get(f"c{i}_field", "")
        value = form.get(f"c{i}_value", "").strip()
        if not key or not value:
            continue
        negate = form.get(f"c{i}_op") == "not"
        if key == rules.YEAR:
            years = [int(y) for y in re.findall(r"\d{4}", value)]
            match.append({"field": key, "op": "between", "value": years * 2 if len(years) == 1 else years})
        elif key == rules.TEXT:
            match.append({"field": key, "op": "contains", "value": value})
        else:
            multi = key in fields and fields[key].multi
            op = ("has_not" if negate else "has") if multi else ("is_not" if negate else "is")
            match.append({"field": key, "op": op, "value": value})
    return {"match": match, "sort": form.get("sort", "")}


def _load_rules_arg(raw):
    try:
        value = json.loads(raw) if raw else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _collection_form(collection, *, errors=(), smart_rules=None, copy_q=None, copy_order=None):
    db = get_db()
    shown_rules = smart_rules if smart_rules is not None else (collection.rules if collection else None)
    return render_template(
        "browse/collection_form.html",
        collection=collection,
        errors=errors,
        form=request.form,
        smart=shown_rules is not None,
        rule_rows=_rule_rows(db, shown_rules),
        rule_fields=_rule_fields(db, shown_rules),
        sort=(shown_rules or {}).get("sort", "newest"),
        orders=orders(),
        can_library=is_editor(),
        owner_default=request.args.get("owner"),
        places=pages.placements(get_db(), [collection.id])[collection.id] if collection is not None and collection.owner_id is None else set(),
        page_labels=pages.PAGE_LABELS,
        can_mine=can(g.principal, "playlist.edit.own") or can(g.principal, "playlist.edit.any"),
        copy_q=copy_q,
        copy_order=copy_order,
        shelf=_origin_shelf(_request_source().get("from")),
    ), (400 if errors else 200)


def _save_collection(db, collection, form, *, creating):
    """Validate the form into `collection`. Returns a list of errors."""
    errors = []
    title = meta.clean_text(form.get("title", ""))
    if not title:
        errors.append("Give it a title.")
    elif len(title) > 255:
        errors.append("Titles can be at most 255 characters.")
    if creating:
        owner = form.get("owner", "mine")
        if owner not in ("mine", "library"):
            # Anything else would skip both checks below and still make a personal collection.
            errors.append("Choose a playlist or a shelf.")
            owner = "mine"
        if owner == "library" and not is_editor():
            errors.append("You can’t create shelves.")
        if owner == "mine" and not (can(g.principal, "playlist.edit.own") or can(g.principal, "playlist.edit.any")):
            errors.append("You can’t create playlists.")
        collection.owner_id = None if owner == "library" else g.profile.id
    if creating:
        # New library collections are visible unless the form says otherwise; personal ones private.
        collection.visibility = "public" if collection.owner_id is None else "private"
    if form.get("visibility") in ("private", "public"):
        collection.visibility = form["visibility"]
    if creating:
        if form.get("smart"):
            try:
                collection.rules = rules.validate(db, rules_from_form(db, form))
            except rules.RuleError as error:
                errors.extend(error.errors)
        else:
            collection.rules = None
    elif collection.is_smart:
        try:
            collection.rules = rules.validate(db, rules_from_form(db, form))
        except rules.RuleError as error:
            errors.extend(error.errors)
    if form.get("set_sent") and collection.owner_id is None and is_editor():
        collection.is_set = form.get("is_set") == "1" and not collection.is_smart
    collection.title = title
    collection.sort_title = title
    collection.description = (form.get("description") or "").strip()
    collection.updated_at = utcnow()
    return errors


@browse_bp.route("/collections/new", methods=["GET", "POST"])
@viewer_required
def collection_create():
    if not can_create_collections():
        return deny()
    db = get_db()
    if request.method == "GET":
        prefill = _load_rules_arg(request.args.get("rules"))
        try:
            prefill = rules.validate(db, prefill) if prefill is not None else None
        except rules.RuleError:
            prefill = None
        return _collection_form(
            None, smart_rules=prefill, copy_q=request.args.get("copy_q"), copy_order=request.args.get("copy_order")
        )
    copy_q = meta.clean_text(request.form.get("copy_q", ""))
    copy_order = request.form.get("copy_order")
    copied = _search_ids(db, copy_q, copy_order) if copy_q else []
    db.rollback()
    try:
        with write_transaction() as db:
            collection = Collection(id=public_ids.new_id(db, "collection"), created_at=utcnow())
            errors = _save_collection(db, collection, request.form, creating=True)
            if errors:
                raise _Invalid(errors)
            db.add(collection)
            db.flush()
            if copied and not collection.is_smart:
                collection_store.append_items(db, collection.id, copied, g.user.id)
                plugin_host.emit(db, "my_list.added", video_ids=copied)
            settled = sets.settle(db, collection) if collection.is_set else None
            collection_id = collection.id
            library_made = collection.owner_id is None
    except _Invalid as invalid:
        return _collection_form(
            None, errors=invalid.errors, smart_rules=_posted_rules(), copy_q=copy_q, copy_order=copy_order
        )
    if settled is not None and settled.message():
        flash(settled.message())
    if library_made:
        flash("To show it as a row on Home, Movies or Series, add it in Library → Rows.")
    return redirect(url_for("browse.collection_page", collection_id=collection_id))


class _Invalid(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


def _posted_rules():
    return rules_from_form(get_db(), request.form) if request.form.get("smart") else None


def _search_ids(db, q, order):
    """Every video a search finds, as its results show them: movies, episodes, then videos, best match first.

    `order` is kept for old links; search has one order now.
    """
    from ...library import search_index

    return search_index.video_ids(db, q)


@browse_bp.route("/c/<collection:collection_id>/edit", methods=["GET", "POST"])
@viewer_required
def collection_edit(collection_id):
    db = get_db()
    collection = visible_collection_or_404(db, collection_id)
    if not can_edit_collection(collection):
        return deny_item()
    if not collection.is_smart:
        # Hand-ordered collections (My List too) have one edit screen, the editor; its settings panel holds
        # what this form did. Only smart collections, with their rules, keep the form.
        kept = {"edit": 1}
        shelf = _origin_shelf(_request_source().get("from"))
        if shelf:
            kept["from"] = shelf
        return redirect(url_for("browse.collection_page", collection_id=collection_id, **kept))
    if request.method == "GET":
        return _collection_form(collection)
    db.rollback()
    try:
        with write_transaction() as db:
            editing = db.get(Collection, collection_id)
            errors = _save_collection(db, editing, request.form, creating=False)
            if errors:
                raise _Invalid(errors)
    except _Invalid as invalid:
        return _collection_form(collection, errors=invalid.errors, smart_rules=_posted_rules())
    kept = {}
    shelf = _origin_shelf(_request_source().get("from"))
    if shelf:
        kept["from"] = shelf
    return redirect(url_for("browse.collection_page", collection_id=collection_id, **kept))


@browse_bp.post("/c/<collection:collection_id>/delete")
@viewer_required
def collection_delete(collection_id):
    db = get_db()
    collection = visible_collection_or_404(db, collection_id)
    if not can_edit_collection(collection):
        return deny_item()
    title, tab = collection.title, "library" if collection.owner_id is None else "mine"
    db.rollback()
    with write_transaction() as db:
        sets.settle(db, db.get(Collection, collection_id), deleting=True)
        db.execute(delete(Collection).where(Collection.id == collection_id))
    art.remove_owner(current_app.config["DATA_DIR"], "collection", collection_id)
    flash(f"Deleted “{title}”.")
    return redirect(url_for("browse.collections", tab=tab))
