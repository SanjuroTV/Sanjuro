"""Add to collection: choosing a collection for a video or series, from a card's menu or the watch page."""

from flask import (
    abort,
    current_app,
    flash,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)

from ... import plugin_host, public_ids
from ...auth.permissions import can, deny, deny_item
from ...db import get_db, write_transaction
from ...library import collection_store, lists, loaders, meta
from ...library.paging import fetch_page
from ...models import Collection, utcnow
from ..common import (
    browse_bp,
    can_create_collections,
    can_edit_collection,
    is_editor,
    public_arg,
    series_or_404,
    viewer_required,
    visible_video_or_404,
    wants_fragment,
)
from ..util import local_next
from .entries import collection_items


class _AlreadyIn(Exception):
    def __init__(self, title):
        self.title = title


# `mine` is the previous name of the personal side.
_PERSONAL_SIDES = ("personal", "mine")


def _named_side(value):
    """`personal` or `library`, or the value unchanged when it is neither."""
    if value in _PERSONAL_SIDES:
        return "personal"
    return value


def _pick_access():
    """`(side, can_personal, can_library)` for the add dialog.

    An explicit side that this person cannot use is 403. When the request names
    no side, the `collection_side` cookie is used if that side is allowed.
    """
    can_personal = can(g.principal, "playlist.edit.own") or can(g.principal, "playlist.edit.any")
    can_library = is_editor()
    requested = request.values.get("side")
    if requested:
        side = _named_side(requested)
        if side not in ("personal", "library"):
            abort(404)
        if (side == "personal" and not can_personal) or (side == "library" and not can_library):
            abort(403)
    else:
        side = _named_side(request.cookies.get("collection_side"))
        if side not in ("personal", "library"):
            side = "personal" if can_personal else "library"
        if (side == "personal" and not can_personal) or (side == "library" and not can_library):
            side = "personal" if can_personal else "library"
    return side, can_personal, can_library


def _pick_target(db):
    """The video or series being added. Exactly one of the two arguments."""
    video_id = public_arg(request.values, "video", "video")
    series_id = public_arg(request.values, "series", "series")
    if (video_id is None) == (series_id is None):
        abort(400)
    if video_id is not None:
        return visible_video_or_404(db, video_id), None
    return None, series_or_404(db, series_id)


def _pick_choices(db, owner_id, video, series):
    """The ten collections for this side, and whether this item is already in each."""
    q = meta.clean_text(request.values.get("q", ""))
    bounds = lists.title_bounds(q)
    if bounds is None:
        listing = lists.recent_collections(owner_id)
        ids = [row[0] for row in fetch_page(db, listing, limit=lists.PICK_LIMIT).rows]
    elif bounds is False:
        ids = []
    else:
        listing = lists.collections_prefixed(owner_id, *bounds)
        ids = [row[0] for row in fetch_page(db, listing, limit=lists.PICK_LIMIT).rows]
    target = {"video_id": video.id} if video is not None else {"series_id": series.id}
    choices = []
    for collection in loaders.load_collections(db, ids):
        choices.append(
            {
                "collection": collection,
                "added": collection_store.item_id_for(db, collection.id, **target) is not None,
            }
        )
    exact = collection_store.collection_titled(db, owner_id, q) if q else None
    return q, choices, exact


def _pick_context(db, *, error=None):
    side, can_personal, can_library = _pick_access()
    video, series = _pick_target(db)
    owner_id = None if side == "library" else g.profile.id
    q, choices, exact = _pick_choices(db, owner_id, video, series)
    return {
        "side": side,
        "can_personal": can_personal,
        "can_library": can_library,
        "video": video,
        "series": series,
        "q": q,
        "choices": choices,
        "exact": exact is not None,
        "button": "Create" if q and exact is None else "Add",
        "error": error,
    }


def _remember_side(response, side):
    """Keep the dialog's last Personal/Library choice for the next time it opens."""
    response.set_cookie(
        "collection_side",
        side,
        max_age=60 * 60 * 24 * 400,
        httponly=True,
        secure=current_app.config.get("SESSION_COOKIE_SECURE", False),
        samesite="Lax",
        path="/collections/pick",
    )
    return response


def _pick_response(context, status=200):
    template = "browse/_collection_pick.html" if wants_fragment() else "browse/collection_pick.html"
    return _remember_side(make_response(render_template(template, **context), status), context["side"])


def _add_to_collection(db, collection, video, series):
    """Append the target unless it is already an entry. Raises `_AlreadyIn` when it is."""
    if collection is None or collection.is_smart or not can_edit_collection(collection):
        return deny_item()
    target = {"video_id": video.id} if video is not None else {"series_id": series.id}
    if collection_store.item_id_for(db, collection.id, **target) is not None:
        raise _AlreadyIn(collection.title)
    if collection_store.append_entry(db, collection.id, added_by=g.user.id, **target):
        plugin_host.emit(db, "my_list.added", **target)
    return collection


@browse_bp.route("/collections/pick", methods=["GET", "POST"])
@viewer_required
def collection_pick():
    """Add a video or a series to a hand-ordered collection, or create one and add it."""
    if not can_create_collections():
        return deny()
    db = get_db()
    if request.method == "GET":
        return _pick_response(_pick_context(db))
    side, _can_personal, _can_library = _pick_access()
    video, series = _pick_target(db)
    collection_id = public_arg(request.form, "collection_id", "collection")
    if request.form.get("collection_id") and collection_id is None:
        abort(404)
    title = meta.clean_text(request.form.get("q", ""))
    owner_id = None if side == "library" else g.profile.id
    if collection_id is None and not title:
        return _pick_failure(db, "Give it a title.")
    if collection_id is None and len(title) > 255:
        return _pick_failure(db, "Titles can be at most 255 characters.")
    db.rollback()
    try:
        with write_transaction() as writing:
            if collection_id is not None:
                collection = _add_to_collection(writing, writing.get(Collection, collection_id), video, series)
            else:
                existing = collection_store.collection_titled(writing, owner_id, title)
                if existing is not None:
                    collection = _add_to_collection(writing, writing.get(Collection, existing), video, series)
                else:
                    now = utcnow()
                    collection = Collection(
                        id=public_ids.new_id(writing, "collection"),
                        title=title,
                        sort_title=title,
                        description="",
                        owner_id=owner_id,
                        visibility="private",
                        created_at=now,
                        updated_at=now,
                    )
                    writing.add(collection)
                    writing.flush()
                    _add_to_collection(writing, collection, video, series)
            added_title = collection.title
            added_id = collection.id
    except _AlreadyIn as duplicate:
        return _pick_failure(db, f"Already in {duplicate.title}.")
    message = f"Added to “{added_title}”."
    if wants_fragment():
        return _remember_side(jsonify(message=message), side)
    flash(message)
    return _remember_side(
        redirect(local_next(url_for("browse.collection_page", collection_id=added_id))), side
    )


def _pick_failure(db, message):
    if wants_fragment():
        return jsonify(error=message), 409
    return _pick_response(_pick_context(db, error=message), 409)


@browse_bp.post("/collections/add")
@viewer_required
def collection_add():
    """The watch page's "Add to" form, which names the collection in a field."""
    collection_id = public_arg(request.form, "collection_id", "collection")
    if collection_id is None:
        abort(400)
    return collection_items(collection_id)
