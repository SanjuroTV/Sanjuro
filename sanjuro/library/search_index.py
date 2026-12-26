"""The search index: names of collections, listed series and visible videos, and the values of every field
but kind that some visible video has (`search_index`, kept by triggers).

Each typed word matches the start of a word in a name (like `\\bsam`); all of them must match. Best match puts
names that start with the first typed word first, then the rest, by name. Approved (2026-11-26): FTS5 lookups
show as `SCAN search_index VIRTUAL TABLE INDEX`, and best match sorts the matches for those words. See
docs/plans/2026-11-26-09-58-44-search.md and docs/plans/2026-11-26-21-00-00-search-every-field.md.

Field values' kind in the index is `field:<field id>`. A collection's says who may see it:
`collection` (public), `collection:hidden` (a hidden library collection) or `collection:p<owner id>` (private).
Every lookup takes a `Seen` and leaves out the collections it doesn't cover, in the same FTS5 statement, and
reports the ones it keeps as `collection`; so counts and pages never take in collections the person can't open.
The search pages are in `sanjuro.web.browse.search`.
"""

import re
from typing import NamedTuple

from sqlalchemy import select, text

from ..models import FieldValue
from .paging import decode_cursor, encode_cursor

# The order kinds appear in, everywhere. Fields' values follow them, a section per field (`FIELD` + its id).
KINDS = ("collection", "series", "movie", "episode", "video")
FIELD = "field:"
VIDEO_KINDS = ("movie", "episode", "video")
SEE_ALL = 48
WORD = re.compile(r"\w+", re.UNICODE)

COLLECTION = "collection"
HIDDEN_COLLECTION = "collection:hidden"
PRIVATE_COLLECTION = "collection:p"  # + the owner's id


class Seen(NamedTuple):
    """Which collections a search may count and show, beyond public ones: this person's private ones
    (`profile_id`), hidden library ones (`hidden`, library editors) and everyone's private ones (`private`)."""

    profile_id: int | None = None
    hidden: bool = False
    private: bool = False


PUBLIC_ONLY = Seen()


def collection_kind(visibility, owner_id):
    """The index kind of a collection, as its triggers write it."""
    if visibility == "public":
        return COLLECTION
    return HIDDEN_COLLECTION if owner_id is None else f"{PRIVATE_COLLECTION}{owner_id}"


def _seen_params(seen):
    seen = seen or PUBLIC_ONLY
    own = f"{PRIVATE_COLLECTION}{seen.profile_id}" if seen.profile_id is not None else None
    return {"own": own, "hidden": int(seen.hidden), "private": int(seen.private)}


# The FTS5 matches a person may see, each collection kind reported as `collection`. `kind` is UNINDEXED: these
# test each match the lookup found, after it, not the table.
_SEEN = """
    (substr(kind, 1, 10) != 'collection' OR kind = 'collection' OR kind = :own
     OR (:hidden AND kind = 'collection:hidden') OR (:private AND substr(kind, 1, 12) = 'collection:p'))
"""
_KIND = "CASE WHEN substr(kind, 1, 10) = 'collection' THEN 'collection' ELSE kind END"


def words(q):
    return WORD.findall(q or "")[:8]


def match_expression(q):
    """Each typed word as a quoted prefix term: `"sam"* "jack"*`. Nothing typed is read as FTS5 syntax."""
    found = words(q)
    return " ".join(f'"{word}"*' for word in found) if found else None


_RANKED = f"""
    SELECT {_KIND} AS kind, ref, name,
           CASE WHEN name LIKE :first ESCAPE '\\' THEN 0 ELSE 1 END AS bucket
    FROM search_index WHERE search_index MATCH :match AND {_SEEN}
"""


def _first_like(q):
    first = words(q)[0]
    return first.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def top(db, q, per_kind, per_field, seen=None):
    """`{kind: [(ref, name), …]}`, best match first, `per_kind[kind]` of each kind and `per_field` of each
    field's values, in one statement."""
    match = match_expression(q)
    if match is None:
        return {}
    limits = " ".join(f"WHEN '{kind}' THEN {int(n)}" for kind, n in per_kind.items())
    sql = f"""
        SELECT kind, ref, name FROM (
            SELECT kind, ref, name,
                   ROW_NUMBER() OVER (PARTITION BY kind ORDER BY bucket, name COLLATE NOCASE, ref) AS n
            FROM ({_RANKED})
        ) WHERE n <= CASE kind {limits} ELSE {int(per_field)} END
        ORDER BY kind, n
    """
    found = {}
    for kind, ref, name in db.execute(text(sql), {"match": match, "first": _first_like(q), **_seen_params(seen)}):
        found.setdefault(kind, []).append((int(ref), name))
    return found


def counts(db, q, seen=None):
    """`{kind: matches}` for these words, in one statement: only the collections `seen` covers."""
    match = match_expression(q)
    if match is None:
        return {}
    sql = f"SELECT {_KIND} AS k, count(*) FROM search_index WHERE search_index MATCH :match AND {_SEEN} GROUP BY k"
    rows = db.execute(text(sql), {"match": match, **_seen_params(seen)})
    return {kind: n for kind, n in rows}


def page(db, q, kind, after=None, limit=None, seen=None):
    """One kind's matches, best first, after a cursor `(bucket, name, ref)`: `(rows, next_cursor)`."""
    limit = limit or SEE_ALL
    match = match_expression(q)
    if match is None:
        return [], None
    params = {"match": match, "first": _first_like(q), "kind": kind, "limit": limit + 1, **_seen_params(seen)}
    where = "kind = :kind"
    if after is not None:
        where += " AND (bucket, name COLLATE NOCASE, ref) > (:b, :n, :r)"
        params.update(b=after[0], n=after[1], r=after[2])
    sql = f"SELECT ref, name, bucket FROM ({_RANKED}) WHERE {where} ORDER BY bucket, name COLLATE NOCASE, ref LIMIT :limit"
    rows = list(db.execute(text(sql), params))
    more = len(rows) > limit
    rows = rows[:limit]
    cursor = encode_cursor([rows[-1][2], rows[-1][1], int(rows[-1][0])]) if more and rows else None
    return [(int(ref), name) for ref, name, _bucket in rows], cursor


def field_values_matching(db, field, q, limit):
    """One field's values with a word starting with each typed word ("coen" → "Joel and Ethan Coen"), best
    match first. The search index's matches for those words (values some visible video has), then those values
    by primary key."""
    rows, _cursor = page(db, q, field_kind(field), limit=limit)
    ids = [ref for ref, _name in rows]
    if not ids:
        return []
    found = {v.id: v for v in db.scalars(select(FieldValue).where(FieldValue.id.in_(ids)))}
    return [found[i] for i in ids if i in found]


def video_ids(db, q, cap=5000):
    """Every video these words find, as the results list them (Save as playlist): one kind after another."""
    found = []
    for kind in VIDEO_KINDS:
        after = None
        while len(found) < cap:
            rows, cursor = page(db, q, kind, after=decode_cursor(after, 3) if after else None, limit=500)
            found.extend(ref for ref, _name in rows)
            if not cursor:
                break
            after = cursor
    return found[:cap]


def field_kind(field):
    return f"{FIELD}{field.id}"


# What the index holds, as the triggers keep it: `(rowid, name, kind, ref)` for each row that belongs.
SOURCES = (
    "SELECT id * 8 + 4, title, kind, id FROM videos WHERE visible = 1",
    "SELECT id * 8 + 3, title, 'series', id FROM series WHERE listed = 1",
    "SELECT id * 8 + 2, title, CASE WHEN visibility = 'public' THEN 'collection' WHEN owner_id IS NULL "
    "THEN 'collection:hidden' ELSE 'collection:p' || owner_id END, id FROM collections WHERE purpose IS NULL",
    "SELECT id * 8 + 1, value, 'field:' || field_id, id FROM field_values "
    "WHERE field_id IS NOT (SELECT id FROM fields WHERE key = 'kind') AND video_count > 0",
)


def rebuild(db):
    """Recreate the index from the tables (`flask search rebuild`). Reads every source row; approved."""
    db.execute(text("DELETE FROM search_index"))
    for source in SOURCES:
        db.execute(text(f"INSERT INTO search_index(rowid, name, kind, ref) {source}"))


def expected_rows(db):
    """`{rowid: (name, kind, ref)}`: what the index should hold (`library.check`). Reads every source row."""
    return {int(rowid): (name, kind, int(ref)) for source in SOURCES for rowid, name, kind, ref in db.execute(text(source))}


def stored_rows(db):
    """`{rowid: (name, kind, ref)}`: what the index holds (`library.check`). Reads the whole index."""
    rows = db.execute(text("SELECT rowid, name, kind, ref FROM search_index"))
    return {int(rowid): (name, kind, int(ref)) for rowid, name, kind, ref in rows}
