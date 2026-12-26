#!/usr/bin/env python3
"""Print an MP4/MOV file's box (atom) layout: where `moov` and `mdat` sit, each track's id and handler, and any
`tref`/`chap` references (a reference to a track that doesn't exist is worth knowing about). Standard library only.

    python3 mp4-atoms.py movie.mp4 [more.mp4 ...]
"""

import struct
import sys

CONTAINERS = {"moov", "trak", "mdia", "minf", "stbl", "tref", "udta", "edts", "dinf", "moof", "traf", "mvex"}
QUIET = {"stsz", "stco", "co64", "stts", "stss", "stsc", "ctts", "sdtp", "sgpd", "sbgp"}


def walk(f, start, end, depth, out):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        kind = kind.decode("latin1")
        header = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header:
            out.append(f"{'  ' * depth}! bad box size {size} at {pos}")
            return
        if kind not in QUIET:
            line = f"{'  ' * depth}{kind} @{pos} size={size}"
            if kind == "tkhd":
                f.seek(pos + 8)
                version = f.read(1)[0]
                f.seek(pos + 8 + (20 if version == 1 else 12))
                line += f" track_id={struct.unpack('>I', f.read(4))[0]}"
            elif kind == "hdlr":
                f.seek(pos + 16)
                line += f" handler={f.read(4).decode('latin1')}"
            elif kind in ("chap", "sync", "hint", "subt", "forc") and depth > 0:
                f.seek(pos + header)
                count = (size - header) // 4
                line += f" -> tracks {list(struct.unpack(f'>{count}I', f.read(count * 4)))}"
            out.append(line)
        if kind in CONTAINERS:
            walk(f, pos + header, pos + size, depth + 1, out)
        pos += size


for name in sys.argv[1:] or sys.exit(__doc__):
    lines = []
    with open(name, "rb") as f:
        f.seek(0, 2)
        walk(f, 0, f.tell(), 0, lines)
    print(f"== {name}")
    print("\n".join(lines))
