"""The launcher: installs Sanjuro on a new server, starts it and keeps it running
(docs/plans/2026-12-29-01-10-56-releases-and-updates.md). In Docker it's the container's main process.

    python -I <this folder>                 install Sanjuro if there's none, prepare the database, then run Sanjuro until stopped
    python -I <this folder> COMMAND …       prepare the database, then run a command instead, as Sanjuro's processes run
    python -I <this folder> --flask …       a `flask` command beside the Sanjuro that's running: nothing's prepared
    python -I <this folder> --healthy       whether what answers is Sanjuro, or the launcher while it's busy: the image's health check

It uses only Python's standard library and pip, and nothing of Sanjuro's, which it only starts (`version`): it stays small, and nothing
there can take it down.

- `SANJURO_CODE`: a build of one's own, which always runs when Sanjuro's code is there (`store`).
- `SANJURO_VERSION`: the release to install on a new server, in place of the newest.
- `SANJURO_RELEASES`, `SANJURO_PACKAGE_INDEX`: where releases and packages are, to try a release before it's published.
"""

import os
import subprocess
import sys
import urllib.error
import urllib.request

import page
import problems
from installing import START, Installing
from store import Store
from supervisor import Supervisor
from version import OTHER_DATA, say


def main(args):
    if args == ["--healthy"]:
        return healthy()
    store = Store()
    version = store.chosen()
    ready = version is not None and version.whole()
    if args and not ready:
        say("Sanjuro isn't installed yet. Start it first, and wait until it's there")
        return 1
    if args[:1] == ["--flask"]:
        os.execve(sys.executable, [sys.executable, "-P", "-m", "flask", *args[1:]], version.environment())
    # Made first, so a signal to stop counts from now on. A migration isn't cut off by one: it finishes if it can.
    supervisor, shown = Supervisor(), None
    if not ready:
        work = Installing(store)
        shown = page.Page(work)
        work.start()
        version = work.wait(lambda: supervisor.stopping)
        if version is None:
            return 0
        work.step = START
    env = version.environment()
    prepared = subprocess.run(version.command("prepare"), env=env, cwd=version.code).returncode
    if prepared == OTHER_DATA and not args and not supervisor.stopping:
        # Starting again wouldn't help, so it says what's wrong until someone stops it.
        if shown is not None:
            shown.close()
        shown = page.Page(page.Stuck(problems.DATA))
        while not supervisor.stopping:
            supervisor.wait(None)
        return prepared
    if prepared:
        return prepared if prepared > 0 else 128 - prepared
    if supervisor.stopping:
        return 0
    if args:
        try:
            os.execvpe(args[0], args, env)
        except OSError as error:
            say(f"can't run {args[0]}: {error.strerror}")
            return 127
    if shown is not None:
        shown.close()
    # `web` puts background work in the web server's process, so there's only that one.
    apart = (env.get("SANJURO_BACKGROUND") or "process").strip().lower() != "web"
    env["SANJURO_BACKGROUND"] = "process" if apart else "web"
    return supervisor.run(version.command("web"), version.command("background") if apart else None, env=env, cwd=version.code)


def healthy():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{page.port()}/login", timeout=4):
            return 0
    except urllib.error.HTTPError as error:
        return 0 if error.headers.get(page.HEADER) == "busy" else 1
    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
