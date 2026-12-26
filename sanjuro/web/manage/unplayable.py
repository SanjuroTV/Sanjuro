"""Files a browser can't play, and why."""

from flask import render_template
from sqlalchemy import select

from ...db import get_db
from ...library import lists
from ...models import MediaFile
from ..common import editor_required, fragment_page, fragment_response, manage_bp, page_of, wants_fragment


@manage_bp.get("/library/unplayable")
@editor_required
def unplayable():
    db = get_db()
    listing = lists.unplayable()
    page = fragment_page(db, listing) if wants_fragment() else page_of(db, listing)
    files = {f.id: f for f in db.scalars(select(MediaFile).where(MediaFile.id.in_([r[0] for r in page.rows])))}
    found = [files[r[0]] for r in page.rows]
    if wants_fragment():
        return fragment_response(render_template("manage/_unplayable_rows.html", files=found), page)
    return render_template("manage/unplayable.html", page=page, files=found)
