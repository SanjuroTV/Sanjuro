"""The Sets strip on Browse → Videos: visible sets, A–Z, as collection cards."""

from ...library import sets
from .cards import Cards


def strip(db):
    """Cards for the visible sets (at most `sets.STRIP`): one range on `ix_collections_sets`, then one read."""
    ids = sets.visible_sets(db)
    if not ids:
        return []
    return Cards(db, collection_ids=ids).collections(ids)
