"""Keyset pagination shared by every list in the library.

A `Listing` names an index range (its FROM and WHERE) and the index columns it
is ordered by, ending with a unique id. A page is "the next N rows after this
cursor", found with one row-value comparison so SQLite seeks into the index
instead of counting past earlier rows. Membership can change between page
loads; a cursor holds values, not a row reference, so it keeps working when its
row is gone.
"""

import base64
import binascii
import json
from dataclasses import dataclass, field, replace

from sqlalchemy import text

PAGE_SIZE = 48


@dataclass(frozen=True)
class Order:
    name: str
    label: str
    # Sort columns by role; a Listing maps roles to its own column expressions.
    roles: tuple[str, ...]
    descending: bool = False


ORDERS = {
    "newest": Order("newest", "Newest first", ("year_missing", "year_desc", "sort_title")),
    "oldest": Order("oldest", "Oldest first", ("year_missing", "year_asc", "sort_title")),
    "title": Order("title", "Title A to Z", ("sort_title",)),
    "title_desc": Order("title_desc", "Title Z to A", ("sort_title",), descending=True),
    "added": Order("added", "Recently added", (), descending=True),
}
DEFAULT_ORDER = "newest"


def order_named(name):
    return ORDERS.get(name) or ORDERS[DEFAULT_ORDER]


@dataclass(frozen=True)
class Listing:
    """One index range in display order.

    `keys` are the ORDER BY columns, all ascending in the index and ending with
    a unique id; `descending` reads the index backwards. `select` lists the
    extra expressions to return before the keys.
    """

    from_: str
    where: tuple[str, ...]
    keys: tuple[str, ...]
    select: tuple[str, ...]
    params: dict = field(default_factory=dict)
    descending: bool = False

    def also(self, condition, **params):
        return replace(self, where=self.where + (condition,), params={**self.params, **params})


@dataclass
class Page:
    rows: list
    next_cursor: str | None
    prev_cursor: str | None


def encode_cursor(values):
    raw = json.dumps(list(values), separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor, size):
    """The cursor's values, or None when it's malformed or doesn't fit the listing."""
    if not cursor:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(values, list) or len(values) != size:
        return None
    if not all(isinstance(v, (int, str)) and not isinstance(v, bool) for v in values):
        return None
    return values


def listing_sql(listing, *, comparison, ascending, limit):
    columns = ", ".join(listing.select + listing.keys)
    where = list(listing.where)
    params = dict(listing.params)
    if comparison:
        op, values = comparison
        placeholders = ", ".join(f":_k{i}" for i in range(len(values)))
        where.append(f"({', '.join(listing.keys)}) {op} ({placeholders})")
        params.update({f"_k{i}": v for i, v in enumerate(values)})
    direction = "" if ascending else " DESC"
    order = ", ".join(f"{key}{direction}" for key in listing.keys)
    sql = f"SELECT {columns} FROM {listing.from_}"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY {order}"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return sql, params


def page_sql(listing, *, after=None, before=None, limit=PAGE_SIZE):
    """The SQL and parameters for one page, for running or for EXPLAIN QUERY PLAN."""
    forward = before is None
    cursor = after if forward else before
    ascending = not listing.descending if forward else listing.descending
    comparison = None
    if cursor is not None:
        comparison = (">" if ascending else "<", cursor)
    return listing_sql(listing, comparison=comparison, ascending=ascending, limit=limit + 1)


def fetch_page(db, listing, *, after=None, before=None, limit=PAGE_SIZE):
    """Fetch one page. `after`/`before` are encoded cursors; bad ones mean the first page."""
    size = len(listing.keys)
    after_values = decode_cursor(after, size)
    before_values = decode_cursor(before, size) if after_values is None else None
    sql, params = page_sql(listing, after=after_values, before=before_values, limit=limit)
    rows = db.execute(text(sql), params).all()
    more = len(rows) > limit
    rows = rows[:limit]
    if before_values is not None:
        rows.reverse()
    key_count = len(listing.keys)

    def cursor_of(row):
        return encode_cursor(row[-key_count:])

    if before_values is not None:
        next_cursor = cursor_of(rows[-1]) if rows else encode_cursor(before_values)
        prev_cursor = cursor_of(rows[0]) if rows and more else None
    else:
        next_cursor = cursor_of(rows[-1]) if rows and more else None
        prev_cursor = cursor_of(rows[0]) if rows and after_values is not None else None
    return Page(rows=[tuple(row[: len(listing.select)]) for row in rows], next_cursor=next_cursor, prev_cursor=prev_cursor)


def key_of(db, listing, id_expression, id_value):
    """The key tuple of one row in a listing, or None if the row isn't in it."""
    match = listing.also(f"{id_expression} = :_row_id", _row_id=id_value)
    sql, params = listing_sql(match, comparison=None, ascending=True, limit=1)
    row = db.execute(text(sql), params).first()
    return None if row is None else list(row[len(listing.select) :])


def following(db, listing, key, limit):
    """The rows after `key` in display order: "Up next"."""
    ascending = not listing.descending
    sql, params = listing_sql(listing, comparison=(">" if ascending else "<", key), ascending=ascending, limit=limit)
    return [tuple(row[: len(listing.select)]) for row in db.execute(text(sql), params)]


def preceding(db, listing, key, limit):
    """The rows before `key` in an ascending listing, nearest first."""
    sql, params = listing_sql(listing, comparison=("<", key), ascending=False, limit=limit)
    return [tuple(row[: len(listing.select)]) for row in db.execute(text(sql), params)]


def before(db, listing, key, limit):
    """The rows before `key` in display order, nearest first: "Previous". The listing's index read the other way."""
    ascending = not listing.descending
    sql, params = listing_sql(listing, comparison=("<" if ascending else ">", key), ascending=not ascending, limit=limit)
    return [tuple(row[: len(listing.select)]) for row in db.execute(text(sql), params)]


def last(db, listing):
    """The last row in display order, or None."""
    sql, params = listing_sql(listing, comparison=None, ascending=listing.descending, limit=1)
    row = db.execute(text(sql), params).first()
    return None if row is None else tuple(row[: len(listing.select)])
