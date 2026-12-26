# Needs review, a page of its own

Needs review leaves the metadata editor and becomes its own page in Library again, showing what the editor's
Needs review panel shows today: folder names to decide, guessed series and scan notes, redesigned. Its groups
are kept in tables as scans flag videos, so the page reads a bounded range instead of every flagged video.
Status: **built**.

## Decisions (maintainer, 2026-12-12 and 13)

- **Needs review is its own page**: Library → **Needs review**, at `/library/review` (today a redirect into
  the editor). It shows what the panel above the editor's Needs review view shows today, redesigned. It doesn't
  list flagged videos in a table of its own: each group links to the editor, filtered to that group.
- **The metadata editor is always "Metadata"**: its **Needs review** view tab, the renamed head and the panel
  go. Besides a review group's chip and note (below), nothing else on the page changes.
- **"Add to" a shelf is dropped** from a folder name's choices. Its **Do the same for new files** checkbox never
  made a rule for a shelf, and it sent `my_list.added`, which tells the captions and intros plugins a viewer
  saved those videos. A shelf is still reached through the editor: a group's **See them**, select, add.
- **The groups are kept, not worked out on each visit**: today the panel reads every flagged video each time
  (`review.review_summary`), which the no-unbounded-reads rule doesn't allow. A table of groups with their
  counts is kept as videos are flagged and reviewed, and the page reads it a bounded page at a time.
- **The Home notice and Overview's count lead to the new page.**
- **Only folder names are decided on the page.** Every other group (each guessed series, changed files, matches
  several records, restored) has nothing to choose: it's checked and fixed in the editor. So it opens the editor
  filtered to that group, with a note at the top saying what the group is and **Mark these reviewed**.
- **Each guessed series is its own group**, keyed by the series (`series_id`), not by its title: renaming the
  series while fixing it keeps the group, and deleting the series takes the group with it. Today's panel lumps
  every guessed series into one card.

- **The `videos.needs_review` flag goes**, with `path_hints` and `review_note`. What a video needs is the groups
  it's in (below), and a video needs review when it's in at least one.
- **Videos restored unreviewed are a group of their own** (**Restored, not reviewed**), opened in Metadata like
  the other checks.
- **The page follows comp E** (2026-12-13, after A was built and tried): each section is one list, its rows
  separated by dividers. Every folder name's row shows its choices all the time: the name, its folder under it
  with its count beside it ("Incoming/New/ · 42 videos", the count a link to Metadata), the choices (each field,
  **Series**), then **Also create a rule for files under this folder** with **Ignore** (white, one click) and
  **Apply** (filled) on the same row, **Ignore** first. No stills. Guessed series and the other checks are rows whose names open Metadata,
  each with **Mark reviewed**. Section chips at the top. Mockups were kept outside the repo (round 1: A cards, B
  queue and detail, C compact table; round 2: D one list with **Decide**, E one list with every row open); A
  was built first, then E chosen.
- **A list shows at most 10 groups**; its last row is **Show more**, which adds the next 10 in place, until
  there are no more.

## What it replaces

Today a scan sets `videos.needs_review`, and with it `path_hints` (folder names it couldn't place) or
`review_note` (`changed`, `ambiguous`); a numbered file without a season pattern is flagged with neither. The
panel groups them on each visit. Problems with that, besides the full read:

- A video flagged for no reason the panel knows (restored from a backup where it wasn't reviewed) lands under
  **Guessed series**, which isn't what it is.
- The flag is one bit for several reasons: **Mark reviewed** on one group clears a video's flag even if another
  group still holds it, and a folder name decided for a video can leave the flag on or off depending on its
  other hints.

## Design

### Data (migration `0053`)

- **`review_groups`**: `id`, `kind`, `name`, `folder`, `series_id`, `videos` (how many videos are in it).
  - `kind`: `folder` (a folder name to decide: `name` is the word, `folder` its path), `series` (a guessed
    series: `series_id`, and the series' id again as `name`; its title is read from the series when shown),
    `changed` (a different file at a known path), `ambiguous` (matches several metadata records), `restored`
    (not reviewed on the server a backup came from). `name` and `folder` are `''` where they don't apply.
  - Unique `ux_review_groups_key (kind, name, folder)`, for every kind: a scan finds a group by one seek. (A
    partial unique index on `series_id` was tried first; SQLite doesn't choose a partial index for an equality
    lookup, so the series' id went into `name`.)
  - `series_id` references `series(id)` `ON DELETE CASCADE`, with `ix_review_groups_series` (partial, where set)
    for the cascade. `meta.release_series` settles the group's counts (`review.forget_series`) before it deletes
    a series.
  - `ix_review_groups_list (kind, videos, id)`: each section of the page, largest first, read backwards from an
    equality on `kind`; the next page by the row value `(videos, id) < (…)`.
- **`review_items`**: `(group_id, video_id)` primary key: a group's videos in id order, for the editor's filter.
  `ix_review_items_video (video_id, group_id)`: a video's groups, covering, for **Mark reviewed**, the editor's
  Review tag and deleting a video. Both foreign keys `ON DELETE CASCADE`.
- **`library_stats.review_videos`**: how many visible videos are in any group, for the Home notice and the
  Overview, as the other totals there are kept.
- **Keeping counts**: one module (`library/review.py`) adds and removes items, in the caller's transaction:
  `groups.videos` moves with each item, a group left with none is deleted, and `review_videos` moves when a
  video gains its first group or loses its last. A video hidden or shown again moves `review_videos` too.
- **The migration** reads every flagged video once (`ix_videos_review`, the range `needs_review = 1`, in keyset
  batches) and fills the tables from `path_hints` and `review_note`; flagged with neither, a numbered episode
  goes in `series`, anything else in `restored`. Then `needs_review`, `path_hints`, `review_note` and
  `ix_videos_review` go. Down puts the columns back from the tables.

### Where groups are filled

- **Scans** (`library/scan.py`): a new video's suggestion gives its folder names and guessed series; a file
  changed in place gives `changed`; a new work for an ambiguous fingerprint gives `ambiguous`.
- **Resuggest** (`web/manage/bulk.py`): replaces the video's `folder` and `series` items with the new
  suggestion's.
- **Restore** (`backup/replace.py`): a video whose work wasn't reviewed on the other server goes in `restored`;
  an ambiguous one in `ambiguous`.

### Where they're emptied

- **A folder name decided** (`POST /library/review/<group>/decide`): its field value or series is applied to the group's videos, the
  group is deleted with its items, and with **Do the same for new files** an import rule is made.
- **Mark these reviewed** at the top of the editor filtered to a group (series, changed, ambiguous,
  restored), and **Mark reviewed** on that group's row on the page (`POST /library/review/<group>/reviewed`):
  deletes the group with its items. A video in another group too still needs review.
- **Mark reviewed** in the editor (bulk action, and **Reviewed** in a bulk edit): deletes the chosen videos'
  items, whatever their groups.
- A deleted video (`meta.delete_video`): out of its groups first, the counts with it (`review.forget_video`).
- A video hidden or shown again (`meta.set_visible`): its groups' counts and the total follow
  (`review.visibility`).
- **The single video's page** (`manage/video.html`) lists the groups the video is in, each linking to the
  editor filtered to it, with **Still needs review**; unticking it takes the video out of every group.
- **Undo** of a bulk edit that marked videos reviewed puts them back in the groups they were in (`edit_undo`
  keeps the groups' keys; an edit from before this change keeps `path_hints` and `review_note`, read as groups).

### The page (`web/manage/review.py`, `manage/review.html`)

- **Section chips** at the top (**Folder names**, **Guessed series**, **Other checks**) jump to their sections,
  each with its count of groups, counted up to 100 ("100+").
- **Sections**: **Folder names** and **Guessed series**, largest first, 10 at a time, then **Other checks**:
  **Changed files**, **Matches several records**, **Restored, not reviewed**. A section with no groups isn't
  shown; with none at all, an empty state.
- **Show more** (`static/js/review.js`) fetches `?part=folders|series&folders=<cursor>&shown=<n>` with
  `X-Fragment`, which renders the section's next rows alone (`manage/_review_folders.html`,
  `_review_series.html`) and the next **Show more**, and puts them in its own place. It reads "Show more · 10 of
  23" (the size counted up to 100). Without script, it's a link to the page from that group on.
- **A folder name** offers each field and **Series**, then **Apply**, with **Also create a rule for files under
  this folder**; or **Ignore**, one click, which makes no rule. (The old panel's **Suggested** badge for noise
  words such as "New" was dropped: with a one-click **Ignore** it saved nothing.)
- **Every other group is a row**: its name (a guessed series' title and folder; the others' heading), its count
  and **Mark reviewed**. The name links to the editor filtered to the group.
- **Without reloading** (`static/js/review.js`): **Apply**, **Ignore** and **Mark reviewed** post in the background
  (`X-Fragment`; the routes answer `{"message"}` as JSON, 400 when refused, instead of redirecting with a flash).
  The row then folds away (its height to 0, reduced-motion aware), and the section's chip and **Show more**
  counts go down by one. The section's next row then takes its place (`?one=1`, one row and the next **Show
  more**, fetched one at a time per list), so a list keeps 10 rows until the section runs out; a section left
  with nothing goes, with its chip. A refusal shows under the row's buttons. A
  group already gone (404, done in another tab) folds away too. Without script each posts and the page comes
  back.
- **Reads**: one `ix_review_groups_list` range per section shown, the capped sizes, and one for the guessed
  series' titles (`series` by primary key).

### The editor (`library/finder.py`, `manage/metadata.html`)

The Metadata page keeps its look and layout. The changes are limited to these: the group's chip and note are
added, and the Needs review view, its panel and its rail link are removed. Its other view tabs,
filter rail, toolbar, table, columns and bulk actions stay as they are. The comp of the filtered page was a
sketch, not a redesign.

- **`?review=<group id>`** (the internal id, as `?scan=` takes a run's): a chip ("Needs review: “Anime” in Movies/Anime/"), and the list driven by the
  group's `review_items` range, in video-id order. With a series, folder or scan driving, a residual
  `EXISTS` seek on the primary key.
- **A note above the table** for a group other than a folder name: what the group is and what to check (as
  today's panel says it), **Back to Needs review**, and **Mark these reviewed** (the whole group, not only the
  page shown). A guessed series' note also links to **Edit this series**. The group is read once, by primary
  key, for the chip and the note.
- The view tab, the panel, the rail's **Needs attention → Needs review** link and `view=review` go;
  `view=review` redirects to the new page so old links work.
- **The Review tag** on a row: the page's videos' items, read in one statement by `ix_review_items_video`.

### Elsewhere

- **Featured** (`library/featured.py`): a candidate with any item is left out: `EXISTS` on
  `ix_review_items_video`, in the read that already loads candidates.
- **Home notice and Overview**: `library_stats.review_videos`, linking to `/library/review`.
- **Sidebar**: the **Needs review** item opens the new page. It shows no count: the sidebar reads nothing.
- **Backups**: the works' `reviewed` stays as it is in the format; nothing about groups is exported. A backup
  layer's version doesn't change.

## Layout

The new page is not on the tablet-and-up list: it keeps the full rule, like the other quick back-office jobs.

- **Phone (390–430 px)**: a folder name's choices wrap as chips (44 px tall on touch screens); the rule
  checkbox and a full-width **Apply** stack under them.
- **Tablet portrait (768–834 px)**: the sidebar is folded into the Library menu (below 1020 px); groups are
  full width.
- **Tablet landscape and desktop**: sidebar beside the page; the page's content is capped for reading width.
- Rows **Show more** adds fade in, reduced-motion aware; the list grows downward, so nothing above it moves.
- Checked at 390 px and 1280 px.

## Reads

- The page: a fixed number of statements whatever the groups hold (`test_the_page_reads_in_bulk` in
  `tests/test_needs_review.py`): one range per section, the capped section sizes, one for the guessed series'
  titles.
- The editor's group filter: a `review_items` primary-key range.
- Every new query is checked in the query-plan tests.

## Table scans and approvals

- **Migration `0053`** reads every flagged video once, by the `ix_videos_review` range, in batches. Not a table
  scan, but it can be up to the whole library. Approved by the maintainer on 2026-12-13.
- **`flask library check` and `recount`** now also read every review group and item, to recount the groups'
  videos and `library_stats.review_videos` (`review.recount`, from `meta.recount`). These commands are approved
  to read whole tables already (docs/plans/2026-11-26-23-34-36-library-check.md); adding these two tables was
  approved by the maintainer on 2026-12-13.
- Nothing else reads a whole table.

## Tasks

- [x] Migration `0053`: the two tables, `library_stats.review_videos`, filling them, dropping the columns.
- [x] `library/review.py`: add and remove items, keep counts.
- [x] Scans, resuggest and restore fill groups; review hints, Mark reviewed and bulk edits empty them.
- [x] The page, its sections, samples and paging; drop the shelf choice.
- [x] The editor: `?review=`, the chip, the group's note with **Mark these reviewed**, the Review tag; drop the
      view, panel and rail link; redirect.
- [x] Featured, the Home notice, Overview and the sidebar.
- [x] Tests: groups filled by each path and emptied by each action, counts kept, the migration both ways, the
      page's reads, the editor's filter, query plans, statement counts.
