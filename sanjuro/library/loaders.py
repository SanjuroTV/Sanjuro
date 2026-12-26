"""Rows by primary key, in the order asked for, reusing the ones the session already holds: one read for the
rest. What pages use to load the ids a listing returned (see "Read in bulk" in the database rules)."""

from sqlalchemy import inspect, select
from sqlalchemy.orm.util import identity_key

from ..models import Collection, FieldValue, Series, Video


def _load(db, model, ids):
    """Rows by id, in the given order: one primary-key read for the ones the session doesn't already hold."""
    ids = list(ids)
    if not ids:
        return []
    found, missing = {}, []
    for row_id in dict.fromkeys(ids):
        held = db.identity_map.get(identity_key(model, row_id))
        if held is not None and not inspect(held).expired_attributes:
            found[row_id] = held
        else:
            missing.append(row_id)
    if missing:
        found.update((row.id, row) for row in db.scalars(select(model).where(model.id.in_(missing))))
    return [found[i] for i in ids if i in found]


def load_videos(db, ids):
    """Videos by id, in the given order, via primary-key reads."""
    return _load(db, Video, ids)


def load_collections(db, ids):
    return _load(db, Collection, ids)


def load_series(db, ids):
    return _load(db, Series, ids)


def load_values(db, ids):
    """Field values by id, in the given order, via primary-key reads."""
    return _load(db, FieldValue, ids)
