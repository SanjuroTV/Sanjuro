"""The shape a video's picture is shown at when a plugin corrects its file's own (Touch-ups' Picture shape:
docs/plans/2026-12-14-22-34-04-touchups.md), for the pictures Sanjuro draws from the file and what clients are told.

Plugins answer through `provides["display_shape"]` (`plugin_host.display_shapes`); with none, a video is shown at
its file's own shape and nothing here changes how a picture is drawn.
"""

from math import gcd
from pathlib import Path

from sqlalchemy.orm import Session

from .. import plugin_host
from ..db import engine
from . import probe


def shapes(db, videos):
    """`{video_id: (width, height)}`: the size each of these videos is shown at, where a plugin corrects it."""
    return plugin_host.display_shapes(db, list(videos)) if videos else {}


def dar(size):
    """An ffmpeg ratio (`"4/3"`) for a `(width, height)`, or None."""
    if not size:
        return None
    width, height = (int(round(v)) for v in size)
    if width <= 0 or height <= 0:
        return None
    common = gcd(width, height)
    return f"{width // common}/{height // common}"


def dar_of(db, video):
    """The ffmpeg ratio a video's pictures are drawn at, when a plugin corrects its shape; else None."""
    return dar(shapes(db, [video]).get(video.id))


def dar_by_id(video_id):
    """`dar_of` for a video by id, in a session of its own (the scan's thumbnailer, which has none)."""
    from ..models import Video

    if not plugin_host.offers("display_shape"):
        return None
    with Session(engine()) as db:
        video = db.get(Video, video_id)
        return dar_of(db, video) if video is not None else None


def served(doc, size=None):
    """`(width, height)` a file is shown at: a plugin's `size`, else its own (its probe's size and pixel shape), or
    `(None, None)` when the probe doesn't say."""
    if size:
        return int(size[0]), int(size[1])
    doc = doc if isinstance(doc, dict) else {}
    shape = probe.picture_shape(doc)
    if shape is None:
        return None, None
    height = int(doc["height"])
    return int(round(height * shape)), height


# Card stills a change of shape asked to be made again: `thumbs/<id>.remake` beside the still. The next request for the
# still makes it (`web.browse.media`), as the wide one is made on first request.


def remake_marker(data_dir, video_id):
    return Path(data_dir) / "thumbs" / f"{video_id}.remake"
