# Editing metadata: one list, bulk edits you can see, and a series editor

Replace Edit videos (`/library/manage`) and the single-video form with tools built for fixing metadata in bulk:
a filterable list, a bulk editor that shows what the ticked videos have now, a review step for big changes, a
series editor, and better single-video pages. Status: **proposed**. Mockups were kept outside the repo (M1–M6).

## Problems today

- Scopes are typed (`folder:Anime/`, `series:ID`, `field:genre:Horror`), one at a time, with ids copied from URLs.
- The list has no pictures, a wrapping path column, and values printed as `key: a; b; c`.
- The bulk form sits under the list: radio buttons, a column picker and one free-text value box for every action.
  It doesn't show what the ticked videos have now or what will change, and it only reaches the current page.
- There's no series editor. A series' title, description and shared genre or cast change episode by episode.
- The video page leads with a large image, then plain text boxes split by ";", with no suggestions.
- Values drift, and nothing helps: "Science fiction" and "Science-Fiction"; two directors' names in a
  one-value Director; "Season 6" as a genre; titles like "11 - The Title"; a series beside another spelling of itself.

## Decisions (proposed)

- **M1 · Metadata list** (`/library/metadata`; `/library/manage` redirects, and Manage's "Edit videos" becomes
  "Metadata").
  - **Views** across the top: Everything, Movies, Series, Episodes, Other videos, Needs review. Each is a kind
    filter or the review queue.
  - **Filter rail:** Type, Genre (and any browsable field), Director, Year range, Folder, and Needs attention.
    Ticking adds a condition; active ones show as chips above the list. The filter state lives in the URL, so a
    list can be bookmarked and Back works. Counts in the rail are library-wide, from counters.
  - **Rows:** thumbnail, title, path on one truncated line, year, genre, director, length and flags (Review, No
    genre). Columns can be chosen. Clicking a title opens that video's editor.
  - **Selection bar** pinned to the bottom: "6 selected · Select all 38 matching · Clear · Edit 6 movies… · Add
    to collection · More" (Re-suggest from path, Mark reviewed, Use metadata from…). Ticks survive paging.
- **M2 · Edit several** opens as a drawer over the list.
  - Each multi-value field shows every value the ticked videos have, with how many: "Horror 2 of 6". Values on
    all are solid; values on some are dashed. **+** adds a value to all, **✕** removes it from all.
  - Typing suggests existing values with their counts; a new value that looks like an existing one says so and
    offers a merge.
  - Single values that differ show "6 different" with **Set one for all…**. Year, Description and Title say "keep
    each" until changed.
  - Less common edits are collapsed: Titles (find and replace), Description, Series ("Make them episodes of…"),
    Needs review.
  - A footer sums up the change ("add Cult to 6, remove Comedy from 2"). **Apply** for small selections; **Review
    changes** first for large ones or when titles change.
- **M3 · Review changes:** per field, before → after with counts; title edits list each change and can be
  unticked one by one. It warns when videos share metadata with copies of the file, since the copies change too.
- **M4 · One movie** (`/library/videos/<id>`, redesigned):
  - Two columns: the image (with **Change image**), the file, the shared-copies notice with Detach, and other
    tools on the left; the form on the right.
  - Kind is a segmented control, and values are chips with suggestions.
  - "Looks like two people" offers to split a value.
  - Folder hints offer **Use as…** a value.
  - **Previous/next** and **Save and next** follow the list you came from.
- **M5 · A series** (`/library/series/<id>/edit`, linked from the series page and the list's Series view):
  - **Series:** title, sort title, description, image. It also lists look-alike series the scan made, with
    **Merge into this series**.
  - **Every episode:** the M2 component scoped to the series' episodes: "Music 190 of 196", add to all, remove
    from all.
  - **Episodes:** season chips and a table where season, episode number, title, year and director edit in place.
    Duplicate numbers are flagged. Tools: Strip numbers from titles, Renumber season…, Move to season…, Move to
    another series…, and Edit N… for ticked episodes.
  - Nothing saves until **Review and save**, which shows M3.
- **M6 · One episode:** M4 plus a Series combobox (with "New series"), season and episode numbers, and
  previous/next episode. It points to the series editor for changes to every episode.
- **Entry points for editors:** "Edit details" on the watch page and in the card menu, "Edit series" on the series
  page, and "Edit" in the list.
- **No series-level metadata.** Genre and cast stay on each video. The series editor shows them across episodes
  and edits them in bulk. Series-to-episode inheritance stays dropped (see the library plan).

## Open questions for the maintainer

1. **Blank-field filters** ("No genre", "No director", "No year"). The library plan dropped "missing" rule
   operators to avoid scans. The options:
   - **(a)** A sentinel "(none)" value row per tracked field. It's an index range like any value, but every write
     must know which tracked fields end up empty.
   - **(b)** Approve a scan for these filters on admin screens only.
   - **(c)** Leave them out.

   Year can use `year_missing` on the existing year indexes without a scan.
2. **Director as a multi-value field.** Many directors hold two names ("Ted Stearn & Tony Kluck"). Making
   Director multi-value, plus a **Split** tool, fixes this; it changes how Director rules validate (`is` → `has`).
3. **Undo.** An edit history (one row per apply, with each video's before values) would allow Undo after a bulk
   edit. It's useful but adds tables and writes. Phase 3, or not at all?
4. **"Select all matching" on very large sets** (for example, all 2,000 episodes). Apply runs as a background job
   with progress, like Backup. Should the drawer show exact "N of M" counts above a limit (say 1,000 videos), or
   show "on some" without numbers?

## Model

- **No change for phase 1.**
- **Phase 2, background apply:** the job needs a run row for progress the page can poll. The choices:
  - Reuse `backup_runs` with `kind = 'edit'`: no migration. But its unique `active` index allows one job at a time,
    so a bulk edit would block a backup and the other way round.
  - Add a small `edit_runs` table on the same pattern.
- **Phase 3, look-alike values and series:**
  - `field_values.fold` (case- and punctuation-folded value), with `ix_field_values_fold (field_id, fold)`.
  - `series.fold` with `ix_series_fold (fold)`.
  - A new value or series checks its fold with one seek.
- **Phase 3, if Undo is wanted:** `edit_batches` (id, user, at, summary) and `edit_changes` (batch_id, video_id,
  before JSON), read by batch.

## Queries

- **Lists** reuse the smart-collection rules compiler (`rules.compile_rules`):
  - Each positive value condition is a range on `video_values`, and the smallest drives.
  - The others are primary-key `EXISTS` probes.
  - Kind is the `kind` field.
  - The year range narrows year orders.
  - Folder is the `media_files.path` range.
  - Needs review is `ix_videos_review`.
  - Folder combined with values drives from the path range and probes values. Text search stays the approved
    `LIKE` scan.
- **Rail counts** come from `field_values.video_count` and `library_stats`, not from the current filter.
- **Selection summaries (M2):** `video_values` by primary key `video_id IN (…)` for the ticked ids, then values by
  id. For "all matching", the ids come from the listing's index range in pages.
- **Series editor:** episodes by `ix_videos_series (series_id, visible, season_no, episode_no, id)`, then their
  values by primary key, once for the page. Duplicate numbers are found in the rows already read.
- **Suggestions:** `field_values` by the unique `(field_id, value)` index as a prefix range (`value >= :p AND value
  < :p_next`, NOCASE), limited and re-sorted by `video_count` in Python. The same applies to series titles on
  `series.title`.
- **Previous/next:** the list's keyset cursor, one row after and one before the current key.
- **Writes:** `meta.apply_changes`, `set_field`, `add_values` and `remove_values` per video in one write
  transaction for small sets. Large sets are applied in batches of 200 by a background job.

## Tasks

Phase 1: the list, editing several, and the single editors. Built.
- [x] `/library/metadata` (M1, `finder` + `metadata`): views, filter rail (genre, field searches, year, needs
  review, no year, folder), removable chips, URL state, thumbnails, keyset paging, and ticks kept across pages.
  `/library/manage` redirects, turning old scopes into filters.
- [x] Selection bar: count, "All N matching" (by filter, capped at 500 until the background apply), Edit…, and More
  (Mark reviewed, Fill in from file names, Use another video's details, Add to a library collection).
- [x] Editing several (M2) as its own page: per-field values with "n of N", + adds to all and ✕ removes from all
  (checkboxes, so it works without scripts), set or clear single values, kind, year, series and season,
  description, mark reviewed. Shared copies are called out.
- [x] Suggestions from existing values (`/library/metadata/values`) on every value box, including series.
- [x] Video editor (M4/M6): two-column layout, kind control, series and episode section, previous/next and Save and
  next through the list it was opened from.
- [x] Entry points: Manage → Metadata, the series page's "Edit episodes", the review page; the watch page already
  had "Edit details".
- [x] Tests (`tests/test_metadata.py`): filters, rail forms and old scopes, bulk add/remove/set/clear on mixed
  selections, all-matching and its cap, kind/series/review in bulk, suggestions, previous/next, statement counts
  for the list, and query plans for every filter combination, count, key seek and suggestion.
- [ ] Not yet: the drawer over the list (the editor is a page for now), chips in the single editor (it uses ";"
  with suggestions), "Use as…" on folder hints, column choice, and the card menu entry.

Phase 2: series and big edits. Built.
- [x] Series editor (`/series/<id>/edit`, `seriesedit`): title, sort title and description (a name another series
  has is refused, pointing to Merge); Merge another series in by name; Every episode shows each field's values
  with "n of N" and opens the editor for several on the whole series; the episode table by season edits season,
  episode, title and year in place, flags duplicate numbers, renumbers a season in order, and opens the editor
  for ticked episodes or "Strip numbers from titles" for the season.
- [x] Review changes (M3): per field, values added and removed with counts, values set, details, reviewed; every
  title change listed (first 200) with a tick to leave it out. Nothing is written until Apply.
- [x] Titles: find text, find a pattern (Python regular expressions, groups with \1), or strip a number at the
  start. A title that would become empty is left alone.
- [x] Background apply: more than 200 videos run as an `edit_runs` job (migration 0013), 200 videos per write
  transaction with its progress in the same transaction; one at a time; a stalled run is marked interrupted after
  five minutes. The progress page refreshes itself. "All N matching" goes up to 20,000 videos, carried by the
  list's filters rather than ids.
- [x] The list filters by series name and by season; "Edit this series" from a series filter; the series page's
  link is now "Edit series".
- [x] Tests: review without writing, titles with opt-out and patterns, background runs (inline in tests) and the
  one-at-a-time rule, series details, clashes, in-place edits, duplicates, renumbering, merging, filters, and
  query plans for the new reads.
- [ ] Not yet: deleting the emptied series after a merge (`works.series_id` has no index, so finding records that
  still point at it would scan), and the drawer.

Phase 3: data quality. Built. Decisions taken (the maintainer said "go for it" on the recommendations):
blank-field filters are left out (they'd need a scan or a sentinel value); Director holds several values;
bulk edits can be undone; a merged-away series is deleted, with indexes so that's a seek.
- [x] Migration 0014: `field_values.fold` and `series.fold` with indexes (backfilled once, in the migration);
  `ix_works_series` and `ix_collection_items_by_series`; Director becomes multi-value; `edit_undo`, and
  `edit_runs.undone_by` / `undo_of`. `fold` is kept in step by ORM events and by `meta`'s value insert.
- [x] Rules accept is/has (and is not/doesn't have) for any field and use the word that fits, so saved rules
  survive a field changing from one value to several.
- [x] A field's values (Fields → Values): look-alike groups with Merge either way, "several names in one" with
  editable parts and Split, rename (which merges when the name is taken), remove from every video, a prefix
  search, and "Allow several values" for one-value fields. Every change goes through each record that has the
  value, so copies and unlinked records stay right.
- [x] The series editor lists look-alike series (folded title prefixes either way) with Merge. Merging now
  also moves records no video shows and collection entries (keeping one where a collection had both), then
  deletes the emptied series.
- [x] Review warns when a new value looks like an existing one ("Akira-Kurosawa" → "Akira Kurosawa").
- [x] Undo: every edit to several videos is recorded, with each changed video's old values. The list shows your
  last edit (for a day) with Undo; a run's page has Undo too. Small undos apply at once, large ones in the
  background. Undo replaces later changes to the same fields of those videos.
- [x] Tests (`tests/test_data_quality.py`): folding, look-alikes, merge, rename, remove, split, allow several,
  series look-alikes and the full merge, review warnings, quick and background undo, and query plans.

## Table scans and approvals

Migration 0014 reads `field_values` and `series` once each to fill in `fold`. That's the one-off backfill
a new computed column needs, like 0011's seeding; nothing in the app reads them that way.

| Where | Why it reads everything | Decision |
|---|---|---|
| Text search in the Metadata list | `LIKE '%…%'` | Already approved for searches (library plan). |
| "No genre / No director" filters | No index finds an absent value | Left out for now (phase 3). Needs approval of a scan, or a sentinel-value design. |
| Filter rail field lists (`all_fields`) | The small `fields` table | Same case as `/library/fields`, already approved. |
| Counting a list (the "N videos" total) | Walks the list's whole index range, in its own order | Bounded ranges only (an equality on the leading columns). Stored totals are used when the list is a single value or the whole library, as in smart collections. |
| The genre list in the rail | Reads the genre field's `(field_id, value)` range and sorts by count in Python | Same as the Movies page's genre rows. |

Phase 2 reads, all index ranges: seasons with counts are one grouped read of `ix_videos_series`; a series by
name is the unique `series.title` index; merging reads `videos.series_id = ?` on `ix_videos_series`; the running
edit is the unique `edit_runs.active` index; "all matching" pages through the list's own range; values for a
selection are primary-key reads in chunks of 500.

Avoided by design:
- Rail counts come from counters.
- Summaries read only the ticked or matching ids by primary key.
- Suggestions are prefix ranges.
- The series editor reads one series range.
- Previous/next are single keyset seeks.
