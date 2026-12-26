# Delete all unlinked metadata

Library → Unlinked metadata lists the records no video shows; nothing could delete them. On one server, nearly
all of them came from a backup restore: the backup still held records for a series' old `.m4v` files, whose
fingerprints that server never saw, after the files were remuxed to `.mp4` (a few hundred bytes larger, so new
fingerprints). A record that will never attach again needs a way out. Status: **built**.

`flask library purge` stays as it is: it deletes missing files and their videos, and their records become
unlinked, for this to clear.

## Tasks

- [x] `library_stats.unlinked_works` (migration 0033), kept by `meta` wherever `works.linked_videos` goes to or from
  0 (`create_work`, `_copy_work`, `link_video`, `delete_video`, deleting), recomputed by `recount` and compared by
  `flask library check`.
- [x] `meta.delete_unlinked_work`: refuses a record a video shows; unlinks its values (an open field's value nothing
  else has goes; a genre stays), drops its waiting genre terms' counts, deletes it (fingerprints, lookup matches and
  its lookup queue entry by ON DELETE CASCADE), releases its series if nothing else uses it, and removes its images
  after commit.
- [x] `library/unlinked.py`: up to 200 in the request, more as a background edit run (`edits.start_job`), one write
  transaction per batch. The run page says "Deleting…/Deleted" and "N deleted"; no Undo.
- [x] Unlinked metadata: "Delete all N…" beside the title, to a confirmation page that says what goes and that a
  returning file gets a new record from its path. Manage library's Unlinked metadata row shows the count.
- [x] Tests (`tests/test_unlinked.py`): the count through purge, reattach and restore; what a delete takes and
  keeps; a series still used stays; the page, the confirmation, permissions; the background run; query plans;
  migration 0033.

## Reads

- A batch: `ix_works_unlinked (linked_videos, sort_title, id)`, `linked_videos = 0 AND (sort_title, id) > last`,
  `LIMIT 200` (`SEARCH works USING COVERING INDEX ix_works_unlinked (linked_videos=? AND sort_title>?)`). Keyset,
  so a record that can't go is passed over, not read again, and the job ends.
- Per record: a seek on `ix_videos_work`; its `work_values` primary-key range; its `genre_waiting` range
  (`ix_genre_waiting_work`); the cascades go by `ix_work_fingerprints_work`, the `work_sources` primary key, the
  unique `lookup_jobs.work_id` and `ix_genre_waiting_work`; the series check is two seeks.
- The count on the page and as the run's total: `library_stats` by primary key.

## Sizes

- Phone (390): the button wraps under the title, 44 px tall; the confirmation's Delete and Cancel are 44 px and
  share a line. No sideways overflow.
- Tablet portrait (834) and landscape (1024), desktop (1280): the button sits right of the title.
- Checked in headless Chrome at 390, 834, 1024 and 1280 px on a copy of the dev data (444 unlinked after a purge);
  the delete ran in the background and `flask library check` found the counters right.

## Table scans and approvals

- None. Migration 0033 fills the count from the `ix_works_unlinked` range `linked_videos = 0`, once, at upgrade: an
  index range, not a scan. `recount` (already approved as reading everything) counts the same range.
