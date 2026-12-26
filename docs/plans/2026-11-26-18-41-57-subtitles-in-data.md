# Subtitles in Sanjuro's own storage

Before this plan, subtitle files beside a video (`Movie.en.srt`) were read from the library on every watch page
load and never stored. Text tracks inside a video were extracted once, to
`$DATA_DIR/subtitles/<fingerprint>/<n>.vtt`. Backups carried neither. Now the scan imports the files beside a video
into the same folder, the watch page lists only that folder, and backups have a Subtitles section. Nothing about
subtitles goes in the database. Status: **built**.

## Decisions (maintainer, 2026-11-26)

- **Backups carry subtitles:** both the imported files and the extracted tracks, in a new **Subtitles** section,
  named by file fingerprint.
- **Files, not a table.** All a track needs to say is in its path, so there's no migration and no new SQL.
- **One stored format: WebVTT**, converted once on import. It's the only format the player uses, and extracted
  tracks are WebVTT already.
- **A subtitle file that changes on disk is imported again** by the next scan.
- **A subtitle file deleted from disk is kept.** Its track stays in the menu. Deleting orphans gets its own
  interface later.
- **After upgrading, people run a scan** to import the subtitle files already in the library. Until then, the
  watch page shows only extracted tracks. There's no fallback to listing the library folder.

## Files

`$DATA_DIR/subtitles/<fingerprint>/`:

| File | What |
|---|---|
| `side/<suffix>.vtt` | a file beside the video: `Movie.en.srt` → `side/en.srt.vtt`, `Movie.srt` → `side/srt.vtt` |
| `<n>.vtt` | embedded text stream `n` (ffmpeg's `0:s:n`), as before |
| `.extracted` | embedded extraction has run (made tracks, or found none) |

- **The suffix is the part of the name after the video's name.** It keeps the language (`en`, `en.forced`) and
  the original extension. So `Movie.en.srt` and `Movie.en.vtt` don't overwrite each other, and `side/` keeps
  `Movie.2.srt` apart from stream `2.vtt`.
  - A video renamed together with its subtitle files keeps the same suffixes. It needs no matching.
  - In a folder holding `Movie.mkv` and `Movie.Part2.mkv`, `Movie.Part2.en.srt` belongs to the video with the
    longest matching name, not to both.
- **Change detection:** an imported file gets its source's mtime (`os.utime`). A scan imports again when the
  two differ. Replacing a file with other content but the same mtime goes unnoticed. That's acceptable.
- **Encoding:** UTF-8 (with or without a BOM), UTF-16 if it has a BOM, else cp1252.
  - `.srt` gets the WebVTT header, and `,` → `.` in its timings.
  - `.vtt` is kept as written, with the header added if it's missing.
  - `.ass`/`.ssa` (new) go through ffmpeg. Their styling is lost, but the player never drew it.
  - Files over 10 MB aren't subtitles and are skipped.
- **`.extracted`** replaces "the folder exists" as the sign that extraction has run, since imported files can now
  create the folder first. Folders from before this plan, holding `<n>.vtt` or `none`, still count as done.
  Extraction writes into a temporary folder, moves the tracks in, then writes the marker.
- **Two copies of one file** (same fingerprint) in different folders share their tracks. If each folder has its
  own `en.srt`, the last one imported wins.

## Scan

- `walk` yields each video with the subtitle file names in its folder, from the listing `os.walk` already made.
- For every video, new, changed or unchanged, the subtitle files beside it are compared with
  `side/` in its fingerprint's folder (mtimes). New or changed ones are converted and written, outside any
  transaction. Unreadable ones go in the run's errors. No database reads or writes.
- Embedded extraction is unchanged apart from the marker.

## Watch page and serving

- **The track list:** `side/*.vtt` sorted by name, then the probe's text streams whose `<n>.vtt` exists. That's a
  listing of one small folder in the data directory, and no database read.
- **Labels:** the suffix without its extension gives the language (`en.forced.srt` → "English (forced)"). A file
  with no language is "Subtitles".
- **`/subtitles/<video>/<name>`** (`side/en.srt.vtt`, `2.vtt`) serves a name only if it's in the video's track
  list, as is. Track URLs no longer shift when files come and go.

## Backup

- **Export** walks the `subtitles/` folder, a filesystem walk with no SQL. It writes
  `subtitles/<fingerprint>/side/*.vtt`, `<n>.vtt` and `.extracted`, keeping each file's mtime in the zip. A legacy
  folder that counts as done gets `.extracted`. Counts: tracks, files.
  - Every fingerprint's folder is included, also ones with no video here: those are the kept orphans.
- **Restore** writes each file not already here and keeps the ones that are. It sets each file's mtime from the
  zip, which has 2-second resolution, so a subtitle file present on the target too is imported once more. That's
  harmless.
  - A restored `.extracted` means the target doesn't read a whole MKV again for tracks it now has.
  - Tracks for files not scanned here yet are restored anyway: they show once the file is.
  - Chips: added, already here, kept.
- Format `VERSION` stays 1. Older servers list the section as unknown, and older backups don't have it.

## Table scans and approvals

None. Nothing here reads the database. A full-table export of a `subtitle_tracks` table was approved on 2026-11-26
for an earlier version of this plan. It isn't needed now that tracks are files.

## Tasks

- [x] `subtitles.py`: suffixes and labels; decode and convert; `import_sidecars`; `.extracted` with legacy folders;
      `tracks_for` from the data folder only
- [x] `scan.py`: `walk` yields subtitle names per folder; import for every video in a batch
- [x] `views.py`, `watch.html`: tracks by name; serve stored files only
- [x] Backup: `subtitles` section (export, restore, describe, checklist), `--skip subtitles`
- [x] Tests: import (srt, vtt, encodings), change, rename, kept after deletion, longest stem, marker and legacy
      folders, serving by name, backup round trip and merge
