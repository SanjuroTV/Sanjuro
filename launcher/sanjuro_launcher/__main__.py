"""The launcher: starts Sanjuro and keeps it running (docs/plans/2026-12-29-01-10-56-releases-and-updates.md). In Docker it's the
container's main process.

    python -I <this folder>                 prepare the database, then run Sanjuro until stopped
    python -I <this folder> COMMAND …       prepare the database, then run a command instead, as Sanjuro's processes run
    python -I <this folder> --flask …       a `flask` command beside the Sanjuro that's running: nothing's prepared

It uses only Python's standard library and nothing of Sanjuro's, which it only starts (`version`): it stays small, and nothing there
can take it down. `SANJURO_CODE` says where Sanjuro's code is.
"""

import os
import subprocess
import sys

from supervisor import Supervisor
from version import Version


def main(args):
    version = Version(os.environ.get("SANJURO_CODE") or "/app")
    env = version.environment()
    if args[:1] == ["--flask"]:
        os.execve(sys.executable, [sys.executable, "-P", "-m", "flask", *args[1:]], env)
    # `web` puts background work in the web server's process, so there's only that one.
    apart = (env.get("SANJURO_BACKGROUND") or "process").strip().lower() != "web"
    background = version.command("background") if apart else None
    servers_env = {**env, "SANJURO_BACKGROUND": "process" if apart else "web"}
    # Made before preparing, so a signal to stop counts from now on. A migration isn't cut off by one: it finishes if it can.
    supervisor = Supervisor(version.command("web"), background, env=servers_env, cwd=version.code)
    prepared = subprocess.run(version.command("prepare"), env=env, cwd=version.code).returncode
    if prepared:
        return prepared if prepared > 0 else 128 - prepared
    if supervisor.stopping:
        return 0
    if args:
        try:
            os.execvpe(args[0], args, env)
        except OSError as error:
            print(f"launcher: can't run {args[0]}: {error.strerror}", file=sys.stderr)
            return 127
    return supervisor.run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
