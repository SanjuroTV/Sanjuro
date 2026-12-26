"""Home, a field value's page, Browse (everything, by kind), and the day/night switch."""

from datetime import UTC, datetime

from flask import abort, g, render_template, request

from ...auth.permissions import deny
from ...db import get_db
from ...library import lists, meta, review, rules
from ...library.paging import order_named
from ..common import (
    browse_bp,
    can_view_library,
    is_editor,
    viewer_required,
    wants_fragment,
)
from ..pages import home as home_page
from ..pages import sets as sets_page
from ..times import viewer_zone
from .shared import orders, video_list


def greeting(now=None):
    """Home's title: good morning, afternoon or evening, by the viewer's clock (the `tz` cookie), and the name of
    who's watching."""
    hour = (now or datetime.now(UTC).astimezone(viewer_zone())).hour
    part = "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening"
    profile = g.get("profile")
    return f"Good {part}, {profile.name}" if profile is not None else f"Good {part}"


@browse_bp.get("/")
def home():
    if not g.principal.is_authenticated:
        return deny()
    if not can_view_library():
        return render_template("browse/no_access.html")
    db = get_db()
    sections = home_page.home(db)
    needs_review = is_editor() and review.total(db) > 0
    return render_template(
        "browse/home.html",
        greeting=greeting(),
        sections=sections,
        needs_review=needs_review,
        continuing=any(x["kind"] == "continue" for x in sections),
    )


@browse_bp.get("/browse/<key>/<path:value>")
@viewer_required
def browse_value(key, value):
    if key == meta.KIND_FIELD:
        abort(404)
    db = get_db()
    field = meta.field_by_key(db, key)
    if field is None:
        abort(404)
    order = order_named(request.args.get("order"))
    query_rules = rules.field_rules(field.key, field.multi, value, order.name)
    query = rules.compile_rules(db, query_rules)
    return video_list(
        db,
        query.listing(),
        lambda: query.count(db),
        heading=f"{field.label}: {value}",
        unit="video",
        order=order.name,
        orders=orders(),
        save_rules=query_rules,
        select_rules=query_rules,
    )


BROWSE_KINDS = (("all", "Everything"), ("movie", "Movies"), ("episode", "Episodes"), ("video", "Videos"))


@browse_bp.get("/everything")
@viewer_required
def everything():
    """Browse (E3b): every video, or one kind of them, in any order. Search with no words lands here."""
    db = get_db()
    order = order_named(request.args.get("order"))
    kind = request.args.get("kind", "all")
    if kind not in dict(BROWSE_KINDS):
        kind = "all"
    match = [] if kind == "all" else [{"field": meta.KIND_FIELD, "op": "is", "value": kind}]
    query = rules.compile_rules(db, {"match": match, "sort": order.name})
    # Videos in sets leave the Videos list (their kind link is on `in_set`); the sets lead to them.
    strip = sets_page.strip(db) if kind == "video" and not wants_fragment() else []
    # The count says every video, those in sets too (the list shows the rest; the strip leads to them).
    in_sets = lists.videos_in_sets(db) if strip else 0
    return video_list(
        db,
        query.listing(),
        lambda: query.count(db),
        heading="Browse",
        unit="video",
        order=order.name,
        orders=orders(),
        kinds=BROWSE_KINDS,
        kind=kind,
        sets=strip,
        in_sets=in_sets,
        select_rules={"match": match, "sort": order.name},
    )


@browse_bp.get("/search/browse")
@viewer_required
def search_browse():
    """What the search box offers while it's empty (site.js): Browse, by kind, with counts from the kind field's counters."""
    counts = lists.kind_counts(get_db())
    return render_template("browse/_search_browse.html", counts=counts, total=sum(counts.values()), kinds=BROWSE_KINDS)
