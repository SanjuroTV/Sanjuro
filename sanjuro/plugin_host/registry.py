"""The plugins whose code is here: those bundled in `sanjuro/plugins/` (each package's `PLUGIN`), and any other
package's `sanjuro.plugins` entry points. The Docker image runs from its source folder without installing
Sanjuro, so the bundled ones can't rely on entry points.

A bundled plugin comes with the release, and what it uses is approved with it. One from elsewhere is approved
when it's installed, and again when a new version needs more.
"""

import importlib
import pkgutil
from functools import cache
from importlib.metadata import entry_points

from .manifest import Plugin

GROUP = "sanjuro.plugins"
# Packages found as if bundled, for tests (`tests/plugins/`) and development (`DEV`): added before the first
# `available()`.
EXTRA = []
# Found only under `bin/dev` (`SANJURO_DEV`): `dev/plugins/`, which the image doesn't carry.
DEV = ("dev.plugins.sample",)


def _bundled():
    from .. import plugins as bundled

    found = {}
    for module in pkgutil.iter_modules(bundled.__path__):
        if module.ispkg:
            found[module.name] = importlib.import_module(f"{bundled.__name__}.{module.name}").PLUGIN
    for package in EXTRA:
        plugin = importlib.import_module(package).PLUGIN
        found[plugin.name] = plugin
    return found


@cache
def _found():
    from ..plugin_api import API_VERSION

    bundled = _bundled()
    found = dict(bundled)
    for point in entry_points(group=GROUP):
        found.setdefault(point.name, point.load())
    for name, plugin in found.items():
        if not isinstance(plugin, Plugin) or plugin.name != name:
            raise RuntimeError(f"The {name} plugin isn't a plugin named {name}")
        if plugin.api != API_VERSION:
            raise RuntimeError(f"The {name} plugin needs plugin API {plugin.api}; this server has {API_VERSION}")
    return dict(sorted(found.items())), frozenset(bundled)


def available():
    """`{name: Plugin}`, in name order. Read once per process: plugins come with the code."""
    return _found()[0]


def bundled(name):
    """Whether a plugin came with Sanjuro (its access is approved with the release)."""
    return name in _found()[1]


def add_dev():
    """Find the development plugins too (`create_app`, when `DEV` is on). They live beside `sanjuro/`, in the
    source folder, which `flask` already puts on the path; it's added here for any other way of starting."""
    import sys

    from ..migrate import ROOT

    if str(ROOT) not in sys.path:
        sys.path.append(str(ROOT))
    added = [package for package in DEV if package not in EXTRA]
    if added:
        EXTRA.extend(added)
        reset()


def reset():
    """Find the plugins again (tests, after changing `EXTRA`)."""
    _found.cache_clear()
