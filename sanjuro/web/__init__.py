"""The web layer: the site's blueprints and their views. The library's rules and queries are in `sanjuro.library`.

Views are grouped by who they're for, one blueprint each (`common.py` creates them):

- `browse/` → `browse`: everyone who can watch. Home, Movies, Series, collections, watching, media, search,
  history, and your account.
- `manage/` → `manage`: library editors and scanners. Library (`/library/…`), plus the editors' pages
  that live beside what they edit (`/series/<id>/edit`, Arrange rows).
- `admin/` → `admin`: admins (superusers). Library's admin pages (`/admin/…`) and the old addresses of its pages.
- `api/` → `api`: the JSON API under `/api/v1/` (for other clients), signed in with a bearer token only. It
  returns what `pages/` returns, as `browse/` renders it.
- `welcome.py` → `welcome`: setting up a new server, before it has an account (nobody to sign in as yet), and what
  its admin is shown right after.
- `pages/` has no routes: what the browse pages show, as plain data (cards and sections), which `browse/` renders
  as HTML and the API is to return as JSON. It imports no route module.
- `images.py`, the image chooser, serves two of them: editors choose a video's or series' image (`manage`),
  and whoever can edit a collection chooses its image (`browse`).

A route's blueprint follows its guard: `viewer_required` → browse; `editor_required`, `scanner_required` and
`admin_required` → manage; `superuser_required` → admin. URLs don't depend on the blueprint.

Templates follow the same split: `templates/browse/`, `templates/manage/`, `templates/admin/`, and
`templates/images/` for the image chooser. `layout.html`, `base.html`, `error.html` and `_macros.html` (what pages
for every audience use: `csrf`, `pager`, `back_link`, `eye`, `page_names`, `av`, `role_chip`, `when`) are at the
top; the card macros are `browse/_cards.html`, drawn from card data.

Importing this package loads nothing: `register` imports the views, so `sanjuro.web.util` stays light.
"""


def register(app):
    """Import every view module, so their routes are on the blueprints, and register the blueprints."""
    from . import admin, api, browse, images, library_nav, manage, welcome  # noqa: F401  (registers their routes)
    from .. import plugin_host
    from .common import BLUEPRINTS, api_bp

    plugin_host.nest_api(api_bp)

    for blueprint in BLUEPRINTS:
        app.register_blueprint(blueprint)
