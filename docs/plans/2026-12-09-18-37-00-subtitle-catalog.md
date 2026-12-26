# Subtitles in one directory, listed in the database

Every subtitle file lives in one directory, `$DATA_DIR/subtitles/`, named by the video's fingerprint. Which tracks a video has, and the note that used to sit in a JSON file beside an auto-generated track, live in the database. The WebVTT stays a file and is read when someone turns that track on. This replaces the per-video folders in `2026-11-26-18-41-57-subtitles-in-data.md`. Status: **built**.

## Why

The folders exist so `en.vtt` for one video does not overwrite `en.vtt` for another. Putting the fingerprint in the filename does that with one directory. Listing that directory to find one video's tracks means reading every entry in it. A query on the fingerprint does not.

The core writes every track. A plugin passes the text, the language, and whether the track is auto-generated. It does not choose a path. A subtitle downloaded later is a real track. Auto-generated means the words were produced, not that Sanjuro wrote the file.

## Decisions

- **One directory, WebVTT only.** The scan still converts a sidecar once. The player only ever receives WebVTT.
- **The filename says what the track is.** `<fingerprint>.en.vtt` is a real English track. `<fingerprint>.en.auto.vtt` is the auto-generated one. A track with no language is `und`. The role already in a source name stays in the language: `Movie.en.forced.srt` becomes `<fingerprint>.en.forced.vtt`, and the menu already calls that "English (forced)".
- **A second real track that would share a name gets a number.** The first stays `<fingerprint>.en.vtt`. The next is `<fingerprint>.en.2.vtt`, then `.3`, and the menu says "English (2)". There is one auto-generated track per language, so that name never takes a number. The usual labels stay "English" and "English (auto-generated)", which is what this device remembers.
- **The catalog is the list.** Pages, the captions plan, and the scan read it. They do not list the directory. The file is opened to send the track, and the scan still stats the sidecar next to the video to see if that file changed.
- **A real track removes the auto-generated track in that language**, as it does now. A real track with no language, including `und`, removes the auto-generated track whose note says it was spoken in that language.
- **A sidecar deleted from the library is kept**, and so is its row. Nothing is renumbered when one source disappears.
- **Two copies of one file share their tracks.** The fingerprint is the same, so the last import wins.
- **No layout change.** The watch page, the player, and the video's edit page show the same things. Phones, tablets, and desktops are unchanged.

## Files

`$DATA_DIR/subtitles/`:

| File | What |
|---|---|
| `<fingerprint>.en.vtt` | a real track. The language is `en`, `en.forced`, `en.2`, `und`, and so on |
| `<fingerprint>.en.auto.vtt` | the auto-generated track for that language |
| nothing else | a generation in progress lives in the plugin's own folder (`DATA_DIR/plugins/<name>/`), and is added here only when it is finished |

The JSON file and the `.extracted` marker go away. Their contents are rows.

## The catalog

`subtitle_tracks`, one row per track. Primary key `(fingerprint, name)`, `name` being `en.vtt` or `en.auto.vtt`.

| Column | What |
|---|---|
| fingerprint, name | the file `subtitles/<fingerprint>.<name>` |
| language | `en`, `en.forced`, `en.2`, `und` |
| generated | true for an auto-generated track |
| note | how an auto-generated track was made (spoken language, model, when, how long). Empty for a real track. The edit page's "Made …" line reads this |
| origin | where a scan got it: the sidecar's suffix (`en.srt`, `en.forced.srt`) or the stream index (`0`). Empty when a plugin added the track |
| source_mtime_ns | the sidecar's mtime at the last import. Empty for a stream or a plugin's track |

`subtitle_extracted`, primary key `fingerprint`. A row means the scan has already pulled that file's text streams, including when there were none.

The marker is its own table, keyed by fingerprint, because a backup carries it and a restore must not read each video again for tracks it already has. `media_files` stays this server's own and is not in a backup, so a flag on that row would not travel.

Reads, all of them a seek:

- One video's tracks: `WHERE fingerprint = ?`, the leading column of the primary key. The watch page, the edit page, serving one track's lookup, and the scan's import of one file.
- One track: `WHERE fingerprint = ? AND name = ?`, the whole primary key. Serving checks the name, then reads that file.
- Whether extraction has run: `WHERE fingerprint = ?` on `subtitle_extracted`.
- A captions batch: `WHERE fingerprint IN (...)`, the same leading column, one statement for the batch. `plans_for` already loads files, works, and series that way. The plan then sees real tracks and a finished auto-generated track from those rows, and still counts text streams on the probe so a track inside the file counts before it has been extracted.

A video has a handful of tracks. Filtering real from auto-generated happens on those rows. No second index.

Writing a track puts the file in place first (a temporary file, then replace), then the row. A file with no row is invisible. Removing deletes the row, then the file.

## Who writes

The core, in `library/subtitles.py`. Plugins call these through `plugin_api.subtitles`, and each runs in the core's scope, so Captions does not gain a read of these tables:

- `add_track(db, data_dir, fingerprint, language, vtt, *, generated, note=None, origin=None, source_mtime_ns=None)`. A scan passes `origin`. A plugin does not. `generated=False` stores a real track and removes the auto-generated track in that language. `generated=True` stores `en.auto.vtt` and its note. The same origin keeps its name, so a changed sidecar is written over the file it already has.
- `remove_track(db, data_dir, fingerprint, language, *, generated)`.
- `track_info(...)` returns the note.
- `tracks_for` and `real_languages` read the catalog. `iso1` and `label` stay.

`folder`, `AUTO`, `auto_tracks`, and `auto_info` leave the plugin API. Captions stops joining paths. Its worker writes the unfinished track under `ctx.files` and calls `add_track` with the finished text. When a plan no longer keeps a track, it calls `remove_track`.

The scan is unchanged about what it imports. It compares the sidecar's mtime with `source_mtime_ns` and skips the conversion when they match. It does not stat the stored WebVTT to decide that.

## Moving what's there

Once, at startup, before the server serves. For each `subtitles/<fingerprint>/` directory:

- `side/en.srt.vtt` becomes `<fingerprint>.en.vtt`, with origin `en.srt` and the file's mtime as `source_mtime_ns`. `en.forced.srt` keeps the role. A suffix with no language becomes `und`.
- `<n>.vtt` becomes `<fingerprint>.<language>.vtt`. The language comes from that stream's tag on the file's probe (`media_files.fingerprint`, the existing index), or `und` when the tag is missing or the file is no longer here. Origin is the stream index.
- `auto/<lang>.vtt` and its JSON become `<fingerprint>.<lang>.auto.vtt` and the note on that row.
- `.extracted`, or a folder from before that marker that holds an `<n>.vtt` or `none`, becomes a row in `subtitle_extracted`.
- A second file that would take a name already used becomes `en.2`, then `en.3`.
- An in-progress `auto/.partial` is dropped. The job that was writing it runs again.
- The directory is removed after its rows are in. A later start finds no directories and does nothing.

## Watch page and serving

The track list is the catalog: real tracks by name, then auto-generated ones. Each is still `{"name", "label", "srclang", "auto"}`. `name` becomes `en.vtt` or `en.auto.vtt` instead of `side/en.srt.vtt`, `2.vtt`, and `auto/en.vtt`. Clients take `name` from the list. The choice this device remembers is the label, which does not change for the tracks people have.

`/subtitles/<video>/<name>` loads the row and sends that file. A name with no row is a 404.

## Backup

The Subtitles section becomes version 2.

- Files are the flat names, one entry each. A restore already moves `subtitles/` entry by entry, so a file replaces the file of the same name.
- `subtitles/catalog.json` holds the rows of both tables, including fingerprints that were extracted and have no tracks. On a restore the staging library is filled from it, and the copy-back replaces both tables. Orphan files kept after their video was deleted still travel, as they do now.
- A version-1 backup (the per-video folders) is still read. Its files are converted to the new names and rows as they are restored. A version above 2 is refused, as a newer section is today.

The file's mtime in the zip is no longer how a later scan decides that a sidecar changed. `source_mtime_ns` in the catalog is.

## Tasks

- [x] The tables, and `add_track`, `remove_track`, `track_info`, `tracks_for`, `real_languages` on the catalog.
- [x] The scan: import and extract through those, mtime from the row, the extraction row instead of `.extracted`.
- [x] The startup move of the existing directories.
- [x] Captions: partials in its own folder, `add_track` and `remove_track`, the plan and the edit page reading the catalog. Drop `folder`, `AUTO`, `auto_tracks`, and `auto_info` from the plugin API.
- [x] The watch page and serving. `docs/api.md` and `docs/plugins.md`.
- [x] Backup: section version 2, the catalog, version 1 still restores.
- [x] Tests: names and the second track, a changed sidecar and a deleted one, extraction once, a plugin's real track removing the auto-generated one, the startup move, serving by name, a backup round trip both ways, the query plans.

## Table scans and approvals

No request reads a whole table.

- One video is `WHERE fingerprint = ?` on the primary key of `subtitle_tracks`, or of `subtitle_extracted`.
- Serving one track is `WHERE fingerprint = ? AND name = ?`.
- A captions batch is `WHERE fingerprint IN (...)` on that leading column, one statement for the videos the walk already holds. On the tiny tables in the query-plan tests SQLite can scan an `IN` of primary keys; the statement stays this one, which seeks at real size.
- The startup move looks up a probe with `WHERE fingerprint = ?` on `ix_media_files_fingerprint`, and only for a folder that holds an extracted `<n>.vtt`.
- **Export of the two tables**, in the backup job only: a primary-key walk in batches (`fingerprint > ?`, and for tracks `(fingerprint, name) > (?, ?)`, `ORDER BY` those columns, `LIMIT 1000`). A backup has to read every row. This is the same walk every other section uses, approved on 2026-11-26, and the same export of a `subtitle_tracks` table approved that day and then dropped when tracks became files only. It goes back on the allow-list in `tests/test_backup.py`.
