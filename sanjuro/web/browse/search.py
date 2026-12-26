"""Search: suggestions while typing, sorted into kinds, and a results page in sections.

The matching and its queries are in `sanjuro.library.search_index`. Field values come last, a section per
field in the fields' order.
"""

from flask import abort, g, make_response, redirect, render_template, request, url_for
from sqlalchemy import select

from ...auth.permissions import can
from ...db import get_db
from ...models import Field, FieldValue
from ...library import lists, loaders, meta
from ...library import search_index as index
from ...library.paging import decode_cursor
from ..common import browse_bp, can_see_collection, videos_for, viewer_required
from ..pages.cards import Cards

LABELS = {"collection": "Playlists & shelves", "series": "Series", "movie": "Movies", "episode": "Episodes", "video": "Videos"}
SUGGEST = 3  # of each kind
SECTION = 8  # of each kind on the results page: one row of cards at any width
FIELD_CHIPS = 12  # of each field's values on the results page
SEE_ALL_AFTER = 4  # a section links to See all when it has more than this (a row shows at least four)



def _seen():
    """The collections this person's search counts and shows (`can_see_collection`, as index kinds)."""
    return index.Seen(
        profile_id=g.profile.id if g.get("profile") is not None else None,
        hidden=can(g.principal, "library.edit"),
        private=can(g.principal, "playlist.edit.any"),
    )


def _visible_collections(db, ids):
    """The collections with these ids this person may see, in order. The index only finds those already; this
    checks the rows again, in case one changed since."""
    return [c for c in loaders.load_collections(db, ids) if can_see_collection(c)]


def _fields(db, kinds):
    """The fields these index kinds name, in the fields' order: their primary keys `IN (...)`."""
    ids = [int(k[len(index.FIELD):]) for k in kinds if k.startswith(index.FIELD) and k[len(index.FIELD):].isdigit()]
    if not ids:
        return []
    return sorted(db.scalars(select(Field).where(Field.id.in_(ids))), key=lambda f: (f.position, f.id))


def _sections(db, found):
    """`[(field, [values])]` for the field values found, best match first, in the fields' order.

    Every field's values in one statement: their primary keys `IN (...)`, each with its field (joined).
    """
    refs = {kind: [ref for ref, _ in rows] for kind, rows in found.items() if kind.startswith(index.FIELD)}
    ids = [ref for rows in refs.values() for ref in rows]
    if not ids:
        return []
    values = {v.id: v for v in db.scalars(select(FieldValue).where(FieldValue.id.in_(ids)))}
    sections = []
    for kind, rows in refs.items():
        items = [values[ref] for ref in rows if ref in values]
        if items:
            sections.append((items[0].field, items))
    return sorted(sections, key=lambda section: (section[0].position, section[0].id))


def _gather(db, found, limits, extras=True):
    """What the templates show, read in bulk: `{kind: [objects]}` and the field sections, plus (with `extras`,
    for the suggestions) series stills and collection covers."""
    shown = {}
    shown["collection"] = _visible_collections(db, [ref for ref, _ in found.get("collection", [])])[: limits.get("collection", 0)]
    shown["series"] = loaders.load_series(db, [ref for ref, _ in found.get("series", [])])
    video_ids = [ref for kind in index.VIDEO_KINDS for ref, _ in found.get(kind, [])]
    by_id = {video.id: video for video in videos_for(db, video_ids)}
    for kind in index.VIDEO_KINDS:
        shown[kind] = [by_id[ref] for ref, _ in found.get(kind, []) if ref in by_id]
    shown["fields"] = _sections(db, found)
    if not extras:
        return shown, {}, {}, {}
    thumbs = lists.episode_thumbs(db, [s.id for s in shown["series"]])
    covers = lists.collection_covers(db, shown["collection"])
    sizes = lists.collection_counts(db, shown["collection"])
    return shown, thumbs, covers, sizes


def _carded(db, shown):
    """The results as cards (`web/pages/cards.py`), every kind in one read; field sections stay values."""
    cards = Cards(
        db,
        [video.id for kind in index.VIDEO_KINDS for video in shown[kind]],
        [show.id for show in shown["series"]],
        collection_ids=[c.id for c in shown["collection"]],
    )
    carded = {kind: cards.videos(video.id for video in shown[kind]) for kind in index.VIDEO_KINDS}
    carded["series"] = cards.series_list(show.id for show in shown["series"])
    carded["collection"] = cards.collections(c.id for c in shown["collection"])
    carded["fields"] = shown["fields"]
    return carded


@browse_bp.get("/search")
@viewer_required
def search():
    """Results in sections: collections, series, movies, episodes, videos, then each field's values.

    `kind` (or `field`, a field's key) shows one, paged.
    """
    db = get_db()
    q = " ".join(index.words(request.args.get("q", "")))
    if not q:
        # A search with no words is a browse.
        return redirect(url_for("browse.everything"))
    kind = request.args.get("kind")
    field = None
    if request.args.get("field"):
        field = meta.field_by_key(db, request.args["field"])
        if field is None or field.key == meta.KIND_FIELD:
            abort(404)
        kind = index.field_kind(field)
    if kind is not None:
        if field is None and kind not in index.VIDEO_KINDS + ("series", "collection"):
            abort(404)
        after = decode_cursor(request.args.get("after"), 3)
        rows, cursor = index.page(db, q, kind, after=after, seen=_seen())
        found = {kind: rows}
        shown = _carded(db, _gather(db, found, {kind: len(rows)}, extras=False)[0])
        items = (shown["fields"][0][1] if shown["fields"] else []) if field is not None else shown[kind]
        if request.headers.get("X-Fragment") == "1":
            response = make_response(render_template("browse/_search_cards.html", kind=kind, field=field, items=items, q=q))
            if cursor:
                response.headers["X-Next-Cursor"] = cursor
            return response
        totals = index.counts(db, q, _seen())
        return render_template(
            "browse/search.html", q=q, kind=kind, field=field, items=items,
            totals=totals, fields=_fields(db, totals), labels=LABELS, kinds=index.KINDS, next_cursor=cursor,
        )
    limits = {k: SECTION for k in index.KINDS}
    found = index.top(db, q, limits, FIELD_CHIPS, _seen())
    shown = _carded(db, _gather(db, found, limits, extras=False)[0])
    totals = index.counts(db, q, _seen())
    return render_template(
        "browse/search.html", q=q, kind=None, shown=shown,
        totals=totals, fields=[f for f, _values in shown["fields"]], labels=LABELS, kinds=index.KINDS,
        see_all_after=SEE_ALL_AFTER, field_chips=FIELD_CHIPS,
    )


@browse_bp.get("/search/suggest")
@viewer_required
def search_suggest():
    """The search box's suggestions while typing (site.js): a few of each kind, then of each field, in one statement."""
    db = get_db()
    q = " ".join(index.words(request.args.get("q", "")))
    if len(q) < 3:
        return ""
    limits = {k: SUGGEST for k in index.KINDS}
    found = index.top(db, q, limits, SUGGEST, _seen())
    shown, thumbs, _covers, sizes = _gather(db, found, limits)
    return render_template("browse/_search_suggest.html", q=q, shown=shown, thumbs=thumbs, sizes=sizes, labels=LABELS, kinds=index.KINDS)


@browse_bp.app_template_filter("mark_words")
def mark_words(name, q):
    """The name with the starts of words that match what was typed in <mark>, escaped."""
    from markupsafe import Markup, escape

    typed = [w.lower() for w in index.words(q)]
    out, last = [], 0
    for found in index.WORD.finditer(name or ""):
        word = found.group(0)
        hit = max((len(t) for t in typed if word.lower().startswith(t)), default=0)
        if hit:
            out.append(escape(name[last:found.start()]))
            out.append(Markup("<mark>") + escape(word[:hit]) + Markup("</mark>"))
            last = found.start() + hit
    out.append(escape((name or "")[last:]))
    return Markup("").join(out)


