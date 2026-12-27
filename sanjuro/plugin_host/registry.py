"""The plugins whose code is here: those installed from a file (`packages`) and the checkouts `SANJURO_PLUGIN_PATH` names
(`look_in`), those bundled in `sanjuro/plugins/` (each package's `PLUGIN`), and any other package's `sanjuro.plugins`
entry points. Of two with one name, the first found is used. The Docker image runs from its source folder without installing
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
import sys
from dataclasses import dataclass
from functools import cache, partial
from importlib.metadata import entry_points
from importlib.util import module_from_spec, spec_from_file_location

from ..models import Base
from . import packages
from .manifest import WRITES, Plugin, api_of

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
# Where `look_in` looked, and what it found: `{name: (folder, whether it was installed there)}`.
_place = None
_outside = {}


@dataclass(frozen=True)
class Fault:
    """Why a plugin whose code is here can't be used, as a sentence. `api`: it was made for another plugin API."""

    why: str
    api: bool = False


class Unusable(Exception):
    """A plugin that can't be loaded, with its `Fault`."""


def look_in(code, checkouts):
    """Find the plugins installed in `code` and in the checkouts too (`create_app`). Asked for the same again, it
    doesn't look: what a process has loaded stays until it's replaced (`reload`)."""
    global _place, _outside
    place = (str(code), tuple(map(str, checkouts)))
    if place == _place:
        return
    _place, found = place, {}
    for path in checkouts:
        try:
            found.setdefault(packages.package_in(path)[0], (path, False))
        except packages.BadPackage as error:
            log.error("SANJURO_PLUGIN_PATH: %s", error)
    for name, folder in packages.here(code).items():
        found.setdefault(name, (folder, True))
    if found != _outside:
        _outside = found
        reset()


def folder(name):
    """The folder a plugin from outside was loaded from, or None for one that came with Sanjuro or through pip."""
    return _outside[name][0] if name in _outside else None


def installed_here(name):
    """Whether a plugin was installed from a file, so its versions are Sanjuro's to replace and delete."""
    return name in _outside and _outside[name][1]


def _load_from(name, folder, installed):
    """The PLUGIN of a package in a folder that isn't on Python's path. An installed one's plugin.json is read first: one
    made for another plugin API isn't run, nor is one whose manifest says something else used."""
    said = packages.said_in(folder) if installed or (packages.Path(folder) / packages.MANIFEST).is_file() else None
    if said is not None and (why := api_fault(said["api"])):
        raise Unusable(Fault(why, api=True))
    full, package = f"sanjuro_{name}", packages.package_in(folder)[1]
    module = sys.modules.get(full)
    if module is None or getattr(module, "__file__", None) != str(package / "__init__.py"):
        spec = spec_from_file_location(full, package / "__init__.py", submodule_search_locations=[str(package)])
        module = sys.modules[full] = module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except BaseException:
            for loaded in [m for m in sys.modules if m == full or m.startswith(full + ".")]:
                del sys.modules[loaded]
            raise
    plugin = module.PLUGIN
    if isinstance(plugin, Plugin):
        if plugin.package != full:
            raise Unusable(Fault(f"Its package has to be {full}."))
        if said is not None and (wrong := packages.differs(plugin, said)):
            raise Unusable(Fault(f"It isn’t what its plugin.json says ({wrong})."))
        if bool(packages.requirements(folder)) != bool(plugin.libraries):
            raise Unusable(Fault("It has to bring a requirements.txt and say so (`libraries`), or neither."))
    return plugin


def api_fault(needs):
    """Why a plugin that needs this plugin API can't be used here, or ""."""
    from ..plugin_api import API_VERSION

    wanted, have = api_of(needs), api_of(API_VERSION)
    if wanted is None:
        return f"Its plugin API, {needs}, isn’t a version such as {API_VERSION}."
    if wanted[0] != have[0] or wanted[1] > have[1]:
        return f"It needs plugin API {needs}, and this server has {API_VERSION}."
    return ""


def _sources():
    """`(name, how to get its PLUGIN, whether it's bundled)` of each plugin here. Nothing of them is imported yet."""
    from .. import plugins as bundled

    def package(path):
        return lambda: importlib.import_module(path).PLUGIN

    for name, (place, installed) in _outside.items():
        yield name, partial(_load_from, name, place, installed), False
    for module in pkgutil.iter_modules(bundled.__path__):
        if module.ispkg:
            yield module.name, package(f"{bundled.__name__}.{module.name}"), True
    for path in EXTRA:
        yield path.rpartition(".")[2], package(path), True
    for point in entry_points(group=GROUP):
        yield point.name, point.load, False


def _fault(name, plugin, taken):
    """What's wrong with a plugin's manifest, or None. `taken`: `{table: the plugin it's already of}`."""
    if not isinstance(plugin, Plugin) or plugin.name != name:
        return Fault(f"It isn’t a plugin named {name}.")
    if NAME.fullmatch(name) is None:
        return Fault("Its name can’t be used in an address.")
    if why := api_fault(plugin.api):
        return Fault(why, api=True)
    if unknown := [w.what for w in plugin.writes if w.what not in WRITES]:
        return Fault(f"It says it changes {unknown[0]}, which a plugin can’t.")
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
        except (Unusable, packages.BadPackage) as error:
            faults[name] = error.args[0] if isinstance(error, Unusable) else Fault(str(error))
            log.error("The %s plugin can't be used. %s", name, faults[name].why)
            continue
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


def load(name, folder):
    """Load one more plugin installed from a file, while this process runs (`installer.borrow`). Returns its `Fault`, or None."""
    try:
        plugin = _load_from(name, folder, True)
    except Unusable as error:
        return error.args[0]
    except packages.BadPackage as error:
        return Fault(str(error))
    except (Exception, SystemExit) as error:  # noqa: BLE001  (a broken plugin never stops the server)
        log.exception("The %s plugin couldn't be loaded", name)
        return _failure(error)
    found = available()
    fault = _fault(name, plugin, {table: other.label for other in found.values() for table in other.tables})
    if fault is None:
        every = sorted([*found.items(), (name, plugin)])
        found.clear()
        found.update(every)
        _outside[name] = (folder, True)
    return fault


def unload(name):
    """Forget a plugin `load` added."""
    available().pop(name, None)
    _outside.pop(name, None)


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
