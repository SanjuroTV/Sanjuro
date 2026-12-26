# Templates by audience, and `lists.py` by concern

The two loose ends of the architecture review of 26 Nov 2026, after step 7 (commit 34c4d69). Templates still lived
under `templates/library/`, with Manage library's and Administration's pages together in
`templates/library/admin/`, a path that no longer said which they were. And `library/lists.py` (1,306 lines)
held listings, the Movies and Series showcases, a collection's entries, watch contexts and loading rows by id.
Behaviour, URLs, queries and pages are unchanged. Status: **built**.

## Decisions

- **Maintainer (2026-11-27): fix both.**

### Templates

- **Folders follow the web packages**:

  | Folder | Rendered by | What |
  |---|---|---|
  | `browse/` | `web/browse/` | every page for people who watch, their partials, and `account.html` |
  | `manage/` | `web/manage/` | Manage library's pages and partials, and Arrange rows |
  | `admin/` | `web/admin/` | Administration, its layout (`_admin.html`), `_backup.html`, `_users.html` |
  | `images/` | `web/images.py` | the image chooser (`choose.html`, `pick.html`, `_panel.html`), used from browse and manage |
  | (top) | everything | `base.html`, `layout.html`, `error.html`, `_macros.html`; `auth/` stays as it was |

  Names stay the same inside each folder, except the chooser's (`image_choose.html` → `images/choose.html`).
- **Macros every audience uses move to the top-level `_macros.html`**: `csrf`, `pager`, `back_link`, `eye` and
  `page_names` (from `library/_macros.html`), and `av`, `role_chip` and `when` (from the admin `_users.html`,
  because your account page uses them). The card macros, which only browse pages use, are
  `browse/_macros.html`, which imports the three it calls. Without this, Manage and Administration pages would
  import from `browse/`, and your account page from `admin/`.
- **Moved with `git mv`**; every `render_template`, `extends`, `include` and `from … import` was rewritten by a
  script that also split each import of a moved macro to its new file.

### `lists.py`

- **One module per concern**, each with what it was already called from:

  | Module | Lines | What |
  |---|---|---|
  | `lists` | 580 | listings: functions returning a `Listing`, and page-sized reads by index range |
  | `showcases` | 228 | Movies' and Series' featured rows and shelves, and the genre shelves loaded as you scroll |
  | `collection_store` | 215 | a collection's entries (adding, positions, which videos and series it holds) and each person's My List |
  | `contexts` | 281 | watch contexts (Up next, Previous) and where a series resumes |
  | `loaders` | 42 | rows by primary key, reusing what the session holds |

- **Names that can't be mistaken for a local.** The first names tried, `rows` and `shelves`, are local
  variables in more than twenty functions, which would have shadowed the module; `collection_items` is a view's name.
  A check over every function found no clash with the names used.
- **Every `lists.X` call site points at X's new module** (rewritten by script, 32 files); the paging functions
  that were reached through `lists` (`lists.fetch_page`, `preceding`, `following`, `encode_cursor`) are called
  on `paging` directly. The modules depend one way: `showcases` → `lists`; `contexts` → `lists`,
  `collection_store`, `loaders`; `lists` → `loaders`.

## Tasks

- [x] Templates moved to `browse/`, `manage/`, `admin/`, `images/`; shared macros to `_macros.html`.
- [x] `web/__init__.py` and `app.css` say where templates are now.
- [x] `tests/test_templates.py`: each web package renders only its own folder's templates (the chooser,
  `images/`); every `extends`, `include` and `from … import` in every template resolves, and its macros exist
  where they're imported from; nothing is left under `library/`.
- [x] `lists.py` → `lists`, `showcases`, `collection_store`, `contexts`, `loaders`; call sites rewritten.
- [x] Route table unchanged; the full suite passes (302).

## Table scans and approvals

None. No queries were added or changed.
