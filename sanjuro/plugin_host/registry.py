"""The plugins whose code is here: those bundled in `sanjuro/plugins/` (each package's `PLUGIN`), and any other
package's `sanjuro.plugins` entry points. The Docker image runs from its source folder without installing
Sanjuro, so the bundled ones can't rely on entry points.

A bundled plugin comes with the release, and what it uses is approved with it. One from elsewhere is approved
when it's installed, and again when a new version needs more.

A plugin that can't be used (it doesn't import, it was made for another plugin API, what it adds clashes with what's
there) is left out of `available()` and kept in `faults()` with the reason: it's off, its data stays, and the server
starts without it.
"""

import importlib
import logging
import pkgutil
import re
from dataclasses import dataclass
from functools import cache
from importlib.metadata import entry_points

from ..models import Base
from .manifest import Plugin

log = logging.getLogger(__name__)
# The core's own tables, before any plugin adds its own to the same `Base`.
CORE_TABLES = frozenset(Base.metadata.tables)
# A plugin's name is the path segment under `/plugins/`. One slash, dot or space would let it leave that prefix.
NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
GROUP = "sanjuro.plugins"
# Packages found as if bundled, for tests (`tests/plugins/`) and development (`DEV`): added before the first
# `available()`.
EXTRA = []
# Found only under `bin/dev` (`SANJURO_DEV`): `dev/plugins/`, which the image doesn't carry.
DEV = ("dev.plugins.sample",)


@dataclass(frozen=True)
class Fault:
    """Why a plugin whose code is here can't be used, as a sentence. `api`: it was made for another plugin API."""

    why: str
    api: bool = False


def _sources():
    """`(name, how to get its PLUGIN, whether it's bundled)` of each plugin here. Nothing of them is imported yet."""
    from .. import plugins as bundled

    def package(path):
        return lambda: importlib.import_module(path).PLUGIN

    for module in pkgutil.iter_modules(bundled.__path__):
        if module.ispkg:
            yield module.name, package(f"{bundled.__name__}.{module.name}"), True
    for path in EXTRA:
        yield path.rpartition(".")[2], package(path), True
    for point in entry_points(group=GROUP):
        yield point.name, point.load, False


def _fault(name, plugin, taken):
    """What's wrong with a plugin's manifest, or None. `taken`: `{table: the plugin it's already of}`."""
    from ..plugin_api import API_VERSION

    if not isinstance(plugin, Plugin) or plugin.name != name:
        return Fault(f"It isn’t a plugin named {name}.")
    if NAME.fullmatch(name) is None:
        return Fault("Its name can’t be used in an address.")
    if plugin.api != API_VERSION:
        return Fault(f"It needs plugin API {plugin.api}, and this server has {API_VERSION}.", api=True)
    for table in plugin.tables:
        owner = "Sanjuro" if table in CORE_TABLES or table.startswith("alembic_version") else taken.get(table)
        if owner:
            return Fault(f"Its table {table} is already {owner}’s.")
    return None


@cache
def _found():
    found, faults, bundled, taken = {}, {}, set(), {}
    for name, load, ours in _sources():
        if name in found or name in faults:
            continue
        if ours:
            bundled.add(name)
        try:
            plugin = load()
        except (Exception, SystemExit) as error:  # noqa: BLE001  (a broken plugin never stops the server)
            log.exception("The %s plugin couldn't be loaded", name)
            faults[name] = _failure(error)
            continue
        fault = _fault(name, plugin, taken)
        if fault is None:
            found[name] = plugin
            taken.update(dict.fromkeys(plugin.tables, name))
        else:
            log.error("The %s plugin can't be used. %s", name, fault.why)
            faults[name] = fault
    return dict(sorted(found.items())), faults, frozenset(bundled)


def _failure(error):
    return Fault(f"It couldn’t be started ({type(error).__name__}: {str(error)[:200]}).")


def available():
    """`{name: Plugin}`, in name order: those that can be used. Read once per process: plugins come with the code."""
    return _found()[0]


def faults():
    """`{name: Fault}`: the plugins whose code is here but can't be used."""
    return _found()[1]


def fail(name, error):
    """Leave out a plugin that broke while its pages were set up (`plugin_host.init_app`). What was already set up
    answers 404, as while it's off."""
    log.error("The %s plugin couldn't be set up", name, exc_info=error)
    available().pop(name, None)
    faults()[name] = _failure(error)


def bundled(name):
    """Whether a plugin came with Sanjuro (its access is approved with the release)."""
    return name in _found()[2]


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
