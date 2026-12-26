# Delete missing files after 30 days, with their metadata

A file that went missing stayed as a hidden video until someone ran `flask library purge`, and its metadata record
stayed after that until someone deleted the unlinked records. Both now go by themselves. Status: **built**.

This is the first of two steps. The second merges metadata records (`works`) into `videos`.

## Design

- `media_files.missing_since` is set when a scan marks a file missing and cleared when it's found again.
  `last_seen_at` won't do: after a long outage a file would be marked missing and deleted by the same scan.
- A full scan ends by deleting files missing for 30 days: the file's row, its video (and with it watch progress and
  list entries), and its metadata record unless another video shows it.
- Nothing is deleted by a folder scan, a stopped or failed scan, or one that found no file at all (the media folder
  may not be mounted). A file that's back is found before anything is deleted.
- Files already missing at the upgrade count from the upgrade.
- `flask library purge` still deletes every missing file at once, now with its record.
- A file that comes back after that is a new file. Before that, it gets its video back as it was.

## Known gap

- One folder of several that isn't mounted can't be told from one that was deleted: its files go after 30 days.

## Tasks

- [x] Migration 0057, the scan, `purge`.
- [x] The Overview's Missing files and Scan panel, Unlinked metadata's text (text only, no layout change).
- [x] Tests.

## Table scans and approvals

None. Expired files, and those the migration dates, are read from the `status = 'missing'` range of
`ix_media_files_status_path`, in keyset batches by path.
