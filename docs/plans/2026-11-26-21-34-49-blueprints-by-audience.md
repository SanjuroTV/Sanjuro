# Blueprints by audience: browse, manage, admin

Step 4 of the architecture review of 26 Nov 2026. Until now one `Blueprint("library")` held the whole site
apart from sign-in: browsing, Manage library, Administration and your account. Endpoints read
`library.users` for an admin page, and the views sat beside the library's rules and queries in
`sanjuro/library/`. Now there are three blueprints, one per audience, and the views live in a web layer of
their own, `sanjuro/web/`, a package per blueprint. URLs, methods, guards and pages are unchanged.
Status: **built**.

## Decisions

- **Maintainer (2026-11-26): do step 4** after steps 1–3 (commit 15cc335).
- **A route's blueprint follows its guard**, so each one is decided by a rule rather than by a judgement call
  per page:

  | Guard | Blueprint | What |
  |---|---|---|
  | `viewer_required`, or none | `browse` | Home, Movies, Series, collections, watching, media, search, history, theme, choosing a collection's image (its owner can), your account |
  | `editor_required`, `scanner_required`, `admin_required` | `manage` | Manage library (`/library/…`), plus the editors' pages beside what they edit: `/series/<id>/edit`, a video's or series' image, `/arrange/<page>` |
  | `superuser_required` | `admin` | Administration (`/admin/…`), and the 308 redirects from its old `/library/users`, `/library/roles` and `/library/backup` addresses |

- **`/account` is on `browse`**: every signed-in person uses it, and it isn't Administration.
- **Maintainer (2026-11-26): moving files is fine**, so the move is part of this step, not step 5.
- **`sanjuro/web/` is the web layer; `sanjuro/library/` keeps only the library's rules and queries.**

  | Was | Now |
  |---|---|
  | `library/web.py` | `web/common.py`: the blueprints (`browse_bp`, `manage_bp`, `admin_bp`, `BLUEPRINTS`), guards, paging and display helpers |
  | `web_util.py` | `web/util.py`: `safe_next`, `local_next` |
  | `library/views.py`, `history.py` | `web/browse/` |
  | `library/search.py` | the index's queries → `library/search_index.py`; the pages → `web/browse/search.py` |
  | `/account` (in `library/users.py`) | `web/browse/account.py` |
  | `library/admin.py` | `web/manage/tools.py` (it holds Manage library's tools; `admin` would clash with Administration) |
  | `library/metadata.py`, `values.py`, `placement.py`, `seriesedit.py` | `web/manage/` |
  | `library/users.py`, `site.py`, `backups.py` | `web/admin/` |
  | `library/images.py` | `web/images.py` |

- **The image chooser stays one module, `web/images.py`**, with routes on two blueprints: editors choose a
  video's or series' image (`manage`), whoever can edit a collection chooses its image (`browse`). It's one
  feature whose helpers both use; splitting it would have one package import the other's private helpers.
- **The account page's helpers moved to `auth`**, where the other session and permission code is:
  `sessions.live_sessions_of` (was `devices_of`), `sessions.current_token_hash`, `sessions.end_other_sessions`,
  and the permissions' plain-word labels and groups (`permissions.GROUPS`, `LABELS`, `groups()`), which
  Roles, a person's page and your account all show.
- **`import sanjuro.web` loads no views.** `web.register(app)` imports the three packages (each `__init__`
  imports its modules) and registers the blueprints, so `auth` can import `web.util` without the whole site.
- **Templates don't move.** They stay under `templates/library/`; moving 80 templates would change every
  `render_template` and buy nothing a reader needs now.
- **Left for step 6:** `library/edits.py` still imports `Change` and `apply_bulk` from `web/manage/metadata.py`
  (lazily, as before), the one place the library depends on the web layer.
- **`nav_section()` goes by the view's name**, not the blueprint, so the series editor still lights up
  Series, as it did. `request.blueprint` alone would have moved it to none.
- **App-wide template filters and globals** (`duration`, `my_list_saved`, `progress_of`…) register on
  `browse_bp`. Flask makes them app-wide whichever blueprint registers them.

## Tasks

- [x] Three blueprints in `web/common.py`, registered by `web.register(app)` from `create_app`; `Blueprint("library")` is gone.
- [x] Each route decorator moved to its blueprint by the rule above: 50 browse, 40 manage and 20 admin
  rules (114 with sign-in and static).
- [x] Every endpoint name (`url_for`, `redirect`, templates, tests): `library.<view>` → `<blueprint>.<view>`.
  The permission codes `library.edit` and `library.scan` are permission names, not endpoints, and stay.
- [x] `nav_section()` matches the view name.
- [x] Files moved as in the table above (`git mv`, so history follows them); imports rewritten.
- [x] Found while moving: the account page's Autoplay switch had a sixth copy of the next-URL check, which let
  `next=/\evil.example` leave the site. It uses `safe_next` now; `test_the_player_knows_previous_next_and_autoplay`
  checks it, and fails on the code before.
- [x] Checked: the route table before and after (every URL, its methods and its view name) is identical,
  after the split and again after the move.
- [x] `test_each_page_is_on_the_blueprint_for_who_it_is_for`: `/admin` and the old admin addresses are
  `admin`, the rest of `/library` is `manage`, no `admin` page outside them, and no endpoint is named
  `library.…`.

- [x] `test_layers.py`: every `sanjuro.library` module imports without loading `sanjuro.web` (the lazy import in
  `edits` runs only when a background edit does), and importing `sanjuro.web.util` loads no views.

## Table scans and approvals

None. No queries were added or changed.
