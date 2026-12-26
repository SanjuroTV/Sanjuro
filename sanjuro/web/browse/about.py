"""About Sanjuro: its version and license, and the licenses of what it and the installed plugins use. For everyone
signed in, whatever their role, with or without a profile picked. A license is fetched into its row when it's opened
(licenses.js); without script the row links to it, and the groups are links (`?show=`).

Reads nothing from the database (`web/pages/about.py`).
"""

import re
from functools import wraps

from flask import Response, abort, g, render_template, request

from ...auth.permissions import deny
from ..common import browse_bp, wants_fragment
from ..pages import about as data

# A license longer than this isn't put in its row (ONNX Runtime's notices are 330 KB): the row links to it.
LONGEST = 40_000
# A line that starts something of its own, inside a paragraph: a copyright, a bullet, a clause's number.
OWN_LINE = re.compile(r"\s*(?:copyright\b|\(c\)|©|[*•-]\s|\(?\w{1,2}[.)]\s)", re.I)
RULE = re.compile(r"[-=_*]{4,}")


def signed_in(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.principal.is_authenticated:
            return deny()
        return view(*args, **kwargs)

    return wrapped


def paragraphs(text):
    """A license's text as paragraphs: files are wrapped at about 75 characters, which breaks badly on a phone, so
    a paragraph's lines are joined, but for those that start something."""
    found = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = []
        for line in block.splitlines():
            if RULE.fullmatch(line.strip()):
                lines.append("")  # what follows it starts anew
            elif lines and lines[-1] and not OWN_LINE.match(line):
                lines[-1] += " " + line.strip()
            else:
                lines.append(line.strip())
        found += filter(None, lines)
    return found


@browse_bp.get("/about")
@signed_in
def about():
    return render_template("browse/about.html", about=data.about())


@browse_bp.get("/about/license")
@signed_in
def own_license():
    return render_template("browse/license.html", text=data.own_license()["text"], paragraphs=paragraphs)


@browse_bp.get("/about/core-licenses")
@signed_in
def core_licenses():
    found = data.core_licenses()
    keys = {f["key"] for f in found["families"]}
    show = request.args.get("show")
    return render_template(
        "browse/core_licenses.html", families=found["families"], software=found["software"],
        show=show if show in keys else None
    )  # fmt: skip


@browse_bp.get("/about/plugin-licenses")
@signed_in
def plugin_licenses():
    return render_template("browse/plugin_licenses.html", plugins=data.plugin_licenses()["plugins"])


@browse_bp.get("/about/license-text/<owner>")
@browse_bp.get("/about/license-text/<owner>/<key>")
@signed_in
def license_text(owner, key=None):
    """One license as it came, in plain text; or, for the row it opens in (`X-Fragment`), as paragraphs."""
    found = data.license_text(owner, key)
    if found is None:
        abort(404)
    if wants_fragment():
        return render_template(
            "browse/_license_text.html", found=found, paragraphs=paragraphs, longest=LONGEST, address=request.path
        )
    return Response(found["text"] or "It came without a copy of its license.", mimetype="text/plain")
