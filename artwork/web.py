"""The web's logo, built from artwork/mark.svg: the favicon (sanjuro/static/favicon.svg) and the mark beside the name
in the top bar, sign-in and error pages (sanjuro/templates/_brand_mark.html, which the brand_mark macro includes).
Both are the mark on the red tile, its corners rounded 21 of 100 as before.

Run by bin/render-artwork; tests/test_artwork.py checks the files match the mark. Standard library only.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARK = ROOT / "artwork" / "mark.svg"
FAVICON = ROOT / "sanjuro" / "static" / "favicon.svg"
BRAND = ROOT / "sanjuro" / "templates" / "_brand_mark.html"
RED = "#d6403a"


def _inner(source, prefix):
    """What the mark draws, without its <svg> wrapper or comments, its ids given `prefix` so they stay unique on a
    page, whitespace between tags dropped."""
    body = re.search(r"<svg\b[^>]*>(.*)</svg>", source, re.S).group(1)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = re.sub(r">\s+<", "><", body.strip())
    ids = re.findall(r'\bid="([^"]+)"', body)
    for name in ids:
        body = body.replace(f'id="{name}"', f'id="{prefix}{name}"').replace(f"url(#{name})", f"url(#{prefix}{name})")
    return body


def favicon(source):
    mark = _inner(source, "mark-")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
        "<!-- Built from artwork/mark.svg by bin/render-artwork: change the mark there, not here. -->"
        '<clipPath id="tile"><rect width="100" height="100" rx="21"/></clipPath>'
        f'<g clip-path="url(#tile)"><rect width="100" height="100" fill="{RED}"/>{mark}</g></svg>\n'
    )


def brand(source):
    """The top bar's mark: the tile and the letter take their colours from CSS (`.brand-mark .tile`, `.letter`)."""
    mark = _inner(source, "brand-").replace('fill="#fff"', 'class="letter"')
    return (
        "{#- Built from artwork/mark.svg by bin/render-artwork: change the mark there, not here. -#}\n"
        '<svg class="brand-mark" viewBox="0 0 100 100" aria-hidden="true">'
        '<clipPath id="brand-tile"><rect width="100" height="100" rx="21"/></clipPath>'
        f'<g clip-path="url(#brand-tile)"><rect class="tile" width="100" height="100"/>{mark}</g></svg>'
    )


def render():
    source = MARK.read_text()
    FAVICON.write_text(favicon(source))
    BRAND.write_text(brand(source))
    for path in (FAVICON, BRAND):
        print(f"  {path.relative_to(ROOT)}")


if __name__ == "__main__":
    sys.exit(render())
