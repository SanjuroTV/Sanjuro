"""The rows of Home, Movies and Series, in the order library editors chose.

Each page's rows live in `page_rows`, in `(page, position, id)` order: built-in rows (Recently
added, Continue watching…), library collections, and on Movies, genres. A built-in or genre row
taken off a page keeps its row with `shown = False`; a collection taken off a page has no row
there. A hidden library collection (`visibility = 'private'`) keeps its rows, in place, and they
come back as `shown = False` until it's visible again; placing or removing it waits until then.
"""

from dataclasses import dataclass

from sqlalchemy import delete, func, select

from .. import public_ids
from ..models import Collection, FieldValue, PageRow
from . import loaders, meta, paging

PAGES = ("home", "movies", "series")
PAGE_LABELS = {"home": "Home", "movies": "Movies", "series": "Series"}
# Built-in rows each page always has, in their default order. `watch_later` is My List's row (its first name).
# Enabled plugins add rows of their own (`plugin_host.rows`): `builtins` has both.
BUILTINS = {
    "home": ("continue", "watch_later", "movies", "series", "videos"),
    "movies": ("recent", "other_genres", "no_genre"),
    "series": ("recent", "unstarted", "other_genres", "no_genre"),
}
BUILTIN_LABELS = {
    "continue": "Continue watching",
    "watch_later": "My List",
    "movies": "Movies",
    "series": "Series",
    "videos": "Videos",
    "recent": "Recently added",
    "other_genres": "Every other genre",
    "no_genre": "Everything else",
    "unstarted": "You haven’t started",
}
BUILTIN_HINTS = {
    "continue": "Each person’s unfinished videos, and the next episode of each series they’re watching",
    "watch_later": "Each person’s My List",
    "movies": "Newest movies, linking to Movies",
    "series": "Series, linking to Series",
    "videos": "Newest videos that aren’t movies or episodes, linking to Browse",
    "recent": "Newest first",
    "other_genres": "Genres not placed above, most-used first, loaded as you scroll",
    "no_genre": "Movies with no genre, which no genre row can show",
    "unstarted": "A different handful each day of the series each person hasn’t started",
}
# What a built-in row shows where it differs from page to page (`BUILTIN_HINTS` otherwise).
PAGE_HINTS = {
    ("series", "other_genres"): "Genres not placed above, the most series first, loaded as you scroll",
    ("series", "no_genre"): "Series with no genre, which no genre row can show",
}
GENRE_PAGES = ("movies", "series")
# Smart collections list videos; the Series page shows series, so it takes hand-ordered ones only.
SMART_PAGES = ("home", "movies")


def builtins(page, every=False):
    """The page's built-in rows in their default order: the core's, and enabled plugins' (every available
    plugin's, with `every`), each after the core row it names (`Row.after`), else last."""
    from .. import plugin_host

    found = list(BUILTINS[page])
    for key, (_plugin, row) in plugin_host.rows(page, every=every).items():
        at = found.index(row.after) + 1 if row.after in found else len(found)
        # After the plugin rows already placed there, so two that follow one row keep their manifest's order.
        while at < len(found) and found[at] not in BUILTINS[page]:
            at += 1
        found.insert(at, key)
    return tuple(found)


def _plugin_row(key):
    from .. import plugin_host

    for page in PAGES:
        found = plugin_host.rows(page, every=True).get(key)
        if found is not None:
            return found[1]
    return None


def label_of(key):
    """A built-in row's name (Arrange rows)."""
    return BUILTIN_LABELS.get(key) or getattr(_plugin_row(key), "label", key)


def hints(page):
    """`{key: what the row shows}` for the page's built-in rows (Arrange rows)."""
    return {
        key: PAGE_HINTS.get((page, key)) or BUILTIN_HINTS.get(key) or getattr(_plugin_row(key), "hint", "")
        for key in builtins(page)
    }


@dataclass
class Row:
    """One row of a page, ready to draw or arrange."""

    kind: str  # 'builtin' | 'collection' | 'genre'
    shown: bool = True
    builtin: str | None = None
    collection: Collection | None = None
    value_id: int | None = None
    value: str | None = None

    @property
    def key(self):
        """How the Arrange form names this row: `b:<name>`, `c:<collection public id>` or `g:<value id>`."""
        if self.kind == "builtin":
            return f"b:{self.builtin}"
        if self.kind == "collection":
            return "c:" + public_ids.encode("collection", self.collection.id)
        return f"g:{self.value_id}"

    @property
    def label(self):
        if self.kind == "builtin":
            return label_of(self.builtin)
        if self.kind == "collection":
            return self.collection.title
        return self.value


def rows_of(db, page):
    """A page's rows in order: one range on `ix_page_rows_page`, then one primary-key read each for
    the collections and genre values they name. Built-in rows missing from the table come last."""
    stored = list(db.scalars(select(PageRow).where(PageRow.page == page).order_by(PageRow.position, PageRow.id)))
    names = builtins(page)
    collections = {c.id: c for c in loaders.load_collections(db, [r.collection_id for r in stored if r.collection_id])}
    value_ids = [r.value_id for r in stored if r.value_id]
    values = {v.id: v.value for v in db.scalars(select(FieldValue).where(FieldValue.id.in_(value_ids)))} if value_ids else {}
    rows = []
    for row in stored:
        if row.kind == "builtin" and row.builtin in names:
            rows.append(Row("builtin", bool(row.shown), builtin=row.builtin))
        elif row.kind == "collection" and row.collection_id in collections:
            collection = collections[row.collection_id]
            if collection.owner_id is None:
                rows.append(Row("collection", is_visible(collection), collection=collection))
        elif row.kind == "genre" and row.value_id in values and page in GENRE_PAGES:
            rows.append(Row("genre", bool(row.shown), value_id=row.value_id, value=values[row.value_id]))
    return _with_missing(rows, page, names)


def _with_missing(rows, page, names):
    """The built-in rows the stored ones lack, added: the core's last, as before; a plugin's (new, or turned on
    since the page was arranged) after the row it follows by default, else last."""
    have = {r.builtin for r in rows if r.kind == "builtin"}
    for n, name in enumerate(names):
        if name in have:
            continue
        at = len(rows)
        before = names[n - 1] if n else None
        if name not in BUILTINS[page] and before in have:
            at = next(i + 1 for i, r in enumerate(rows) if r.kind == "builtin" and r.builtin == before)
        rows.insert(at, Row("builtin", True, builtin=name))
        have.add(name)
    return rows


def placements(db, collection_ids):
    """`{collection_id: {page, …}}`: one `IN` read on `ix_page_rows_collection`.

    A request's read session reads each collection's placements once (access checks read them too).
    """
    ids = list(dict.fromkeys(collection_ids))
    cache = db.info.get("reads")
    missing = [i for i in ids if ("places", i) not in cache] if cache is not None else ids
    found = {collection_id: set() for collection_id in missing}
    if missing:
        for collection_id, page in db.execute(
            select(PageRow.collection_id, PageRow.page).where(PageRow.collection_id.in_(missing))
        ):
            found[collection_id].add(page)
    if cache is None:
        return found
    for collection_id, places in found.items():
        cache[("places", collection_id)] = places
    return {collection_id: set(cache[("places", collection_id)]) for collection_id in ids}


def allowed_pages(collection):
    return SMART_PAGES if collection.is_smart else PAGES


def is_visible(collection):
    """A library collection everyone can see. A hidden one's rows are kept but not shown, and locked."""
    return collection.visibility == "public"


def place(db, collection, page, on):
    """Put a library collection on a page (at the top, as Arrange rows would show it) or take it off.

    A hidden collection's rows are locked: they wait, in place, until it's visible again.
    """
    if not is_visible(collection):
        return
    existing = db.scalar(select(PageRow).where(PageRow.collection_id == collection.id, PageRow.page == page))
    if on and existing is None and page in allowed_pages(collection):
        first = db.scalar(select(func.min(PageRow.position)).where(PageRow.page == page))
        db.add(PageRow(page=page, position=(first or 0) - 1, kind="collection", collection_id=collection.id, shown=True))
    elif not on and existing is not None:
        db.delete(existing)


def set_places(db, collection, pages):
    """Make a library collection's pages exactly `pages`."""
    current = placements(db, [collection.id])[collection.id]
    for page in PAGES:
        if (page in pages) != (page in current):
            place(db, collection, page, page in pages)


def append(db, page, *, collection_id=None, value_id=None):
    """Add a collection or genre row after the page's last row, unless the page already has it."""
    column = PageRow.collection_id if collection_id is not None else PageRow.value_id
    target = collection_id if collection_id is not None else value_id
    if db.scalar(select(PageRow.id).where(column == target, PageRow.page == page)) is not None:
        return False
    last = db.scalar(select(func.max(PageRow.position)).where(PageRow.page == page))
    db.add(
        PageRow(
            page=page,
            position=(last if last is not None else -1) + 1,
            kind="collection" if collection_id is not None else "genre",
            collection_id=collection_id,
            value_id=value_id,
            shown=True,
        )
    )
    return True


def save(db, page, rows):
    """Replace a page's rows with `rows`, in order."""
    db.execute(delete(PageRow).where(PageRow.page == page))
    for position, row in enumerate(rows):
        db.add(
            PageRow(
                page=page,
                position=position,
                kind=row.kind,
                collection_id=row.collection.id if row.kind == "collection" else None,
                value_id=row.value_id if row.kind == "genre" else None,
                builtin=row.builtin if row.kind == "builtin" else None,
                shown=True if row.kind == "collection" else row.shown,
            )
        )


CHOICES = 100


def genre_choices(db, page="movies"):
    """Genres Arrange offers as rows: the 100 most used, by name. One page of `ix_field_values_used`, or on Series of
    `ix_field_values_series` (the genres most series have)."""
    from . import genres, lists

    field = meta.field_by_key(db, "genre")
    if field is None:
        return []
    if page == "series":
        found = paging.fetch_page(db, lists.series_genres_used(field.id), limit=CHOICES)
    else:
        found = paging.fetch_page(db, genres.most_used(field.id).also("d.video_count > 0"), limit=CHOICES)
    return sorted(((row[0], row[1]) for row in found.rows), key=lambda pair: pair[1].casefold())


def read_form(db, page, keys, shown_keys):
    """Rows from the Arrange form, in its order. Unknown or repeated keys are dropped."""
    collection_ids, value_ids = [], []
    for key in keys:
        kind, _, ref = key.partition(":")
        if kind == "c":
            collection_id = public_ids.decode("collection", ref)
            if collection_id is not None:
                collection_ids.append(collection_id)
        elif kind == "g" and ref.isdigit() and page in GENRE_PAGES:
            value_ids.append(int(ref))
    collections = {c.id: c for c in loaders.load_collections(db, collection_ids)}
    genre_field = meta.field_by_key(db, "genre")
    values = {}
    if value_ids and genre_field is not None:
        values = {
            v.id: v.value
            for v in db.scalars(select(FieldValue).where(FieldValue.id.in_(value_ids), FieldValue.field_id == genre_field.id))
        }
    rows, seen, names = [], set(), builtins(page)
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        kind, _, ref = key.partition(":")
        shown = key in shown_keys
        if kind == "b" and ref in names:
            rows.append(Row("builtin", shown, builtin=ref))
        elif kind == "c":
            collection = collections.get(public_ids.decode("collection", ref))
            if collection is None or collection.owner_id is not None or page not in allowed_pages(collection):
                continue
            if not is_visible(collection):
                # Locked while hidden: its box isn't posted, and its row stays where the form put it.
                rows.append(Row("collection", False, collection=collection))
            elif shown:
                rows.append(Row("collection", True, collection=collection))
        elif kind == "g" and ref.isdigit() and int(ref) in values:
            rows.append(Row("genre", shown, value_id=int(ref), value=values[int(ref)]))
    return _with_missing(rows, page, names)
