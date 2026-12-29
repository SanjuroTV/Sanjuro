"""requirements.txt, the exact packages servers install, keeps up with pyproject.toml. CI installs it on every machine and
Python we support (`packages` in tests.yml)."""

import re
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from sanjuro import licenses

LOCKED = Path(__file__).resolve().parents[1] / "requirements.txt"


def _locked():
    """Each package's line with what continues it, by normalized name."""
    lines = LOCKED.read_text(encoding="utf-8").replace("\\\n", " ").splitlines()
    packages = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
    return {canonicalize_name(re.split(r"[=<>~!;\s\[]", line)[0]): line for line in packages}


def test_every_package_is_an_exact_version_with_hashes():
    loose = [line for line in _locked().values() if not re.match(r"[\w.-]+==[\w.]+\s.*--hash=sha256:[0-9a-f]{64}", line)]
    assert not loose


def test_what_pyproject_asks_for_is_locked():
    """Fails after a change to pyproject.toml's packages until `bin/dev lock` has been run."""
    locked, project = _locked(), licenses.project()
    for line in [*project["dependencies"], *project["optional-dependencies"]["server"]]:
        wanted = Requirement(line)
        name = canonicalize_name(wanted.name)
        assert name in locked, f"{name} isn't in requirements.txt: run bin/dev lock"
        version = re.match(r"[\w.-]+==([\w.]+)", locked[name])[1]
        assert wanted.specifier.contains(version, prereleases=True), f"requirements.txt has {name} {version}, not {wanted.specifier}: run bin/dev lock"
