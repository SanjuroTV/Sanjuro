# Exchanging and applying metadata records

Phase 3 of the identity work: export/import by fingerprint, "Use metadata from…", Detach, and the
Unlinked metadata page. Builds on works (phase 2).

## Export and import, version 2

- Export (`jsonio.export`, the JSON page, `flask library export`) writes
  `{"version": 2, "exported_at": "…Z", "works": [...]}`. Each record holds its metadata, every fingerprint it has,
  and the paths of the files showing it (for people only). The whole library (scope `all`, no text, or the CLI
  with no `--where`) also includes unlinked records.
- Import matches each record by fingerprint (`meta.works_by_fingerprint`, then `meta.choose_work`):
  - **One record here:** update it, and add any fingerprints it lacks.
  - **None:** add it as an unlinked record; it attaches when one of its files is scanned.
  - **Several:** prefer the only one shown by a video, then the only one shown by a *visible* video. Leftovers
    from purged or missing duplicates give way. If still ambiguous, the record is **skipped and listed** and the
    rest applies. Two incoming records that land on the same record here are both skipped.
- Malformed files are still all-or-nothing errors. The preview shows changes by record and file, new unlinked
  records, skipped conflicts, and records edited here since `exported_at`.
- Version 1 files (a list of videos) still import by path.
- Field keys can't be `fingerprints` or `paths`.

The scan uses the same `choose_work`, so a copy of a file whose leftover duplicate record was purged picks up
the live record's metadata instead of being flagged ambiguous.

## Applying records to videos

- **Edit videos → "Use metadata from…"** (and the same link on a video's edit page) opens a picker that searches
  record titles by prefix (`ix_works_title`). "Use this" relinks the videos (`meta.link_video`) and adds their
  fingerprints to the record. Their old records are kept.
- **A video's edit page** lists the other videos sharing its record. **Detach** (`meta.detach`) gives the video
  its own copy.
- **Unlinked metadata** (`/library/unlinked`, linked from Manage library) pages through records no video shows
  (`ix_works_unlinked`).

## Tasks

- [x] `jsonio` v2 export/import, `ImportPlan`; admin JSON page, preview and CLI.
- [x] `meta`: `works_by_fingerprint`, `choose_work`, `apply_work_changes`, `work_values_of`, `fingerprints_of`,
  `detach`; the scan uses `choose_work`.
- [x] Picker, Detach and Unlinked pages; Manage action; admin index link.
- [x] Tests: another library's export landing on the same files whatever their ids and paths, unlinked records,
  new fingerprints, leftover and hidden-duplicate tie-breaks, conflicts skipped while the rest applies, edits since
  the export, v1 still by path, and the picker/Detach/Unlinked flows; counters match `recount`.
- [x] Real data: the dev library's export imported into a freshly scanned copy of the same media (different ids
  and guessed titles) fixes every title except one pair of byte-identical files (two episodes of one
  series), which is skipped as unclear. Importing the library into itself changes nothing.

## Table scans and approvals

None new. Lookups seek on: the `work_fingerprints` primary key (`fingerprint IN (...)`, in chunks of 500) and
`ix_work_fingerprints_work`, the `work_values` primary key, `ix_works_title` (picker), `ix_works_unlinked`
(Unlinked page and whole-library export), and `ix_videos_work` (the visible tie-break, only for ambiguous
records). Export still pages through the chosen video listing as before.

## Known gaps

- Records whose only videos are hidden (files missing but not purged) aren't in a whole-library export until
  they're purged, because export walks visible videos plus unlinked records. Including them would mean reading
  every work, which is a table scan and would need approval.
- Watch progress and collection entries still belong to videos, not records.
