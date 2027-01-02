"""Scan the content folder into `media_files` and `videos`.

Slow work (stat, fingerprint, ffprobe, path parsing) happens outside any
transaction. Results are written in batches, each in its own short
`BEGIN IMMEDIATE` transaction, so web requests waiting on SQLite's single
writer lock never wait long, and an interrupted scan leaves a consistent
database that the next scan continues from.

A scan also records the folders it walks (`media_folders`, with their times) and the folder each
file is in. A full scan walks every folder; a folder scan (`folders=[...]`, from the watcher in `watch.py`) only
the folders named, each without its subfolders, and marks files missing within them alone.

When the media folder goes away during a scan (an unplugged drive, a network folder that dropped out), the scan stops
(`FolderGone`) before it takes files for missing. The watcher's full scan is then tried again (`tries.py`).
"""

import os
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from flask import current_app, has_app_context
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .. import background, full_disk, plugin_host, runs
from ..db import engine, write_transaction
from ..models import MediaFile, MediaFolder, ScanRun, Video, utcnow
from ..settings import set_setting
from . import meta, review, tries
from .probe import VIDEO_EXTENSIONS, fingerprint, folder_poster, probe_file
from .subtitles import import_sidecars, is_sidecar, sidecars_of, text_tracks
from .suggest import guess, suggest

BATCH_SIZE = 200
# The first batch, each one after it twice the last up to `BATCH_SIZE`: a new library, or one just restored, shows its
# first videos in seconds rather than after 200 files are probed.
FIRST_BATCH = 5
# How many scans try to make a still that's missing. More than once, as a busy server can be why it failed.
STILL_TRIES = 3
# How long a file can be missing before a full scan deletes it for good, with its video and metadata.
MISSING_DAYS = 30
# A setting: when the last full scan finished (UTC, ISO). The watcher waits for one, and runs one nightly.
FULL_SCAN_AT = "scan_full_at"


class FolderGone(Exception):
    """The media folder went away during a scan."""

    def __init__(self):
        super().__init__(
            "The videos’ folder went away during the scan, so the scan stopped. Videos it hadn’t checked yet were left as they were."
        )


class _Root:
    """The media folder as it was when the scan started, by its device and number: when a drive goes away, an empty folder can be
    left at the same path."""

    def __init__(self, path):
        self.path = path
        self.was = self._look()
        self.check()

    def _look(self):
        try:
            stat = self.path.stat()
            with os.scandir(self.path) as entries:
                next(entries, None)
        except OSError:
            return None
        return stat.st_dev, stat.st_ino

    def check(self):
        """Raise FolderGone unless it's still there, can be read, and is the same one."""
        if self.was is None or self._look() != self.was:
            raise FolderGone


@dataclass
class ScanResult:
    counts: dict = field(
        default_factory=lambda: {
            "seen": 0,
            "added": 0,
            "updated": 0,
            "moved": 0,
            "unplayable": 0,
            "missing": 0,
        }
    )
    errors: list = field(default_factory=list)
    new_video_ids: list = field(default_factory=list)
    # Videos whose file a scan found changed (same path, new bytes), for the intros-and-credits queue.
    changed_video_ids: list = field(default_factory=list)
    # New or changed files left for later because they were still changing (`settle_s`).
    waiting: int = 0
    # Files missing for `MISSING_DAYS`, deleted with their videos and metadata.
    removed: int = 0

    def counts_for_run(self):
        extra = {"waiting": self.waiting, "removed": self.removed}
        return {**self.counts, **{key: count for key, count in extra.items() if count}}

    def found_files(self):
        """Whether the scan found any file at all: an unmounted media folder looks empty."""
        return any(self.counts[key] for key in ("seen", "added", "updated", "moved", "unplayable"))


@dataclass
class _Found:
    path: str
    absolute: Path
    size: int
    mtime: float
    fingerprint: str | None = None
    probe: dict | None = None
    reason: str | None = None
    guessed: object = None
    poster: str | None = None
    folder: str = ""


@dataclass
class _Dir:
    """A folder as a scan found it: its path ("" for the media folder), its times, and its subfolders' names."""

    path: str
    mtime: float
    ctime: float
    subdirs: list


def parent_of(path):
    """The folder a folder or file is in: "" for the media folder's own entries, None for the media folder."""
    if path == "":
        return None
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _list(root, rel):
    """One folder: `(_Dir, [(relative path, absolute path, subtitles)])`, or None when it isn't a folder now.

    The times are read before the listing, so a change made while it's listed shows up at the next look. Hidden
    entries are skipped; links to folders aren't followed (as `os.walk` does), links to files are."""
    folder = root / rel if rel else root
    try:
        stat = folder.stat()
        with os.scandir(folder) as it:
            entries = [(e.name, e.is_dir(follow_symlinks=False), e.is_dir()) for e in it]
    except OSError:
        return None
    subdirs = sorted(name for name, real_dir, _dir in entries if real_dir and not name.startswith("."))
    names = sorted(name for name, _real, is_dir in entries if not is_dir)
    videos = [n for n in names if not n.startswith(".") and Path(n).suffix.lower() in VIDEO_EXTENSIONS]
    subtitles = [n for n in names if is_sidecar(n)]
    prefix = f"{rel}/" if rel else ""
    files = [
        (prefix + name, folder / name, sidecars_of(name, subtitles, videos) if subtitles else {}) for name in videos
    ]
    return _Dir(rel, stat.st_mtime, stat.st_ctime, subdirs), files


def _tree(root, check=lambda: None):
    """Every folder under `root`, top-down in a stable order, each followed by its files: `("dir", _Dir)` and
    `("file", (path, absolute, subtitles, folder))`. `check` is called when a folder can't be opened, before it's skipped."""
    pending = [""]
    while pending:
        listed = _list(root, pending.pop())
        if listed is None:
            check()
            continue
        found, files = listed
        yield "dir", found
        for path, absolute, beside in files:
            yield "file", (path, absolute, beside, found.path)
        pending.extend(f"{found.path}/{name}" if found.path else name for name in reversed(found.subdirs))


def _some(root, folders, check=lambda: None):
    """The named folders alone (not their subfolders), as `_tree` gives them. Folders gone since are skipped:
    their parent's scan finds them gone."""
    for rel in sorted(set(folders)):
        listed = _list(root, rel)
        if listed is None:
            check()
            continue
        found, files = listed
        yield "dir", found
        for path, absolute, beside in files:
            yield "file", (path, absolute, beside, found.path)


def walk(content_dir):
    """Likely video files, skipping hidden entries, in a stable order: `(relative path, absolute path, subtitles)`,
    where `subtitles` is `{suffix: file name}` for the subtitle files beside it (see `subtitles.sidecars_of`)."""
    for kind, item in _tree(Path(content_dir).resolve()):
        if kind == "file":
            yield item[:3]


def walk_folders(content_dir):
    """`(path, mtime, ctime)` of every folder a full scan would walk, top-down: one `stat` and one listing each, nothing
    about their files."""
    root = Path(content_dir).resolve()
    pending = [""]
    while pending:
        rel = pending.pop()
        folder = root / rel if rel else root
        try:
            stat = folder.stat()
            with os.scandir(folder) as it:
                subdirs = sorted(e.name for e in it if not e.name.startswith(".") and e.is_dir(follow_symlinks=False))
        except OSError:
            continue
        yield rel, stat.st_mtime, stat.st_ctime
        pending.extend(f"{rel}/{name}" if rel else name for name in reversed(subdirs))


def _batches(items, size):
    """`(folders, files)` with at most `size` of each, and fewer files at first (`FIRST_BATCH`), in walk order: a
    folder comes in the batch of its first file, or before."""
    folders, files, most = [], [], min(FIRST_BATCH, size)
    for kind, item in items:
        (folders if kind == "dir" else files).append(item)
        if len(files) >= most or len(folders) >= size:
            yield folders, files
            folders, files, most = [], [], min(most * 2, size)
    if folders or files:
        yield folders, files


class _Run:
    """The `scan_runs` row a scan reports to: stop requests, heartbeat and progress."""

    HEARTBEAT_EVERY_S = 2.0

    def __init__(self, run_id, now):
        self.id = run_id
        self.now = now
        self.last_beat = 0.0

    def stop_requested(self):
        """Whether to stop: someone asked, or the run was marked interrupted and its slot freed."""
        with Session(engine()) as read:
            row = read.execute(select(ScanRun.stop_requested, ScanRun.active).where(ScanRun.id == self.id)).first()
        return row is None or bool(row.stop_requested) or row.active is None

    def beat(self, path):
        """Record liveness, at most every couple of seconds so unchanged files don't each cost a commit."""
        if time.monotonic() - self.last_beat < self.HEARTBEAT_EVERY_S:
            return
        with write_transaction() as db:
            self.report(db, path, None)

    def report(self, db, path, result):
        values = {"heartbeat_at": self.now(), "current_path": path}
        if result is not None:
            values.update(counts=result.counts_for_run(), errors="\n".join(result.errors))
        db.execute(update(ScanRun).where(ScanRun.id == self.id).values(**values))
        self.last_beat = time.monotonic()

    def finish(self, result, state, error=None, full=False, gone=False):
        """`gone`: it ended because the media folder went away."""
        with write_transaction() as db:
            run = db.get(ScanRun, self.id)
            if not runs.end(run, state, error):
                return
            run.finished_at = self.now()
            run.current_path = None
            run.video_id_after = db.scalar(select(func.max(Video.id))) or 0
            run.counts = result.counts_for_run()
            run.errors = "\n".join(result.errors)
            if full and state == "finished":
                set_setting(db, FULL_SCAN_AT, run.finished_at.isoformat())
                tries.done(db)
            if gone and run.trigger == "nightly":
                tries.again(db, run.finished_at)
                background.wake(tries.WATCHER)  # it may be asleep until the next night


def scan(
    content_dir, *, run_id, batch_size=BATCH_SIZE, probe=probe_file, thumbnail=None, subtitles=None, data_dir=None,
    read_chapters=None, find_bars=None, has_still=None, now=utcnow, folders=None, settle_s=None,
):
    """Scan the whole content folder, or with `folders` only those folders, reporting to a `scan_runs` row.

    The caller creates the row (see `scanning.start`). Before each file the scan
    checks for a stop request; a stopped scan keeps what it wrote and skips
    marking files missing, since it didn't see every file.
    `thumbnail(video_id, absolute_path, duration_s, box)` is called after each batch
    commits, for videos created in it, and for videos whose black bars were just found (`box`, else None). `subtitles(fingerprint, absolute_path, probe)`
    is called then too, for every file in the batch whose probe lists text subtitle
    tracks (new, changed or unchanged); it skips files already done.
    Subtitle files beside each video are imported into `data_dir` (by default the app's `DATA_DIR`) as the
    batch goes, new, changed or unchanged video alike; see `subtitles.import_sidecars`. The stored file's row
    keeps the source's mtime, and a scan imports again when the two differ.
    `read_chapters(absolute_path, duration)` fills `probe["chapters"]` on an unchanged file whose probe has no
    such key: a list (including `[]`) is kept, and None leaves the key absent so the next scan tries again.
    The write is that file's row, by primary key, in the batch's transaction. None skips this.
    `find_bars(absolute_path, probe)` gives the picture inside any black bars (`art.bars`), or None. It's stored
    as `probe["bars"]` (None when there are none) on each new file, and once on an unchanged file whose probe has
    no such key; when bars are found there, that file's video gets its still made again, cropped. None skips this.
    `has_still(video_id)` says whether an unchanged file's video has its still. One that doesn't, as the server went away before it was
    made, gets it now. Some files never give one, so how often it failed is kept as `probe["still_tries"]` and it's tried `STILL_TRIES` times,
    until the file changes. None skips this.
    `folders` (relative paths, "" for the media folder) scans just those folders, each without its subfolders; a
    file not found there is marked missing, and so are the files of a subfolder that's gone. Without it, every
    folder is walked and files not seen anywhere are marked missing at the end; then those missing for
    `MISSING_DAYS` are deleted (`remove_expired`).
    When `content_dir` goes away meanwhile, it raises FolderGone: what was written stays, and nothing more is marked missing.
    `settle_s` leaves a new or changed file whose time is less than that many seconds ago for a later scan (it may
    still be being copied); its folder is then recorded without a time, so the watcher looks at it again.
    """
    run = _Run(run_id, now)
    result = ScanResult()
    if data_dir is None and has_app_context():
        data_dir = current_app.config.get("DATA_DIR")
    try:
        with Session(engine()) as read:
            row = read.get(ScanRun, run_id)
            started = row.started_at
        root = Path(content_dir).resolve()
        check = _Root(root).check
        walked = _Folders(
            started, folder_scan=folders is not None, settle_s=settle_s, batch_size=batch_size, check=check
        )
        items = _tree(root, check) if folders is None else _some(root, folders, check)
        stopped = False
        for found_folders, batch in _batches(items, batch_size):
            stopped = _scan_batch(
                root, batch, result, probe, now, thumbnail, run, subtitles, data_dir, read_chapters, find_bars,
                has_still=has_still, walked=walked, found_folders=found_folders,
            )
            if stopped:
                break
            walked.finish(walked.done_before(found_folders), result, run, now)
        stopped = stopped or run.stop_requested()
        if not stopped:
            walked.finish(walked.done_at_end(), result, run, now)
            if folders is None:
                check()
                _mark_missing(started, batch_size, result, run)
                stopped = remove_expired(batch_size, result, run)
    except FolderGone as error:
        run.finish(result, "failed", error=str(error), gone=True)
        raise
    except BaseException as error:
        run.finish(result, "failed", error=full_disk.words(error))
        raise
    run.finish(result, "stopped" if stopped else "finished", full=folders is None)
    return result


class _Folders:
    """The folders a scan walks: their `media_folders` rows, when each is finished, and which hold a file still
    being copied. A folder is finished when the walk has moved on to the next one (its files come together)."""

    def __init__(self, started, *, folder_scan, settle_s, batch_size, check):
        self.started = started
        self.folder_scan = folder_scan
        self.settle_s = settle_s
        self.batch_size = batch_size
        # Raises FolderGone when the media folder isn't there any more.
        self.check = check
        # path -> id, for the folders walked so far and their parents.
        self.ids = {}
        # The last folder walked: its files may go on into the next batch.
        self.open = None
        # Folders with a file left for later: recorded without a time.
        self.unsettled = set()

    def settling(self, mtime):
        """Whether a file changed this recently is left for a later scan."""
        return self.settle_s is not None and mtime > time.time() - self.settle_s

    def store(self, db, found):
        """In a batch's transaction: rows for the folders walked in it. New ones get no time until finished.
        One read by `path IN (...)` (unique) for them and their parents."""
        wanted = {d.path for d in found} | {parent_of(d.path) for d in found if d.path}
        wanted -= set(self.ids)
        if wanted:
            self.ids.update(db.execute(select(MediaFolder.path, MediaFolder.id).where(MediaFolder.path.in_(wanted))).all())
        for d in found:
            self.id_of(db, d.path)

    def id_of(self, db, path):
        """A folder's id, making its row (and any missing parents') if it has none."""
        if path in self.ids:
            return self.ids[path]
        folder_id = db.scalar(select(MediaFolder.id).where(MediaFolder.path == path))
        if folder_id is None:
            parent = parent_of(path)
            row = MediaFolder(path=path, parent_id=None if parent is None else self.id_of(db, parent))
            db.add(row)
            db.flush()
            folder_id = row.id
        self.ids[path] = folder_id
        return folder_id

    def done_before(self, found):
        """The folders finished once a batch that walked `found` is written."""
        if not found:
            return []
        done = ([self.open] if self.open is not None else []) + found[:-1]
        self.open = found[-1]
        return done

    def done_at_end(self):
        done = [self.open] if self.open is not None else []
        self.open = None
        return done

    def finish(self, done, result, run, now):
        """Finish folders: forget subfolders that are gone; in a folder scan, mark missing the files of these
        folders that weren't seen, and those of the gone subfolders; then record each folder's times."""
        if not done:
            return
        self.check()
        ids = [self.ids[d.path] for d in done]
        with Session(engine()) as read:
            # Their stored subfolders: `parent_id IN (...)` on ix_media_folders_parent.
            children = read.execute(
                select(MediaFolder.id, MediaFolder.path, MediaFolder.parent_id).where(MediaFolder.parent_id.in_(ids))
            ).all()
            listed = {(self.ids[d.path], name) for d in done for name in d.subdirs}
            gone = [c.id for c in children if (c.parent_id, c.path.rsplit("/", 1)[-1]) not in listed]
            gone_tree = _subtrees(read, gone) if self.folder_scan else []
        if self.folder_scan:
            for folder_id in ids + gone_tree:
                _mark_missing_in(folder_id, self.started, self.batch_size, result, run)
        with write_transaction() as db:
            if gone:
                # Their subfolders' rows go with them (ON DELETE CASCADE).
                db.execute(delete(MediaFolder).where(MediaFolder.id.in_(gone)))
            for d in done:
                mtime, ctime = (None, None) if d.path in self.unsettled else (d.mtime, d.ctime)
                db.execute(
                    update(MediaFolder)
                    .where(MediaFolder.id == self.ids[d.path])
                    .values(mtime=mtime, ctime=ctime, checked_at=now())
                )


def _subtrees(read, folder_ids):
    """These folders and every folder under them, a level at a time by `parent_id IN (...)`."""
    found, level = [], list(folder_ids)
    while level:
        found.extend(level)
        level = list(read.scalars(select(MediaFolder.id).where(MediaFolder.parent_id.in_(level))))
    return found


def _stored_duration(probe_doc):
    """The duration a probe stored, or None when it isn't a number of seconds."""
    try:
        duration = float(probe_doc.get("duration"))
    except (TypeError, ValueError):
        return None
    return duration if duration == duration and duration >= 0 else None


def _bars(find_bars, path, absolute, probe_doc, result):
    """The picture inside a file's black bars, as a list for the probe, or None; a failure is an error and None."""
    try:
        box = find_bars(absolute, probe_doc)
    except OSError as error:
        result.errors.append(f"{path}: {error}")
        return None
    return list(box) if box else None


def _scan_batch(
    root, batch, result, probe, now, thumbnail, run, subtitles=None, data_dir=None, read_chapters=None, find_bars=None,
    *, has_still=None, walked, found_folders=(),
):
    """Scan one batch. Returns True if a stop was requested part way through."""
    known = {}
    if batch:
        with Session(engine()) as read:
            paths = [path for path, *_rest in batch]
            known = {f.path: f for f in read.scalars(select(MediaFile).where(MediaFile.path.in_(paths)))}
    # Files seen, by folder path: their `last_seen_at` and `folder_id` are written with the batch.
    seen = {}

    def saw(folder, file_id):
        seen.setdefault(folder, []).append(file_id)

    changed = []
    # Files with text subtitle tracks, extracted after the batch commits: `(fingerprint, absolute, probe)`.
    with_text = []
    # Unchanged files whose probe lacks chapters or bars: id -> the filled probe, written by primary key with the batch.
    fills = {}
    # Unchanged files whose bars were just found: `(file id, absolute, duration, box)`, their stills made again.
    recrop = []
    # Every other unchanged file that plays, whose still may be missing: `(file id, path, absolute, probe)`.
    unchanged = []
    stopped = False
    last_path = None
    for path, absolute, beside, folder in batch:
        if run.stop_requested():
            stopped = True
            break
        run.beat(path)
        last_path = path
        try:
            stat = absolute.stat()
        except OSError as error:
            result.errors.append(f"{path}: {error}")
            if path in known:
                saw(folder, known[path].id)
            continue
        existing = known.get(path)
        if (
            existing is not None
            and existing.status != "missing"
            and existing.size == stat.st_size
            and existing.mtime == stat.st_mtime
        ):
            saw(folder, existing.id)
            if text_tracks(existing.probe):
                with_text.append((existing.fingerprint, absolute, existing.probe))
            _import_beside(data_dir, existing.fingerprint, path, absolute, beside, result)
            probed = existing.probe if isinstance(existing.probe, dict) else None
            if read_chapters is not None and probed is not None and "chapters" not in probed:
                try:
                    found_chapters = read_chapters(absolute, _stored_duration(probed))
                except OSError as error:
                    result.errors.append(f"{path}: {error}")
                    found_chapters = None
                if found_chapters is not None:
                    fills[existing.id] = probed = {**probed, "chapters": found_chapters}
            if find_bars is not None and probed is not None and "bars" not in probed and existing.status == "ok":
                box = _bars(find_bars, path, absolute, probed, result)
                fills[existing.id] = probed = {**probed, "bars": box}
                if box:
                    recrop.append((existing.id, absolute, _stored_duration(probed), box))
                    continue
            if existing.status == "ok" and (probed or {}).get("still_tries", 0) < STILL_TRIES:
                unchanged.append((existing.id, path, absolute, probed or {}))
            continue
        if walked.settling(stat.st_mtime):
            # Still changing, perhaps still being copied: left for a later scan, which its folder will get.
            result.waiting += 1
            walked.unsettled.add(folder)
            if existing is not None:
                saw(folder, existing.id)
            continue
        found = _Found(path=path, absolute=absolute, size=stat.st_size, mtime=stat.st_mtime, folder=folder)
        try:
            found.fingerprint = fingerprint(absolute, stat.st_size)
            found.probe, found.reason = probe(absolute)
            if found.reason is not None:
                open(absolute, "rb").close()  # one that went away meanwhile isn't unplayable, and would stay so
        except OSError as error:
            result.errors.append(f"{path}: {error}")
            if existing is not None:
                saw(folder, existing.id)
            continue
        if found.reason is None:
            if find_bars is not None:
                found.probe = {**found.probe, "bars": _bars(find_bars, path, absolute, found.probe, result)}
            found.guessed = guess(path, found.probe.get("duration"))
            found.poster = folder_poster(root, path)
            if text_tracks(found.probe):
                with_text.append((found.fingerprint, absolute, found.probe))
        _import_beside(data_dir, found.fingerprint, path, absolute, beside, result)
        changed.append(found)

    created = []
    with write_transaction() as db:
        walked.store(db, found_folders)
        for folder, file_ids in seen.items():
            db.execute(
                update(MediaFile)
                .where(MediaFile.id.in_(file_ids))
                .values(last_seen_at=now(), folder_id=walked.id_of(db, folder))
            )
            result.counts["seen"] += len(file_ids)
        for file_id, probed in fills.items():
            db.execute(update(MediaFile).where(MediaFile.id == file_id).values(probe=probed))
        changed_before = len(result.changed_video_ids)
        for found in changed:
            video = _record(db, root, found, result, now, walked.id_of(db, found.folder))
            if video is not None:
                created.append((video.id, found.absolute, video.duration_s, (found.probe or {}).get("bars")))
        added = [video_id for video_id, *_rest in created] + result.changed_video_ids[changed_before:]
        plugin_host.emit(db, "videos.added", video_ids=added)
        run.report(db, last_path, result)

    for video_id, absolute, duration, box in created:
        result.new_video_ids.append(video_id)
        if thumbnail is not None:
            thumbnail(video_id, absolute, duration, box)
    if thumbnail is not None and recrop:
        # The videos of files whose bars were just found, in one read by the unique file id.
        with Session(engine()) as read:
            file_ids = [file_id for file_id, *_rest in recrop]
            video_of = dict(read.execute(select(Video.file_id, Video.id).where(Video.file_id.in_(file_ids))).all())
        for file_id, absolute, duration, box in recrop:
            if file_id in video_of:
                thumbnail(video_of[file_id], absolute, duration, box)
    if thumbnail is not None and has_still is not None and unchanged:
        # Their videos, in one read by the unique file id.
        with Session(engine()) as read:
            file_ids = [file_id for file_id, *_rest in unchanged]
            video_of = dict(read.execute(select(Video.file_id, Video.id).where(Video.file_id.in_(file_ids))).all())
        for file_id, path, absolute, probed in unchanged:
            if file_id in video_of and not has_still(video_of[file_id]):
                if run.stop_requested():
                    return True
                run.beat(path)
                thumbnail(video_of[file_id], absolute, _stored_duration(probed), probed.get("bars"))
                if has_still(video_of[file_id]) or not absolute.is_file():
                    continue  # made, or the folder just went away
                with write_transaction() as db:
                    tried = {**probed, "still_tries": probed.get("still_tries", 0) + 1}
                    db.execute(update(MediaFile).where(MediaFile.id == file_id).values(probe=tried))
    if subtitles is not None:
        for fingerprint_, absolute, probed in with_text:
            if run.stop_requested():
                return True
            subtitles(fingerprint_, absolute, probed)
    return stopped


def _import_beside(data_dir, fingerprint_, path, absolute, beside, result):
    """Import the subtitle files beside a video. One short write for the file's tracks."""
    if data_dir is None or not beside:
        return
    _imported, errors = import_sidecars(data_dir, fingerprint_, absolute.parent, beside)
    folder = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
    result.errors.extend(f"{folder}{name}: {reason}" for name, reason in errors)


def _record(db, root, found, result, now, folder_id=None):
    """Write one new or changed file. Returns a newly created video, if any.

    How a file finds its metadata, strongest first:
    1. Same path: the same video. If the bytes changed, the video is flagged "changed", since a different video may
       have taken the old name.
    2. A known file with the same fingerprint whose old path is gone: moved, or back after it was missing; same video.
    3. Another file with the same fingerprint has a video (a second copy): a new video with a copy of its metadata.
    4. Otherwise a new video from the path.
    """
    status = "ok" if found.reason is None else "unplayable"
    media_file = db.scalar(select(MediaFile).where(MediaFile.path == found.path))
    old_fingerprint = media_file.fingerprint if media_file is not None else None
    if media_file is not None:
        result.counts["updated"] += 1
    else:
        media_file = _moved_from(db, root, found)
        if media_file is not None:
            result.counts["moved"] += 1
            old_fingerprint = media_file.fingerprint
        else:
            media_file = MediaFile(path=found.path, first_seen_at=now())
            db.add(media_file)
            if status == "ok":
                result.counts["added"] += 1
    media_file.path = found.path
    media_file.size = found.size
    media_file.mtime = found.mtime
    media_file.fingerprint = found.fingerprint
    media_file.probe = found.probe
    media_file.status = status
    media_file.reason = found.reason
    media_file.last_seen_at = now()
    media_file.missing_since = None
    media_file.folder_id = folder_id
    db.flush()
    if status == "unplayable":
        result.counts["unplayable"] += 1

    video = db.scalar(select(Video).where(Video.file_id == media_file.id))
    if video is not None:
        if old_fingerprint is not None and old_fingerprint != found.fingerprint:
            review.flag(db, video, review.CHANGED)
            result.changed_video_ids.append(video.id)
        meta.set_visible(db, video, status == "ok")
        return None
    if status != "ok":
        return None
    duration = (media_file.probe or {}).get("duration")
    other = meta.video_with_contents(db, found.fingerprint)
    if other is not None:
        video = meta.create_video(db, media_file, title=other.title, kind=other.kind, duration_s=duration)
        meta.copy_metadata(db, video, other)
        plugin_host.emit(db, "videos.copied", video_id=video.id, source_id=other.id)
        return video
    return create_from_suggestion(db, media_file, suggest(db, found.path, guessed=found.guessed), poster=found.poster)


def _moved_from(db, root, found):
    """A known file with the same fingerprint whose old path is gone: the same file, moved. Of several, one with the
    same file name, then one from the same folder, then the first."""
    folder, _slash, name = found.path.rpartition("/")

    def distance(candidate):
        old_folder, _slash, old_name = candidate.path.rpartition("/")
        return old_name != name, old_folder != folder, candidate.id

    candidates = db.scalars(select(MediaFile).where(MediaFile.fingerprint == found.fingerprint)).all()
    for candidate in sorted(candidates, key=distance):
        if candidate.status == "missing" or not (root / candidate.path).exists():
            return candidate
    return None


def create_from_suggestion(db, media_file, suggestion, *, poster=None, video_id=None, added_at=None):
    """A new video from path suggestions (with `video_id` and `added_at`, as `meta.create_video`)."""
    series = meta.series_by_title(db, suggestion.series) if suggestion.series else None
    if series is not None and series.poster_path is None and poster:
        series.poster_path = poster
    video = meta.create_video(
        db,
        media_file,
        title=suggestion.title,
        kind=suggestion.kind,
        year=suggestion.year,
        series=series,
        season_no=suggestion.season_no,
        episode_no=suggestion.episode_no,
        poster_path=poster if series is None else None,
        values=suggestion.values,
        duration_s=(media_file.probe or {}).get("duration"),
        video_id=video_id,
        added_at=added_at,
    )
    review.flag_suggestion(db, video, suggestion)
    return video


def _mark_missing(started, batch_size, result, run):
    """Mark files not seen since `started` as missing, in batches, via `(status, last_seen_at)`."""
    for status in ("ok", "unplayable"):
        query = select(MediaFile).where(MediaFile.status == status, MediaFile.last_seen_at < started)
        _mark_each(query, batch_size, result, run)


def _mark_missing_in(folder_id, started, batch_size, result, run):
    """Mark one folder's files not seen since `started` as missing, in batches, via `ix_media_files_folder`."""
    for status in ("ok", "unplayable"):
        query = select(MediaFile).where(
            MediaFile.folder_id == folder_id, MediaFile.status == status, MediaFile.last_seen_at < started
        )
        _mark_each(query, batch_size, result, run)


def _mark_each(query, batch_size, result, run):
    while True:
        with write_transaction() as db:
            run.report(db, None, result)
            files = db.scalars(query.limit(batch_size)).all()
            for media_file in files:
                media_file.status = "missing"
                media_file.missing_since = run.now()
                video = db.scalar(select(Video).where(Video.file_id == media_file.id))
                if video is not None:
                    meta.set_visible(db, video, False)
            result.counts["missing"] += len(files)
        if len(files) < batch_size:
            break


def remove_expired(batch_size, result, run):
    """Delete the files missing for `MISSING_DAYS`, at the end of a full scan: files that came back have been found
    by then. Nothing is deleted when the scan found no file at all (the media folder may not be mounted).
    Returns whether it was stopped partway."""
    if not result.found_files():
        return False
    for removed in _purge(batch_size, before=run.now() - timedelta(days=MISSING_DAYS)):
        result.removed += removed
        with write_transaction() as db:
            run.report(db, None, result)
        if run.stop_requested():
            return True
    return False


def purge(batch_size=BATCH_SIZE):
    """Delete every missing file now, however long it's been missing, with its video and metadata."""
    return sum(_purge(batch_size))


def _purge(batch_size, before=None):
    """Delete missing files (with `before`, those missing since then or earlier), their videos with their
    metadata. Yields how many went, a transaction each.

    Reads the `status = 'missing'` range of `ix_media_files_status_path` in keyset batches, so files not yet
    expired are passed over once."""
    after = None
    while True:
        with write_transaction() as db:
            query = select(MediaFile).where(MediaFile.status == "missing")
            if before is not None:
                query = query.where(MediaFile.missing_since <= before)
            if after is not None:
                query = query.where(MediaFile.path > after)
            files = db.scalars(query.order_by(MediaFile.path).limit(batch_size)).all()
            for media_file in files:
                after = media_file.path
                video = db.scalar(select(Video).where(Video.file_id == media_file.id))
                if video is not None:
                    meta.delete_video(db, video)
                db.delete(media_file)
        if files:
            yield len(files)
        if len(files) < batch_size:
            return
