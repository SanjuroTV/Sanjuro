# Splitting the browse and Manage library views

Step 5 of the architecture review of 26 Nov 2026. After step 4 (commit 6ed1505), two modules still held most
of the site: `web/browse/views.py` (2,296 lines: Home, Movies, Series, collections, adding to one, its
entries, watching, the card helpers and media) and `web/manage/tools.py` (906 lines: Manage library's page,
scans, bulk edits, one video, review, fields, import rules, unplayable files). Each is now a module per page
or tool, along the section headings they already had. Behaviour, URLs and queries are unchanged.
Status: **built**.

## Decisions

- **Maintainer (2026-11-26): do step 5.**
- **One module per section heading**, so the split follows seams the code already drew:

  | `web/browse/views.py` | | `web/manage/tools.py` | |
  |---|---|---|---|
  | `home` | Home, a value's page, Browse, the day/night switch | `index` | Manage library's page and its totals |
  | `movies` | showcase, shelves, a genre, All movies | `scans` | starting, stopping and following a scan |
  | `series` | the list, All series, a series, seasons | `bulk` | editing several videos, Re-suggest from path |
  | `collections` | the list, My List, a collection, make/edit/delete | `videos` | one video, linking records, unlinked records |
  | `pick` | Add to collection | `review` | the review queue and its hints |
  | `entries` | a collection's entries: add, remove, move, save order | `fields` | fields |
  | `watch` | the player, progress, My List's +, a card's menu | `import_rules` | import rules (`rules` would read as `library.rules`) |
  | `cards` | `my_list_saved`, `progress_of`: bulk reads for cards | `unplayable` | unplayable files |
  | `media` | files, stills, posters, covers, subtitles | | |

- **What several modules use goes in a leaf module**, never in one of the pages, so sibling modules never import
  each other in a circle. `web/browse/shared.py`: the order choices, a page's visible rows, a paged list of
  videos. `web/manage/shared.py`: the form error `Invalid`, `RANGE_PAGE`, `int_or_none`. The only other
  imports between siblings point one way (`watch` → `collections`, `media`; `series` → `movies`; `index` →
  `scans`), checked for cycles by the split.
- **Two lookups move to `web/common.py`**: `series_or_404` and `public_arg`, used by browse pages and the image
  chooser alike, next to `visible_video_or_404` and `visible_collection_or_404`.
- **A helper another module uses loses its underscore** (`_visible_entries` → `visible_entries`, and 16 more):
  importing a sibling's private name would hide that it's shared. None of the new names clashed with a local.
- **Not moved:** `videos_for` and `video_values` stay in `web/common.py`, where every package already finds them;
  `cards.py` holds only the template globals and `prefetch_cards`. `lists.py` (1,306 lines) is the library's,
  not the web layer's, and isn't part of this step.
- **How it was done:** a script moved whole top-level blocks (with the comments directly above them), added
  the imports each new module uses and dropped the rest. Checked afterwards: every top-level definition of the
  two old files is in exactly one new module, only the section headings were dropped (the module docstrings
  say the same), and the route table (every URL, its methods and its view name) is unchanged.

## Tasks

- [x] `web/browse/views.py` → `home`, `movies`, `series`, `collections`, `pick`, `entries`, `watch`, `cards`,
  `media`, `shared`.
- [x] `web/manage/tools.py` → `index`, `scans`, `bulk`, `videos`, `review`, `fields`, `import_rules`,
  `unplayable`, `shared`.
- [x] `series_or_404` and `public_arg` in `web/common.py`.
- [x] Package docstrings say which module holds what; `web/images.py` and the tests follow the moves
  (`CONTINUE_CAP` is `web.browse.home`'s).
- [x] Imports merged and ordered in the new modules; no unused or undefined names.
- [x] The full suite passes (294), `test_pages_read_their_cards_in_bulk` included.

## Table scans and approvals

None. No queries were added or changed.
