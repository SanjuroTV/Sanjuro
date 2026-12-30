"""Runs the web server, and background work beside it where it has a process of its own.

- Background work that ends is started again, after a second at first and up to a minute when it keeps failing. (It ends
  by itself, without an error, to load plugins again.) What it had running (ffmpeg, a plugin's programs) is killed first, so the new one doesn't work beside it. The web server isn't touched.
- When the web server ends, so does this, with its exit code, and Docker (or whatever runs the launcher) starts it again.
- On SIGTERM (`docker stop`) both are asked to stop, and killed after GRACE_S; Docker itself waits 10 seconds.
"""

import os
import select
import signal
import subprocess
import time

from version import say

GRACE_S = 8
FIRST_WAIT_S = 1
LONGEST_WAIT_S = 60
# Background work that ran this long was well: the wait starts from the first again.
WELL_AFTER_S = 60


class Supervisor:
    def __init__(self):
        """From here on, a signal to stop is noted (`stopping`)."""
        self.commands, self.env, self.cwd = {}, None, None
        self.pids = {}  # name: pid, while it runs
        self.codes = {}  # name: how it last ended
        self.stopping = False
        # Signals interrupt `wait` through this pipe.
        self.woken, waker = os.pipe()
        for fd in (self.woken, waker):
            os.set_blocking(fd, False)
        signal.set_wakeup_fd(waker, warn_on_full_buffer=False)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, self._stop)

    def _stop(self, *_):
        self.stopping = True

    def start(self, name):
        """Each in a session, so a process group, of its own: all it started can be killed with it."""
        try:
            child = subprocess.Popen(self.commands[name], env=self.env, cwd=self.cwd, start_new_session=True)
        except OSError as error:
            say(f"can't start {name}: {error}")
            self.codes[name] = 127
            return
        child.returncode = 0  # it's waited for here, not by subprocess
        self.pids[name] = child.pid

    def wait(self, timeout):
        """Sleep until a signal or the timeout, then collect whatever has ended (orphans too: this is process 1)."""
        select.select([self.woken], [], [], timeout)
        try:
            os.read(self.woken, 4096)
        except BlockingIOError:
            pass
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            for name, known in list(self.pids.items()):
                if known == pid:
                    del self.pids[name]
                    self.codes[name] = os.waitstatus_to_exitcode(status)
                    self.kill_group(pid)

    def kill_group(self, pid):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # nothing left in it

    def run(self, web, background=None, *, env=None, cwd=None):
        """Run them until stopped, given their commands, and the environment and the folder they start in. Without `background`,
        there's only the web server."""
        self.commands = {"web": web} if background is None else {"web": web, "background": background}
        self.env, self.cwd = env, cwd
        for name in self.commands:
            self.start(name)
        started, wait_s, again_at = time.monotonic(), FIRST_WAIT_S, None
        while not self.stopping and "web" in self.pids:
            now = time.monotonic()
            if "background" in self.commands and "background" not in self.pids:
                if again_at is None:
                    if now - started >= WELL_AFTER_S or self.codes["background"] == 0:
                        wait_s = FIRST_WAIT_S
                    say(f"background work ended ({self.codes['background']}); starting it again in {wait_s} s")
                    again_at, wait_s = now + wait_s, min(wait_s * 2, LONGEST_WAIT_S)
                if now >= again_at:
                    started, again_at = now, None
                    self.start("background")
                    continue
            self.wait(None if again_at is None else max(0, again_at - now))
        asked = self.stopping
        self.finish()
        if asked:
            return 0
        code = self.codes["web"]
        say(f"the web server ended ({code})")
        return code if code >= 0 else 128 - code

    def finish(self):
        for pid in self.pids.values():
            os.kill(pid, signal.SIGTERM)
        until = time.monotonic() + GRACE_S
        while self.pids and time.monotonic() < until:
            self.wait(max(0, until - time.monotonic()))
        for pid in self.pids.values():
            self.kill_group(pid)
