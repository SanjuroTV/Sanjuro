# Library collection visibility, and one edit screen

A library collection could only be seen by viewers while it was a row on some page, so a movie series
("Star Wars") couldn't be found in search without also being a row on Home, Movies or Series, and hiding one
meant taking it off every page and forgetting where it was. Collections also had two edit screens (the editor
and Settings) that overlapped. Status: **built**. Mockups were kept outside the repo.

## Decisions (maintainer, 2026-11-26)

- **A movie series is a hand-ordered library collection, visible and on no page.** No "movie series" flag, no
  Up next from Movies or genres, no "Part of …" link for now.
- **Visibility stands on its own.** A library collection is *Visible to anyone who can watch* or *Library
  editors only*, set by an eye in Manage → Library collections and by "Visible to" in the editor. Its page rows
  say only where it shows.
- **Hiding keeps the rows.** A hidden collection's rows stay in `page_rows`, in place; pages leave them out (for
  editors too: a page shows what viewers see). Its page toggles show as off and locked, with "Hidden · comes
  back on Home, Movies"; showing it again brings them back as they were. Arrange rows lists it in place, tinted,
  tagged Hidden, its box locked; it can still be moved.
- **One edit screen.** Hand-ordered collections (personal and library) are edited only in the editor (`?edit=1`),
  which gains a settings panel: Visible to, and for library collections Show as a row on. Smart collections keep
  the form (their rules), with the same Visible to. Settings links go; `/c/…/edit` sends hand-ordered collections
  to the editor. Personal hand-ordered collections can now change between Only me and Anyone after creation.
- **No notice on a hidden collection's page**; the status line is enough.
- **No arrows in Arrange rows when JavaScript runs** (drag by the grip, or its ↑ ↓). Without JavaScript they stay.

## What changes

- `can_see_collection`: a library collection is visible to library editors, and to everyone when its
  `visibility` is `public`. Placement no longer decides it, so the `placements` read it did goes.
- `pages.rows_of`: a collection row's `shown` is its collection's visibility, like an off genre row; every
  caller already filters on `shown`. `read_form` keeps a hidden collection's rows whatever the form says (their
  boxes are disabled, so they aren't posted). Add a row doesn't offer hidden collections.
- Placing a hidden collection (Manage's pills, the editor, the form) is refused or ignored: the pills are
  disabled, and `places_sent` is disabled with them, so nothing is posted.
- New library collections default to visible (the form says so); ones made from the collection picker stay
  hidden, as they were (editors only, on no page).
- Backups: library collection entries gain `"visible"`. Older backups have none; there a collection is visible
  when it had pages, as the migration does.

## Data

| Read or write | Statement | Index |
|---|---|---|
| Who may see a collection | the collection row, already loaded | none (no read) |
| A page's rows | unchanged: `page_rows` range, then collections by primary key | `ix_page_rows_page`, primary key |
| Hide or show (Manage) | `UPDATE collections SET visibility = ? WHERE id = ?` | primary key |
| Migration 0019 | `UPDATE collections SET visibility = CASE WHEN EXISTS (SELECT 1 FROM page_rows WHERE collection_id = collections.id) THEN 'public' ELSE 'private' END WHERE owner_id IS NULL` | an `owner_id` index (`ix_collections_recent`, `owner_id = NULL`), then one `ix_page_rows_collection` seek per library collection |

Search's collection results no longer read placements, and neither do the collection page's back link and
Watch history's checks, which read them one collection at a time.

## Tasks

- [x] Migration 0019: library collections on a page become visible, the rest hidden.
- [x] `can_see_collection` by visibility; drop `placed`; search, rows and history follow.
- [x] Page rows: hidden collections' rows kept, skipped on pages, locked in Arrange; Add a row skips them.
- [x] Manage → Library collections: the Visible eye (`/library/collections/<id>/visibility`), locked pills and
      notes for hidden ones, Edit instead of Settings.
- [x] The editor's settings panel (Visible to; Show as a row on), saved with the rest; `/c/…/edit` redirects
      hand-ordered collections; the collection page loses Settings and gains the status line.
- [x] The form (new collections, smart ones): Visible to for library collections too; pills locked when hidden.
- [x] Arrange rows: no arrows with JavaScript; the hint names the grip's ↑ ↓.
- [x] Backup: `"visible"` on library entries, with the fallback for older backups.
- [x] Tests.

## Table scans and approvals

None. Migration 0019 reads the library collections through an `owner_id` index and seeks
`ix_page_rows_collection` once for each; it reads no table end to end.
