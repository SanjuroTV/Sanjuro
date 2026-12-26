# Profiles in the account menu, and the theme as a preference

The account menu lists the account's profiles, to switch in one click, and the theme moves from the menu to the
Preferences page, where it follows the profile. Status: **built**.

## Decisions (maintainer, 2026-12-19)

- **The active profile first, the others below it.** The menu's first line stays the profile watching, with its
  gear. Below it, the account's other profiles in the order they were made.
- **Select Profile becomes Manage profiles**, and opens `/profiles/manage`.
- **Nothing else about switching changes.** A row posts to the same route as a tile on Who's watching?, and comes
  back to the page it was on. That screen, and Account settings' Select Profile, stay.
- **The theme follows the profile**, on every device, instead of being each browser's.
- **Appearance is the last card on Preferences.**
- The page's note loses "Picking a language in the player is for that video only." The player still works that way.

## Design

- **Menu:** without `profile.manage` there's no Manage profiles (the page would only send them to the picker), but
  the other profiles are still listed.
- **Preference:** `core.theme`, `system` (the default), `light` or `dark`. It's the first of a new kind, `choice`:
  one of the preference's `choices`. Plugins can declare them too. Up to three choices show as radios side by side,
  more as a select.
- **Drawing pages:** `page_theme()` (`web/theme.py`) gives `base.html` the profile's theme, so it's right from the
  first paint. On System the page follows the device, as before.
- **Pages without a profile** (signing in, Who's watching?): the `theme` cookie, now only a copy of the last theme
  shown in this browser.
- `POST /theme` is gone: the page's form saves the theme like any other preference.
- **Choices made before this** lived in each browser and can't be tied to a profile: every profile starts on System.

## Layout

- **Phones:** the same menu, every row at least 44 px tall on touch screens; on Preferences the choices drop under
  the label, full width.
- **Tablets and desktops:** the choices sit beside the label, 300 px wide, as a select does.

## Table scans and approvals

- None. Every page drawn for a profile reads its preferences once, `profile_prefs WHERE profile_id = ?` (the
  primary key's leading column); pages with cards and the watch page already did.
- The menu reads the account's profiles, a range of `ix_profiles_account` (at most five), in place of their count.

## Tasks

- [x] `choice` preferences and `core.theme`; the Appearance card.
- [x] `web/theme.py`; `POST /theme` removed; `theme.js` follows the page's radios.
- [x] The menu: other profiles, Manage profiles; Appearance removed.
- [x] `docs/api.md`, `docs/plugins.md`.
- [x] Tests: the menu's order and permissions; the theme by profile, across devices, refused values, signed out.
