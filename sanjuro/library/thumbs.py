import os
import threading
from pathlib import Path

from .. import full_disk, whole_files
from . import probe

CARD_WIDTH = 480
WIDE_WIDTH = 1280


def thumb_path(data_dir, video_id):
    """The 480px card still the scan writes for every new video."""
    return Path(data_dir) / "thumbs" / f"{video_id}.jpg"


def wide_path(data_dir, video_id):
    """The 1280px still for featured headers, made the first time one is shown."""
    return Path(data_dir) / "thumbs" / "wide" / f"{video_id}.jpg"


def _write(destination, source, duration_s, width, box=None, dar=None):
    """Make a still into a file of its own, then rename it into place, so no one reads half an image."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f"{destination.stem}.{os.getpid()}.{threading.get_ident()}.part.jpg")
    try:
        if probe.make_thumbnail(source, partial, duration_s, width=width, box=box, dar=dar):
            whole_files.put(partial, destination)
            return True
        return False
    finally:
        partial.unlink(missing_ok=True)


def make_wide(data_dir, video_id, source, duration_s, box=None, dar=None):
    """Write the wide still from the same frame as the card still, black bars cropped off by `box` as the card
    still's are, at the shape `dar` when a plugin corrects it (`library.display`). Returns whether it exists now."""
    destination = wide_path(data_dir, video_id)
    if whole_files.there(destination):
        return True
    try:
        _write(destination, source, duration_s, WIDE_WIDTH, box, dar)
    except OSError as error:
        if not full_disk.caused(error):
            raise
    return whole_files.there(destination)


def make_card(data_dir, video_id, source, duration_s, box=None, dar=None):
    """Write the card still again (a change of shape asked for it: `library.display.remake_marker`). Returns
    whether it was made."""
    return _write(thumb_path(data_dir, video_id), source, duration_s, CARD_WIDTH, box, dar)


def make_for(app):
    """A scanner callback that writes `$SANJURO_DATA_DIR/thumbs/<video id>.jpg`, black bars cropped off by `box`.

    It also serves a video already scanned whose bars were just found: the card still is written again, and the
    wide still is removed, to be made again (cropped) the next time a featured header shows it."""
    data_dir = app.config["DATA_DIR"]

    def make(video_id, source, duration_s, box=None):
        from .display import dar_by_id

        # A file a plugin already corrects (a moved file keeps its fingerprint, and what plugins keep by it).
        if _write(thumb_path(data_dir, video_id), source, duration_s, CARD_WIDTH, box, dar_by_id(video_id)):
            wide_path(data_dir, video_id).unlink(missing_ok=True)

    return make
