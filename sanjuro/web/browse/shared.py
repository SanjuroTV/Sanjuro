"""What several browse pages share: the order choices, a page's visible rows, and a paged list of videos."""

from flask import abort, render_template

from ...library.paging import ORDERS, Page
from ..pages.rows import SHELF_ROW, shown_rows, visible_rows  # noqa: F401  (re-exported for the pages that use them)
from ..common import fragment_page, fragment_response, page_of, wants_fragment
from ..pages.movies import video_cards


RULE_ROWS = 6
COPY_PAGE = 500


def orders():
    return [(o.name, o.label) for o in ORDERS.values()]


def video_list(db, listing, count, context=None, posters=False, **template_args):
    """A page of `library/videos.html` that loads its next page on scroll (pager.js).

    `listing` is None for an empty list. `count` is called only for the full page: a fragment request
    returns just the next page's cards. `posters`: a list of movies alone, which may show posters.
    """
    if wants_fragment():
        if listing is None:
            abort(404)
        page = fragment_page(db, listing)
        return fragment_response(
            render_template("browse/_video_cards.html", cards=video_cards(db, page, posters), context=context), page
        )
    if listing is None:
        page, found, count = Page(rows=[], next_cursor=None, prev_cursor=None), [], 0
    else:
        page = page_of(db, listing)
        found = video_cards(db, page, posters)
        count = count()
    return render_template(
        "browse/videos.html", page=page, cards=found, count=count, context=context, **template_args
    )
