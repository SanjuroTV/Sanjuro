# Metadata belongs to the video

A metadata record (`works`) and the video showing it (`videos`) become one row. Second of two steps; the first
(`2026-12-19-00-00-00-remove-missing-files.md`) deletes files missing for 30 days with their metadata. Status:
**built**. Table scans approved by the maintainer on 2026-12-19.

## Why

Records were kept apart so that copies of a file could share one, and so that metadata could outlive its file. In
practice a library has almost no copies, and records without files are clutter. The price is every title, value and
counter stored twice and kept in step by `meta`.

## What changes for people

- Two copies of a file each have their own metadata. A new copy starts with the other's; editing one no longer
  changes the other.
- **Use metadata from…** copies once. **Detach** goes, since nothing is shared.
- **Unlinked metadata** goes: there's no metadata without a video.
- A restore still brings back every record. One whose file isn't here becomes a missing file, hidden, and gets its
  file when a scan finds it. Like any missing file it's deleted after 30 days, counted from the restore.

## Tables

- `videos` gains `art_poster` and `spoken_language`, the only two columns it doesn't already copy, and loses `work_id`.
- `video_values` is the only list of a video's values. `field_values.link_count` counts its rows, hidden videos'
  included.
- `works`, `work_values`, `work_fingerprints`, the trigger `queue_jobs_work_gone` and
  `library_stats.unlinked_works` go. A file's fingerprint is `media_files.fingerprint`, as now; earlier fingerprints
  of a file that was replaced in place are no longer kept.
- `genre_waiting` and the plugins' `work_sources`, `similar_works` and `caption_work_choices` are keyed by
  `video_id`. Queue jobs about a record (subject `work`) are about a video.
- Videos keep their ids, so their addresses, stills and watch progress don't change.

## Migrating

1. **Core migration**, foreign keys off (dropping `works` with them on empties the plugins' tables):
   - makes `work_videos (work_id, video_id)`, the map everything else is rekeyed by;
   - copies the two columns, rekeys `genre_waiting` and the `work` queue jobs (a job for each video; one that the
     queue already has for that video is dropped), and resets the walks that went through `works`;
   - turns a record no video shows into a hidden video on a missing file, unless a file here has its fingerprint (a
     leftover), and then drops the tables.
2. **Each plugin's migration** rebuilds its own table through `work_videos`, which plugin migrations may read. The
   core can't do it: a plugin's tables may be missing or at an earlier version. The map stays until a later release,
   for a plugin whose migrations run later.
3. **Artwork:** existing images keep their stored value (`work/<id>/…`) and still open; new ones are `video/<id>/…`.
   A video's images are removed by value, not by folder. A record shown by several videos has its images copied
   for all but the first, so each file still has one owner.

Tried in memory on SQLite 3.46.1: the drop with foreign keys off keeps the plugins' rows, a plugin's rebuild with
them on passes `foreign_key_check`, deleting a video then deletes its rows, and a new library can run the plugins'
first migrations, which still name `works`.

A downgrade gives each video a record of its own, for tests of earlier migrations: sharing isn't rebuilt, and the
plugins' tables lose their rows. The way back for a server is a copy of its database from before the upgrade.

Lookups' migration also rekeys jobs that its own earlier migrations bring to the queue after the core's has run, on a
server old enough to have them.

## Two files with the same contents

`media_files.fingerprint` is indexed, not unique, and stays so: each path is a row of its own with a video of its
own. What's about the contents stays shared by fingerprint (subtitles, previews, touch-ups, intro and credits marks).
Two places have to tell such files apart:

- **Moved files:** of several missing files with the fingerprint, the one with the same file name comes back first,
  then the same folder, then the lowest id. Now it's whichever is read first.
- **Backups:** everything that names a video by its fingerprint (watch progress, My List, playlists, ratings, lookup
  matches, caption choices) also gives its `path`, and a restore picks by it when several files match.
  Without one, as in earlier backups, it does what it does now. Scanned stills stay stored once by
  fingerprint, since the contents are the same; chosen ones are each record's.

## Scanning

`scan._record` loses its ambiguous case: same path, the same video; a known file that moved or came back, its video;
the fingerprint of another file's video, a new video with a copy of its metadata, artwork, lookup matches and
caption choice (a visible one first, then the lowest id); otherwise a guess from the path. Plugins copy what they
keep when they hear `videos.copied`.

Different contents at a known path are the same video, flagged **Changed files**, even when they're another known
file's: files that swap names would otherwise lose one's details.

## Backup and restore

- The metadata section becomes version 2: a record for each video, with its file's `path`, `fingerprint`, size and
  whether it's missing. Version 1 is still read, and the container's format stays 3.
- A restore pairs records with this server's files by fingerprint, then by path among files with the same one.
- A record with no file here makes a row in `media_files` with status `missing`, dated from the restore. If its path
  is taken by a different file, or it's from a version 1 backup (which has no paths), it gets a placeholder path.
- A version 1 record can have several fingerprints. It goes to each file here that has one of them. With none here
  it makes one missing file, with the fingerprint its still is stored under, or else the first.
- `media_files` stays this server's own, with those rows added. A file already missing here that no record claims
  is left out, since a restore replaces.
- Watch history, playlists and ratings for files that aren't here are restored too, since their videos now exist.

## Tasks

- [x] Core migration, plugin migrations, models.
- [x] `meta`, the scan, `genres`, `check` and `recount`.
- [x] Lookups, Captions, Ratings & recommendations, and the plugin API (`Work` goes).
- [x] Backup and restore, reading version 1.
- [x] Pages: **Use metadata from…**, Detach and Unlinked metadata removed. No layout changes.
- [x] Tests, including two files with the same contents (scanned, edited apart, moved together, purged one at a
      time, backed up and restored); the migration with shared and unlinked records and with plugins off, uninstalled and at
      earlier versions; a version 1 backup; the query plans.
- [x] Try the upgrade and a restore on a copy of a real library, and compare every video before and after.

## Checked on a copy of a real library

About 3,000 videos, 30,000 values and 4,000 lookup matches:

- The upgrade takes under half a second, and leaves every video, value, match, queue job, place and list as it was.
  `flask library check` finds nothing.
- A backup restored on the same server gives the same library, and so does one restored where 40 files are gone and
  40 have moved (those 40 are hidden, with all their details). A restore takes 23 s, from 32 s.
- A version 1 backup restores the same, but for one lookup match between two files with the same contents.

## Layout

Text and removals only: **Use metadata from…** shows each video's file instead of how many videos share a record.
Looked at on a phone's width and a desktop's.

## Table scans and approvals

**Approved by the maintainer on 2026-12-19:**

- **The migrations, once, at upgrade:** every row of `works`, `work_values`, `work_fingerprints`, `videos`,
  `genre_waiting`, the `work` queue jobs, `work_sources`, `similar_works` and `caption_work_choices`. Every row
  changes its key, so there's no way round reading them. On a library of 3,000 videos that's about 50,000 rows.
- **The background walks of `works`** (Lookups' two, More like this' one) go through `videos` instead: primary-key
  batches, as often as now.

**Already approved, now reading fewer tables:** `recount` and `check`, the export, and the restore's walk of
`media_files`.

Nothing else scans. A copy's metadata is found by the `media_files.fingerprint` index and `videos.file_id` (unique);
a genre's videos by the `value_id` range of `ix_video_values_added`.
