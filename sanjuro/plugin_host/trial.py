"""A plugin's code run in a process of its own, before the server's processes load it: `python -m
sanjuro.plugin_host.trial`, with what to do as JSON on its input, and what it found as JSON in the file that names. What
goes wrong there, even a crash, changes nothing here.

- `look`: load it on this server, and say what its manifest says. Nothing is written.
- `exercise`: on a new, empty library: make its tables, install it, and uninstall it again (`flask plugins pack`).
- `install`: run its migrations and record it, once its code is in place.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

LIMIT_S = 300


class Failed(Exception):
    """What went wrong, as a sentence."""


def run(what, name, *, config=None, folder=None, user_id=None):
    """Do `what` with a plugin and return what was found. `folder`: its code, before it's in place. `config`: this
    server's (`app.config`), or None for a new library."""
    root = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="sanjuro-trial-") as scratch:
        if config is None:
            given = {"DATA_DIR": f"{scratch}/data", "SECRET_KEY": "trial", "PLUGIN_PATH": []}
        else:
            given = {k: config[k] for k in ("DATA_DIR", "DATABASE_URL", "SECRET_KEY", "PLUGIN_CODE", "PLUGIN_PATH")}
        given = {k: v if isinstance(v, list) else str(v) for k, v in given.items()}
        if folder is not None:
            given["PLUGIN_PATH"] = [str(folder), *given["PLUGIN_PATH"]]
        answer = Path(scratch) / "answer.json"
        asked = {"what": what, "name": name, "config": given, "user_id": user_id, "answer": str(answer)}
        # Not a development run, whose sample plugin isn't on every server, nor gunicorn's.
        env = {k: v for k, v in os.environ.items() if k not in ("SANJURO_DEV", "SERVER_SOFTWARE", "SANJURO_PLUGIN_PATH")}
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(root), env.get("PYTHONPATH")]))
        env["PYTHONDONTWRITEBYTECODE"] = "1"  # a version's folder is never changed
        try:
            done = subprocess.run(
                [sys.executable, "-m", __name__], input=json.dumps(asked), env=env, cwd=scratch, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=LIMIT_S,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise Failed(f"It took more than {LIMIT_S // 60} minutes.") from None
        try:
            found = json.loads(answer.read_text())
        except (OSError, ValueError):
            last = (done.stdout.strip().splitlines() or ["nothing said"])[-1]
            raise Failed(f"It ended without an answer ({done.returncode}): {last[:300]}") from None
    if "error" in found:
        raise Failed(found["error"])
    return found


def _do(what, name, config, user_id):
    from sanjuro import create_app, migrate
    from sanjuro.db import engine
    from sanjuro.plugin_host import lifecycle, packages, registry, state

    app = create_app({**config, "BACKGROUND_APART": os.environ.get("SANJURO_BACKGROUND") == "process", "NIGHTLY": False})
    fault = registry.faults().get(name)
    if fault is not None:
        raise Failed(fault.why)
    if name not in registry.available():
        raise Failed("Its code wasn’t found.")
    plugin = registry.available()[name]
    with app.app_context():
        if what == "exercise":
            migrate.upgrade(engine())
            state.refresh()
            lifecycle.install(name)
            migrate.downgrade_branch(engine(), name)
        elif what == "install":
            state.refresh()
            lifecycle.install(name, user_id=user_id, keep_state=True)
    settings = plugin.settings_page
    if settings and settings not in {e for nav in plugin.nav for e in (nav.endpoint, *nav.views)}:
        raise Failed("Its settings page isn’t in its sidebar item (NavItem).")
    return {"plugin": packages.describe(plugin)}


def main():
    asked = json.load(sys.stdin)
    try:
        found = _do(asked["what"], asked["name"], asked["config"], asked["user_id"])
    except Exception as error:  # noqa: BLE001  (it's the answer)
        import traceback

        traceback.print_exc()
        found = {"error": str(error) if type(error).__name__ in ("Failed", "PluginError") else f"{type(error).__name__}: {str(error)[:300]}"}
    Path(asked["answer"]).write_text(json.dumps(found))


if __name__ == "__main__":
    main()
