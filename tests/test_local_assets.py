"""Pages load nothing from the internet: fonts, stylesheets, scripts, images and icons are served by Sanjuro itself.

A server on a LAN without internet must work as well as with it; a stylesheet from elsewhere blocks every page
until its lookup fails. See `.cursor/rules/local-assets.mdc`. Plain links someone clicks (`<a href>`) are fine.
"""

import re
from pathlib import Path

import sanjuro

ROOT = Path(sanjuro.__file__).parent
EXTERNAL = r"""\s*["']?\s*(?:https?:)?//"""
# XML namespaces are names, not addresses: nothing is fetched from them.
NAMESPACE = re.compile(r"https?://www\.w3\.org/[\w/.]+")

IN_TEMPLATES = [
    re.compile(r"\b(?:src|srcset|poster|data|action|formaction|background)\s*=" + EXTERNAL, re.I),
    re.compile(r"<link\b[^>]*\bhref\s*=" + EXTERNAL, re.I),
]
IN_CSS = [re.compile(r"url\(" + EXTERNAL, re.I), re.compile(r"@import\s+(?:url\()?" + EXTERNAL, re.I)]
IN_JS = [re.compile(r"""["'`](?:https?:)?//[\w-]""")]


def _hits(paths, patterns):
    found = []
    for path in paths:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            line = NAMESPACE.sub("", line)
            if any(p.search(line) for p in patterns):
                found.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()[:120]}")
    return found


def test_templates_load_nothing_from_the_internet():
    templates = sorted((ROOT / "templates").rglob("*.html"))
    assert _hits(templates, IN_TEMPLATES + IN_CSS) == []


def test_stylesheets_load_nothing_from_the_internet():
    assert _hits(sorted((ROOT / "static").rglob("*.css")), IN_CSS) == []


def test_scripts_load_nothing_from_the_internet():
    assert _hits(sorted((ROOT / "static").rglob("*.js")), IN_JS) == []


def test_the_checks_catch_what_they_should():
    """The patterns above find the forms we've used before, and leave plain links alone."""
    bad_html = [
        '<link href="https://fonts.googleapis.com/css2?family=X" rel="stylesheet">',
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>',
        '<script src="//cdn.example.net/x.js"></script>',
        "<img src='https://example.net/a.png'>",
    ]
    good_html = ['<a href="https://www.imdb.com/title/tt0056443/">IMDb</a>', '<img src="{{ url_for(\'static\', filename=\'a.png\') }}">']
    assert all(any(p.search(s) for p in IN_TEMPLATES) for s in bad_html)
    assert not any(p.search(s) for p in IN_TEMPLATES for s in good_html)
    assert any(p.search('@import url("https://x.example/a.css");') for p in IN_CSS)
    assert any(p.search("background: url(https://x.example/a.svg)") for p in IN_CSS)
    assert not any(p.search(NAMESPACE.sub("", "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'\")")) for p in IN_CSS)
    assert any(p.search('fetch("https://api.example.net/x")') for p in IN_JS)
    assert not any(p.search(NAMESPACE.sub("", 'document.createElementNS("http://www.w3.org/2000/svg", "svg")')) for p in IN_JS)
