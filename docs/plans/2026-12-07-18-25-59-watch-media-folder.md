# Notice new files in the media folder

Today a video shows up in Sanjuro only after an admin presses Scan on Library's Overview. This plan has the server
notice changes in the media folder on its own and scan just the folders that changed, so a file copied in shows up
within minutes, with its still, captions and lookup queued as after a manual scan. It also changes how every scan
says how it started and who may stop it. Status: **built**.

## Decisions (maintainer, 2026-12-07)

- **On by default**, for new installs and existing ones: every 15 minutes, with a nightly full scan.
- **Intervals:** 5 minutes, 15 minutes, 1 hour. No "Only nightly".
- **Settle time:** 2 minutes since a file's last change.
- **Nightly full scan at 02:00** server time, before the featured build at 04:00, so the night's new videos are in
  its pools.
- **Stopping:** any scanner may stop an automatic scan, and any admin may stop any scan.
- **Every scan says how it started**: "Started by Ana", "Scheduled scan" or "Automatic scan", in the panel and
  in history.

## How changes are noticed: polling folder times

A folder's modification time changes when a file is added to it, removed from it or renamed in it. The server
keeps each folder's time from the last look. Every few minutes it walks the folder tree, stat-ing **folders
only**, and compares their times with the stored ones. Folders whose time changed, or that are new, get scanned.

Why polling and not file-system events (inotify, `watchdog`):

- Events don't reach the container from network shares (NFS, SMB), which is where large libraries usually live.
  On Docker Desktop they reach it unreliably through the bind mount. Polling with `stat` works on all of these.
- Events are lost when the server is down. Polling compares against stored times, so it catches up after a
  restart.
- Walking only folders is cheap: a library of 20,000 files in 1,500 folders is 1,500 `stat`s a poll. Nothing is
  opened or probed unless a folder changed.

The folder's change time (`ctime`) is stored and compared too (added 2026-12-18, migration 0055). A copy that keeps
times (`rsync -t`) gives a new folder its original modification time, and gives it back when the files are in. A
look in between recorded that time with the folder still empty, so the finished folder seemed unchanged until the
nightly scan. Nothing can set `ctime` back. Folders recorded before the migration have none, and are scanned once.

What folder times miss, and the backstop:

- A file **rewritten in place** under the same name (`cp` over it, a re-encode written to the same path) doesn't
  change its folder's time. Saving to a temporary name and renaming does.
- So a **full scan runs once a night** at 02:00 server time, as a manual scan does now. It catches in-place
  rewrites and anything the polls missed. Unchanged files are skipped by size and time, as today.

## Files still being copied

A file that's still being copied is in its folder well before it's complete. Probing it then stores the wrong
fingerprint and duration, and the next scan flags the video "changed" for review.

- A folder scan **skips a file modified in the last 2 minutes** (`SETTLE_S`) and doesn't store the folder's new
  time. The next poll scans the folder again, and the file is taken once it has stopped changing.
- Partial-download names (`.part`, `.crdownload`, `.!qB`, `.tmp`) aren't video extensions, so the walk already
  skips them; when they're renamed, the folder's time changes.
- A manual scan keeps scanning recent files, as today: someone pressing Scan expects their file to show up.

## Folder scans

`scan(...)` gains `folders=[...]`. With it, the run walks only those folders (not their subfolders: a changed
subfolder has its own changed time). It marks files missing only within them: the folder's own stored files
(`media_files.folder_id`, below) that weren't seen. A **removed or renamed folder** changes its parent's time: the
parent's stored subfolders that are gone are found in `media_folders` by `parent_id`, and their files (and their
subfolders', folder by folder) are marked missing. A renamed folder's files are then matched as moves by
fingerprint when the new folder is scanned, as today.

Automatic scans are ordinary `scan_runs` rows, so the Overview panel, history, "Review the new videos" and the
heartbeat/reap logic work as they are. The changes:

- `scan_runs.trigger`: `manual`, `watch` (folders) or `nightly` (full). `started_by` is NULL for the last two.
- `scan_runs.folders`: how many folders a watch run looked at, for the panel ("Checked 3 changed folders").
- A poll that finds nothing changed **writes no row**, so history isn't filled with empty runs.
- One scan at a time: if a scan (or a restore) is running, the poll skips this turn and the changed folders are
  still changed next time.

## Stored folder times

A new table, `media_folders`:

| column | |
|---|---|
| `id` | primary key |
| `path` | relative to the media folder, `""` for the root; unique |
| `parent_id` | the folder it's in; NULL for the root; indexed |
| `mtime` | the folder's modification time when it was last scanned |
| `ctime` | its change time then |
| `checked_at` | when a scan last finished it |

- `media_files.folder_id`: the folder a file is in, with `ix_media_files_folder (folder_id, status)`. Without it,
  a folder's own files could only be found by path prefix, which also reads everything below the folder: when a
  new film's folder is added under `Movies/`, `Movies` changes, and a prefix range would read every movie.
- Both are filled by scans, not by the migration: a full scan (manual or nightly) records every folder it walks and
  sets `folder_id` on the files it sees, in the same batched `UPDATE ... WHERE id IN (...)` that sets
  `last_seen_at`. Watching is on by default, so the watcher starts that first full scan itself (as a scheduled
  scan) when the table is empty, and polls once it has finished.
- A folder scan updates its folders' rows and its new files' `folder_id`, and deletes the rows of folders that no
  longer exist.

## The watcher service

`library/watch.py`, a `background.Service` like the caption and lookup workers (only with `NIGHTLY` on, so the
container and not `bin/dev`):

1. If watching is off, wait and return.
2. Walk the folders under the media folder (hidden ones skipped, symlinks not followed, as `scan.walk` does), in
   batches of 200. Read each batch's stored rows by `path IN (...)` and collect the changed and new folders.
3. If any changed, claim a scan run (`trigger='watch'`) and scan those folders.
4. Return the poll interval.

Nightly full scan: the same service starts one (`trigger='nightly'`) once a day at 02:00 server time
(`background.next_at`), unless a full scan (any, manual included) has finished since 02:00 that day or the
watcher has already started one since (a stopped one isn't started again). After a restart it still starts one
until 08:00, not later in the day. If a scan is running at 02:00, it tries again in 5 minutes. The watcher's first
turn after the upgrade starts a full scan at once, since watching can't work until one has run (below); if that
one is stopped, it tries again a day later.

Under `bin/dev`: `bin/dev flask library watch-once` runs steps 2–3 once, in the foreground.

## How a scan started, and who may stop it

This applies to every scan, manual ones included.

- **Shown everywhere a run is**: the panel while it runs, the last run, and History.
  - `manual`: "Started by Ana". If the account has since been deleted (`started_by` is NULL): "Started by a
    deleted user".
  - `nightly`: "Scheduled scan".
  - `watch`: "Automatic scan of 3 changed folders".
  - History has a By column: "Ana", "Scheduled", "Automatic · 3 folders".
  - Runs from before the upgrade are `manual` (the column's default), so they read as today.
- **Stopping** (`scanning.request_stop`, `may_stop`): the starter of a manual scan, any admin for any scan, and
  anyone with `library.scan` for an automatic one (`watch` or `nightly`). Anyone else gets 403, as now.
- The panel shows Stop to whoever may stop the run. The line "Only Ana can stop this scan" names the starter and
  admins: "Only Ana or an admin can stop this scan." It's never shown on an automatic run, which every scanner
  may stop.

## Settings and the page

On Library's Overview, the Scan panel gets a **Look for new files** setting (stored in `settings`, saved by
`POST /library/scan/watch`, which needs `library.scan` and wakes the watcher). A change is saved as soon as it's
made (`scan.js` posts the form and swaps in the status line the server returns, starting "Saved." for a moment);
without JavaScript a Save button does it:

- **Every 5 minutes** / **Every 15 minutes** / **Every hour** / **Off: only when someone scans**.
- **Full scan nightly at 02:00 (Server time)**, a checkbox, on by default. Shown with `times.server_clock` in
  the viewer's zone, as the captions window is.
- One line of status: "Last looked Today 14:05: nothing new." (or how many folders changed, or why it couldn't
  look). Under `bin/dev` it says the folder isn't watched there and names `flask library watch-once`. Times are
  shown in the viewer's zone (`local`).
- A run that left files for later says so: "1 file was still being copied, and will be added once it stops
  changing."
- Only admins and people with `library.scan` see and change the setting; others don't see it.

Sizes: the setting sits under the run in the Scan panel: a row with the label and the select, then a row with
the checkbox. On a phone (390 px) each row wraps, the select under its label; on tablets and desktops
they sit side by side. Nothing needs hover; the select and the checkbox row are 44 px high.

## Docs

- AGENTS.md's Deploying section: a line on watching (on by default, set in the Overview's Scan panel; that it
  polls, and that in-place rewrites are caught by the 02:00 full scan; under `bin/dev`, `flask library
  watch-once`).
- No API changes; the Apple TV app sees new videos as it does after a manual scan.

## Tasks

- [x] Migration 0040: `media_folders`; `media_files.folder_id` and its index; `scan_runs.trigger` (default
  `manual`) and `scan_runs.folders`.
- [x] `scan.walk_folders` and `scan(folders=...)`: walking only those folders, settle-time skipping, missing
  files marked within them, `media_folders` kept by full and folder scans.
- [x] `library/watch.py`: the poll, the nightly full scan, the service; `flask library watch-once`.
- [x] `scanning`: starting automatic runs; `may_stop` (starter, any admin, any scanner for automatic runs), used
  by `request_stop` and the panel.
- [x] Overview Scan panel and History: how each run started; Stop for whoever may; the setting and status line.
- [x] Tests: a new file shows up after one poll; a file still being copied waits; a removed folder's files go
  missing; a renamed folder's files are moves; nothing changed writes no run; a running scan skips the poll; the
  nightly scan starts at 02:00 and not twice in a day; an admin stops someone else's scan; a scanner stops an
  automatic scan but not another person's manual one; each trigger's line in the panel and history; query-plan
  tests for every new statement.
- [x] AGENTS.md.

## Reads

Per poll, with nothing changed: one `stat` per folder, and per 200 folders one read of `media_folders` by
`path IN (...)` (the unique `path` index). No other table is read.

Per folder scan:

- The folder's own stored files, for missing ones: `media_files` by `folder_id = ? AND status IN ('ok',
  'unplayable')` (`ix_media_files_folder`), a range bounded by the one folder.
- Its stored subfolders, to find removed ones: `media_folders` by `parent_id = ?`. A removed folder's files are
  read the same way, folder by folder, in batches of 200.
- Everything else is the existing scan's per-batch reads (`path IN`, fingerprint seeks).

The settings: one read of `settings` by primary key `IN (...)`.

## Table scans and approvals

None proposed. The folder walk reads the file system, not the database. Its reads of `media_folders` are seeks
on the unique path index in batches, like the scan's `media_files` reads. A folder's files and subfolders are
ranges bounded by one folder's id. The nightly full scan is today's manual scan, run on a schedule; it reads
`media_files` in path batches and marks missing via `ix_media_files_status_seen`, as now.

- The new columns aren't filled by the migration, which would read every `media_files` row at upgrade. The first
  full scan, which the watcher starts itself after the upgrade, fills them as it goes.
- Checked with `EXPLAIN QUERY PLAN` (`tests/test_watch.py`): folders by `path IN` on the unique path index;
  subfolders by `parent_id IN` on `ix_media_folders_parent`; a folder's unseen files on `ix_media_files_folder
  (folder_id=? AND status=? AND last_seen_at<?)`; deleting a gone folder cascades through the same two indexes.
