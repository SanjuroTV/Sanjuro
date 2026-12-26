"""The plugins a backup has and this server doesn't: which of them the directory has, for the review shown before a
restore, and getting them for the restore itself.

A restore runs in the web process, which reads the plugins' code as it starts. So these are downloaded, checked and tried in a
process of their own (`trial`), then loaded into this one for as long as the restore needs them (`registry.load`): their
migrations run in the staging library and their parts of the backup load there. Their pages were never set up here, so
they're off (`state.RELOADING`) until the server has loaded the plugins again, right after. A restore that fails takes them
away again.
"""

import tempfile
from dataclasses import dataclass
from types import SimpleNamespace

from flask import current_app

from . import directory, fetching, installer, lifecycle, packages, registry, reload, state

CHANGED = "The list of plugins has changed since this page was opened. Look at what they use, and restore again."


@dataclass(frozen=True)
class Missing:
    """A plugin in the backup whose code isn't here."""

    name: str
    label: str
    # The version to download, or None, with `why` as a sentence.
    release: directory.Release | None = None
    publisher: str = ""
    ours: bool = False
    why: str = ""

    @property
    def uses(self):
        return [(item["group"], item["text"]) for item in self.release.said["access"]]


def missing(entries, copy=None):
    """`[Missing]`, by label, of a backup's plugins this server has no code of (`{name: its entry in the manifest}`). In memory."""
    copy = copy or directory.copy()
    found = [_missing(name, entry, copy) for name, entry in entries.items()]
    return sorted(found, key=lambda m: (m.label.casefold(), m.name))


def review(db, backup):
    """What the page shown before a restore says of the plugins this server doesn't have: those to `get`, those left `out`, and
    whether the list is being asked for (`asking`), which it is when there's none yet or it's old. None when it has them all."""
    if not backup.plugins_left_out:
        return None
    directory.ask_if_old(db)
    copy = directory.copy()
    found = missing(backup.plugins_absent, copy)
    named = {m.name for m in found}
    found += [Missing(name, name, why="What the backup says of it can’t be read.") for name in backup.plugins_left_out if name not in named]
    return SimpleNamespace(
        get=[m for m in found if m.release is not None], out=[m for m in found if m.release is None],
        asking=copy is None and directory.asking(), problem=directory.problem(),
    )  # fmt: skip


def approved(form):
    """`{name: SHA-256}` of the plugins ticked on that page."""
    return dict(value.partition(":")[::2] for value in form.getlist("plugin"))


def _missing(name, entry, copy):
    listed = copy.directory.plugins.get(name) if copy is not None else None
    label = entry.get("label")
    if not isinstance(label, str) or not label.isprintable() or not 0 < len(label) <= 60:
        label = listed.label if listed is not None else name

    def no(why):
        return Missing(name, label, why=why)

    if name in registry.faults():
        return no(registry.faults()[name].why)
    if copy is None:
        return no("This server doesn’t have the list of plugins to download it from.")
    if listed is None:
        return no("It isn’t on the list of plugins.")
    if entry.get("repo") not in (None, listed.repo):
        return no(f"The list has another plugin with its name, by {listed.publisher}.")
    release, version = listed.usable, entry.get("version")
    if release is None:
        return no(f"{listed.why}." if listed.releases else "It has no version to download.")
    if isinstance(version, str) and packages.VERSION.fullmatch(version) and directory.number_of(version) > directory.number_of(release.version):
        return no(f"The backup has version {version}, and the newest to download is {release.version}.")
    return Missing(name, label, release, listed.publisher, listed.ours)


def chosen(entries, wanted):
    """What to download for the plugins someone approved, `{name: the SHA-256 of the version whose uses were shown}`. Raises
    PluginError when that isn't what there is now."""
    there = {m.name: m for m in missing(entries) if m.release is not None}
    if any(name not in there or there[name].release.sha256 != sha256 for name, sha256 in wanted.items()):
        raise lifecycle.PluginError(CHANGED)
    return [
        {"name": m.name, "label": m.label, "version": m.release.version, **fetching.file_of(m.release)}
        for name, m in there.items() if name in wanted
    ]  # fmt: skip


def get(files, progress):
    """Download them all, then load them into this process. Raises PluginError, having changed nothing. `progress(label)`."""
    loaded = []
    with tempfile.TemporaryDirectory(prefix="sanjuro-plugin-") as folder:
        paths = []
        for file in files:
            progress(file["label"])
            paths.append(fetching.fetch(folder, **file))
        try:
            for file, path in zip(files, paths, strict=True):
                progress(file["label"])
                installer.borrow(path)
                loaded.append(file["name"])
        except BaseException:
            give_back(loaded)
            raise
    return loaded


def give_back(names):
    """After the restore: those it didn't install lose their code again, and every process loads the plugins as they are
    now. Whether the server is doing that."""
    if not names:
        return False
    state.refresh()
    for name in names:
        row, plugin = state.recorded(name), registry.available().get(name)
        if row is None or plugin is None or row.version != plugin.version:
            registry.unload(name)
            packages.remove(current_app.config["PLUGIN_CODE"], name)
    return reload.reload()
