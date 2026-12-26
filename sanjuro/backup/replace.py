"""Replacing this server's data with a backup's (docs/plans/2026-12-08-17-15-00-full-backup.md).

1. A staging library: a new database made by the migrations, in its own app, with a staging folder for its files.
   It starts with this server's public-id key and id high-water marks, so no id it gives out was ever used here.
2. The backup's sections load into it (`restore.py`).
3. The backup's records become videos (`records.assign`), on this server's files with their fingerprints: a walk of
   `media_files` in keyset batches. Each file's video keeps the id and date it has here, so its URLs and stills
   stay. A file no record claims gets its metadata from its path, as in a scan (unless it's missing: it's left
   out). A record with no file here gets a missing file, and a hidden video a scan shows again when it finds it.
4. Then the sections that point at videos: stills, shelves, playlists, history.
5. One write transaction replaces every table the backup covers with the staging copy, so a failure before it
   commits leaves this server as it was. What's this server's own stays: its files (with the missing
   ones just made added) and folders, run history, the workers' status. Sessions, featured picks, recommendations, edit undo and the queues are
   emptied (the staging copy has none), so everyone is signed out.
   Plugins' sections load last (`plugin_host.backups.stage`), each in its own scope, after their migrations run
   in the staging library; a plugin installed here but not in the backup is kept there, turned off and empty.
   The staging library's version tables come too: the core's revision is the same, and each plugin has its own.
   A plugin installed here whose code is gone keeps its tables, emptied.
6. The staging files move in: artwork and pictures replace this server's; stills and subtitles replace those of
   the same video or file.
7. Plugins hear of every video (`videos.added`: Captions and Lookups plan their queues), and the featured picks
   rebuilt on the schedule's next turn.

Approved table scans, in this job only: the walk of `media_files` (step 3), and emptying and filling the replaced
tables (step 5), whose deletes and inserts fire the search index's triggers.
"""

import shutil
from pathlib import Path

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from .. import background, migrate, outage, plugin_host, public_ids
from ..db import engine, make_engine, write_transaction
from ..library import meta, review, watch
from ..library.scan import create_from_suggestion
from ..library.suggest import suggest
from ..models import BackupRun, LibraryStats, MediaFile, Setting, Video, utcnow
from ..plugin_host import backups as plugin_backups, directory as plugin_directory, registry as plugin_registry, state as plugin_state
from .records import assign, create
from .restore import AFTER_FILES, BEFORE_FILES, Context, Outcome, adopt_images, remember_file, restore_subtitles

WALK_BATCH = 1000
SIGNAL_BATCH = 500
# This server's own: never in a backup, kept through a restore. The search index is kept by its triggers.
KEPT_TABLES = {
    "media_files",
    "media_folders",
    "scan_runs",
    "edit_runs",
    "backup_runs",
    "featured_runs",
    "plugin_runs",
}
KEPT_SETTINGS = [
    public_ids.KEY_SETTING,
    # How many heavy tasks run at once: this server's hardware, not the library's.
    "heavy_slots",
    watch.INTERVAL,
    watch.NIGHTLY,
    watch.STATUS,
    watch.FULL_STARTED,
    # An admin's outage: this server's, and still on after a restore made during it.
    outage.KEY,
    # Whether it may ask for the list of plugins by itself.
    plugin_directory.AUTOMATIC,
]
# Folders of the data directory a restore replaces whole, and those it replaces entry by entry.
WHOLE = ["art", "avatars"]
BY_ENTRY = ["thumbs", "thumbs/wide", "subtitles"]


def _staging_app(app, folder):
    """An app on a new database made by the migrations, with `folder/data` for its files."""
    from .. import create_app

    url = f"sqlite:///{folder / 'staging.db'}"
    fresh = make_engine(url)
    try:
        migrate.upgrade(fresh)
    finally:
        fresh.dispose()
    config = {key: value for key, value in app.config.items() if key.isupper()}
    config.update(DATA_DIR=str(folder / "data"), DATABASE_URL=url, NIGHTLY=False)
    return create_app(config)


def _seed(live, also=None):
    """This server's kept settings and id high-water marks, into the staging library: primary-key reads. `also(db)`
    writes what else is to arrive with the backup's data, in the one commit that puts it in place."""
    with Session(live) as read:
        kept = {s.key: s.value for s in read.scalars(select(Setting).where(Setting.key.in_(KEPT_SETTINGS)))}
        stats = read.get(LibraryStats, 1)
        marks = (stats.last_video_id, stats.last_series_id, stats.last_collection_id) if stats else (0, 0, 0)
        # Rows inserted without `new_id` (tests) count too: `max(id)` is one seek each.
        highest = [read.scalar(select(func.max(model.id))) or 0 for model, _column in public_ids.COUNTERS.values()]
    with write_transaction() as db:
        for key, value in kept.items():
            row = db.get(Setting, key)
            if row is None:
                db.add(Setting(key=key, value=value))
            else:
                row.value = value
        stats = db.get(LibraryStats, 1)
        stats.last_video_id, stats.last_series_id, stats.last_collection_id = (max(a, b) for a, b in zip(marks, highest))
        if also is not None:
            also(db)


def _files_with(live, fingerprints):
    """`[(id, path, fingerprint, missing)]`: this server's files with these fingerprints, by their index, in chunks."""
    found, prints = [], list(dict.fromkeys(fingerprints))
    with Session(live) as read:
        for start in range(0, len(prints), 500):
            rows = read.execute(
                select(MediaFile.id, MediaFile.path, MediaFile.fingerprint, MediaFile.status == "missing").where(
                    MediaFile.fingerprint.in_(prints[start : start + 500])
                )
            )
            found += [tuple(row) for row in rows]
    return found


def _attach_files(live, backup, ctx, progress):
    """Give each of this server's files its video in the staging library, with the metadata of the backup's record
    for it. Walks `media_files` by id in batches; each batch's videos are read by `videos.file_id`
    (unique). Returns the staging library's video ids, the highest
    id of this server's files, and which records have no file here."""
    given = assign(ctx.records, _files_with(live, [f for record in ctx.records for f in record.fingerprints]))
    video_ids = []
    after = 0
    done = 0
    while True:
        with Session(live) as read:
            files = list(read.scalars(select(MediaFile).where(MediaFile.id > after).order_by(MediaFile.id).limit(WALK_BATCH)))
            if not files:
                break
            here = {
                v.file_id: (v.id, v.visible, v.added_at, v.duration_s)
                for v in read.execute(
                    select(Video.file_id, Video.id, Video.visible, Video.added_at, Video.duration_s).where(
                        Video.file_id.in_([f.id for f in files])
                    )
                )
            }
            read.expunge_all()
        after = files[-1].id
        with write_transaction() as db:
            for found in files:
                db.add(
                    MediaFile(
                        id=found.id,
                        path=found.path,
                        size=found.size,
                        mtime=found.mtime,
                        fingerprint=found.fingerprint,
                        probe=found.probe,
                        status=found.status,
                        reason=found.reason,
                        first_seen_at=found.first_seen_at,
                        last_seen_at=found.last_seen_at,
                        missing_since=found.missing_since,
                    )
                )
            db.flush()
            for found in files:
                index = given.get(found.id)
                if index is None and (found.id not in here or found.status == "missing"):
                    continue  # unplayable or never shown here (a scan makes its video when it can), or gone
                video_id, visible, added_at, duration = here.get(found.id) or (None, found.status == "ok", None, None)
                media_file = db.get(MediaFile, found.id)
                if index is not None:
                    record = ctx.records[index]
                    video = create(db, media_file, record, duration_s=duration, video_id=video_id, added_at=added_at, visible=visible)
                    adopt_images(backup, ctx, db, video, record)
                    remember_file(record, video.id)
                    if record.reviewed is False:
                        review.flag(db, video, review.RESTORED)
                else:
                    video = create_from_suggestion(db, media_file, suggest(db, found.path), video_id=video_id, added_at=added_at)
                    if not visible:
                        meta.set_visible(db, video, False)
                video_ids.append(video.id)
        done += len(files)
        progress("metadata", f"{done:,} files attached")
    used = set(given.values())
    return video_ids, after, [record for index, record in enumerate(ctx.records) if index not in used]


def _add_missing(live, backup, ctx, last_file_id, records, progress):
    """The backup's records with no file here: a missing file each, from now, and its hidden video. The files are
    numbered after this server's (`last_file_id`), and added to them by `_copy_in`. Returns the videos' ids."""
    now = utcnow()
    stills = {fingerprint for fingerprint, _wide, _name in backup.thumbnails()}
    video_ids = []
    for start in range(0, len(records), WALK_BATCH):
        batch = records[start : start + WALK_BATCH]
        with Session(live) as read:
            taken = set(read.scalars(select(MediaFile.path).where(MediaFile.path.in_([r.path for r in batch if r.path]))))
        with write_transaction() as db:
            for number, record in enumerate(batch, start=start + 1):
                # A version 1 record's current file is the one its still was stored under.
                fingerprint = next((f for f in record.fingerprints if f in stills), record.fingerprints[0])
                path = record.path
                if path is None or path in taken:
                    path = f".missing/{last_file_id + number}-{fingerprint}"
                taken.add(path)
                media_file = MediaFile(
                    id=last_file_id + number, path=path, size=record.size, mtime=0, fingerprint=fingerprint,
                    status="missing", first_seen_at=now, last_seen_at=now, missing_since=now,
                )  # fmt: skip
                db.add(media_file)
                db.flush()
                video = create(db, media_file, record, visible=False)
                adopt_images(backup, ctx, db, video, record)
                remember_file(record, video.id)
                if record.reviewed is False:
                    review.flag(db, video, review.RESTORED)
                video_ids.append(video.id)
        progress("metadata", f"{start + len(batch):,} records without a file here")
    return video_ids


def _tables(conn):
    """The staging library's tables that replace this server's."""
    names = [row[0] for row in conn.exec_driver_sql("SELECT name FROM staging.sqlite_master WHERE type = 'table'")]
    return [n for n in names if n not in KEPT_TABLES and not n.startswith(("sqlite_", "search_index"))]


def _create_missing(conn):
    """Make the staging library's tables (a plugin's, installed by the restore) that this server doesn't have yet,
    with their indexes and triggers, so they can be filled."""
    have = {row[0] for row in conn.exec_driver_sql("SELECT name FROM main.sqlite_master")}
    rows = conn.exec_driver_sql(
        "SELECT name, sql FROM staging.sqlite_master WHERE sql IS NOT NULL ORDER BY type = 'table' DESC"
    ).all()
    for name, sql in rows:
        if name not in have and not name.startswith("sqlite_"):
            conn.exec_driver_sql(sql)


def _plugin_outcome(name, counts):
    outcome = Outcome(f"plugin:{name}", label=plugin_backups.registry.available()[name].label)
    for key, value in counts.items():
        outcome.chip("ok", value, key.replace("_", " "))
    return outcome


def _copy_in(live, staging_db, last_file_id, stranded=()):
    """Replace this server's tables with the staging library's, in one write transaction. Every table is emptied
    before any is filled, so the deletes' cascades can't reach rows already copied; foreign keys are checked at
    commit. The run's heartbeat, which nothing else can write meanwhile, is written last, so it's fresh at the commit and
    no one takes the restore for dead. The missing files made for records with none here (ids after `last_file_id`) are added to this server's.
    `stranded`: the tables of plugins whose code is gone, emptied: what they say is about what was here."""
    with live.connect() as conn:
        # ATTACH and DETACH can't run inside a transaction: they go to the driver's connection outside one.
        raw = conn.connection.dbapi_connection
        raw.execute("ATTACH DATABASE ? AS staging", (str(staging_db),))
        try:
            with conn.execution_options(sqlite_immediate=True).begin():
                conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
                _create_missing(conn)
                tables = _tables(conn)
                here = {row[0] for row in conn.exec_driver_sql("SELECT name FROM main.sqlite_master WHERE type = 'table'")}
                emptied = [n for n in stranded if n in here and n not in tables and n not in plugin_registry.CORE_TABLES]
                for name in [*tables, *emptied]:
                    conn.exec_driver_sql(f'DELETE FROM main."{name}"')
                conn.exec_driver_sql(
                    "INSERT INTO main.media_files (id, path, size, mtime, fingerprint, status, first_seen_at, last_seen_at,"
                    " missing_since) SELECT id, path, size, mtime, fingerprint, status, first_seen_at, last_seen_at,"
                    " missing_since FROM staging.media_files WHERE id > ?",
                    (last_file_id,),
                )
                for name in tables:
                    columns = ", ".join(
                        f'"{row[1]}"' for row in conn.exec_driver_sql(f'PRAGMA staging.table_info("{name}")')
                    )
                    conn.exec_driver_sql(f'INSERT INTO main."{name}" ({columns}) SELECT {columns} FROM staging."{name}"')
                conn.execute(update(BackupRun).where(BackupRun.active == 1).values(heartbeat_at=utcnow()))
        finally:
            if conn.in_transaction():
                conn.rollback()
            raw.execute("DETACH DATABASE staging")


def _move_files(staged, data_dir, old):
    """Move the staging files in: whole folders for artwork and pictures (the old ones go to `old`), and entry by
    entry for stills and subtitles."""
    old.mkdir(parents=True, exist_ok=True)
    for name in WHOLE:
        target = data_dir / name
        if target.exists():
            target.rename(old / name)
        if (staged / name).exists():
            (staged / name).rename(target)
    for name in BY_ENTRY:
        source = staged / name
        if not source.is_dir():
            continue
        target = data_dir / name
        target.mkdir(parents=True, exist_ok=True)
        for entry in source.iterdir():
            if entry.is_dir() and name == "thumbs":
                continue  # thumbs/wide, moved on its own
            destination = target / entry.name
            if destination.is_dir():
                destination.rename(old / f"{name.replace('/', '-')}-{entry.name}")
            entry.replace(destination)


def _plan_queues(app, video_ids):
    """Tell plugins of the restored videos (they plan their own queues), a batch at a time (each
    reads its videos by primary key)."""
    for start in range(0, len(video_ids), SIGNAL_BATCH):
        chunk = video_ids[start : start + SIGNAL_BATCH]
        with write_transaction() as db:
            if start == 0:
                plugin_state.refresh(db)
            plugin_host.emit(db, "videos.added", video_ids=chunk)


def replace(app, backup, progress, also=None):
    """Replace this server's data with `backup`'s. Run in `app`'s context. `also`: see `_seed`. Returns each section's
    outcome."""
    data_dir = Path(app.config["DATA_DIR"])
    folder = data_dir / "restore-staging"
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "data").mkdir(parents=True)
    live = engine()
    outcomes = {}
    plugin_state.refresh(app=app)
    installed, stranded = plugin_backups.here(app), plugin_backups.without_code(app)
    try:
        staging = _staging_app(app, folder)
        with staging.app_context():
            _seed(live, also)
            ctx = Context(folder / "data")
            for name, restorer in BEFORE_FILES.items():
                if name == "subtitles":
                    continue  # after the files are attached, so a stream's language can come from its probe
                progress(name, "")
                outcomes[name] = restorer(backup, ctx)
            progress("metadata", "attaching this server’s files")
            video_ids, last_file_id, rest = _attach_files(live, backup, ctx, progress)
            video_ids += _add_missing(live, backup, ctx, last_file_id, rest, progress)
            outcomes["metadata"].chip("ok", ctx.images, "chosen images")
            progress("subtitles", "")
            outcomes["subtitles"] = restore_subtitles(backup, ctx)
            for name, restorer in AFTER_FILES.items():
                progress(name, "")
                outcomes[name] = restorer(backup, ctx)
            progress("plugins", "")
            for name, counts in plugin_backups.stage(backup, backup.plugins, installed, stranded).items():
                outcomes[f"plugin:{name}"] = _plugin_outcome(name, counts)
            with engine().connect() as conn:
                broken = conn.execute(text("PRAGMA foreign_key_check")).first()
            if broken is not None:
                raise RuntimeError(f"The restored data doesn’t fit together ({broken[0]} points at a missing row).")
            engine().dispose()
        progress("watch_history", "replacing this server’s data")
        _copy_in(live, folder / "staging.db", last_file_id, [t for row in stranded.values() for t in row.tables or ()])
        _move_files(folder / "data", data_dir, folder / "old")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    _plan_queues(app, video_ids)
    background.wake("featured-schedule")
    return outcomes
