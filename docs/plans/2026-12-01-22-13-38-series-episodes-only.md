# Only episodes are in a series

A video of kind Video kept the series it had as an episode (changing Kind left series, season and episode alone, and
the editor's Series field took a name for any kind). It was then two things at once: a plain video in Browse → Videos
or a set, and one of the series' episodes (counted in it and listed in its seasons). Opened from no list (Continue
watching, search) it played in the series, not its set. Status: **built**.

## Decisions (maintainer, 2026-12-01)

- **Series belong to episodes only.** A movie or video has no series, season or episode number.
- **Existing ones are fixed by a migration** (option a): one pass over `works` and `videos` at upgrade.
- **Background metadata fetches never set a series on a non-episode.** Lookups don't write series today
  (`lookups.apply.FIELDS`); the rule lives in `meta`, so nothing can, whatever the source.

## How

- `meta._set_kind`: any kind but episode leaves its series (`_leave_series`: series cleared, season and episode 0;
  a series nothing uses any more is released, as before).
- `meta._apply_changes`: `series`, `season_no` and `episode_no` are applied only when the work is an episode after
  the kind change, for every source (a person, `lookup:*`, `restore`, `scan`, import rules), and no series is made
  for nothing. `meta.set_series` ignores a series for a non-episode; `meta.create_work` drops it (and releases one
  made just for it). `backup.records.apply_create` only looks a series up for an episode.
- The bulk editors: naming a series makes the videos episodes (Metadata → Edit several: an error if Kind is set to
  something else; the bulk page's Set column → Series adds Kind Episode). Import rules and the review queue already did.
- The video editor: **Series and episode** shows only while Kind is Episode (it slides open and shut, grid rows
  0fr→1fr, none with reduced motion; without script it always shows and the server clears it). When the video is in
  a series and another kind is picked, a note says "Saving takes it out of <series>".
- `contexts.default_context`: a plain video in a visible set opens in its set before any series.
- Sizes: the editor section is the existing collapsible field, full width at every size; the note is a line of hint
  text. Nothing new on phones, tablets or desktops.

## Tasks

- [x] `meta`: `_leave_series`, the kind/series rule in `_apply_changes`, `set_series`, `create_work`
- [x] Restore: no series made for a non-episode record
- [x] Bulk editors make named-series videos episodes
- [x] Video editor: section by kind, the leaving note (metadata.js, app.css)
- [x] `default_context` prefers the set for a plain video
- [x] Migration 0031 and tests (`tests/test_series_episodes_only.py`)

## Table scans and approvals

- **Migration 0031 reads every row of `works` and `videos` once**, in id batches of 1000 (`WHERE id > ? ORDER BY id
  LIMIT 1000`, a primary-key range), to find non-episodes with a series or numbers. Nothing indexes "kind isn't
  episode and has a series", and it runs once. Approved (maintainer, 2026-12-01). Each series that lost a video is
  then recounted with ranges on `ix_videos_series` and `ix_works_series` bounded by that series.
- Nothing at request time reads more than before: the new checks look at the work already loaded.
