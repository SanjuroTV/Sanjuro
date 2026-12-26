# Search every field

Search found the names of collections, series and videos, and genre values. Director, cast and any field added
under Fields weren't searched ("kurosawa" found nothing). This puts every field's values in the search index,
each field with a section of its own, after everything else. Status: **built**.

## Decisions (maintainer, 2026-11-26)

- Every field added under Fields is searchable, not only genre. This replaces "No people" in
  [the search plan](2026-11-26-09-58-44-search.md).
- Field matches come last: collections, series, movies, episodes and videos take precedence. Genre is a field,
  so its chips move from first to the field sections.
- A section per field, each with its own limit, so a large field like Cast doesn't crowd out the others.
- The migration's one-time fill may read every value (approved).

## Behaviour

- **Results**: after Videos, a section per field that has matches, in the fields' order (their position on
  Fields): its label, its count, and up to 12 chips ("Akira Kurosawa · 3 videos"), each opening the value's
  browse page. More than 12 links to **See all**, `/search?q=…&field=<key>`, the chips paged as you scroll.
- **Suggestions**: up to three values of each field, after the other kinds, headed by the field's label.
- **Counts line**: "2 movies · 1 director match · 3 cast matches".
- Which values: every field but kind, while some visible video has the value (as genres were). Fields not
  marked browsable are searched too. A new field's values come in as they're set; a deleted field's leave.
- **Metadata rail** (Manage library → Metadata): a field's box suggests values with a word starting with what's
  typed ("coen" → "Joel and Ethan Coen"), as well as values that start with it. Submitted without picking one,
  words that find exactly one value mean that value; several are offered above the list ("No director is
  “coen”. With that word: …"), each replacing the typed filter.

## Data

`search_index` keeps its columns. A value's row has `kind = 'field:<field id>'` and rowid `id * 8 + 1`, as
genres had. Migration 0021 replaces 0018's genre triggers with ones for every field's values but kind's
(insert; update of `value`/`video_count`; delete), takes out the old genre rows by rowid, and fills in the
values. `flask search rebuild` does the same.

| Read | Statement | Index |
|---|---|---|
| Each kind's and field's best matches | `search_index MATCH ?`, ranked per kind (fields take the `ELSE` limit) | the FTS index (approved in the search plan) |
| Counts | `search_index MATCH ? GROUP BY kind` | the FTS index |
| The values shown, with their fields | `field_values.id IN (...)`, fields joined by primary key | primary keys |
| See all's field tabs | `fields.id IN (...)` for the fields that matched | primary key |
| Rail suggestions and "With that word" | the FTS index for `kind = 'field:<id>'`, then `field_values.id IN (...)` | FTS index, primary key |
| See all for one field | `fields.key = ?`, then the FTS index for `kind = 'field:<id>'` | unique key, FTS index |

Measured on a copy of the dev library (about 1,000 values, most of them cast): every search under 3 ms.

## Tasks

- [x] Migration 0021: triggers for every field's values, clear the genre rows, fill.
- [x] `search.top` takes a limit for fields; `_sections` reads every field's values in one statement.
- [x] Results: field sections last, chips, See all by `field=`; tabs for fields.
- [x] Suggestions: field sections last.
- [x] `flask search rebuild` indexes every field.
- [x] Metadata rail: word matches in suggestions; one match taken, several offered.
- [x] Tests: the index follows new and deleted fields, never kind; sections last in field order; See all for a
  field; suggestions' order; bulk reads (`/search?q=dee` with more values in more fields); the field reads seek.

## Table scans and approvals

| Where | Why | Decision |
|---|---|---|
| Migration 0021 (`CLEAR`, `FILL`) and `flask search rebuild` | Reads every `field_values` row once, to index what's already here | Approved by the maintainer (2026-11-26) |
| `search_index MATCH …` | Unchanged from the search plan | Approved there |
