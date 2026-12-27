"""The plugin API: what a plugin may import from Sanjuro, and nothing else (`tests/test_plugins.py` checks).

A plugin is a package with a `PLUGIN` (`Plugin`, below) that says what it is and everything it uses; see
`docs/plugins.md`. It reaches the server through its context (`context(name)` → `PluginContext`): its database
sessions run in its scope, where it reads its own tables and the core tables its manifest names, and writes only
its own; its settings, preferences and files are its own.

- `sanjuro.plugin_api`: the manifest's parts (`Pref` among them), `context`, `Service`, and running programs (`run_tool`,
  `run_child`), calling outside hosts (`fetch`), and saying that long work is getting on (`still_working`).
- `sanjuro.plugin_api.models`: the core's tables a plugin may name in `Read`, its own tables' `Base`, `utcnow`.
- `sanjuro.plugin_api.queue`: background queues the core keeps and runs (`Plugin.queues`, `ctx.queue(name)`).
- `sanjuro.plugin_api.schedule`: when background work runs (the nightly window, "while nobody's watching").
- `sanjuro.plugin_api.library`: reads of the library, and the core's writes a plugin may make (spoken language).
- `sanjuro.plugin_api.subtitles`: a file's subtitle tracks. The core stores the file; a plugin passes the text.
- `sanjuro.plugin_api.web`: who may open a page, safe redirects, times shown in the viewer's zone, JSON errors.

`API_VERSION` is major.minor. What it covers is in `docs/plugins.md` ("What the plugin API covers"). An addition raises
the minor; a change an existing plugin would notice raises the major. A plugin names the lowest it needs (`Plugin.api`),
and loads on the same major with that minor or a later one.
"""

from ..background import Service, still_working
from ..plugin_host.context import AccessDenied, PluginContext, context, fetch, run_child, run_tool
from ..plugin_host.manifest import Action, BackupSection, Change, Component, Event, NavItem, Plugin, Read, Row, Scan, Shelf, Slot, Write
from ..prefs import Pref
from ..queues import Part, Queue, Reason, Walk, Weight

API_VERSION = "1.2"

__all__ = [
    "API_VERSION",
    "Action",
    "AccessDenied",
    "BackupSection",
    "Change",
    "Component",
    "Event",
    "NavItem",
    "Part",
    "Plugin",
    "Pref",
    "Queue",
    "PluginContext",
    "Read",
    "Reason",
    "Row",
    "Scan",
    "Service",
    "Shelf",
    "Slot",
    "Walk",
    "Weight",
    "Write",
    "context",
    "fetch",
    "run_child",
    "run_tool",
    "still_working",
]
