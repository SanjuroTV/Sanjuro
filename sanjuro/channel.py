"""Messages between processes: to background work, which in the container runs in a process of its own
(`background.run`; docs/plans/2026-12-19-14-07-55-background-process.md), and to the web server, from `flask` commands
and the web process's own changes (docs/plans/2026-12-20-19-14-07-outage.md).

| Message | Says | To | Sent with | Handled in |
|---|---|---|---|---|
| `played` | something is playing | background | `tell` | `activity` |
| `wake` | a service should take its next turn now | background | `tell` | `background` |
| `stuck` | which services have been on one turn too long? | background | `ask` | `background` |
| `problems` | what went wrong in plugins lately? | background | `ask` | `plugin_host.problems` |
| `clear` | forget a plugin's | background | `tell` | `plugin_host.problems` |
| `run` | start this run, already claimed | background | `ask` | `runs` |
| `outage` | read whether there's an outage again | background, server | `tell`, `tell_server` | `outage` |
| `plugins` | what's installed changed | server | `tell_server` | `plugin_host.state` |
| `loaded` | which plugins, in which versions, have you loaded? | background | `ask` | `plugin_host.reload` |
| `libraries` | whose Python packages are being downloaded, or couldn't be? | background | `ask` | `plugin_host.libraries` |
| `zone` | the system's time zone changed | background | `tell` | `helper` |
| `reload` | load the plugins' code again | background, server | `ask`, `ask_server` | `plugin_host.reload` |

To background work: with `BACKGROUND_APART` (the container) a message goes over a Unix socket in the data folder that
only the server's user can open: one connection each, JSON both ways. Without it (`bin/dev`, tests, the background
process itself, or `SANJURO_BACKGROUND=web`) it's a call here (`here`).

To the server: the web server listens on a socket of its own, from its start under gunicorn and from its first request
elsewhere (`serve`; not in tests). In it, a
message is a call here; elsewhere (a `flask` command, the background process) it goes over that socket, and is dropped
when no server is listening. Each socket answers only the messages registered for it (`handles(name, at=...)`).

- `tell` never waits for the other side: video requests use it, and they mustn't slow down because background work is
  busy. When nobody's there it's dropped; every service looks for itself sooner or later.
- `ask` waits up to `LIMIT_S`, then raises `Unavailable` (`Failed` when it was answered with an error).

What's sent is never logged: an encrypted backup's password travels in `run`.
"""

import json
import os
import socket
import time
from pathlib import Path

from flask import current_app

LIMIT_S = 1.0
# How long `tell` may take to hand its message to the system. It doesn't wait for anyone to read it.
TELL_S = 0.1
SOCKET = "background.sock"
SERVER_SOCKET = "server.sock"
BACKGROUND, SERVER = "background", "server"
# After failing to take a connection (too many open files, say).
RETRY_S = 1.0

# {(where, name): function}
_handlers = {}


class Unavailable(Exception):
    """Background work didn't answer: its process is starting, or too busy."""


class NotRunning(Unavailable):
    """Its process isn't there, so nothing was sent."""


class Failed(Unavailable):
    """It answered, but couldn't do what was asked. Its log has the details."""


def handles(name, at=BACKGROUND):
    """Register the function that handles a message sent to `at` (`BACKGROUND` or `SERVER`), called with what was sent
    as keywords."""

    def register(fn):
        _handlers[(at, name)] = fn
        return fn

    return register


def tell(name, /, **message):
    """Send a message without waiting. Dropped when background work isn't there."""
    if not _apart():
        here(name, **message)
        return
    _hand_over(_path(current_app), name, message)


def tell_server(name, /, **message):
    """Send a message to the web server without waiting. Dropped when no server is listening: it reads what it keeps
    as it starts."""
    if serving():
        here(name, _at=SERVER, **message)
        return
    _hand_over(_server_path(current_app), name, message)


def ask_server(name, /, **message):
    """Send the web server a message and return its answer. Raises `Unavailable`, also when none is running."""
    if serving():
        return here(name, _at=SERVER, **message)
    return _asked(_server_path(current_app), name, message, "The server")


def serving(app=None):
    """Whether this process is the web server: it has opened its socket (`serve`)."""
    return bool((app or current_app).extensions.get(SERVING))


def _hand_over(path, name, message):
    try:
        with _connect(path, TELL_S) as sock:
            sock.sendall(_packed(name, message, False))
    except OSError:
        pass


def ask(name, /, **message):
    """Send a message and return the answer. Raises `Unavailable`."""
    if not _apart():
        return here(name, **message)
    return _asked(_path(current_app), name, message, "Background work")


def _asked(path, name, message, who):
    try:
        with _connect(path, LIMIT_S) as sock:
            sock.sendall(_packed(name, message, True))
            sock.shutdown(socket.SHUT_WR)
            found = json.loads(_read(sock, time.monotonic() + LIMIT_S))
    except (OSError, ValueError) as error:
        kind = NotRunning if isinstance(error, (ConnectionRefusedError, FileNotFoundError)) else Unavailable
        raise kind(f"{who} didn't answer {name} ({type(error).__name__}).") from None
    if "error" in found:
        raise Failed(f"{who} failed on {name} ({found['error']}).")
    return found["answer"]


def _apart():
    return bool(current_app) and bool(current_app.config.get("BACKGROUND_APART"))


def here(name, /, _at=BACKGROUND, **message):
    """Handle a message in this process. Passed through JSON here too, so nothing that can't leave the process (a function, a session) slips in."""
    return _plain(_handlers[(_at, name)](**_plain(message)))


def _plain(value):
    return json.loads(json.dumps(value))


def _packed(name, message, answer):
    return json.dumps({"name": name, "message": message, "answer": answer}).encode()


def _path(app):
    return app.config.get("BACKGROUND_SOCKET") or str(Path(app.config["DATA_DIR"]) / SOCKET)


def _server_path(app):
    return app.config.get("SERVER_SOCKET") or str(Path(app.config["DATA_DIR"]) / SERVER_SOCKET)


def _connect(path, limit_s):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(limit_s)
    try:
        sock.connect(path)
    except BaseException:
        sock.close()
        raise
    return sock


def _read(sock, until):
    """All that's sent, by `until`, however slowly it comes."""
    parts = []
    while True:
        left = until - time.monotonic()
        if left <= 0:
            raise TimeoutError
        sock.settimeout(left)
        part = sock.recv(65536)
        if not part:
            return b"".join(parts)
        parts.append(part)


SERVING = "sanjuro.serving"


def serve(app):
    """Have the web server listen on its socket, so `flask` commands can tell it of changes: at once under gunicorn, whose
    worker makes the app, and from its first request elsewhere, where a `flask` command makes one too.
    Not in tests, which call the handlers themselves. Gunicorn has one worker; a new one takes the socket over."""
    import threading

    lock = threading.Lock()

    tried = []

    def first():
        if tried or app.testing:
            return
        with lock:
            if tried:
                return
            tried.append(True)
            from .background import start_thread

            try:
                answer = listen(app, SERVER)
            except OSError as error:
                # Pages work without it: `flask` commands' changes are then seen when the server next starts.
                app.logger.warning("The server can't listen on %s (%s): flask commands can't reach it", _server_path(app), error)
                return
            app.extensions[SERVING] = True
            start_thread(app, "server channel", answer)

    app.before_request(first)
    if under_gunicorn():
        first()


def under_gunicorn():
    """Whether this process is one of gunicorn's, which it says in its environment."""
    return os.environ.get("SERVER_SOFTWARE", "").startswith("gunicorn/")


def listen(app, at=BACKGROUND):
    """Open a socket: the background process's, or the server's. Returns the function that answers messages, for a
    thread. Messages wait in the socket's queue until it's called, so what's read between the two isn't missed."""
    path = _path(app) if at == BACKGROUND else _server_path(app)
    Path(path).unlink(missing_ok=True)  # left by a process that was killed
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    before = os.umask(0o177)
    try:
        server.bind(path)
    finally:
        os.umask(before)
    server.listen(128)

    def answer():
        while True:
            # Nothing may end this: the process would go on, hearing nothing, and no one would start it again.
            try:
                conn, _address = server.accept()
                with conn:
                    _answer(app, conn, at)
            except Exception:  # noqa: BLE001  (logged; it goes on listening)
                app.logger.exception("Background work couldn't take a message")
                time.sleep(RETRY_S)

    return answer


def _answer(app, conn, at=BACKGROUND):
    try:
        request = json.loads(_read(conn, time.monotonic() + LIMIT_S))
        name, wanted = request["name"], request["answer"]
        if (at, name) not in _handlers:
            return  # not one this socket answers
    except (OSError, ValueError, KeyError, TypeError):
        return  # cut off, or not one of ours
    with app.app_context():
        try:
            found = {"answer": here(name, _at=at, **request["message"])}
        except Exception as error:  # noqa: BLE001  (logged; the next message is answered)
            app.logger.exception("The message %s failed", name)
            found = {"error": type(error).__name__}
    if wanted:
        conn.settimeout(LIMIT_S)
        try:
            conn.sendall(json.dumps(found).encode())
        except OSError:
            pass  # it stopped waiting
