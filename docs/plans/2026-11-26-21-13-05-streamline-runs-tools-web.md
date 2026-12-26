# Streamlining: background runs, ffmpeg calls, and shared web helpers

Steps 1–3 of the architecture review of 26 Nov 2026 (commit 0fa10eb). Each one removes code copied between
modules and fixes bugs the review found: six of its eight. A follow-up fixes the other two. Behaviour and URLs stay the same, apart from the
fixes and the restore/edit waiting below. Status: **built**.

## Decisions (maintainer, 2026-11-26)

- **Do steps 1–3 of the review's plan now**: one module for background runs, one wrapper for ffmpeg and
  ffprobe, and shared web helpers, with sign-in writes in write transactions. The blueprint split, breaking
  up `views.py`/`admin.py`, the domain/web layering and the invariant check (steps 4–7) come later.
- Steps 1–3 first (commit 4e19689). Then, as a follow-up, the review's other two bugs: images left on disk
  by deleting a user or merging a series, and the `made_up_password` docstring.

## Decisions made while building (for review)

- **No new table and no migration for "runs wait for each other".** A claim checks the other kinds' active
  rows and inserts its own in one `BEGIN IMMEDIATE` transaction. That transaction holds SQLite's single write
  lock, so the check and the claim can't interleave with another claim. A shared slot row would have needed a
  migration and bought nothing more.
- **Who waits for whom** (`runs.BLOCKED_BY`): a restore waits for scans and background edits, and they wait for
  it. Scans and edits still run side by side, as before: both write through `meta`, one batch per
  transaction, and stopping edits during a scan would block editors for a scan's whole length. Exports wait
  only for other backup runs (same table), as before. Small edits applied in the request aren't runs and
  don't wait. *New:* a background edit can't start during a restore, and a restore can't start during one.
- **The heartbeat comes from a thread beside the work**, every 30 s, for as long as the work's thread lives.
  It no longer depends on the work reporting progress, so a long ffmpeg call (subtitle extraction may take
  up to 15 minutes) or a batch of thumbnails can't make a live run look dead. Reaping after 5 minutes without
  a heartbeat now means the process died. Scans and backups still write their own progress, which also
  moves the heartbeat.
- **A reaped scan stops itself.** `_Run.stop_requested()` is also true when its row is no longer active, so a
  scan the reaper freed can't go on writing alongside the next one.
- **Before a claim waits on another kind, that kind's dead run is reaped**, so a scan that died with a server
  restart no longer blocks a restore until someone opens Manage library.
- **One runner setting**, `JOB_RUNNER` (`"thread"` by default, `"inline"` in tests), replaces
  `LIBRARY_SCAN_RUNNER`, `EDIT_RUNNER` and `BACKUP_RUNNER`. They were test-only settings.
- **`probe.run_tool()` returns None for a timeout or a tool that can't start**, and never raises. ffprobe
  timing out or printing something that isn't JSON makes the file unplayable with a reason ("ffprobe: didn't
  finish within 60 seconds"), which the next scan retries since the reason is recorded, rather than failing
  the scan. A thumbnail or frame that times out is simply missing, as other ffmpeg failures already were.
- **One next-URL check**, `web_util.safe_next()`: the one sign-in already used, which rejects backslashes and
  control characters, now in every view. `local_next()` reads the form's `next`, then the query string's.
- **Sign-in, session refresh and sign-out write in `write_transaction()`.** The request's read session never
  becomes a writer. Password rehashing (rare) happens before the write lock is taken. `authenticate()` now
  only reads, and `record_login()` writes.

- **Images are removed after the delete commits**, never inside the transaction: a rolled-back delete must
  not lose files. Deleting a user removes the image folder of each of their collections (My List included).
  Merging a series removes the merged-away series' folder. Deletes already missing images are fine:
  `art.remove_owner` ignores what isn't there. Images orphaned before this change stay; cleaning them up
  would mean walking `art/`, and isn't part of this.

## Tasks

- [x] `sanjuro/runs.py`: `claim` (with `BLOCKED_BY`), `reap_stale`, `end`, `beat`, `launch` with a heartbeat
  thread. Scans, edits and backups use it in place of their own `_active_id`, `reap_stale`, `_claim`,
  `_launch` and `STALE_AFTER`. `backup.jobs.restore_running` goes.
- [x] Scans stop when their run has been reaped.
- [x] `JOB_RUNNER` replaces the three runner settings, in the code and tests.
- [x] `probe.run_tool()`, used by `probe`, `art` (grab, frame, bars, frame rate) and `subtitles` (extraction,
  `.ass`/`.ssa` conversion). No other `subprocess` calls are left in `sanjuro/library`.
- [x] `sanjuro/web_util.py`: `safe_next`, `local_next`. Five copies in `views`, `history`, `placement`,
  `admin` and `metadata` go, along with sign-in's private copy.
- [x] `web.hand_ordered_library_collections()` replaces the copies in `admin` and `metadata`.
- [x] Sign-in, session refresh and expiry, and sign-out write in write transactions.
- [x] Tests: `test_runs.py` (waiting both ways, scans beside edits, reaping before a wait, beats only while
  active, a reaped scan stops, a thread run beats while its work is slow); `test_tools.py` (timeouts, a
  missing binary, output that isn't JSON); `test_sessions.py` (sign-in while another writer commits, a
  refresh, `next` never leaves the site). The sign-in and `next` tests fail on the code before this change.
- [x] Follow-up: deleting a user removes their collections' chosen images; merging a series removes the
  merged series' images. `test_disable_enable_and_delete` and
  `test_lookalike_series_merge_moves_everything_and_deletes_it` check the folders (and fail before the fix).
- [x] Follow-up: `made_up_password`'s docstring says three words and a number, about 22 bits.

## Table scans and approvals

None. New or changed statements, checked with `EXPLAIN QUERY PLAN`:

| Statement | Plan |
|---|---|
| `runs.active_id`: `SELECT id FROM <runs> WHERE active = 1` | `SEARCH … USING COVERING INDEX ix_<runs>_active (active=?)` |
| `runs._running`: `SELECT kind FROM backup_runs WHERE active = 1` | `SEARCH backup_runs USING INDEX ix_backup_runs_active (active=?)` |
| `runs.reap_stale`: the active run's `heartbeat_at` | `SEARCH … USING INTEGER PRIMARY KEY` |
| `runs.beat`: `UPDATE <runs> SET heartbeat_at … WHERE id = ? AND active = 1` | `SEARCH … USING INTEGER PRIMARY KEY` |
| `scan._Run.stop_requested`: `stop_requested, active` by id | `SEARCH scan_runs USING INTEGER PRIMARY KEY` |
| Session refresh and expiry, by `token_hash` | `SEARCH sessions USING INDEX sqlite_autoindex_sessions_1 (token_hash=?)` |
| `accounts.record_login`, by user id | `SEARCH users USING INTEGER PRIMARY KEY` |
| Deleting a user: `SELECT id FROM collections WHERE owner_id = ?` | `SEARCH collections USING COVERING INDEX ix_collections_recent (owner_id=?)`: the range of that person's collections |

A claim adds three seeks (one per runs table) and a write every 30 s per running background run.
