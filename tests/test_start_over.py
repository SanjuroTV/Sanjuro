"""Start over: the watch page opened partway through, the series page's ⋯ menu, and a started card's ⋮."""

import html
import re

from sqlalchemy import select

from sanjuro.db import get_db
from sanjuro.models import Video

from .test_library_web import ids, library, ref, wire  # noqa: F401  (the fixture)


def data_start(page):
    return re.search(r'data-start="([^"]*)"', page).group(1)


def test_the_watch_page_offers_start_over_when_it_resumes(library):
    v = ids(library)["Ikiru"]
    fresh = library.bob.get(f"/watch/{v}").data.decode()
    assert data_start(fresh) == "0" and "data-start-over" not in fresh

    library.bob.post(f"/watch/{v}/progress", data={"position": "2052"})
    page = library.bob.get(f"/watch/{v}").data.decode()
    assert data_start(page) == "2052.0"
    # No overlay on the picture (|< starts over there); Start over is in the ⋯ menu under the player.
    assert "data-vp-resumed" not in page and "data-start-over" in page

    again = library.bob.get(f"/watch/{v}?from=start").data.decode()
    assert data_start(again) == "0" and "data-start-over" not in again


def test_start_over_keeps_the_context(library):
    show = wire(library)
    with library.app_context():
        first = get_db().scalar(select(Video.id).where(Video.series_id == show).order_by(Video.season_no, Video.episode_no))
    episode = ref(library, "video", first)
    library.bob.post(f"/watch/{episode}/progress", data={"position": "40"})
    page = html.unescape(library.bob.get(f"/watch/{episode}?in=series:{show}").data.decode())
    assert f'href="/watch/{episode}?in=series:{show}&from=start"' in page


def _more_menu(page):
    start = page.index("data-frame-menu")
    return page[start:page.index("</details>", start)]


def test_the_series_page_has_start_over_only_when_resuming(library):
    show = wire(library)
    with library.app_context():
        rows = get_db().execute(select(Video.id, Video.season_no, Video.episode_no).where(Video.series_id == show)).all()
    episodes = {(r.season_no, r.episode_no): ref(library, "video", r.id) for r in rows}
    first = episodes[(1, 1)]
    library.bob.post(f"/watch/{first}/progress", data={"position": "40"})
    menu = html.unescape(_more_menu(library.bob.get(f"/series/{show}").data.decode()))
    assert "Start S01E01 over" in menu and f'href="/watch/{first}?in=series:{show}&from=start"' in menu
    library.bob.post(f"/watch/{first}/progress", data={"position": "5000"})  # finished: the next one, to Play
    page = library.bob.get(f"/series/{show}").data.decode()
    assert "Up next · S01E02" in page and "over</a>" not in _more_menu(page)


def test_a_started_card_offers_play_from_the_beginning(library):
    v = ids(library)
    library.bob.post(f"/watch/{v['Ikiru']}/progress", data={"position": "600"})
    home = html.unescape(library.bob.get("/").data.decode())
    menu = re.search(rf'href="(/collections/actions\?[^"]*video={v["Ikiru"]}[^"]*)"', home).group(1)
    assert "started=1" in menu
    items = library.bob.get(menu, headers={"X-Fragment": "1"}).data.decode()
    assert "Play from the beginning" in items and f'/watch/{v["Ikiru"]}?from=start' in html.unescape(items)
    # A card with no progress doesn't get it.
    plain = library.bob.get(f"/collections/actions?video={v['Rashomon']}", headers={"X-Fragment": "1"}).data.decode()
    assert "Play from the beginning" not in plain


def test_the_players_sliders_are_not_restored_by_the_browser(library):
    # Firefox's session restore put the seek bar back where it was last dragged and fired `input`, which sent a
    # resumed video back there (player.js also ignores `input` nobody made).
    v = ids(library)["Ikiru"]
    library.bob.post(f"/watch/{v}/progress", data={"position": "2052"})
    page = library.bob.get(f"/watch/{v}").data.decode()
    sliders = re.findall(r'<input class="vp-(?:seek|vol)"[^>]*>', page)
    assert len(sliders) == 2 and all('autocomplete="off"' in s for s in sliders)
