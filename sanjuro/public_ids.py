"""Short public ids for videos, series and collections.

A public id is the internal integer id, scrambled with a secret key and written
in base64url. Nothing is stored and nothing is looked up: encoding and decoding
are pure functions of the id and the key.

- **Length grows with the id.** An id gets the shortest length `L` (4 to 11
  characters) whose space is at least 1024 times larger than the ids that
  length holds: `id < 2 ** (6L - 10)`. Up to 16,383 that's 4 characters, up to
  about a million 5, up to about 67 million 6.
- **1 in 1024 strings is valid.** The id is shifted left 10 bits before
  scrambling, and decoding rejects anything whose low 10 bits aren't zero, so
  guessing finds a real id about once per thousand tries.
- **Not sequential.** The scramble is a keyed Feistel permutation of the whole
  `6L`-bit space, separate for each kind and length, so neighbouring ids look
  unrelated and the same number gives different strings for a video and a
  series.

The key is made by the first migration and kept in the `settings` table, so it
travels with the database. Changing it changes every URL.
"""

import hashlib

from flask import current_app
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from werkzeug.routing import BaseConverter, ValidationError

from .db import engine
from .models import Collection, LibraryStats, Series, Setting, Video

KEY_SETTING = "public_id_key"
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
INDEX = {char: number for number, char in enumerate(ALPHABET)}
MIN_LENGTH = 4
MAX_LENGTH = 11
SPARSITY_BITS = 10
ROUNDS = 6
KINDS = {"video": b"v", "series": b"s", "collection": b"c"}
_EXTENSION = "sanjuro.public_id_hasher"


def _ceiling(length):
    """Ids below this get at most `length` characters."""
    return 1 << (6 * length - SPARSITY_BITS)


def _floor(length):
    return 1 if length == MIN_LENGTH else _ceiling(length - 1)


def _load_key():
    """Read the key the first migration made. Never written here: the caller may hold a write transaction. In the core's scope:
    the first to need it after a start may be a plugin."""
    from .plugin_host import access

    with access.scope(None), Session(engine()) as read:
        value = read.scalar(select(Setting.value).where(Setting.key == KEY_SETTING))
    if value is None:
        raise RuntimeError("The public id key is missing. Run `flask db upgrade`.")
    return bytes.fromhex(value)


def _hasher():
    """A keyed BLAKE2b to copy for each round; loaded once per app."""
    hasher = current_app.extensions.get(_EXTENSION)
    if hasher is None:
        hasher = hashlib.blake2b(key=_load_key(), digest_size=8)
        current_app.extensions[_EXTENSION] = hasher
    return hasher


def _round(base, tag, length, number, half_value, mask):
    hasher = base.copy()
    hasher.update(tag + bytes((length, number)) + half_value.to_bytes(8, "big"))
    return int.from_bytes(hasher.digest(), "big") & mask


def _permute(kind, length, value, *, inverse=False):
    base = _hasher()
    tag = KINDS[kind]
    half = 3 * length
    mask = (1 << half) - 1
    left, right = value >> half, value & mask
    if inverse:
        for number in reversed(range(ROUNDS)):
            left, right = right ^ _round(base, tag, length, number, left, mask), left
    else:
        for number in range(ROUNDS):
            left, right = right, left ^ _round(base, tag, length, number, right, mask)
    return (left << half) | right


def encode(kind, number):
    """The public id for an internal id."""
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise TypeError(f"A {kind} public id needs a positive integer id, not {number!r}.")
    length = MIN_LENGTH
    while number >= _ceiling(length):
        length += 1
        if length > MAX_LENGTH:
            raise ValueError(f"{kind} id {number} is too large for a public id.")
    value = _permute(kind, length, number << SPARSITY_BITS)
    chars = []
    for _ in range(length):
        chars.append(ALPHABET[value & 63])
        value >>= 6
    return "".join(reversed(chars))


def decode(kind, text):
    """The internal id for a public id, or None if it isn't one."""
    if not isinstance(text, str) or not MIN_LENGTH <= len(text) <= MAX_LENGTH:
        return None
    value = 0
    for char in text:
        digit = INDEX.get(char)
        if digit is None:
            return None
        value = (value << 6) | digit
    plain = _permute(kind, len(text), value, inverse=True)
    if plain & ((1 << SPARSITY_BITS) - 1):
        return None
    number = plain >> SPARSITY_BITS
    # Each id has one length; a shorter id spelled long is not an id.
    return number if number >= _floor(len(text)) else None


def decode_all(kind, texts):
    """Internal ids for the valid public ids among `texts`, in order, without duplicates."""
    found = []
    for text in texts:
        number = decode(kind, text)
        if number is not None and number not in found:
            found.append(number)
    return found


COUNTERS = {
    "video": (Video, LibraryStats.last_video_id),
    "series": (Series, LibraryStats.last_series_id),
    "collection": (Collection, LibraryStats.last_collection_id),
}


def new_id(db, kind):
    """The internal id for a new row. Never one a deleted row had, so an old URL can't open something else.

    SQLite reuses the highest rowid after it's deleted; this keeps a high-water
    mark in `library_stats` instead. `max(id)` is a single seek, and covers rows
    inserted without this (tests).
    """
    model, column = COUNTERS[kind]
    highest = select(func.coalesce(func.max(model.id), 0)).scalar_subquery()
    return db.execute(
        update(LibraryStats)
        .where(LibraryStats.id == 1)
        .values({column: func.max(column, highest) + 1})
        .returning(column)
    ).scalar_one()


class _Converter(BaseConverter):
    """`<video:video_id>`: the URL holds a public id, the view gets the internal id."""

    kind = ""
    regex = r"[A-Za-z0-9_-]{4,11}"

    def to_python(self, value):
        number = decode(self.kind, value)
        if number is None:
            raise ValidationError()
        return number

    def to_url(self, value):
        """An internal id, or a public id as card data carries it (`web/pages/cards.py`)."""
        if isinstance(value, str):
            if decode(self.kind, value) is None:
                raise ValueError(f"{value!r} isn't a {self.kind} public id.")
            return value
        return encode(self.kind, value)


class VideoConverter(_Converter):
    kind = "video"


class SeriesConverter(_Converter):
    kind = "series"


class CollectionConverter(_Converter):
    kind = "collection"


def init_app(app):
    """Register the URL converters and the `public_id` template filter. Call before adding routes."""
    app.url_map.converters.update(video=VideoConverter, series=SeriesConverter, collection=CollectionConverter)
    app.jinja_env.filters["public_id"] = lambda number, kind: encode(kind, number)
