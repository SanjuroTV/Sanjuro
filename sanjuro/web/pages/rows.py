"""A page's rows (Arrange rows), what a smart collection lists, and a library collection's row."""

from ... import public_ids
from ...library import pages, rules
from ..common import editable_hand_ordered

SHELF_ROW = 6  # a showcase row's first cards, and each load as it scrolls


def shown_rows(db, page):
    """A page's rows this person sees: the shown ones."""
    return visible_rows(pages.rows_of(db, page))


def visible_rows(rows):
    """The shown rows. A hidden library collection's row isn't shown, for library editors too: a page shows
    what viewers see (`pages.rows_of`)."""
    return [row for row in rows if row.shown]


def collection_listing(db, collection):
    """`(listing, query)` for a smart collection."""
    query = rules.compile_rules(db, collection.rules)
    return query.listing(), query


def row_collection(collection):
    """A library collection's row as data: `{"id", "title", "smart", "remove_from"}`, `remove_from` being its id
    when this person may take entries out of it (a hand-ordered list they can edit), else None."""
    ref = public_ids.encode("collection", collection.id)
    return {
        "id": ref,
        "title": collection.title,
        "smart": collection.is_smart,
        "remove_from": ref if editable_hand_ordered(collection) else None,
    }
