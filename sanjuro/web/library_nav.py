"""The Library area's sidebar: one list for the back office (what was Manage library and Administration).

Each item says who sees it and which views belong to it. A page shows the sidebar when its view is one of
these; `current` is the item it belongs to. Reads nothing: permissions are on `g.principal`.

Plugins have a group of their own, between Organize and Server: Manage (admins), then each plugin that's on, with
the item its manifest gives (`plugin_api.NavItem`).

Items marked `wide` are laid out for tablets and up (`.cursor/rules/web-layout-all-platforms.mdc`). On phones
they still work, and the menu lists them last, under "Best on a larger screen".
"""

from dataclasses import dataclass

from flask import g, request, url_for

from .. import helper, plugin_host, updating
from ..auth.permissions import can
from .common import browse_bp


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    endpoint: str
    # Who sees it: "manage" (edit or scan), "edit" (library.edit), "scan" (library.scan) or "admin" (superusers).
    who: str
    # Other views that belong to this item.
    views: tuple = ()
    wide: bool = False
    # Pages that need the width (Metadata: a wide table beside its own filters): the sidebar folds into the menu
    # below 1440 px.
    roomy: bool = False
    # Query arguments of its page (`url_for` takes them), which also say when a page of `endpoint` is this item.
    args: tuple = ()
    # What the Library menu (tablets, phones) names its pages, when the item's label needs its group to make sense.
    title: str = ""


GROUPS = (
    ("Files & metadata", (
        Item("overview", "Overview", "manage.admin_index", "manage", ("admin.admin_overview", "manage.scan_status")),
        Item("review", "Needs review", "manage.review", "edit", ("manage.review_decide", "manage.review_done")),
        Item("metadata", "Metadata", "manage.metadata_list", "edit", (
            "manage.metadata_edit", "manage.metadata_run", "manage.video_edit", "manage.series_edit",
            "manage.link_pick", "manage.link_apply", "manage.manage_apply", "manage.resuggest_apply",
            "manage.metadata_values",
        ), wide=True, roomy=True),
        Item("unplayable", "Unplayable files", "manage.unplayable", "edit"),
    )),
    ("Organize", (
        Item("rows", "Rows", "manage.library_collections", "edit", ("manage.arrange",), wide=True),
        Item("fields", "Fields", "manage.fields", "edit", ("manage.field_values_page", "manage.field_delete", "manage.field_create", "manage.field_update", "manage.genres_page", "manage.genres_panel", "manage.genres_change"), wide=True),
        Item("rules", "Import rules", "manage.import_rules", "edit", (
            "manage.import_rule_edit", "manage.import_rule_apply", "manage.import_rule_delete",
        ), wide=True),
    )),
    ("Server", (
        Item("users", "Users", "admin.users", "admin", ("admin.user_edit", "admin.user_new", "admin.user_delete")),
        Item("signup", "Sign-up", "admin.signup_settings", "admin"),
        Item("roles", "Roles & permissions", "admin.roles_page", "admin"),
        Item("backup", "Backup & restore", "admin.backup_page", "admin", (
            "admin.backup_restore", "admin.backup_run",
        )),
        Item("updates", "Updates", "admin.updates_page", "admin"),
    )),
)  # fmt: skip

PLUGINS = "Plugins"
MANAGE = Item("plugins", "Manage", "admin.plugins_page", "admin", ("admin.plugin_change", "admin.plugin_uninstall", "admin.plugins_schedule", "admin.browse_plugins", "admin.update_plugins"), title="Plugins")


# Only on servers where the folder is chosen on a page (`helper`).
VIDEOS_FOLDER = Item("videos-folder", "Videos folder", "manage.videos_folder", "admin")


def _groups():
    """`GROUPS` with the Plugins group before Server: Manage, then each plugin that's on. Server starts with Videos folder, where there's one."""
    items = [MANAGE] + [
        Item(nav.key, nav.label, nav.endpoint, nav.who, tuple(nav.views))
        for plugin in plugin_host.enabled_plugins()
        for nav in plugin.nav
    ]
    label, server = GROUPS[-1]
    if helper.present():
        server = (VIDEOS_FOLDER, *server)
    return GROUPS[:-1] + ((PLUGINS, tuple(items)), (label, server))


def _item_for(groups, endpoint, args):
    """The item this page belongs to: one whose query arguments it has, else the one its view belongs to."""
    every = [item for _label, items in groups for item in items]
    for item in every:
        if item.args and endpoint == item.endpoint and all(args.get(k) == v for k, v in item.args):
            return item
    for item in every:
        if item.args and endpoint in item.views:
            return item
    for item in every:
        if not item.args and endpoint in (item.endpoint, *item.views):
            return item
    return None


def _allowed(item):
    principal = g.principal
    if not principal.is_authenticated:
        return False
    if item.who == "admin":
        return principal.is_superuser
    if item.who == "edit":
        return can(principal, "library.edit")
    if item.who == "scan":
        return can(principal, "library.scan")
    return can(principal, "library.edit") or can(principal, "library.scan")


def can_open_library():
    """Whether this person has any page of the Library area: the account menu's Library entry."""
    principal = g.get("principal")
    return principal is not None and principal.is_authenticated and (
        principal.is_superuser or can(principal, "library.edit") or can(principal, "library.scan")
    )


def library_nav():
    """The sidebar for this page, or None when the page isn't in the Library area.

    `{"current": key or None, "groups": [(label, [item, ...]), ...], "wide": [item, ...]}`: each item a dict with
    `key`, `label`, `url`, `wide` and `waiting` (what a badge on it counts, or ""). `wide` lists the tablet-and-up items again, for the phone menu's last group.
    """
    every = _groups()
    found = _item_for(every, request.endpoint or "", request.args)
    if found is None or g.get("principal") is None:
        return None
    groups = []
    for label, items in every:
        shown = [
            {
                "key": item.key,
                "label": item.label,
                "url": url_for(item.endpoint, **dict(item.args)),
                "wide": item.wide,
                # A new version of Sanjuro: read from small files, not the database.
                "waiting": "1 update" if item.key == "updates" and updating.announced() is not None else "",
            }
            for item in items
            if _allowed(item)
        ]
        if shown:
            groups.append((label, shown))
    if not groups:
        return None
    return {
        "current": found.key,
        "current_label": found.title or found.label,
        "roomy": found.roomy,
        "groups": groups,
        "wide": [item for _label, items in groups for item in items if item["wide"]],
    }


browse_bp.add_app_template_global(library_nav, name="library_nav")
browse_bp.add_app_template_global(can_open_library, name="can_open_library")
