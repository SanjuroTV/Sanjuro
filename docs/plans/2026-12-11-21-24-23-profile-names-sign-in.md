# Accounts without usernames

An account no longer has a username: it signs in with its email and password, and every account has an email.
Each profile's name is unique across the whole server, and the account is shown by its first profile's name.
Status: **built**.

## Decisions (maintainer, 2026-12-11)

- **An account has no username.** `users.username` goes.
- **Profile names are unique across the server**, not only within an account.
- **Signing in takes an email and a password**, and nothing else. Every account has an email: it's required.
- **Creating an account asks for an email and a password.** A profile name is optional. Without one, the first
  profile is named after the email's user part (`foo` for `foo@host.com`), shown as a preview while the email is
  typed. Names never clash: when `foo` is taken (by `foo@hotmail.com`, say), `foo@gmail.com` has to choose
  another. The server always checks for a clash before it makes the account.
- **The migration assumes every account has an email and no names clash.** If either isn't so, it fails and says
  which, and nothing changes. They're fixed on the running version first: an email in **Account settings**, a
  profile renamed in **Manage profiles**.
- **"That name is taken" may tell someone that a name exists elsewhere on the server.** Accepted.
- **Case:** names are compared without regard to case for A–Z only, as SQLite does ("Émile" and "émile" are
  different names). Accepted.
- **No backups from before this change need restoring.** A backup made before it is refused, as backups from
  before format 3 are.

## What it means

- **Sign in** with the account's email and password. **Who's watching?** follows as today.
- **The account is shown by its first profile** (the one it was made with, which can't be deleted), with its
  email under it: in Library → Users, the account menu, **Account settings**, and wherever the app says who did
  something (a scan started, a plugin installed, a job moved to the front of a queue).
- **An account's email** can be changed in **Account settings**, but not removed.

## Design

### Data

- **`profiles.name`**: a unique index across the server (`ux_profiles_name_all`, `name` with NOCASE) replaces
  `ux_profiles_name (account_id, name)`. `ix_profiles_account` stays for listing an account's profiles. Names keep
  their rules: 1 to 20 characters, no control characters.
- **`users.username`** is dropped, with its unique index. **`users.email`** becomes `NOT NULL`, still unique.
- **Migration `0052`** checks first, and fails with a message naming what to fix:
  1. accounts without an email (`users WHERE email IS NULL`: "These accounts have no email: … Add one in Account
     settings, then start again");
  2. profile names that clash across accounts ("These profile names are used by more than one account: … Rename
     all but one, then start again").

  Then it makes the new index, drops the old one and `users.username`, and makes `users.email` required. Going
  back down gives each account its first profile's name as a username.
- **A failed start**: migrations run as the container starts, so the server doesn't come up, and the message is
  in its log (`docker compose logs sanjuro`, and in `bin/deploy`'s output). The data is as it was.

### Creating an account

**Create account** (sign-up) and **Library → Users → Add account** ask for:

- **Email** (required) and **Password** (sign-up; Add account makes one up, as today).
- **Profile name** (optional). While it's empty, its placeholder is the name the email gives (`foo` for
  `foo@gmail.com`), updated as the email is typed, and the hint under it says "Left empty, it's the start of your
  email, shown in the box."
- **The name is checked for a clash** as either field changes, after a short pause: the typed name, or the
  placeholder's when it's empty. When it's taken, the hint becomes "**foo** is taken on this server. Choose a
  different profile name." and the field is marked invalid. The check is
  `GET /signup/name?email=…&name=…` → `{"name", "free", "problem"}`, rate-limited. It answers only while sign-up
  is open (and for admins, on Add account).
- **The user part** is everything before the last `@`, trimmed. It works as a name when it's 1 to 20 characters.
  When it's longer, the hint says "**…** is longer than 20 characters. Choose a profile name."
- **Creating** always checks again, inside the write transaction that makes the account: the email's account, then
  the name's profile, each one seek on its unique index. A clash is refused on the form with the same words, and
  nothing is made. The unique index refuses it too, if two sign-ups race.
- Without script, there's no preview: the form says what an empty name becomes, and the same checks run when it's
  posted.

### Signing in (`auth/accounts.py`)

- `find_account(db, email)`: `users.email`, its unique index. The sign-in field is **Email**
  (`type="email"`, `autocomplete="username"`).
- Failures say "Invalid email or password", and take as long whether or not the email exists (`burn_verify`, as
  today). Rate limits stay per address and per account.

### Profiles

- **Adding or renaming a profile** (Select Profile, Library → Users): refused when any profile on the server has
  the name, "That name is taken on this server." The check is one seek on the new index.

### Where an account is named

`accounts.label(account)` is its first profile's name. Lists read the first profiles in bulk:
`profiles.first_names(db, account_ids)` reads the accounts' profiles in one statement, a range of
`ix_profiles_account` each (`account_id IN (...)`, at most five rows an account), and keeps the first of each.

- **Library → Users**: each account's row shows its first profile's name and email, with its other profiles'
  names under them. Search on the page finds an account by any of its profiles' names or its email.
- **Account settings → Details**: the username field goes. Email is required. Renaming is done on the profile
  (Select Profile → Manage profiles), as for any profile.
- **The account menu**: the profile's name, then the role. The account's name line goes, since there's none to
  show.
- **Who did what**: scan runs, plugin installs, queue moves and the like store the account id, and show its
  label when drawn. The strings already stored with a username stay as they were written.
- **CLI**: `flask users reset-password` and `set-role` take an email or any of the account's profiles' names.
  `AGENTS.md` changes to say so.

### API

- `POST /api/v1/session` takes `{"identifier", "password"}` as today, where `identifier` is now an email. `user`
  becomes `{"name", "email", "username"}`. `name` and `username` are both the account's label. `username` stays
  because v1 keeps working, and `docs/api.md` marks it as kept for older clients.
- `GET /api/v1/profiles` is unchanged.

### Backups

- `users.json` names each account by its email and its profiles, without a username. The users layer's version
  in `manifest.json` goes up by one.
- **Restoring** a backup from before this change (the users layer's older version) is refused before anything is
  replaced: "This backup was made before accounts lost their usernames, and can't be restored here."
- **Owners** of playlists, history and ratings (`owners_of`, `local_owner`): matched by the profile's name, which
  is unique now.

## Layout

Mockups were kept outside the repo (N1–N5): N1 sign-in, N2 creating an account, with the email's name as the
profile name's placeholder, N3 Library → Users, N4 a name that's taken when adding a profile, N5 creating an
account when the email's name is taken.

- **Sign-in and Create account** keep their card (440 px at most). On phones the card is the screen's width less
  16 px on each side, as today. Fields are 48 px tall. The hint under the profile name field wraps, and is
  announced as it changes (`aria-live="polite"`). Screen readers don't reliably read a placeholder, so the
  hint also carries the name in visually hidden text ("Your profile will be foo").
- **Library → Users** keeps its table: on tablets and desktops a row per account, with the profiles' names under
  the first one. On phones the table scrolls inside its box, as it does today.
- **The profile dialogs** (Add a profile, Edit) are unchanged: only the message is new, shown where their errors
  already show, at the top of the dialog.
- Nothing needs hover. Every button and link is a 44 px target.

## Reads

| What | Statement | Index |
| --- | --- | --- |
| Sign in | `users WHERE email = ?` | its unique index |
| Is a name taken (preview, creating, profiles) | `profiles WHERE name = ?` | `ux_profiles_name_all` |
| Is an email taken | `users WHERE email = ?` | its unique index |
| The account's label, for one | the first profile, `profiles WHERE account_id = ?` ordered by id, `LIMIT 1` | `ix_profiles_account` |
| Labels, for a list | the accounts' profiles by `account_id IN (...)`, in id order, one statement; the first of each kept | `ix_profiles_account` |
| Library → Users search | profile names by prefix, `name >= ? AND name < ?` | `ux_profiles_name_all` |

## Table scans and approvals

- **Migration `0052`'s checks** read every row of `users` (for a missing email) and of `profiles` (for names
  used by more than one account), once, as the upgrade runs. Approved by the maintainer on 2026-12-11. Both tables
  are small: an account per person, five profiles at most each.
- Nothing else reads a whole table.

## Tasks

- [x] Migration `0052`: the two checks and their messages, the new index, drop `users.username`, email required.
- [x] `auth/accounts.py`: sign-in by email, `label`, creating with an optional name (the email's user part
      otherwise), checked in the transaction.
- [x] `GET /signup/name` and the preview (sign-up and Add account), rate-limited.
- [x] `auth/profiles.py`: names checked across the server; `first_names`.
- [x] The sign-in and sign-up pages.
- [x] Library → Users: rows by first profile, other profiles under it, search by name or email, Add account.
- [x] Account settings (email required) and the account menu, without a username.
- [x] Who did what: account ids, drawn with the label.
- [x] CLI with names or emails; `AGENTS.md`.
- [x] API: `identifier` as an email, `user.name` and `user.email`; `docs/api.md`.
- [x] Backups: export without usernames, the users layer's version, older backups refused, owners by profile
      name.
- [x] Tests: sign-in by email, failures that look alike, the preview (free, taken, too long), creating with and
      without a name, a clash refused at creation (and a race), a name taken across accounts, the migration
      failing on each check and passing, a backup restored and an older one refused, the API, statement counts.
