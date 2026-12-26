#!/usr/bin/env python3
"""A throwaway test server for debugging on someone's device (see ../SKILL.md).

Serves the files in --dir with Range support (media players need it), prints `GET /log?...` beacons from the
test page, and writes its process id to serve.pid in --dir. Standard library only.

    python3 serve-variants.py --dir . --port 8099 > serve.log 2>&1 &
    kill "$(cat serve.pid)"
"""

import argparse
import mimetypes
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

mimetypes.add_type("text/vtt", ".vtt")
mimetypes.add_type("video/mp4", ".m4v")


def make_handler(root):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # one line per request, with the Range asked for
            rng = self.headers.get("Range", "-")
            sys.stdout.write(f"{time.strftime('%H:%M:%S')} {self.client_address[0]} {fmt % args} range={rng}\n")
            sys.stdout.flush()

        def do_GET(self):
            parts = urlsplit(self.path)
            if parts.path == "/log":
                print(f"LOG {time.strftime('%H:%M:%S')} {unquote(parts.query)}", flush=True)
                self.send_response(204)
                self.end_headers()
                return
            name = "index.html" if parts.path == "/" else unquote(parts.path.lstrip("/"))
            path = os.path.realpath(os.path.join(root, name))
            if not path.startswith(root + os.sep) or not os.path.isfile(path):
                self.send_error(404)
                return
            size = os.path.getsize(path)
            kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = f.read(min(left, 1 << 16))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default=".", help="folder to serve (index.html is the page)")
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    root = os.path.realpath(args.dir)
    with open(os.path.join(root, "serve.pid"), "w") as f:
        f.write(str(os.getpid()))
    print(f"Serving {root} on port {args.port}", flush=True)
    ThreadingHTTPServer(("", args.port), make_handler(root)).serve_forever()


if __name__ == "__main__":
    main()
