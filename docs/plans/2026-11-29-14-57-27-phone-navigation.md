# Navigation on phones and tablets

On a phone the top bar had no section links (they hid below 900 px), so Movies, Series and My List were reached
only through Home's row headings and Collections not at all. The search box was squeezed to a few letters, the
day/night switch took room beside it, and Home's rows stacked one card per line. Tablets in portrait lost the
links too. On every size the top bar had more room right of the account button than left of the logo.
Status: **built**.

## Decisions

- **Maintainer (2026-11-29): go ahead**, from the comps in the mobile canvas (P1–P3, T1–T2, D1).
- **Phones (760 px and below): a bar of sections along the bottom**: Home, Movies, Series, My List (for those who
  can make collections) and Collections, the current one in red. It's fixed, above the page; the page keeps room
  for it, and toasts sit above it. The top bar keeps the logo, a search button and the avatar (no name or chevron).
- **Tablets (761–1020 px): the section links stay in the top bar** (they used to hide below 900 px). The
  account button shows just the avatar and chevron.
- **Up to 1020 px the search box folds into a search button.** Pressed, the box opens across the whole bar with
  a back arrow (the rest of the bar hides), and the suggestions drop below as before. Escape or the arrow closes
  it. Without script the button is a link to the search page. The box's text is 16 px there, so iOS doesn't zoom.
- **The day/night switch moves into the account menu as Appearance: System, Light, Dark**, on every size.
  System forgets the choice (`POST /theme` with `system` deletes the cookie), so the page follows the device again,
  and follows it live while open. Without script it's a plain form.
- **The top bar's right edge matches its left.** The account button's pill reaches into the margin, and the
  `<details>` no longer puts a gap after it (its closed contents kept a box).
- **Home's rows scroll sideways on a phone**, two and a bit cards showing, like the sideways rows elsewhere,
  which show as many there. The rows' arrow buttons hide on phones (swipe instead).
- **The Library editor bar moves into the account menu** (on every size), under a "Library editor" heading:
  Arrange rows for the page you're on (Home, Movies or Series, which set `editor_page`; elsewhere it's left out)
  and Library collections. On a phone the bar took two lines above the content.

## Sizes

- Phone: bottom bar; top bar is logo, search button, avatar; rows sideways.
- Tablet portrait and landscape up to 1020 px: links in the top bar, search button, avatar and chevron.
- Over 1020 px: as before, with the search box, the name in the account button, and no day/night switch.
- Checked in headless Chrome at 402, 834 and 1440 px, light and dark, with the menu and search open; the logo's
  and the avatar's margins measure the same (16, 33, 58 px), and nothing scrolls sideways.

## Tasks

- [x] `layout.html`: the search button and the box's back arrow, Appearance in the account menu, the tab bar.
- [x] `set_theme` accepts `system`; `theme.js` handles all three and follows the device while on System.
- [x] `site.js`: opening and closing the folded search box.
- [x] Styles in `app.css`; the day/night switch's styles and the old hide rules removed.
- [x] Tests: System clears the choice and is marked; the tab bar lists the sections and marks the current one.
- [x] The editor bar's items in the account menu; the bar, its macro and styles removed; a test that editors see
  Arrange rows for the page they're on and others see neither.

## Table scans and approvals

None. No queries were added or changed.
