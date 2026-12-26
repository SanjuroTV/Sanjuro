"""What the web layer's views share: the blueprints, access checks, paging and display helpers.

See `sanjuro.web` for which blueprint a route belongs on.
"""

from functools import wraps

from flask import Blueprint, abort, g, make_response, request
from sqlalchemy import select
from sqlalchemy.orm.attributes import set_committed_value

from .. import public_ids
from ..auth import profiles as profile_rules
from ..auth.permissions import can, deny
from ..db import get_db
from ..library import art, lists, loaders, meta, scanning, showcases
from ..library.paging import PAGE_SIZE, decode_cursor, fetch_page
from ..models import LibraryStats
from . import times

browse_bp = Blueprint("browse", __name__)
manage_bp = Blueprint("manage", __name__)
admin_bp = Blueprint("admin", __name__)
api_bp = Blueprint("api", __name__, url_prefix="/api/v1")
welcome_bp = Blueprint("welcome", __name__)
BLUEPRINTS = (browse_bp, manage_bp, admin_bp, api_bp, welcome_bp)


# Access. Browsing, watching and media need a login plus `video.view`, even when
# the anonymous role holds `video.view`.


def can_view_library():
    return g.principal.is_authenticated and can(g.principal, "video.view")


def viewer_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not can_view_library():
            return deny()
        return view(*args, **kwargs)

    return wrapped


def editor_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.principal.is_authenticated or not can(g.principal, "library.edit"):
            return deny()
        return view(*args, **kwargs)

    return wrapped


def _requires_any(*actions):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not g.principal.is_authenticated or not any(can(g.principal, a) for a in actions):
                return deny()
            return view(*args, **kwargs)

        return wrapped

    return decorator


def superuser_required(view):
    """Superusers only: backups can hold every account, including password hashes."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.principal.is_authenticated or not g.principal.is_superuser:
            return deny()
        return view(*args, **kwargs)

    return wrapped


scanner_required = _requires_any("library.scan")
# The /library index: anyone who can edit metadata or run scans.
admin_required = _requires_any("library.edit", "library.scan")


def can_manage():
    return can(g.principal, "library.edit") or can(g.principal, "library.scan")


def is_editor():
    return can(g.principal, "library.edit")


def can_see_collection(collection):
    """Public collections: every viewer. Private: the owner and `playlist.edit.any`.

    Library collections: every viewer when visible (`visibility = 'public'`), wherever they're rows;
    hidden ones, library editors only. Reads nothing: the row says it.
    """
    if collection.owner_id is None:
        return collection.visibility == "public" or can(g.principal, "library.edit")
    if collection.visibility == "public":
        return True
    if g.principal.profile is not None and collection.owner_id == g.principal.profile.id:
        return True
    return can(g.principal, "playlist.edit.any")


def can_edit_collection(collection):
    if collection.owner_id is None:
        return can(g.principal, "library.edit")
    return can(g.principal, "playlist.edit", collection)


def collection_kind(library, smart=False, is_set=False):
    """A collection's kind in words: a personal one is a playlist, a library one a shelf (or a video set)."""
    if is_set:
        return "Video set"
    if library:
        return "Smart shelf" if smart else "Shelf"
    return "Smart playlist" if smart else "Playlist"


def add_to_label():
    """What Add to … says: playlists for people who have them, shelves for library editors who don't."""
    personal = can(g.principal, "playlist.edit.own") or can(g.principal, "playlist.edit.any")
    return "Add to playlist" if personal or not can(g.principal, "library.edit") else "Add to shelf"


def can_create_collections():
    return can(g.principal, "library.edit") or can(g.principal, "playlist.edit.own") or can(
        g.principal, "playlist.edit.any"
    )


def editable_hand_ordered(collection):
    """The collection when this person can remove an entry from it, else None.

    Not My List: its + takes things out, and keeps every copy of the card on the page in step.
    """
    if collection is None or collection.is_smart or collection.is_my_list or not can_edit_collection(collection):
        return None
    return collection


def visible_collection_or_404(db, collection_id):
    from ..models import Collection

    collection = db.get(Collection, collection_id)
    if collection is None or not can_see_collection(collection):
        abort(404)
    return collection


def visible_video_or_404(db, video_id):
    """Hidden videos (file missing or unplayable) are 404 except for library editors."""
    from ..models import Video

    video = db.get(Video, video_id)
    if video is None or (not video.visible and not is_editor()):
        abort(404)
    return video



def series_or_404(db, series_id):
    """Series with no visible episodes (unlisted) are 404 except for library editors."""
    from ..models import Series

    series = db.get(Series, series_id)
    if series is None or (not series.listed and not is_editor()):
        abort(404)
    return series


def public_arg(source, name, kind):
    """The internal id named by a public id in a form or query field, or None."""
    return public_ids.decode(kind, source.get(name) or "")

# Paging and display


def page_of(db, listing, limit=PAGE_SIZE):
    return fetch_page(db, listing, after=request.args.get("after"), before=request.args.get("before"), limit=limit)


# Loading the next page on scroll (pager.js): the page's Next link, fetched with X-Fragment, returns just
# that page's items, with the cursor after them in X-Next-Cursor.


def wants_fragment():
    return request.headers.get("X-Fragment") == "1"


def fragment_page(db, listing, limit=PAGE_SIZE):
    """The page a scroll request asked for. 404 when its cursor does not fit this listing."""
    if decode_cursor(request.args.get("after"), len(listing.keys)) is None:
        abort(404)
    return page_of(db, listing, limit=limit)


def fragment_response(body, page):
    response = make_response(body)
    if page.next_cursor:
        response.headers["X-Next-Cursor"] = page.next_cursor
    return response


def hand_ordered_library_collections(db):
    """The first 100 library collections a video can be added to by hand (not smart ones), for editors' menus."""
    page = fetch_page(db, lists.collections_of(None), limit=100)
    return [c for c in loaders.load_collections(db, [row[0] for row in page.rows]) if not c.is_smart]


def videos_for(db, ids):
    """Videos in order, with their series loaded in one read and attached, so templates never lazy-load them."""
    videos = loaders.load_videos(db, ids)
    series = {show.id: show for show in loaders.load_series(db, {v.series_id for v in videos if v.series_id})}
    for video in videos:
        if video.series_id in series:
            set_committed_value(video, "series", series[video.series_id])
    return videos


def video_values(db, videos):
    return meta.values_of(db, [v.id for v in videos])


@browse_bp.app_template_filter("duration")
def format_duration(seconds):
    if not seconds:
        return ""
    total = int(round(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


@browse_bp.app_template_filter("running_time")
def running_time(seconds):
    """A series' running time: "38 h" from ten hours, "1 h 20 m" below that, "45 m" under an hour."""
    minutes = int(round((seconds or 0) / 60))
    if not minutes:
        return ""
    hours, rest = divmod(minutes, 60)
    if hours >= 10:
        return f"{int(round(minutes / 60))} h"
    if hours:
        return f"{hours} h {rest} m" if rest else f"{hours} h"
    return f"{rest} m"


@browse_bp.app_template_filter("title_size")
def title_size(title):
    """How far a featured title steps down from full size, by its length: "" (up to 24 characters), "long",
    "longer" or "longest" (70 or more). The length stands in for its width, so the words beside the frame
    rarely run taller than it."""
    length = len(title or "")
    if length >= 70:
        return "longest"
    if length >= 45:
        return "longer"
    if length >= 25:
        return "long"
    return ""


@browse_bp.app_template_filter("episode_code")
def episode_code(video):
    if video.kind != "episode" or not (video.season_no or video.episode_no):
        return ""
    return f"S{video.season_no:02}E{video.episode_no:02}"


def art_v(value):
    """`{"v": token}` for a chosen image's URL, so a new choice is a new URL; `{}` for automatic images."""
    return {"v": art.token(value)} if value else {}


def nav_section():
    """Which top-bar link the current page belongs to ("movies", "series", "my_list", "more" for
    Playlists and Videos, "manage"), or None. The watch page sets its own, from the video it plays.

    Pages beside what they edit (`manage.series_edit`) belong to its link, so this goes by the view's name."""
    if request.path.startswith("/library"):
        return "manage"
    view = (request.endpoint or "").rpartition(".")[2]
    for section, prefix in (("movies", "movies"), ("series", "series"), ("my_list", "my_list"), ("more", "collection"), ("more", "everything")):
        if view.startswith(prefix):
            return section
    return None


browse_bp.add_app_template_global(nav_section, name="nav_section")
browse_bp.add_app_template_global(art_v, name="art_v")
browse_bp.add_app_template_global(can_create_collections, name="can_create_collections")
browse_bp.add_app_template_global(collection_kind, name="collection_kind")
browse_bp.add_app_template_global(add_to_label, name="add_to_label")
browse_bp.add_app_template_global(can_edit_collection, name="can_edit_collection")
browse_bp.add_app_template_global(editable_hand_ordered, name="editable_hand_ordered")
browse_bp.add_app_template_filter(times.format_local, name="local")
browse_bp.add_app_template_global(times.server_clock, name="server_clock")
browse_bp.add_app_template_global(times.zone_suffix, name="zone_suffix")


@browse_bp.app_template_global()
def other_profiles():
    """The signed-in account's profiles but the one watching, in the order they were made, for the account menu to
    switch to: a range of `ix_profiles_account`, at most five rows."""
    if g.get("user") is None:
        return []
    watching = g.profile.id if g.get("profile") else None
    return [p for p in profile_rules.of_account(get_db(), g.user.id) if p.id != watching]


def finding():
    """Why there may be nothing to show yet (`scanning.finding`), once per request; asked only where a list is empty."""
    if "finding" not in g:
        g.finding = scanning.finding(get_db())
    return g.finding


browse_bp.add_app_template_global(finding, name="finding")


@browse_bp.app_template_global()
def library_has_no(what):
    """Whether no `videos` (the stored count, by its key) or `series` (one seek) are visible at all, rather than none
    in one genre or filter. Asked only where a list is empty."""
    db = get_db()
    if what == "series":
        return not showcases.any_series(db)
    return not db.scalar(select(LibraryStats.visible_videos).where(LibraryStats.id == 1))


def account_label():
    """How the signed-in account is shown: its first profile's name (`accounts.label`), once per request."""
    if g.get("user") is None:
        return ""
    if "account_label" not in g:
        from ..auth import accounts

        g.account_label = accounts.label(get_db(), g.user.id)
    return g.account_label


browse_bp.add_app_template_global(account_label, name="account_label")


@browse_bp.app_context_processor
def library_globals():
    return {
        "can_view_library": lambda: g.get("principal") is not None and can_view_library(),
        "can_create_collections": can_create_collections,
        "can_manage": lambda: g.get("principal") is not None and can_manage(),
        "is_editor": lambda: g.get("principal") is not None and is_editor(),
        "can_personal_collections": lambda: g.get("principal") is not None
        and (can(g.principal, "playlist.edit.own") or can(g.principal, "playlist.edit.any")),
    }
