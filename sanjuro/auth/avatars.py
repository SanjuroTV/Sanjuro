"""Profile pictures: an uploaded photo, kept as a fresh 512 px square JPEG.

Nothing of the upload is kept. It must be a JPEG, PNG or WebP (by its first bytes), at most `MAX_BYTES`, and at
most `MAX_PIXELS` (read from its header by ffprobe before anything decodes it). FFmpeg reads it with that format's
demuxer only, from a local file, crops the middle square (the page has usually cropped it already, see
`static/js/profiles.js`), scales it to `SIZE` and writes a new JPEG without the original's metadata, so where a
photo was taken doesn't come along.

Files live in `$SANJURO_DATA_DIR/avatars/`, named `<profile id>-<token>.jpg`. The token changes with every upload,
so a picture's address changes too and a cached copy is never shown for a new one.
"""

import json
import re
import secrets
import shutil
import tempfile
from pathlib import Path

from ..library import probe

SIZE = 512
MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000
NAME = re.compile(r"(\d+)-[0-9a-f]{16}\.jpg\Z")
# The upload's first bytes, and the demuxer that reads only that format.
FORMATS = (
    (b"\xff\xd8\xff", "jpeg_pipe"),
    (b"\x89PNG\r\n\x1a\n", "png_pipe"),
)
NOT_A_PICTURE = "That file isn’t a picture Sanjuro can read. Use a JPEG, PNG or WebP photo of 10 MB or less."


class PictureError(ValueError):
    pass


def root(data_dir):
    return Path(data_dir) / "avatars"


def path_for(data_dir, name, profile_id=None):
    """The file for a stored name, or None for a name that isn't one of ours (or, with `profile_id`, not this
    profile's)."""
    match = NAME.match(name or "")
    if match is None or (profile_id is not None and int(match.group(1)) != int(profile_id)):
        return None
    return root(data_dir) / name


def remove(data_dir, name):
    path = path_for(data_dir, name)
    if path is not None:
        path.unlink(missing_ok=True)


def _format(data):
    for magic, demuxer in FORMATS:
        if data.startswith(magic):
            return demuxer
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp_pipe"
    return None


def _dimensions(ffprobe, demuxer, source):
    result = probe.run_tool(
        [ffprobe, "-v", "error", "-protocol_whitelist", "file", "-f", demuxer, "-i", str(source),
         "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json"],
        text=True,
    )  # fmt: skip
    if result is None or result.returncode != 0:
        return None
    try:
        stream = json.loads(result.stdout)["streams"][0]
        return int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def save(data_dir, profile_id, data):
    """Store an upload as this profile's picture. Returns the new file's name; PictureError when it can't be one."""
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ffmpeg is None or ffprobe is None:
        raise PictureError("FFmpeg isn’t installed on the server, so pictures can’t be used.")
    if not data or len(data) > MAX_BYTES:
        raise PictureError(NOT_A_PICTURE)
    demuxer = _format(data)
    if demuxer is None:
        raise PictureError(NOT_A_PICTURE)
    name = f"{int(profile_id)}-{secrets.token_hex(8)}.jpg"
    target = root(data_dir) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        source, out = Path(folder) / "upload", Path(folder) / "out.jpg"
        source.write_bytes(data)
        size = _dimensions(ffprobe, demuxer, source)
        if size is None or min(size) < 1 or size[0] * size[1] > MAX_PIXELS:
            raise PictureError(NOT_A_PICTURE)
        result = probe.run_tool(
            [ffmpeg, "-v", "error", "-y", "-protocol_whitelist", "file", "-f", demuxer, "-i", str(source),
             "-frames:v", "1", "-vf", f"crop='min(iw,ih)':'min(iw,ih)',scale={SIZE}:{SIZE},setsar=1",
             "-map_metadata", "-1", "-q:v", "3", "-f", "image2", "-c:v", "mjpeg", str(out)],
        )  # fmt: skip
        if result is None or result.returncode != 0 or not out.is_file() or not out.stat().st_size:
            raise PictureError(NOT_A_PICTURE)
        out.replace(target)
    return name


def copy_in(data_dir, profile_id, data):
    """A picture from a backup: already one of ours, but read and written again all the same."""
    return save(data_dir, profile_id, data)
