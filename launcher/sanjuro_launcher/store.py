"""Which version runs, and where versions are kept: `app/` in the data folder.

    app/state.json              {"current": "0.2.0"}
    app/0.2.0/code              a version
    app/0.2.0/packages-3.13     its Python packages, for this Python
    app/0.2.0/release.json      what its release said of it

`state.json` is a file, not a setting of Sanjuro's, as the launcher reads it before there's a Sanjuro to ask.
"""

import json
import os
import shutil
from pathlib import Path

from releases import NUMBER
from version import PYTHON_HERE, Version, data_folder, say


class Store:
    def __init__(self):
        self.folder = data_folder() / "app"
        self.own = Path(os.environ.get("SANJURO_CODE") or "/app")

    def chosen(self):
        """The version to run, or None on a server that has none yet. Its packages may still be missing (`Version.whole`)."""
        if (self.own / "sanjuro" / "start.py").is_file():  # a build of one's own: what someone deploys by hand always runs
            return Version(self.own)
        name = self._current()
        return self._version(name) if name and (self.folder / name / "code").is_dir() else None

    def wanted(self):
        """The version to install when there's none, or None for the newest."""
        return self._current() or os.environ.get("SANJURO_VERSION", "").strip() or None

    def add(self, name, made):
        """Put a version that's whole in its place, and run it from now on."""
        place = self.folder / name
        shutil.rmtree(place, ignore_errors=True)
        made.rename(place)
        new = self.folder / "state.json.new"
        with open(new, "w") as file:
            json.dump({"current": name}, file)
            file.flush()
            os.fsync(file.fileno())
        new.replace(self.folder / "state.json")
        return self._version(name)

    def clean(self):
        """Delete what an installation that was cut off left."""
        for left in self.folder.glob(".new-*"):
            shutil.rmtree(left, ignore_errors=True)

    def _version(self, name):
        return Version(self.folder / name / "code", self.folder / name / f"packages-{PYTHON_HERE}")

    def _current(self):
        try:
            name = json.loads((self.folder / "state.json").read_text())["current"]
            if NUMBER.fullmatch(name):
                return name
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            pass
        # Damaged. The highest version here is the last that was installed.
        here = [path.name for path in self.folder.iterdir() if NUMBER.fullmatch(path.name) and (path / "code").is_dir()]
        say("app/state.json can't be read" + (", so the highest version here runs" if here else ""))
        return max(here, key=lambda name: tuple(map(int, name.split("."))), default=None)
