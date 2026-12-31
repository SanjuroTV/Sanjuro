"""A stand-in for the helper that mounts drives (`sanjuro/helper.py`): what it answers, without mounting anything. Tests ask it in their own process.

To look at the pages: `.venv/bin/python -m tests.helper_stand_in /tmp/helper.sock MEDIA_FOLDER`, then `SANJURO_HELPER=/tmp/helper.sock bin/dev run`. The folder
MEDIA_FOLDER becomes a link to the chosen one. Lines typed there change what's connected: `unplug`, `plug`, `low`, `ok`."""

import copy
import json
import os
import socketserver
import sys
import threading
from pathlib import Path

GB = 10**9
MOVIES = {
    "id": "drive:0f0e-0d0c", "name": "Movies", "format": "ext4", "size": 4000 * GB, "usb": True, "problem": None, "at": "/media/Movies", "theirs": False,
    "unclean": False, "only_read": False,
}  # fmt: skip
SHARED = {
    "id": "at:/mnt/shared", "at": "/mnt/shared", "kind": "elsewhere", "name": "", "format": "nfs4", "usb": False, "from": "192.0.2.10:/videos", "size": 8000 * GB,
    "free": 1000 * GB, "read_only": False, "ours": False, "comes_back": False, "unclean": False, "only_read": False,
}  # fmt: skip
UNREADABLE = {**MOVIES, "id": None, "name": "", "size": 500 * GB, "format": "", "problem": "unreadable", "at": None}


class StandIn:
    """`drives`: what's connected and not mounted. `folders`: what's in each place, by place and folder. `fails`: why the next `ask` of a kind fails."""

    def __init__(self, *drives, mounted=(), content=None):
        self.waiting = [copy.deepcopy(d) for d in drives]
        self.mounted = [copy.deepcopy(m) for m in mounted]
        self.tree = {"": ["Films", "Series"], "Films": [], "Series": ["Comedy", "Drama"]}
        self.on_card = ["srv/videos", "home/maya"]
        self.closed = {"home/maya"}
        self.content = Path(content) if content else None
        self.chosen = None
        self.power = "ok"
        self.zone_name = "Etc/UTC"
        self.fails = {}
        self.asked = []
        self.unplugged = []

    def ask(self, question, **given):
        self.asked.append((question, given))
        if question in self.fails:
            return {"ok": False, "why": self.fails[question]}
        try:
            return {"ok": True, **copy.deepcopy(getattr(self, question)(**given))}
        except KeyError as why:
            return {"ok": False, "why": why.args[0]}

    def _place(self, place):
        for each in self.mounted:
            if each["id"] == place:
                return each
        raise KeyError("gone")

    def places(self):
        chosen = None
        if self.chosen:
            place, folder, kept = self.chosen
            here = place == "card" or any(m["id"] == place for m in self.mounted)
            chosen = {**kept, "place": place if here else None, "folder": folder, "available": here}
        return {
            "mounted": self.mounted, "not_mounted": self.waiting, "card": {"id": "card", "kind": "card", "size": 32 * GB, "free": 98 * GB // 10},
            "chosen": chosen, "power": self.power, "zone": self.zone_name, "computer": "Raspberry Pi",
        }  # fmt: skip

    def mount(self, place, read_only):
        for drive in self.waiting:
            if drive["id"] == place:
                self.waiting.remove(drive)
                more = {"kind": "drive", "from": None, "free": drive["size"] * 3 // 10, "ours": not drive["theirs"], "comes_back": True}
                self.mounted.append({**drive, **more, "read_only": read_only or drive["only_read"]})
                return {"place": place}
        self._place(place)["read_only"] = read_only
        return {"place": place}

    def folders(self, place, folder):
        if place == "card":
            if not folder:
                return {"at": "/", "more": False, "folders": [{"name": f"/{f}", "folder": f, "closed": f in self.closed} for f in self.on_card]}
            if folder in self.closed:
                raise KeyError("closed")
            return {"at": f"/{folder}", "more": False, "folders": []}
        at = self._place(place)["at"] + (f"/{folder}" if folder else "")
        if folder in self.closed:
            raise KeyError("closed")
        if folder and folder not in self.tree and folder.rpartition("/")[2] not in self.tree.get(folder.rpartition("/")[0], []):
            raise KeyError("gone")
        inside = [{"name": n, "folder": f"{folder}/{n}" if folder else n, "closed": (f"{folder}/{n}" if folder else n) in self.closed} for n in self.tree.get(folder, [])]
        return {"at": at, "folders": inside, "more": False}

    def use(self, place, folder):
        at = self.folders(place, folder)["at"]
        found = {"kind": "card", "name": None, "usb": None, "size": None, "from": None} if place == "card" else self._place(place)
        self.chosen = (place, folder, {**{k: found[k] for k in ("kind", "name", "usb", "size", "from")}, "at": at})
        return {}

    def zone(self, zone):
        if "/" not in zone:
            raise KeyError("unknown-zone")
        self.zone_name = zone
        return {}

    def unplug(self):
        """The drive goes away, and leaves its folder empty."""
        self.unplugged, self.mounted = self.mounted, []
        if self.content and self.content.is_dir():
            self.content.rename(self.content.with_name(self.content.name + "-away"))
            self.content.mkdir()

    def plug(self):
        self.mounted, self.unplugged = self.unplugged, []
        if self.content:
            self.content.rmdir()
            self.content.with_name(self.content.name + "-away").rename(self.content)


def serve(path, stand_in):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            given = json.loads(self.rfile.readline())
            self.wfile.write(json.dumps(stand_in.ask(given.pop("ask"), **given)).encode() + b"\n")

    if os.path.exists(path):
        os.unlink(path)
    server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    here = StandIn(MOVIES, UNREADABLE, content=sys.argv[2])
    serve(sys.argv[1], here)
    for line in sys.stdin:
        if line.strip() in ("unplug", "plug"):
            getattr(here, line.strip())()
        elif line.strip() in ("low", "ok"):
            here.power = line.strip()
