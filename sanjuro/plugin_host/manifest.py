"""What a plugin is and what it uses. A plugin package's `PLUGIN` is a `Plugin`; `registry` finds them.

Everything a plugin does is in its manifest, and each item of what it uses has a line for the install dialog
(`Plugin.access`), under one of a few kinds (`GROUPS`), each drawn with its own icon. Installing approves all of
it: there's nothing to pick item by item.
"""

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# Columns no plugin is given, whatever it asks for.
NEVER = {("users", "password_hash"), ("sessions", "token_hash"), ("api_tokens", "token_hash")}
# Tables no plugin reads: they hold secrets or sign-ins. A plugin's settings go through `ctx.settings`.
NEVER_TABLES = {"settings", "sessions", "api_tokens", "plugins"}


@dataclass(frozen=True)
class Read:
    """A core table, or some of its columns, the plugin reads."""

    table: str
    why: str
    columns: tuple = ()


# What of the library a plugin may change, through the core: {what: the install dialog's words}. "details" are videos' and
# series' (titles, descriptions, fields, posters, spoken language).
WRITES = {"details": "Changes videos’ and series’ details", "subtitles": "Adds and removes subtitle tracks"}


@dataclass(frozen=True)
class Write:
    """Something of the library the plugin changes (`WRITES`), through `plugin_api.library` or `plugin_api.subtitles`,
    which refuse one that doesn't say so."""

    what: str
    why: str


@dataclass(frozen=True)
class Scan:
    """A table scan the maintainer approved, in background work only, with the date (`.cursor/rules`, database
    efficiency). Its plan names it in "Table scans and approvals"."""

    id: str
    table: str
    why: str
    approved: str


@dataclass(frozen=True)
class Event:
    """An event the plugin acts on (`events.NAMES`): `handler(ctx, db, **data)`, inside the core's write."""

    name: str
    handler: Callable
    why: str


@dataclass(frozen=True)
class Change:
    """Takes part when the core changes videos' details (a video's or a series' edit page, a lookup, a restore),
    inside its write: `before(ctx, db, videos)` returns what it needs to compare, before the change;
    `after(ctx, db, videos, before, form)` acts on it, with the edit page's form when there is one (the fields of
    its `video_form` slot)."""

    before: Callable
    after: Callable
    why: str


@dataclass(frozen=True)
class Action:
    """A link or button a plugin adds to a core page (`ACTION_PLACES`): `endpoint` with the place's ids (a series'
    `series_id`), shown to those `who` may ("edit", "scan", "manage", "admin"). `fills` names what it fills in (a
    page offers it where that's missing: "description"); `icon` is one of the core's ("search"); `description` is
    for the Overview's Fix up list."""

    place: str
    label: str
    endpoint: str
    who: str = "edit"
    fills: tuple = ()
    icon: str = ""
    description: str = ""


# Where actions go: a series' ⋯ menu and edit page ("series"), the Metadata list's More menu for the ticked videos
# ("metadata_bulk", a button posting the same form to `endpoint`), and the Overview's Fix up list ("fix_up").
ACTION_PLACES = {"series", "metadata_bulk", "fix_up"}


@dataclass(frozen=True)
class NavItem:
    """Its item in Library's Plugins group. `who` is as the core's items: "edit", "scan", "manage" or "admin"."""

    key: str
    label: str
    endpoint: str
    who: str
    views: tuple = ()


@dataclass(frozen=True)
class Slot:
    """A place in a core page the plugin fills (`slots.NAMES`): `data(ctx, db, **page)` returns its template's
    values, or None for nothing there."""

    name: str
    template: str
    data: Callable
    why: str


@dataclass(frozen=True)
class Row:
    """A row it adds to a browse page (`page`: "home"), which library editors place with the core's rows (Arrange
    rows). `key` names it there and in the API's sections; `after` is the core row it follows until someone
    arranges the page. `build(ctx, db, profile_id)` returns its sections for the person watching:
    `[{"title", "anchor": (kind, id) or None, "items": [(kind, id)]}]`, kind "video" or "series"; none for
    nothing to show."""

    page: str
    key: str
    label: str
    hint: str
    build: Callable
    after: str = ""


# Pages plugins add rows to.
ROW_PAGES = {"home"}


@dataclass(frozen=True)
class Shelf:
    """A shelf it adds to a title's page, under its details (`page`: "watch", a movie's or another video's, not an
    episode's; "series"). `items(ctx, db, subject, profile_id)`, with the page's `Video` or `Series`, returns what
    it shows, best first: `[(kind, id)]`, kind "video" or "series", with what this person shouldn't see already
    left out; none for no shelf. The core reads the cards with the page's, and leaves out what's hidden or
    unlisted."""

    page: str
    key: str
    title: str
    items: Callable
    why: str


# Pages plugins add shelves to.
SHELF_PAGES = {"watch", "series"}


@dataclass(frozen=True)
class BackupSection:
    """Its part of every backup. `export(ctx, db, out)` writes its files and returns their counts;
    `replace(ctx, db, section)` loads them into a library being restored and returns its counts."""

    version: int
    export: Callable
    replace: Callable
    what: str
    # What it leaves out because it makes it again after a restore, in a few words ("pictures of each video"); empty for nothing.
    remade: str = ""


@dataclass(frozen=True)
class Component:
    """Something it uses that someone else made, for the About page's **Plugin licenses**: software, a model, a
    provider's data. `license` is the SPDX name where there is one ("MIT"); `what` says what it's for, in a few
    words; `about` is the credit it asks for, in a sentence or two; `url` its page; `license_url` and `text` where
    its license is, and the license in full. For a Python package, `package` is its name: its version, page and
    license text are read from what's installed (`text` is for one that comes without a copy), and so are the
    packages it needs in turn, which needn't be listed."""

    name: str
    what: str
    license: str
    url: str = ""
    license_url: str = ""
    about: str = ""
    text: str = ""
    package: str = ""


def api_of(version):
    """A plugin API's `(major, minor)` from its "major.minor", or None for anything else."""
    major, dot, minor = version.partition(".") if isinstance(version, str) else ("", "", "")
    return (int(major), int(minor)) if dot and all(p.isascii() and p.isdigit() and len(p) < 10 for p in (major, minor)) else None


@dataclass(frozen=True)
class AccessItem:
    key: str
    group: str
    text: str


# The kinds of access, in the install dialog's order: (key, label). Each has an icon (`templates/_plugins.html`).
GROUPS = (
    ("data", "Data"),
    ("background", "Background work"),
    ("pages", "Pages"),
    ("programs", "Programs and files"),
    ("outside", "Outside hosts"),
)


@dataclass(frozen=True)
class Plugin:
    name: str
    label: str
    version: str
    description: str
    # A line for each notable thing it does, {kind: words} (`IN_SHORT`), for the short list shown before it's installed on
    # a new server. Which kinds are shown is up to what it uses, not to this; one without a line gets the access's own words.
    in_short: dict = field(default_factory=dict)
    # The lowest plugin API it works with, as major.minor (`sanjuro.plugin_api.API_VERSION`).
    api: str = "1.0"
    # Its own tables: it reads and writes them, and its migrations make them.
    tables: tuple = ()
    # Tables an earlier version kept, which its migrations may still read and drop (and make again going down).
    dropped: tuple = ()
    reads: tuple = ()
    # What of the library it changes (`Write`).
    writes: tuple = ()
    scans: tuple = ()
    events: tuple = ()
    services: tuple = ()
    # Its background queues (`plugin_api.queue.Queue`), kept and run by the core.
    queues: tuple = ()
    # Whether it works in the server's nightly schedule, in words ("checks seasons at night"), for services that
    # aren't queues. A queue says so itself (`Queue.when`).
    nightly: str = ""
    programs: tuple = ()
    # Its own modules run as programs (`python -m <package>.<module>`, through `run_child`), not imported.
    children: tuple = ()
    # What the Python packages in the `requirements.txt` beside its package are for, in words with their size ("to turn
    # speech into text, about 230 MB"). Only its `children` can import them; they're downloaded once it's on (`libraries`).
    libraries: str = ""
    # Whether it reads the video files, in words.
    media: str = ""
    # Outside hosts it calls: ((host, why), ...).
    hosts: tuple = ()
    nav: tuple = ()
    # The endpoint of its settings (the gear on Plugins › Manage), when it has any.
    settings_page: str = ""
    # A line for Plugins › Manage: `status(ctx, db)` → (text, warning or None), from a read or two by key.
    status: Callable | None = None
    slots: tuple = ()
    actions: tuple = ()
    # Rows it adds to browse pages (`Row`).
    rows: tuple = ()
    # Shelves it adds to a title's page (`Shelf`).
    shelves: tuple = ()
    # Its own scripts, paths under its package's `static/` ("js/example.js"), served at `/plugins/<name>/static/…`
    # and put in its pages with `_plugins.html`'s `script`. Nothing else of `static/` is served.
    scripts: tuple = ()
    # Its own stylesheet, a path under `static/` ("css/example.css"): on every page while it's on, so each rule is
    # about its own classes, which start with its name (`checks.style_problems`).
    stylesheet: str = ""
    # What people call where its changes come from, {source: name} (`{"example:site": "Example Site"}`, the `source` it passes
    # `library.change_video`), for the genres' mappings. Not access.
    sources: dict = field(default_factory=dict)
    # When the core changes videos' details (`Change`).
    changes: Change | None = None
    # Page data it adds: {"watch": fn(ctx, db, video) -> dict, "series": fn(ctx, db, series) -> dict}.
    page_data: dict = field(default_factory=dict)
    # What it provides other parts of the core: {"segments": fn(ctx, db, videos) -> {video_id: [segment]},
    # "not_wanted": fn(ctx, db, profile_id, kind, ids) -> {id}, what that person doesn't want offered,
    # "featured": fn(ctx, db, profile_id, page) -> [id] or None, what to put first in that person's carousel,
    # "previews": fn(ctx, db, videos) -> {video_id: description}, small frames for the player's bar,
    # "media_header": fn(ctx, db, video) -> {"path", "start", "length", "size", "mtime", "tag"} or None, a replacement
    # for part of the video's file as `/media` sends it (`path` in its own folder), "display_shape": fn(ctx, db,
    # videos) -> {video_id: (width, height)}, the size a video's picture is shown at when it corrects the file's own}.
    provides: dict = field(default_factory=dict)
    # Its role permissions, {code: description}. Not supported yet: only listed among its access (`docs/plugins.md`).
    permissions: dict = field(default_factory=dict)
    # Its routes: a function returning a Blueprint, called once per app. The core mounts it at
    # `/plugins/<name>/` (a prefix on the blueprint itself is not used). Its API's, under `/api/v1/`.
    blueprint: Callable | None = None
    api_blueprint: Callable | None = None
    # Old addresses that redirect to one of its endpoints, `(path, endpoint)`, while it's on. Refused when
    # that path is already a page, so a plugin can't take `/admin/users`.
    redirects: tuple = ()
    backup: BackupSection | None = None
    # Its profile preferences (`Pref`, named without the `<name>.` prefix): kept with the core's (`sanjuro.prefs`),
    # changed through the same interface, and shown on the Preferences page when `page` is set.
    prefs: tuple = ()
    # Its own license ("Apache-2.0"), and where to read it; a `LICENSE` file in its package is shown in full. Then
    # what it uses that others made (`Component`). About says all of it; none of it is access, so a change to it
    # doesn't need approving again.
    license: str = ""
    license_url: str = ""
    components: tuple = ()
    package: str = ""

    @property
    def root(self):
        import importlib

        return Path(importlib.import_module(self.package).__file__).parent

    @property
    def migrations(self):
        folder = self.root / "migrations"
        return folder if folder.is_dir() else None

    @property
    def templates(self):
        folder = self.root / "templates"
        return folder if folder.is_dir() else None

    def access(self):
        """Everything it uses, in the install dialog's order. An item's key is what's approved, and is written in the
        plugin's file (`packages.describe`): the words may change here, a key can't within one major of the plugin
        API."""
        items = []
        if self.tables:
            items.append(AccessItem("tables", "data", "Keeps its own tables, and its part of every backup" if self.backup else "Keeps its own tables"))
        for read in self.reads:
            what = f"{', '.join(read.columns)} of {read.table}" if read.columns else f"the library’s {read.table.replace('_', ' ')}"
            items.append(AccessItem(":".join(["read", read.table, *sorted(read.columns)]), "data", f"Reads {what}: {read.why}"))
        items += [AccessItem(f"write:{w.what}", "data", f"{WRITES[w.what]}: {w.why}") for w in self.writes]
        items += [AccessItem(f"scan:{s.id}", "data", f"Reads every row of {s.table}, in the background: {s.why}") for s in self.scans]
        items += [AccessItem(f"event:{e.name}", "background", f"Acts when {EVENT_TEXT.get(e.name, e.name)}: {e.why}") for e in self.events]
        if self.changes is not None:
            items.append(AccessItem("changes", "background", f"Acts when a video’s details change: {self.changes.why}"))
        items += [AccessItem(f"queue:{q.name}", "background", f"Runs a queue: {queue_text(q)}") for q in self.queues]
        if self.nightly:
            items.append(AccessItem("nightly", "background", f"Works in the nightly schedule: {self.nightly}"))
        elif self.services:
            items.append(AccessItem("services", "background", "Runs in the background"))
        if self.nav:
            items.append(AccessItem("pages", "pages", "Adds " + " and ".join(f"{n.label} to Library’s Plugins" for n in self.nav)))
        items += [AccessItem(f"slot:{s.name}", "pages", s.why) for s in self.slots]
        items += [AccessItem(f"action:{a.place}:{a.endpoint}", "pages", f"Adds {a.label} to {ACTION_TEXT[a.place]}") for a in self.actions]
        items += [AccessItem(f"row:{r.page}:{r.key}", "pages", f"Adds a {r.label} row to {r.page.capitalize()}") for r in self.rows]
        items += [AccessItem(f"shelf:{s.page}:{s.key}", "pages", s.why) for s in self.shelves]
        items += [AccessItem(f"data:{page}", "pages", f"Adds to what the {page} page shows") for page in self.page_data]
        items += [AccessItem(f"script:{path}", "pages", f"Runs its own script in its pages ({path.rsplit('/', 1)[-1]})") for path in self.scripts]
        items += [AccessItem(f"permission:{code}", "pages", f"Adds a role permission: {text}") for code, text in self.permissions.items()]
        items += [AccessItem(f"program:{p}", "programs", f"Runs {p}") for p in self.programs]
        items += [AccessItem(f"child:{c}", "programs", f"Runs its own program, {c}, at low priority") for c in self.children]
        if self.media:
            items.append(AccessItem("media", "programs", f"Reads the video files: {self.media}"))
        if self.libraries:
            items.append(AccessItem("libraries", "outside", f"Downloads the Python packages its own programs use from pypi.org: {self.libraries}"))
        items += [AccessItem(f"host:{host}", "outside", f"Calls {host}: {why}") for host, why in self.hosts]
        return items

    def access_hash(self):
        """Changes when a version needs more (or different) access, which a plugin added later asks for again."""
        return hashlib.sha256("\n".join(sorted(i.key for i in self.access())).encode()).hexdigest()[:16]


# What someone about to install a plugin should know first, in this order: (kind, words, whether a key of its access
# (`Plugin.access`) is of that kind). The words are Sanjuro's, so a plugin can't leave one out or soften it.
_WATCHED = {"watch_progress", "series_resume_points", "set_resume_points"}
_PEOPLE = {"users", "profiles", "profile_prefs"}
IN_SHORT = (
    ("online", "Goes online", lambda key: key == "libraries" or key.startswith("host:")),
    ("details", "Changes your videos’ details", lambda key: key == "write:details"),
    ("subtitles", "Adds subtitles to your videos", lambda key: key == "write:subtitles"),
    ("watching", "Reads what people watch", lambda key: _table_read(key) in _WATCHED),
    ("people", "Reads people’s accounts and profiles", lambda key: _table_read(key) in _PEOPLE),
    ("files", "Reads your video files", lambda key: key == "media"),
    ("programs", "Runs other programs", lambda key: key.startswith(("program:", "child:"))),
)


def _table_read(key):
    return key.split(":")[1] if key.startswith("read:") else None


def in_short(said):
    """The notable part of what a plugin uses, from its `plugin.json`: `[(kind, Sanjuro's words, its own line)]`."""
    words, found = said.get("in_short") or {}, []
    for kind, title, is_one in IN_SHORT:
        of_it = [item["text"] for item in said["access"] if is_one(item["key"])]
        if of_it:
            found.append((kind, title, words.get(kind) or "; ".join(of_it)))
    return found


def queue_text(queue):
    """How the install dialog and Manage describe a queue: "Example, at night, taking turns with other heavy work"."""
    when = "at night" if queue.when == "nightly" else "any time"
    heavy = ", taking turns with other heavy work" if queue.heavy else ""
    return f"{queue.label}, {when}{heavy}"


# How the install dialog names each place for actions.
ACTION_TEXT = {"series": "a series’ menu", "metadata_bulk": "the Metadata list’s menu", "fix_up": "Library’s Overview"}

# How the install dialog names each event.
EVENT_TEXT = {
    "videos.added": "a scan finds new or changed videos",
    "videos.copied": "a video gets a copy of another’s metadata",
    "progress.saved": "someone starts or finishes a video",
    "my_list.added": "something is added to My List or a playlist",
    "featured.built": "the featured picks are built at night",
    "videos.picture_changed": "how a video’s picture is shown changes",
}
