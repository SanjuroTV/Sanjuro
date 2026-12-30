"""A plugin as a file, `<name>-<version>.zip`, and the plugins' code on this server
(docs/plans/2026-12-25-16-17-53-external-plugins.md).

The zip holds `plugin.json`, the package `sanjuro_<name>/`, and `requirements.txt` when it brings Python packages for its own
programs (`libraries`), nothing else. `plugin.json` is written from the plugin's
manifest by `flask plugins pack`, and says what it is and what it uses without any of its code being run; a plugin
whose manifest says otherwise isn't loaded (`differs`).

On the server its code is in `DATA_DIR/plugin-code/<name>/<version>-<hash>/`, apart from its data in
`DATA_DIR/plugins/<name>/`. `current` beside the versions names the one to load. A version's folder is written once and
never changed, so a server still running from it isn't disturbed; the one before is kept until the next.
"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from packaging.requirements import InvalidRequirement, Requirement

from .manifest import GROUPS, api_of

FORMAT = 1
MANIFEST = "plugin.json"
REQUIREMENTS = "requirements.txt"
CURRENT = "current"
# `sanjuro_<name>` is a Python package.
NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
VERSION = re.compile(r"\d{1,9}(\.\d{1,9}){0,2}")
FOLDER = re.compile(r"[0-9.]+-[0-9a-f]{12}")
MAX_BYTES = 50 * 1024 * 1024
MAX_FILES = 2000
MAX_MANIFEST = 256 * 1024
HASH = re.compile(r"--hash=sha256:[0-9a-f]{64}")


class BadPackage(Exception):
    """Why a file can't be installed as a plugin, as a sentence."""


def describe(plugin):
    """What `plugin.json` says of a plugin."""
    return {
        "format": FORMAT,
        "name": plugin.name,
        "label": plugin.label,
        "description": plugin.description,
        "version": plugin.version,
        "api": plugin.api,
        "license": plugin.license,
        "license_url": plugin.license_url,
        "tables": [*plugin.tables, *plugin.dropped],
        "access": [{"key": i.key, "group": i.group, "text": i.text} for i in plugin.access()],
        "access_hash": plugin.access_hash(),
        **({"in_short": dict(plugin.in_short)} if plugin.in_short else {}),
    }


def differs(plugin, said):
    """How a plugin's manifest isn't what its `plugin.json` says, or "". The words of its access may differ (Sanjuro
    writes them, and may reword them); what it uses may not."""
    is_now = describe(plugin)
    wrong = [f for f in ("name", "version", "api", "tables", "access_hash") if is_now[f] != said.get(f)]
    return ", ".join(f.replace("_hash", "") for f in wrong)


def check_description(said):
    """`plugin.json`, read: raises `BadPackage` unless it's whole and agrees with itself."""
    if not isinstance(said, dict) or said.get("format") != FORMAT:
        raise BadPackage("Its plugin.json isn’t one this Sanjuro reads.")
    texts = ("name", "label", "description", "version", "api", "license", "license_url", "access_hash")
    if any(not isinstance(said.get(f), str) or len(said[f]) > 1000 or not said[f].isprintable() for f in texts):
        raise BadPackage("Its plugin.json is missing something.")
    if NAME.fullmatch(said["name"]) is None or VERSION.fullmatch(said["version"]) is None or api_of(said["api"]) is None:
        raise BadPackage("Its plugin.json has a name, version or API that can’t be used.")
    groups = {key for key, _label in GROUPS}
    tables, access = said.get("tables"), said.get("access")
    if not isinstance(tables, list) or not all(isinstance(t, str) for t in tables) or not isinstance(access, list):
        raise BadPackage("Its plugin.json is missing something.")
    for item in access:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("key", "group", "text")) or item["group"] not in groups:
            raise BadPackage("Its plugin.json has a use it can’t name.")
    short = said.get("in_short", {})  # not in one packed before there was any
    if not isinstance(short, dict) or not all(isinstance(line, str) and len(line) <= 200 and line.isprintable() for line in short.values()):
        raise BadPackage("Its plugin.json says what it does in short in a way that can’t be read.")
    if hash_of(item["key"] for item in access) != said["access_hash"]:
        raise BadPackage("Its plugin.json lists other uses than it was made with.")
    return said


def hash_of(keys):
    """As `Plugin.access_hash`."""
    return hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest()[:16]


# --- The file ---------------------------------------------------------------------------------------------------


def package_in(folder):
    """`(name, the package's folder)` of the one plugin in a folder: a checkout, or an unpacked file."""
    found = [p for p in Path(folder).glob("sanjuro_*") if (p / "__init__.py").is_file()]
    if len(found) != 1 or NAME.fullmatch(found[0].name.removeprefix("sanjuro_")) is None:
        raise BadPackage(f"{folder} has to hold one package named sanjuro_<name>.")
    return found[0].name.removeprefix("sanjuro_"), found[0]


def requirements(folder):
    """The Python packages a plugin's `requirements.txt` asks for, `[Requirement]`, or [] without one. Each is an exact version
    with its files' hashes, and nothing else is allowed: no option of pip's, address or other file, so they come from pypi.org."""
    path = Path(folder) / REQUIREMENTS
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").replace("\\\n", " ").splitlines()
    except (OSError, ValueError):
        raise BadPackage(f"Its {REQUIREMENTS} can’t be read.") from None
    found = []
    for line in filter(None, (re.sub(r"(^|\s)#.*", "", line).strip() for line in lines)):
        wanted, *hashes = re.split(r"\s+(?=--)", line)
        try:
            item = Requirement(wanted)
        except InvalidRequirement:
            raise BadPackage(f"Its {REQUIREMENTS} has a line that isn’t a package: {wanted[:100]}") from None
        exact = [s for s in item.specifier if s.operator == "==" and not s.version.endswith(".*")]
        if item.url or len(item.specifier) != 1 or not exact or not hashes or not all(HASH.fullmatch(h) for h in hashes):
            raise BadPackage(f"Its {REQUIREMENTS} has to give {item.name}’s exact version, with sha256 hashes and nothing else.")
        found.append(item)
    if not found:
        raise BadPackage(f"Its {REQUIREMENTS} names no package.")
    return found


def write(folder, said, out):
    """Make a plugin's file from its checkout. The same code makes the same bytes. Returns its path."""
    name, package = package_in(folder)
    files = {
        f"{package.name}/{p.relative_to(package).as_posix()}": p.read_bytes()
        for p in sorted(package.rglob("*"))
        if p.is_file() and not p.is_symlink() and p.suffix != ".pyc"
        and not any(part == "__pycache__" or part.startswith(".") for part in p.relative_to(package).parts)
    }  # fmt: skip
    licence = Path(folder) / "LICENSE"  # shown in full on About, from the package
    if licence.is_file():
        files.setdefault(f"{package.name}/LICENSE", licence.read_bytes())
    if requirements(folder):
        files[REQUIREMENTS] = (Path(folder) / REQUIREMENTS).read_bytes()
    files[MANIFEST] = (json.dumps(said, indent=2, ensure_ascii=False) + "\n").encode()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}-{said['version']}.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for inside, body in sorted(files.items()):
            entry = zipfile.ZipInfo(inside, (2000, 1, 1, 0, 0, 0))
            entry.compress_type, entry.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            archive.writestr(entry, body)
    return path


def read(path):
    """`(what plugin.json says, the file's SHA-256)`, without unpacking it. Raises `BadPackage`."""
    try:
        with open(path, "rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        with zipfile.ZipFile(path) as archive:
            return _said(archive), digest
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, zipfile.zlib.error) as error:
        raise BadPackage(f"The file can’t be read ({error}).") from None


def _said(archive):
    entries = [e for e in archive.infolist() if e.filename == MANIFEST]
    if len(entries) != 1:
        raise BadPackage("It has no plugin.json: it isn’t a plugin made with flask plugins pack.")
    try:
        with archive.open(entries[0]) as file:
            body = file.read(MAX_MANIFEST + 1)
        if len(body) > MAX_MANIFEST:
            raise ValueError("too long")
        return check_description(json.loads(body))
    except (ValueError, RecursionError):
        raise BadPackage("Its plugin.json can’t be read.") from None


def unpack(path, folder):
    """Unpack a plugin's file into an empty folder. Refuses links, names that lead out of it or twice to one place,
    anything beside the package, and more than the limits, counted as it's written, whatever the file says."""
    try:
        with zipfile.ZipFile(path) as archive:
            top = f"sanjuro_{_said(archive)['name']}"
            entries, left, seen = archive.infolist(), MAX_BYTES, set()
            if len(entries) > MAX_FILES:
                raise BadPackage("It has too many files.")
            for entry in entries:
                inside = PurePosixPath(entry.filename)
                kind = stat.S_IFMT(entry.external_attr >> 16)
                bad = (
                    inside.is_absolute() or "\\" in entry.filename or "\0" in entry.orig_filename or not inside.parts
                    or any(part in ("..", ".") for part in entry.filename.split("/"))
                    or kind not in (0, stat.S_IFREG, stat.S_IFDIR)
                )  # fmt: skip
                if bad or (entry.filename not in (MANIFEST, REQUIREMENTS) and inside.parts[0] != top):
                    raise BadPackage(f"It has a file it can’t have: {entry.filename[:100]!r}.")
                target = Path(folder, *inside.parts)
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                # Two names that differ only in case are one file on some disks.
                if str(inside).lower() in seen:
                    raise BadPackage(f"It has {entry.filename[:100]!r} twice.")
                seen.add(str(inside).lower())
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, open(target, "xb") as out:
                    while chunk := source.read(min(65536, left + 1)):
                        left -= len(chunk)
                        if left < 0:
                            raise BadPackage("It’s too large.")
                        out.write(chunk)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, zipfile.zlib.error) as error:
        raise BadPackage(f"The file can’t be unpacked ({error}).") from None
    if package_in(folder)[1].name != top:
        raise BadPackage(f"It has no package named {top}.")
    requirements(folder)


# --- On this server ---------------------------------------------------------------------------------------------


def current(root, name):
    """The folder of the version of a plugin to load, or None when its code isn't here."""
    home = Path(root) / name
    try:
        version = (home / CURRENT).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    folder = home / version
    return folder if FOLDER.fullmatch(version) and folder.is_dir() else None


def here(root):
    """`{name: folder}` of every plugin whose code is here, in name order."""
    try:
        names = sorted(p.name for p in Path(root).iterdir() if NAME.fullmatch(p.name))
    except OSError:
        return {}
    return {name: folder for name in names if (folder := current(root, name)) is not None}


def said_in(folder):
    """What the `plugin.json` in an installed folder says."""
    try:
        return check_description(json.loads((Path(folder) / MANIFEST).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        raise BadPackage("Its plugin.json can’t be read.") from None


_looking = threading.Lock()


@contextmanager
def lock(root):
    """One change to the code at a time, across processes. Raises BlockingIOError when another is under way. It's a change to a plugin
    too (`changing`)."""
    with changing(root), open(Path(root) / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@contextmanager
def changing(root, alone=False):
    """Held while a plugin is installed or uninstalled, whoever asked for it: several may be (one inside another, across processes), but
    not while Sanjuro gets ready to stop, which takes it `alone` and raises BlockingIOError when anything is."""
    Path(root).mkdir(parents=True, exist_ok=True)
    with open(Path(root) / ".changing", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB if alone else fcntl.LOCK_SH)
        yield


def is_changing(root):
    """Whether a plugin is being installed or uninstalled now, by a page or a command. Looking doesn't get in the way of one that starts: it
    waits for the moment this takes."""
    with _looking:  # or two that look at once would see each other
        try:
            with changing(root, alone=True):
                return False
        except BlockingIOError:
            return True


@contextmanager
def unpacked(root, path):
    """A plugin's file unpacked beside the others, until it's put in place (`place`) or the block ends."""
    folder = Path(tempfile.mkdtemp(prefix=".new-", dir=root))
    try:
        unpack(path, folder)
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def place(root, folder, said, digest):
    """Move an unpacked plugin to where it stays. Not loaded until it's `use`d."""
    target = Path(root) / said["name"] / f"{said['version']}-{digest[:12]}"
    target.parent.mkdir(exist_ok=True)
    if not target.exists():
        os.chmod(folder, 0o755)  # `mkdtemp` made it for its owner alone
        folder.rename(target)
    return target


def use(root, name, folder):
    """Load this version from now on (None: none)."""
    pointer = Path(root) / name / CURRENT
    if folder is None:
        pointer.unlink(missing_ok=True)
        return
    written = pointer.with_name(f".{CURRENT}")
    written.write_text(Path(folder).name + "\n", encoding="utf-8")
    os.replace(written, pointer)


def tidy(root, name, keep):
    """Delete a plugin's other versions."""
    kept = {Path(f).name for f in keep if f is not None}
    for path in (Path(root) / name).iterdir():
        if path.is_dir() and path.name not in kept:
            shutil.rmtree(path, ignore_errors=True)


def remove(root, name):
    """Delete a plugin's code. Whether there was any."""
    home = Path(root) / name
    if NAME.fullmatch(name) is None or not home.is_dir():
        return False
    use(root, name, None)
    shutil.rmtree(home, ignore_errors=True)
    return True
