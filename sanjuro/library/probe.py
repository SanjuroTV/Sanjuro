"""ffprobe and ffmpeg wrappers: playability, fingerprints, thumbnails, folder posters."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".wmv", ".flv",
    ".mpg", ".mpeg", ".ts", ".m2ts", ".ogv", ".3gp",
}  # fmt: skip
PLAYABLE_VIDEO = {"h264", "vp9", "av1"}
PLAYABLE_AUDIO = {"aac", "mp3", "opus", "vorbis"}
POSTER_NAMES = ("poster.jpg", "folder.jpg")
FINGERPRINT_CHUNK = 1024 * 1024
PROBE_TIMEOUT_S = 60
CHAPTER_TITLE_LIMIT = 200
# Two chapter starts closer than this are one chapter: containers sometimes list the same point twice.
CHAPTER_GAP_S = 0.05


class ToolMissing(RuntimeError):
    pass


def require_tool(name):
    path = shutil.which(name)
    if path is None:
        raise ToolMissing(f"{name} isn't installed or isn't on PATH; install FFmpeg to scan the library.")
    return path


def run_tool(command, *, timeout=PROBE_TIMEOUT_S, text=False):
    """Run ffmpeg or ffprobe. The finished process, or None when it couldn't start or ran out of time.

    Every call to the tools goes through here, so a slow disk or a damaged file is never an exception.
    """
    try:
        return subprocess.run(command, capture_output=True, text=text, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def fingerprint(path, size):
    """SHA-256 of the size plus the first and last MiB: cheap, and survives moves and renames."""
    digest = hashlib.sha256(str(size).encode())
    with open(path, "rb") as file:
        digest.update(file.read(FINGERPRINT_CHUNK))
        if size > FINGERPRINT_CHUNK:
            file.seek(max(size - FINGERPRINT_CHUNK, FINGERPRINT_CHUNK))
            digest.update(file.read(FINGERPRINT_CHUNK))
    return digest.hexdigest()


def run_ffprobe(path):
    ffprobe = require_tool("ffprobe")
    result = run_tool(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", str(path)],
        text=True,
    )
    if result is None:
        return None, f"didn't finish within {PROBE_TIMEOUT_S} seconds"
    if result.returncode != 0:
        return None, (result.stderr.strip().splitlines() or ["ffprobe couldn't read the file"])[-1]
    try:
        return json.loads(result.stdout or "{}"), None
    except ValueError:
        return None, "its output couldn't be read"


def _ratio(value):
    """`(w, h)` from ffprobe's "w:h", or None ("0:1", "N/A" and the like)."""
    try:
        w, h = (int(part) for part in str(value).split(":"))
    except (TypeError, ValueError):
        return None
    return (w, h) if w > 0 and h > 0 else None


def picture_shape(doc):
    """The shape a file's own header says to show its picture at, `width / height`, from its probe (the size, and
    the pixel shape when the probe has it), or None."""
    doc = doc if isinstance(doc, dict) else {}
    try:
        width, height = float(doc.get("width")), float(doc.get("height"))
    except (TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    sar = _ratio(doc.get("sar")) or (1, 1)
    return width * sar[0] / sar[1] / height


def classify(path, raw):
    """`(probe document, reason)`; reason is None when a browser can play the file directly."""
    fmt = raw.get("format", {})
    streams = raw.get("streams", [])
    names = set(fmt.get("format_name", "").split(","))
    extension = Path(path).suffix.lower()
    videos = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    subtitles = [s for s in streams if s.get("codec_type") == "subtitle"]
    try:
        duration = float(fmt.get("duration"))
    except (TypeError, ValueError):
        duration = None
    first_video = videos[0] if videos else {}
    doc = {
        "container": fmt.get("format_name"),
        "video_codec": first_video.get("codec_name"),
        "audio_codecs": [s.get("codec_name") for s in audios],
        "duration": duration,
        "width": first_video.get("width"),
        "height": first_video.get("height"),
        # The pixel shape ffprobe reads ("1:1", "32:27"), when it gives one: with the size, the picture's shape.
        **({"sar": first_video["sample_aspect_ratio"]} if _ratio(first_video.get("sample_aspect_ratio")) else {}),
        "audio_tracks": [
            {"codec": s.get("codec_name"), "language": s.get("tags", {}).get("language")} for s in audios
        ],
        "subtitle_tracks": [
            {"codec": s.get("codec_name"), "language": s.get("tags", {}).get("language")} for s in subtitles
        ],
        "chapters": chapters_from(raw, duration),
    }
    if names & {"mp4", "mov"}:
        pass
    elif "webm" in names and extension == ".webm":
        pass
    else:
        return doc, f"Container {fmt.get('format_name') or 'unknown'} isn't MP4, MOV or WebM"
    if not videos:
        return doc, "No video stream"
    if first_video.get("codec_name") not in PLAYABLE_VIDEO:
        return doc, f"Video codec {first_video.get('codec_name')} isn't H.264, VP9 or AV1"
    unplayable_audio = [s.get("codec_name") for s in audios if s.get("codec_name") not in PLAYABLE_AUDIO]
    if audios and len(unplayable_audio) == len(audios):
        return doc, f"Audio codec {unplayable_audio[0]} isn't AAC, MP3, Opus or Vorbis"
    return doc, None


def probe_file(path):
    """`(probe document, reason)` for a file; reason is None when it's playable."""
    raw, error = run_ffprobe(path)
    if raw is None:
        return {"error": error}, f"ffprobe: {error}"
    return classify(path, raw)


def _chapter_start(chapter):
    """A chapter's start in seconds, or None when ffprobe didn't give a number."""
    if not isinstance(chapter, dict):
        return None
    for key in ("start_time", "start"):
        try:
            start = float(chapter[key])
        except (KeyError, TypeError, ValueError):
            continue
        if start == start:  # not NaN
            return start
    return None


def chapters_from(raw, duration=None):
    """Chapters as `[{start, title}, …]`, in order. `[]` when the file has none.

    `raw` is ffprobe's JSON. Starts that aren't numbers, are negative, or fall past `duration` are dropped.
    Two starts within `CHAPTER_GAP_S` are one chapter. A blank title becomes "Chapter N".
    """
    items = raw.get("chapters") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    found = []
    for chapter in items:
        start = _chapter_start(chapter)
        if start is None or start < 0 or (duration is not None and start >= duration):
            continue
        tags = chapter.get("tags") if isinstance(chapter, dict) else None
        title = tags.get("title") if isinstance(tags, dict) else None
        title = " ".join(title.split()) if isinstance(title, str) else ""
        found.append((start, title))
    found.sort(key=lambda item: item[0])
    kept = []
    for start, title in found:
        if kept and start - kept[-1][0] < CHAPTER_GAP_S:
            if title and not kept[-1][1]:
                kept[-1] = (kept[-1][0], title)
            continue
        kept.append((start, title))
    return [
        {"start": round(start, 3), "title": (title or f"Chapter {n}")[:CHAPTER_TITLE_LIMIT]}
        for n, (start, title) in enumerate(kept, start=1)
    ]


def read_chapters(path, duration=None):
    """Chapters in one file, or None when ffprobe couldn't be read. `[]` when it has none.

    Chapters only, not a full probe, so a scan can fill the key on a file it has already classified
    without changing whether that file plays.
    """
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    result = run_tool(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_chapters", str(path)], text=True
    )
    if result is None or result.returncode != 0:
        return None
    try:
        raw = json.loads(result.stdout or "{}")
    except ValueError:
        return None
    return chapters_from(raw, duration)


def folder_poster(content_dir, relative_path):
    """Folder artwork next to a video (`poster.jpg`, `folder.jpg`), as a path in the library, or None."""
    path = Path(content_dir) / relative_path
    try:
        siblings = sorted(path.parent.iterdir())
    except OSError:
        return None
    for sibling in siblings:
        if sibling.name.lower() in POSTER_NAMES:
            return str(sibling.relative_to(content_dir))
    return None


def _crop(box):
    """An ffmpeg crop to the picture inside black bars, ahead of the scale, or nothing without a box."""
    try:
        x, y, w, h = (float(v) for v in box)
    except (TypeError, ValueError):
        return ""
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1.001 - x and 0 < h <= 1.001 - y):
        return ""
    return f"crop=trunc(iw*{w:.4f}/2)*2:trunc(ih*{h:.4f}/2)*2:trunc(iw*{x:.4f}):trunc(ih*{y:.4f}),"


def setdar(dar):
    """An ffmpeg filter that tells the rest of the chain to show the picture at `dar` (`"w/h"`, a touch-up's
    shape: `library.display`), ahead of any crop, or nothing without one."""
    return f"setdar={dar}," if dar else ""


def make_thumbnail(source, destination, duration_s=None, width=480, box=None, dar=None):
    """Write a JPEG still, `width` pixels wide, from about 10% into the video.

    The height follows the display aspect ratio (`dar`), not the stored frame size,
    so videos with non-square pixels (DVD rips: 8:9, 32:27) aren't squeezed or
    stretched. `box`, the picture inside black bars as `(x, y, w, h)` fractions of the
    frame (`art.bars`), crops the bars off first. `dar` (`"w/h"`) is the shape to show it at when a plugin corrects the
    file's own (`library.display`). Failures are ignored; the page shows a placeholder.
    """
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return False
    offset = max(1.0, (duration_s or 10) * 0.1)
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = run_tool(
        [ffmpeg, "-v", "error", "-y", "-ss", f"{offset:.1f}", "-i", str(source),
         "-frames:v", "1", "-vf", setdar(dar) + _crop(box) + f"scale={width}:trunc(ow/dar/2)*2,setsar=1", str(destination)],
    )  # fmt: skip
    return result is not None and result.returncode == 0 and destination.exists()
