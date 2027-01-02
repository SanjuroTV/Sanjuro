"""Media: the video file, its stills, series posters and stills, collection covers, and subtitles."""

from pathlib import Path

import mimetypes
from zlib import adler32

from flask import Response, abort, current_app, g, request, send_file
from sqlalchemy import select
from werkzeug.exceptions import RequestedRangeNotSatisfiable
from werkzeug.http import parse_range_header
from werkzeug.wsgi import wrap_file

from ...auth import media_keys
from ...auth.permissions import deny
from ...db import get_db
from ... import activity
from ... import plugin_host
from ... import whole_files
from ...library import art, display, lists, subtitles as subtitle_files
from ...library.thumbs import make_card, make_wide, thumb_path, wide_path
from ...models import CollectionItem, Series, Video
from ..common import (
    browse_bp,
    can_view_library,
    series_or_404,
    viewer_required,
    visible_collection_or_404,
    visible_video_or_404,
)


PLACEHOLDER = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 9">'
    '<rect width="16" height="9" fill="#2a2f38"/>'
    '<path d="M6.5 2.8v3.4l3-1.7z" fill="#5c6573"/></svg>'
)

# Firefox and Chrome ask for the rest of the file in one open range (`bytes=N-`). Sending all of it holds a
# worker thread until the browser finishes reading, and a background tab stops after its buffer fills, so the
# connection stays open for the rest of the movie. One slice ends the response; the player asks for the next.
# A range with an end is sent whole: Apple's players (Safari, AirPlay, AVPlayer) send those, and fail on a
# shorter answer ("content range mismatch").
MEDIA_SLICE = 2 * 1024 * 1024


def _content_dir():
    return Path(current_app.config["CONTENT_DIR"]).resolve()


def _content_file(relative):
    root = _content_dir()
    path = (root / relative).resolve()
    if root not in path.parents or not path.is_file():
        abort(404)
    return path


class _SeekingFile:
    """File wrapper for `/media`. Gunicorn's own can only read forward, and Werkzeug then walks from byte 0
    to the range it was asked for. A movie's index is at the end, so that walk reads the whole file before
    a picture can start. This one seeks, which is the path Werkzeug uses when `seekable()` is true."""

    def __init__(self, file, buffer_size=8192):
        self.file = file
        self.buffer_size = buffer_size

    def close(self):
        self.file.close()

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        return self.file.seek(offset, whence)

    def tell(self):
        return self.file.tell()

    def __iter__(self):
        return self

    def __next__(self):
        data = self.file.read(self.buffer_size)
        if data:
            return data
        raise StopIteration


class _SplicedFile:
    """A video's file with part of it replaced (`plugin_host.media_header`), read as
    one file: the file's bytes before `start`, the replacement, then the file's bytes after `start + length`.
    Seekable, so ranges are read from where they start. The original file is never written."""

    def __init__(self, path, header):
        self.file = open(path, "rb")
        self.part = open(header["path"], "rb")
        self.start = int(header["start"])
        self.after = self.start + int(header["length"])
        self.part_size = Path(header["path"]).stat().st_size
        self.size = int(header["size"]) - int(header["length"]) + self.part_size
        self.position = 0

    def close(self):
        self.file.close()
        self.part.close()

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        base = {0: 0, 1: self.position, 2: self.size}[whence]
        self.position = min(max(base + offset, 0), self.size)
        return self.position

    def tell(self):
        return self.position

    def read(self, count=-1):
        if count is None or count < 0:
            count = self.size - self.position
        chunks = []
        while count > 0 and self.position < self.size:
            at = self.position
            if at < self.start:
                source, offset, left = self.file, at, self.start - at
            elif at < self.start + self.part_size:
                source, offset, left = self.part, at - self.start, self.start + self.part_size - at
            else:
                source, offset, left = self.file, self.after + at - self.start - self.part_size, self.size - at
            source.seek(offset)
            data = source.read(min(count, left))
            if not data:
                break
            chunks.append(data)
            self.position += len(data)
            count -= len(data)
        return b"".join(chunks)


def _matching_header(db, video, path):
    """A plugin's replacement for part of this file (`plugin_host.media_header`) when it was made for the file as it
    is now (its size and time) and its file is there, else None: the file is then sent as it is."""
    if not plugin_host.offers("media_header"):
        return None
    header = plugin_host.media_header(db, video)
    if header is None:
        return None
    try:
        stat = path.stat()
        part = Path(header["path"])
        if stat.st_size != int(header["size"]) or abs(stat.st_mtime - float(header["mtime"])) > 1e-3 or not part.is_file():
            return None
    except (OSError, TypeError, ValueError, KeyError):
        return None
    return header


def _send_spliced(path, header):
    """The file with its replacement, as `send_file` sends a file: ranges, a length, a time and an ETag that names
    the replacement, so a cached range of the original is never mixed with it."""
    spliced = _SplicedFile(path, header)
    stat = path.stat()
    response = Response(
        wrap_file(request.environ, spliced),
        mimetype=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        direct_passthrough=True,
    )
    response.content_length = spliced.size
    response.last_modified = stat.st_mtime
    response.cache_control.no_cache = True
    response.cache_control.max_age = 0
    check = adler32(str(path).encode()) & 0xFFFFFFFF
    response.set_etag(f"{stat.st_mtime}-{stat.st_size}-{check}-{header['tag']}")
    try:
        return response.make_conditional(request.environ, accept_ranges=True, complete_length=spliced.size)
    except RequestedRangeNotSatisfiable:
        spliced.close()
        raise


def _limited_range(header, size):
    """An open range (`bytes=N-`) shortened to `MEDIA_SLICE` bytes, or None to send what was asked.

    A range with an end, a suffix (`bytes=-N`), a list of ranges, or a header that doesn't parse is left for
    `send_file`: Apple's players reject a response shorter than the range they named."""
    parsed = parse_range_header(header) if header else None
    if parsed is None or parsed.units != "bytes" or len(parsed.ranges) != 1 or size <= 0:
        return None
    start, end = parsed.ranges[0]
    if start < 0 or end is not None or start >= size or size - start <= MEDIA_SLICE:
        return None
    return f"bytes={start}-{start + MEDIA_SLICE - 1}"


@browse_bp.get("/media/<video:video_id>")
def media(video_id):
    """The file, for someone signed in who may watch, or with a key from the watch page (`?k=`, for AirPlay)."""
    db = get_db()
    viewer = g.principal if can_view_library() else media_keys.viewer(db, request.args.get("k"), video_id)
    if viewer is None:
        return deny()
    profile_id = viewer.profile.id if viewer.profile is not None else None
    video = db.get(Video, video_id)
    if video is None or not video.visible:
        abort(404)
    path = _content_file(video.file.path)
    # A plugin's corrected header, read by key; with none, the file is sent exactly as it is on disk.
    header = _matching_header(db, video, path)
    db.rollback()
    activity.touch(profile_id)
    size = path.stat().st_size if header is None else int(header["size"]) - int(header["length"]) + Path(header["path"]).stat().st_size
    limited = _limited_range(request.environ.get("HTTP_RANGE"), size)
    if limited is not None:
        request.environ["HTTP_RANGE"] = limited
    # Installed for this response: Gunicorn has already set a wrapper that can't seek.
    request.environ["wsgi.file_wrapper"] = _SeekingFile
    if header is not None:
        return _send_spliced(path, header)
    return send_file(path, conditional=True, max_age=0)


def _image(relative):
    if relative:
        root = _content_dir()
        path = (root / relative).resolve()
        if root in path.parents and path.is_file():
            return send_file(path, max_age=3600)
    return Response(PLACEHOLDER, mimetype="image/svg+xml", headers={"Cache-Control": "max-age=3600"})


def _wants_wide():
    return request.args.get("size") == "wide"


def _art_file(value, wide):
    """A chosen image's file when it's on disk, else None (and the automatic image stands in)."""
    if not value:
        return None
    path = art.file_for(current_app.config["DATA_DIR"], value, small=not wide)
    return path if path is not None and path.is_file() else None


def _stamp(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _video_image(db, video, wide):
    """A video's image: the chosen still, else the scan's still (made wide on first request), else a poster."""
    chosen = _art_file(video.art_still, wide)
    if chosen:
        return send_file(chosen, max_age=3600)
    data_dir = current_app.config["DATA_DIR"]
    video_id = video.id
    poster = video.poster_path or (video.series.poster_path if video.series else None)
    if wide:
        wide_file = wide_path(data_dir, video_id)
        if not whole_files.there(wide_file):
            source = (_content_dir() / video.file.path).resolve()
            duration = video.duration_s
            box = art.stored_bars(video.file.probe)
            dar = display.dar_of(db, video)
            db.rollback()  # don't hold a read transaction while ffmpeg runs
            if _content_dir() in source.parents and source.is_file():
                make_wide(data_dir, video_id, source, duration, box, dar)
        if whole_files.there(wide_file):
            return send_file(wide_file, max_age=3600)
    made = thumb_path(data_dir, video_id)
    marker = display.remake_marker(data_dir, video_id)
    if marker.is_file():
        # Its shape changed (`plugin_api.library.picture_changed`): the card still is made again. The marker goes
        # once it's made, so a still that couldn't be (ffmpeg failed, the file is away) is tried on the next request.
        source = (_content_dir() / video.file.path).resolve()
        duration, box, dar = video.duration_s, art.stored_bars(video.file.probe), display.dar_of(db, video)
        db.rollback()
        asked = _stamp(marker)
        if _content_dir() in source.parents and source.is_file() and make_card(data_dir, video_id, source, duration, box, dar):
            # Not when the shape changed again meanwhile: that change's still is still to be made.
            if _stamp(marker) == asked:
                marker.unlink(missing_ok=True)
    if whole_files.there(made):
        return send_file(made, max_age=3600)
    return _image(poster)


@browse_bp.get("/thumb/<video:video_id>")
@viewer_required
def thumb(video_id):
    """The card still. `?size=wide` asks for the 1280px still, made on first request; the card still stands in if it can't be made."""
    db = get_db()
    return _video_image(db, visible_video_or_404(db, video_id), _wants_wide())


@browse_bp.get("/thumb/<video:video_id>/poster")
@viewer_required
def video_poster(video_id):
    """A movie's poster from a lookup, else the folder's poster file; 404 with neither."""
    db = get_db()
    video = visible_video_or_404(db, video_id)
    chosen = _art_file(video.art_poster, True)
    if chosen:
        return send_file(chosen, max_age=3600)
    if video.poster_path:
        return _image(video.poster_path)
    abort(404)


@browse_bp.get("/series/<series:series_id>/poster")
@viewer_required
def series_poster(series_id):
    """The chosen poster, else the folder's poster.jpg. Unlisted series: library editors only, as their pages."""
    series = series_or_404(get_db(), series_id)
    chosen = _art_file(series.art_poster, True)
    if chosen:
        return send_file(chosen, max_age=3600)
    return _image(series.poster_path) if series.poster_path else _image(None)


def _series_still(db, series, wide):
    """The chosen still, else the first visible episode's image, as the series card shows today."""
    chosen = _art_file(series.art_still, wide)
    if chosen:
        return send_file(chosen, max_age=3600)
    first = lists.episode_thumbs(db, [series.id]).get(series.id)
    video = db.get(Video, first) if first else None
    return _video_image(db, video, wide) if video is not None else _image(None)


@browse_bp.get("/series/<series:series_id>/still")
@viewer_required
def series_still(series_id):
    db = get_db()
    return _series_still(db, series_or_404(db, series_id), _wants_wide())


COLLECTION_IMAGE_ITEMS = 12


@browse_bp.get("/c/<collection:collection_id>/thumb")
@viewer_required
def collection_thumb(collection_id):
    """The chosen still, else the image of the first entry that's showing.

    Reads at most a dozen entries from `(collection_id, position, id)`, each
    by primary key. Smart collections have no stored entries: they show their
    name until someone chooses a frame.
    """
    db = get_db()
    collection = visible_collection_or_404(db, collection_id)
    wide = _wants_wide()
    chosen = _art_file(collection.art_still, wide)
    if chosen:
        return send_file(chosen, max_age=3600)
    if collection.is_smart:
        return _image(None)
    rows = db.execute(
        select(CollectionItem.video_id, CollectionItem.series_id)
        .where(CollectionItem.collection_id == collection.id)
        .order_by(CollectionItem.position, CollectionItem.id)
        .limit(COLLECTION_IMAGE_ITEMS)
    ).all()
    for video_id, series_id in rows:
        if video_id is not None:
            video = db.get(Video, video_id)
            if video is not None and video.visible:
                return _video_image(db, video, wide)
        else:
            series = db.get(Series, series_id)
            if series is not None and series.listed:
                return _series_still(db, series, wide)
    return _image(None)


@browse_bp.get("/subtitles/<video:video_id>/<path:name>")
@viewer_required
def subtitles(video_id, name):
    db = get_db()
    video = visible_video_or_404(db, video_id)
    path = subtitle_files.track_path(db, current_app.config["DATA_DIR"], video.file.fingerprint, name)
    db.rollback()
    if path is None:
        abort(404)
    return send_file(path, mimetype="text/vtt", conditional=True, max_age=0)
