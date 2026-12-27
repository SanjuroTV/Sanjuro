"""A video's subtitle tracks, for a plugin that makes them. The core stores the file and the row. A plugin passes
the WebVTT, the language, and whether the track is auto-generated; it does not choose a path. A real track
removes the auto-generated one in that language."""

from ..library.subtitles import (
    TWO_LETTER,
    add_track as _add_track,
    iso1,
    label,
    path_of,
    real_languages as _real_languages,
    remove_track as _remove_track,
    rows_for_many as _rows_for_many,
    track_info as _track_info,
    tracks_for as _tracks_for,
)
from ..plugin_host.access import core_api, core_write

# These read and write the catalog, so they run in the core's scope whatever scope calls them.
add_track = core_write("subtitles")(_add_track)
remove_track = core_write("subtitles")(_remove_track)
track_info = core_api(_track_info)
tracks_for = core_api(_tracks_for)
rows_for_many = core_api(_rows_for_many)


def _languages(db, media_file, rows=None):
    if rows is None:
        rows = _rows_for_many(db, [media_file.fingerprint]).get(media_file.fingerprint, [])
    return _real_languages(media_file, rows)


real_languages = core_api(_languages)

__all__ = [
    "TWO_LETTER", "add_track", "iso1", "label", "path_of", "real_languages", "remove_track", "rows_for_many",
    "track_info", "tracks_for",
]
