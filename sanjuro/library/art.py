"""Custom images: a frame someone chose for a video, series or collection.

A column holding NULL means automatic: the image is picked the same way as
before custom images existed. A set column holds `<owner>/<id>/<shape>-<token>`,
the files' path under `$SANJURO_DATA_DIR/art/` without the size suffix or
extension. Files belong to one owner, so replacing or resetting an image can
delete the old files without checking for other users; the token changes with
each choice, so URLs carrying it never serve a stale copy.
"""

import os
import re
import secrets
import shutil
import threading
from fractions import Fraction
from pathlib import Path

from .. import whole_files
from . import probe

OWNERS = ("video", "series", "collection")
# Each shape's output files: (suffix, width, height). The first is the large one.
SHAPES = {
    "still": (16 / 9, (("", 1280, 720), ("-sm", 480, 270))),
    "poster": (2 / 3, (("", 400, 600),)),
}
# `work/…`: images from before metadata was kept on videos, still where they were.
VALUE = re.compile(r"(video|work|series|collection)/(\d+)/(still|poster)-([0-9a-f]{8})\Z")
FRAME_WIDTHS = (320, 1280)
# Where black bars are looked for: these fractions of the duration, one second each.
BAR_SAMPLES = (0.12, 0.24, 0.36, 0.48, 0.6, 0.72, 0.84)
BAR_TOLERANCE = 0.01
EDGE = 2  # source pixels a trimmed edge moves inward


class ArtError(Exception):
    pass


def root(data_dir):
    return Path(data_dir) / "art"


def token(value):
    """The part of a value that changes with each choice, for cache-busting URLs; None when unset."""
    return value.rsplit("-", 1)[1] if value else None


def file_for(data_dir, value, *, small=False):
    """The file for a stored value, or None for a value that isn't one of ours."""
    match = VALUE.match(value or "")
    if match is None:
        return None
    suffix = "-sm" if small and match.group(3) == "still" else ""
    return root(data_dir) / f"{value}{suffix}.jpg"


def parts(data_dir, value):
    """`(shape, [(suffix, path)])` for a stored value, or None for a value that isn't one of ours."""
    match = VALUE.match(value or "")
    if match is None:
        return None
    shape = match.group(3)
    return shape, [(suffix, root(data_dir) / f"{value}{suffix}.jpg") for suffix, _w, _h in SHAPES[shape][1]]


def _files(data_dir, value):
    match = VALUE.match(value or "")
    if match is None:
        return []
    return [root(data_dir) / f"{value}{suffix}.jpg" for suffix, _w, _h in SHAPES[match.group(3)][1]]


def remove(data_dir, value):
    """Delete a value's files, and its owner's folder once empty. Missing files are fine."""
    files = _files(data_dir, value)
    for path in files:
        path.unlink(missing_ok=True)
    if files:
        try:
            files[0].parent.rmdir()
        except OSError:
            pass


def remove_owner(data_dir, owner, owner_id):
    """Delete every image of one owner, such as a deleted collection."""
    shutil.rmtree(root(data_dir) / owner / str(int(owner_id)), ignore_errors=True)


def new_value(owner, owner_id, shape):
    if owner not in OWNERS or shape not in SHAPES:
        raise ValueError((owner, shape))
    return f"{owner}/{int(owner_id)}/{shape}-{secrets.token_hex(4)}"


def duplicate(data_dir, value, owner, owner_id):
    """Copy a value's files to another owner. Returns the new value, or None when the files are gone."""
    match = VALUE.match(value or "")
    if match is None:
        return None
    copy = new_value(owner, owner_id, match.group(3))
    sources = _files(data_dir, value)
    targets = _files(data_dir, copy)
    if not all(path.is_file() for path in sources):
        return None
    targets[0].parent.mkdir(parents=True, exist_ok=True)
    for source, target in zip(sources, targets):
        shutil.copyfile(source, target)
    return copy


def adopt(data_dir, owner, owner_id, shape, images):
    """Store already-made images (`{suffix: bytes}`, as a backup holds them) for an owner. Returns the value."""
    value = new_value(owner, owner_id, shape)
    targets = _files(data_dir, value)
    targets[0].parent.mkdir(parents=True, exist_ok=True)
    for (suffix, _w, _h), target in zip(SHAPES[shape][1], targets):
        target.write_bytes(images[suffix])
    return value


def _number(value):
    return f"{float(value):.6f}"


def clean_box(box):
    """`(x, y, w, h)` as fractions of the frame, clamped inside it; ArtError when it can't be a crop."""
    try:
        x, y, w, h = (float(v) for v in box)
    except (TypeError, ValueError):
        raise ArtError("That crop isn't valid.") from None
    if not all(v == v for v in (x, y, w, h)) or w <= 0.01 or h <= 0.01:
        raise ArtError("That crop isn't valid.")
    w, h = min(w, 1.0), min(h, 1.0)
    x = min(max(x, 0.0), 1.0 - w)
    y = min(max(y, 0.0), 1.0 - h)
    return x, y, w, h


def _seek(time_s):
    return f"{max(float(time_s), 0.0):.3f}"


def grab(data_dir, source, owner, owner_id, shape, time_s, box, dar=None):
    """Write the chosen frame, cropped to `box`, in each of the shape's sizes. Returns the new value.

    The frame is first scaled to its display aspect ratio (as the scan's stills
    are), so the box's fractions mean the same thing as in the picker. `dar`
    (`"w/h"`) is that ratio when a plugin corrects the file's own (`library.display`).
    """
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise ArtError("FFmpeg isn't installed, so frames can't be grabbed.")
    x, y, w, h = clean_box(box)
    value = new_value(owner, owner_id, shape)
    outputs = SHAPES[shape][1]
    targets = _files(data_dir, value)
    targets[0].parent.mkdir(parents=True, exist_ok=True)
    stamp = f"{os.getpid()}.{threading.get_ident()}"
    partials = [path.with_name(f"{path.stem}.{stamp}.part.jpg") for path in targets]
    crop = (
        f"[0:v]{probe.setdar(dar)}scale=trunc(ih*dar/2)*2:ih,setsar=1,"
        f"crop=iw*{_number(w)}:ih*{_number(h)}:iw*{_number(x)}:ih*{_number(y)}"
    )
    labels = [f"o{i}" for i in range(len(outputs))]
    if len(outputs) == 1:
        graph = f"{crop},scale={outputs[0][1]}:{outputs[0][2]},setsar=1[o0]"
    else:
        splits = "".join(f"[s{i}]" for i in range(len(outputs)))
        graph = f"{crop},split={len(outputs)}{splits}" + "".join(
            f";[s{i}]scale={width}:{height},setsar=1[o{i}]" for i, (_suffix, width, height) in enumerate(outputs)
        )
    command = [ffmpeg, "-v", "error", "-y", "-ss", _seek(time_s), "-i", str(source), "-frames:v", "1", "-filter_complex", graph]
    for label, partial in zip(labels, partials):
        command += ["-map", f"[{label}]", "-frames:v", "1", "-q:v", "3", str(partial)]
    try:
        result = probe.run_tool(command)
        if result is None:
            raise ArtError("FFmpeg took too long to grab that frame.")
        if result.returncode != 0 or not all(path.is_file() and path.stat().st_size for path in partials):
            raise ArtError("FFmpeg couldn't grab that frame.")
        for partial, target in zip(partials, targets):
            whole_files.put(partial, target)
    finally:
        for partial in partials:
            partial.unlink(missing_ok=True)
    return value


def frame(source, time_s, width, dar=None):
    """One frame as JPEG bytes, `width` pixels wide at the display aspect ratio (`dar`, `"w/h"`, when a plugin
    corrects the file's own), for the picker. None on failure."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or width not in FRAME_WIDTHS:
        return None
    quality = "5" if width <= 320 else "3"
    result = probe.run_tool(
        [ffmpeg, "-v", "error", "-ss", _seek(time_s), "-i", str(source), "-frames:v", "1",
         "-vf", f"{probe.setdar(dar)}scale={width}:trunc(ow/dar/2)*2,setsar=1", "-q:v", quality, "-f", "image2pipe", "-c:v", "mjpeg", "-"],
    )  # fmt: skip
    return result.stdout if result is not None and result.returncode == 0 and result.stdout else None


CROP = re.compile(rb"crop=(\d+):(\d+):(\d+):(\d+)")


def bars(source, duration_s, width, height):
    """The picture inside any black bars, as `(x, y, w, h)` fractions, or None when there are none.

    `cropdetect` runs for a second at several points. Each edge is the median
    of what they find, so a dark scene (which looks like all bars) doesn't move
    it, and bars are taken as matching pairs (see below).
    """
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or not duration_s or not width or not height:
        return None
    edges = []
    for share in BAR_SAMPLES:
        result = probe.run_tool(
            [ffmpeg, "-hide_banner", "-ss", _seek(duration_s * share), "-i", str(source), "-t", "1",
             "-vf", "cropdetect=limit=24:round=2:reset=0", "-an", "-sn", "-f", "null", "-"],
        )  # fmt: skip
        if result is None:
            continue
        found = CROP.findall(result.stderr)
        if found:
            w, h, x, y = (int(v) for v in found[-1])
            edges.append((x, y, x + w, y + h))
    if len(edges) < 3:
        return None
    left, top, right, bottom = (sorted(edge[i] for edge in edges)[len(edges) // 2] for i in range(4))
    # Bars come in matching pairs, and the thicker of a pair is the true one: subtitles
    # burned into one bar make it look thinner than it is.
    side, band = max(left, width - right), max(top, height - bottom)
    # Bars fade into the picture over a pixel or two; a trimmed edge steps past that.
    side, band = side + EDGE if side else 0, band + EDGE if band else 0
    left, right, top, bottom = side, width - side, band, height - band
    if right - left < width * 0.3 or bottom - top < height * 0.3:
        return None
    box = (left / width, top / height, (right - left) / width, (bottom - top) / height)
    if box[2] >= 1 - BAR_TOLERANCE and box[3] >= 1 - BAR_TOLERANCE:
        return None
    return tuple(round(v, 4) for v in box)


def bars_for(source, probe_doc):
    """`bars` for a file the scan just probed (its stored frame size and duration), or None."""
    if not isinstance(probe_doc, dict):
        return None
    return bars(source, probe_doc.get("duration"), probe_doc.get("width"), probe_doc.get("height"))


def stored_bars(probe_doc):
    """The black bars the scan stored on a file's probe, as `(x, y, w, h)` fractions, or None."""
    box = probe_doc.get("bars") if isinstance(probe_doc, dict) else None
    return tuple(box) if isinstance(box, list) and len(box) == 4 else None


def frame_rate(source):
    """Frames per second of the first video stream, or None."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    result = probe.run_tool(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate,r_frame_rate",
         "-of", "default=noprint_wrappers=1:nokey=1", str(source)],
        text=True,
    )  # fmt: skip
    if result is None:
        return None
    for line in result.stdout.split():
        try:
            rate = float(Fraction(line))
        except (ValueError, ZeroDivisionError):
            continue
        if 1 <= rate <= 240:
            return round(rate, 3)
    return None
