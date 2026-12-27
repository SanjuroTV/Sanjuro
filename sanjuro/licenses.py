"""What Sanjuro is made with, and under which licenses: the About page's lists (`web/pages/about.py`).

The Python packages are the ones installed here, read from their own metadata: the core's are those `pyproject.toml`
asks for and whatever they need, and a plugin's are those its manifest names (`plugin_api.Component`) and whatever
they need besides, looked for first among the packages it brings (`plugin_host.libraries`). So the lists can't fall behind what's running. What isn't a Python package (Python itself, FFmpeg,
the fonts) is listed here by hand.

`python -m sanjuro.licenses` checks an environment: every package installed is on a list, with its license's text, under
a license we've looked at (`KNOWN`). CI runs it on what the Docker image installs, and the tests on the development packages.
"""

import platform
import re
import sys
import sysconfig
import tomllib
from dataclasses import dataclass
from functools import cache, partial
from importlib import metadata
from pathlib import Path
from typing import Callable

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
FONTS = Path(__file__).resolve().parent / "static" / "fonts"
# Licenses of the core's packages that come without a copy, from their projects at the version we use:
# `<normalized name>.txt`. A plugin keeps its own packages' (`Component.text`).
STORED = Path(__file__).resolve().parent / "license_texts"
LICENSE = "Apache-2.0"

# The groups the core's list is shown in: (key, label).
FAMILIES = (("mit", "MIT"), ("bsd", "BSD"), ("apache", "Apache 2.0"), ("gpl", "GPL and LGPL"), ("other", "Others"))
# The licenses we've looked at and can ship, by SPDX name (or the only name a package gives), and their group. One
# that isn't here stops CI until someone has read it.
KNOWN = {
    "MIT": "mit", "MIT-0": "mit",
    "BSD": "bsd", "BSD-2-Clause": "bsd", "BSD-3-Clause": "bsd", "0BSD": "bsd",
    "Apache-2.0": "apache",
    "GPL-2.0-or-later": "gpl", "GPL-3.0-or-later": "gpl", "LGPL-2.1-or-later": "gpl", "LGPL-3.0-or-later": "gpl",
    "CC0-1.0": "other", "ISC": "other", "MPL-2.0": "other", "OFL-1.1": "other", "PSF-2.0": "other",
    "Public Domain": "other", "Unlicense": "other", "Zlib": "other",
}  # fmt: skip
# Other ways packages write those.
WRITTEN = {
    "MIT License": "MIT",
    "BSD License": "BSD",
    "Apache 2.0": "Apache-2.0",
    "Apache Software License": "Apache-2.0",
    "The Unlicense (Unlicense)": "Unlicense",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
}
# Tools that install packages; the app doesn't use them.
INSTALLERS = {"pip", "setuptools", "wheel", "sanjuro"}

LICENSE_FILE = re.compile(r"licen[sc]e|copying|notice", re.I)
DEBIAN = Path("/usr/share")
DPKG = Path("/var/lib/dpkg/status")


@dataclass(frozen=True)
class Software:
    """One thing on a list. `read()` is its license in full, as it came with it: read when someone asks for it, since
    finding and reading them all takes a server most of a second. Empty when it came with none, and then `url` or
    `license_url` is where to read it. `what` is what it's for, `about` its credit."""

    name: str
    version: str
    license: str
    url: str = ""
    read: Callable = str
    what: str = ""
    about: str = ""
    license_url: str = ""

    @property
    def key(self):
        return canonicalize_name(re.sub(r"[^\w.-]+", "-", self.name)).strip("-")

    @property
    def family(self):
        """Its group: its first known license's, so `Apache-2.0 OR BSD-2-Clause` is with Apache's."""
        return next((KNOWN[part] for part in parts(self.license) if part in KNOWN), "other")


def parts(name):
    """The licenses in an expression: `BSD-3-Clause AND 0BSD` is two."""
    return [part for part in re.split(r"\s+(?:AND|OR|WITH)\s+|\s*,\s*|[()]", name) if part.strip()]


# Sanjuro itself.


@cache
def project():
    """`pyproject.toml`'s `[project]`. The Docker image runs from its source folder without installing Sanjuro, so
    its own metadata isn't there to ask."""
    try:
        return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    except FileNotFoundError:
        return {}


def version():
    return project().get("version", "dev")


@cache
def own_text():
    """Sanjuro's license in full."""
    return (ROOT / "LICENSE").read_text()


# Python packages.


def _dist(name, brought=None):
    """An installed package. `brought`: the folder of those a plugin brings, looked in first."""
    if brought is not None:
        found = next(iter(metadata.distributions(name=name, path=[str(brought)])), None)
        if found is not None:
            return found
    try:
        return metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return None


def closure(requirements, brought=None):
    """The installed packages these requirements ask for, and all they need in turn, by normalized name. One that
    isn't installed is left out: another system's, or an extra that isn't used here. `brought`: as for `_dist`."""
    found, waiting = {}, [Requirement(r) for r in requirements]
    seen = set()
    while waiting:
        wanted = waiting.pop()
        for extra in ("", *sorted(wanted.extras)):
            name = canonicalize_name(wanted.name)
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            dist = _dist(wanted.name, brought)
            if dist is None:
                continue
            found[name] = dist
            for line in dist.requires or ():
                need = Requirement(line)
                if need.marker is None or need.marker.evaluate({"extra": extra}):
                    waiting.append(need)
    return found


def license_name(meta):
    """A package's license as its metadata gives it: the expression, else the short name, else the classifiers."""
    short = (meta.get("License") or "").strip()
    name = meta.get("License-Expression") or (short if short and "\n" not in short and len(short) <= 80 else "")
    if not name:
        given = [c.rsplit("::", 1)[-1].strip() for c in meta.get_all("Classifier") or () if c.startswith("License ::")]
        name = ", ".join(given)
    return WRITTEN.get(name, name)


def _home(meta):
    links = {}
    for line in meta.get_all("Project-URL") or ():
        label, _, url = line.partition(",")
        links[re.sub(r"[^a-z]", "", label.lower())] = url.strip()
    for label in ("homepage", "home", "repository", "source", "sourcecode", "github", "documentation"):
        if label in links:
            return links[label]
    return meta.get("Home-page") or f"https://pypi.org/project/{meta['Name']}/"


def _texts(dist):
    """Every license and notice it came with, one after another, each headed by its file's name when there are more."""
    found = {}
    for path in sorted(dist.files or (), key=lambda p: (len(p.parts), str(p))):
        if not LICENSE_FILE.search(path.name) or path.suffix in (".py", ".pyc") or {"test", "tests"} & set(path.parts):
            continue
        try:
            text = path.locate().read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text and text not in found.values():
            found[str(path).split("licenses/", 1)[-1].split(".dist-info/", 1)[-1]] = text
    if len(found) == 1:
        return next(iter(found.values()))
    return "\n\n\n".join(f"{name}\n\n{text}" for name, text in found.items())


def _package_text(dist, stored=""):
    """What it came with, else the copy we keep of its project's."""
    return _texts(dist) or stored or _read(STORED / f"{canonicalize_name(dist.metadata['Name'])}.txt")


def _package(dist, stored="", **more):
    meta = dist.metadata  # parsed at each asking
    return Software(**{
        "name": meta["Name"], "version": meta["Version"], "license": license_name(meta), "url": _home(meta),
        "read": partial(_package_text, dist, stored), **more,
    })  # fmt: skip


def _named(software):
    return tuple(sorted(software, key=lambda s: s.name.lower()))


# The core.


@cache
def _core_packages():
    wanted = project()
    return closure([*wanted.get("dependencies", ()), *wanted.get("optional-dependencies", {}).get("server", ())])


def _read(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _python():
    return Software(
        "Python", platform.python_version(), "PSF-2.0", "https://www.python.org",
        partial(_read, Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"), license_url="https://docs.python.org/3/license.html",
    )  # fmt: skip


def _ffmpeg_text():
    """Debian's copyright file, then each license it says is in `common-licenses`."""
    text = _read(DEBIAN / "doc" / "ffmpeg" / "copyright")
    named = dict.fromkeys(re.findall(r"/usr/share/common-licenses/([\w+-]+(?:\.\w+)*)", text))
    return "\n\n\n".join(filter(None, (text, *(_read(DEBIAN / "common-licenses" / name) for name in named))))


def _ffmpeg():
    """The image's FFmpeg is Debian's, which comes with its copyright file; the licenses that names are beside it.
    Elsewhere it's whichever FFmpeg is on the path."""
    status = _read(DPKG)
    given = re.search(r"^Package: ffmpeg\n(?:.+\n)*?Version: (?:\d+:)?([^\s-]+)", status, re.M)
    return Software(
        "FFmpeg", given[1] if given else "", "GPL-2.0-or-later", "https://ffmpeg.org", _ffmpeg_text,
        license_url="https://ffmpeg.org/legal.html",
    )  # fmt: skip


def _font(name, file, url):
    return Software(name, "font", "OFL-1.1", url, partial(_read, FONTS / file))


@cache
def core():
    """Everything the core uses, by name. Read once per process: what's installed comes with the code."""
    return _named([
        *(_package(dist) for dist in _core_packages().values()),
        _python(),
        _ffmpeg(),
        _font("Figtree", "OFL-figtree.txt", "https://github.com/erikdkennedy/figtree"),
        _font("Schibsted Grotesk", "OFL-schibsted-grotesk.txt", "https://github.com/schibsted/schibsted-grotesk"),
    ])  # fmt: skip


# Plugins.


def _component_packages(plugin):
    return {canonicalize_name(c.package): c for c in plugin.components if c.package}


@cache
def _plugin_uses(name, brought=None):
    from .plugin_host import registry

    return _uses(registry.available()[name], brought)


def _uses(plugin, brought):
    found = []
    for item in plugin.components:
        given = {
            "name": item.name, "license": item.license, "what": item.what, "about": item.about,
            "license_url": item.license_url,
        }  # fmt: skip
        if item.url:
            given["url"] = item.url
        dist = _dist(item.package, brought) if item.package else None
        if dist:
            found.append(_package(dist, stored=item.text, **given))
        else:
            found.append(Software(version="", read=partial(str, item.text), **given))
    named = _component_packages(plugin)
    needed = closure(named, brought)
    return tuple(found) + _named(
        _package(dist) for name, dist in needed.items() if name not in named and name not in _core_packages()
    )


def plugin_uses(plugin):
    """What a plugin says it uses, in its order, then the packages those need that the core doesn't have."""
    from .plugin_host import libraries

    return _plugin_uses(plugin.name, libraries.folder(plugin.name))


def plugin_text(plugin):
    """A plugin's own license in full: the `LICENSE` file in its package, or Sanjuro's when it came with Sanjuro
    under the same one."""
    from .plugin_host import registry

    text = _read(plugin.root / "LICENSE")
    return text or (own_text() if plugin.license == LICENSE and registry.bundled(plugin.name) else "")


# The check.


def problems():
    """What's wrong with the lists here, in words: a license nobody has looked at, a package that came without its
    license's text and has none stored, or one on no list."""
    from .plugin_host import registry

    wrong = []
    for software in core():
        wrong += _unknown(software, "Sanjuro")
        if canonicalize_name(software.name) in _core_packages():
            wrong += _without_text(software, "Sanjuro")
    listed = set(_core_packages()) | INSTALLERS | set(closure(project().get("optional-dependencies", {}).get("dev", ())))
    for plugin in registry.available().values():
        listed |= set(closure(_component_packages(plugin)))
        wrong += _plugin_problems(plugin, None)
    return wrong + _on_no_list(metadata.distributions(), listed)


def brought_problems(plugin, brought):
    """The same for the packages a plugin brings, in the folder `brought` (`flask plugins libraries`)."""
    listed = set(_core_packages()) | set(closure(_component_packages(plugin), brought))
    return _plugin_problems(plugin, brought) + _on_no_list(metadata.distributions(path=[str(brought)]), listed)


def _unknown(software, whose):
    unknown = [part for part in parts(software.license) if part not in KNOWN]
    if not software.license:
        return [f"{whose}: {software.name} doesn't say what its license is"]
    return [f"{whose}: {software.name} is under {' and '.join(unknown)}, which nobody has looked at yet"] if unknown else []


def _without_text(software, whose):
    return [] if software.read() else [f"{whose}: {software.name} came without its license's text, and none is stored"]


def _plugin_problems(plugin, brought):
    wrong, named = [], _component_packages(plugin)
    needed = closure(named, brought)
    for package, item in named.items():
        says = license_name(needed[package].metadata) if package in needed else item.license
        if KNOWN.get(says) != KNOWN.get(item.license):
            wrong.append(f"{plugin.label}: says {item.name} is {item.license}; the package says {says}")
    uses = _uses(plugin, brought)
    for item, software in zip(plugin.components, uses):
        if item.package and canonicalize_name(item.package) in needed:
            wrong += _without_text(software, plugin.label)
    for software in uses[len(plugin.components):]:
        wrong += _unknown(software, plugin.label) + _without_text(software, plugin.label)
    return wrong


def _on_no_list(there, listed):
    names = {canonicalize_name(dist.metadata["Name"]) for dist in there}
    return [f"{name} is installed, but on no list" for name in sorted(names - listed)]


def main():
    wrong = problems()
    for line in wrong:
        print(line, file=sys.stderr)
    if wrong:
        print("See sanjuro/licenses.py: read the license, then add it to KNOWN, store its text (STORED), or list what's missing.", file=sys.stderr)
        return 1
    print(f"{len(core())} used by Sanjuro, all under licenses we know.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
