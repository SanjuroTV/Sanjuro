# Releases, and Sanjuro updating itself

Sanjuro gets numbered releases, and an admin can install a newer one with a button. It works the same in a Docker container
and on a computer that runs Sanjuro without Docker, such as the ready-made image for small computers that's planned next.

Status: **planned**. Nothing is built yet.

## Today

- There are no releases. `pyproject.toml` says 0.1.0 whatever the code is, and a server runs whatever was deployed to it.
- Everyone builds the Docker image themselves, from a checkout.
- The image installs the newest Python packages that fit on the day it's built, so two builds of the same code can differ.
- Plugins can be updated from a page. Sanjuro can't.

## Design in short

1. A release is one file with Sanjuro's code, and a Docker image with the same code.
2. **Update** downloads the file into the data folder, beside the version that's running.
3. The supervisor, the small program that already starts Sanjuro's processes, copies the database and starts the new version.
4. If the new version doesn't start properly, the supervisor puts back the old one, with its database.

| Other way | Why not |
|---|---|
| Give Sanjuro Docker's socket, so it replaces its own container | Whoever controls Docker controls the host. It also does nothing for servers without Docker |
| A second container that does it | It needs the same socket, and is one more thing to set up |
| Install the new version over the old one | There's nothing to go back to when it fails. One similar application was checked: it does this, in Docker too |

Sanjuro replacing its own code adds little risk: plugins' code is already downloaded into the data folder and run.

## A release

The version is `pyproject.toml`'s. A pull request raises it, and pushing the tag `vX.Y.Z` runs a **Release** workflow, which
stops if the tag and the version differ or the tests fail. It publishes:

| What | Contents |
|---|---|
| `sanjuro-X.Y.Z.zip` | The code, its migrations, `alembic.ini`, `pyproject.toml`, `LICENSE` and `requirements.txt` |
| `release.json` | What a server needs to know before it downloads anything (below) |
| A Docker image, `ghcr.io/sanjurotv/sanjuro` | For Intel and ARM, 64-bit. Tagged `X.Y.Z` and `latest` |
| Release notes | Written by hand, for the people who run servers |

`release.json` has:

- the version, its date, its notes as plain text, and the file's address, size and SHA-256
- the Python versions it runs on, and the oldest FFmpeg
- the **launcher** version it needs: what it expects of the supervisor
- its plugin API version

**Packages are locked.** `requirements.txt` lists exact versions with their hashes, and the image and the updates both install
from it. All of today's packages come ready-made for Intel and ARM on Python 3.12 and 3.13 (checked 2026-12-29: 34 packages,
10 MB). The tests check that this stays true, since an update never compiles anything. They also start running on 3.13.

## Finding out about a new version

A server reads `release.json` from the newest release, at an address that never changes. The request says nothing about the
server beyond the User-Agent that every outside call has. It asks once a day by itself, unless an admin turns that off on
**Updates**. The answer is kept in the data folder, so no page waits for it.

An admin sees a new version on Library's **Overview**, where plugin updates are already announced, and on a new **Updates**
page. **Check now** asks right away.

### Withdrawing a bad release

The release before it is made the newest again on GitHub, and the image's `latest` tag is put back on that release's image. So
servers that don't have the bad one aren't offered it, and don't pull it. Its own files and its `X.Y.Z` tag stay.

**A server that already runs it stays on it,** as its database may have moved on: "the newest" in **Which one runs** doesn't
look at what was withdrawn. When the version it runs is newer than the newest release, **Updates** says that it was withdrawn
and that a fixed one will be offered. The fix is always a release with a higher number.

**Someone who runs it from the image** and pulls `latest` again gets the older one. If the bad release changed the database, that
one doesn't start, and the log names the version to use (below): its `X.Y.Z` tag brings the server back until the fix is out. So a fix
matters more than withdrawing, and follows as soon as it can.

## Where versions live

```
/app                     the image's own version
/data/app/state.json     which version runs, which is being tried, which came before
/data/app/0.3.0/code     a downloaded version
/data/app/0.3.0/packages its Python packages
/data/app/before-0.3.0.db the database as it was before that update
```

`state.json` is a file, not a setting, because going back replaces the database. The running version and the one before it are
kept, and older ones are deleted.

### Which one runs

At each start the supervisor picks:

1. **The image's, if it isn't a release.** `bin/deploy` and `docker compose build` make such images. What someone deploys by
   hand always runs, even with a newer version downloaded.
2. **Otherwise the newest** of the image's and the downloaded one, so pulling a newer image works as people expect.
3. **Never a downloaded one that doesn't fit** the image's Python, FFmpeg or launcher. The image's runs instead.

The Release workflow marks its image as a release when it builds it; no other build has the mark.

**An older version must not run on a newer database.** Rules 1 and 3 can lead there: a downloaded version updated the
database, and then the image's older code is chosen. Sanjuro then doesn't start, changes nothing, and the log says which
version the database needs.

## Updating

**Before the button is offered**, the page checks what it can and says what's in the way:

- The image is too old: "This version needs a newer Docker image", with the commands to pull it.
- A plugin wouldn't work with the new plugin API: it's named, and the admin can go on without it.
- There isn't room for the download and a copy of the database, with 1 GB left over.
- A backup is being made or restored, or something else is being installed.

It also says that Sanjuro will be away for a few minutes and whether anyone is watching.

**Then:**

1. *Sanjuro is still up.* The file is downloaded and its SHA-256 checked, and it's unpacked. Its packages are installed from
   pypi.org as plugins' are: ready-made only, with hashes. Anything that fails here changes nothing.
2. The new version is tried in a process of its own, on an empty data folder made for it: it runs its migrations there and
   loads. It never sees this server's data.
3. `state.json` says it's to be tried, and the web server asks the supervisor to switch.
4. The supervisor stops both processes, then copies the database. SQLite keeps the latest changes in a log beside it
   (`sanjuro.db-wal`), so the log is merged into the database first; if that can't be done, the update stops here.
5. It runs the new version's migrations, Sanjuro's and then each installed plugin's, as every start does, and starts it.
6. The new version is **confirmed** when the web server answers and background work has stayed up for 30 seconds.

**If 4, 5 or 6 fails**, the supervisor starts the old version again. If the new one's migrations had begun, it first puts the
database's copy back, and deletes `sanjuro.db-wal` and `sanjuro.db-shm`, or SQLite would add the new version's changes to it. The
page then says that the update failed and why. The version isn't offered again by itself, but an admin can retry it.

**A plugin whose migrations fail** doesn't undo the update. It's turned off and says why, as at any start today.

**If the power goes out**, the next start reads `state.json`. A version that was being tried and never confirmed is undone in
the same way.

What people and apps get meanwhile:

| Steps | Pages | The API |
|---|---|---|
| 1 to 3, downloading and trying | Everything works | Everything works |
| 4 and 5, both processes stopped | Nothing answers. A page that's open stays, and asks until the server is back | The connection is refused |
| 6, confirming | The outage page, for admins too | `503 outage` |

So nobody can change anything that going back would lose. `docs/api.md` will tell apps to keep trying when the connection is
refused, as they do after a 503.

### Going back later, by hand

Once a version is confirmed there's no way back from a page: the copy of the database would drop everything done since. The copy
stays until the next update, for going back by hand, and `AGENTS.md` will say how, and this:

- **It's the database as it was just before the update,** and nothing changes it afterwards, not even restoring a backup.
  Going back to it drops everything since, a restored backup included.
- **A backup made after the update may not restore on the older version.** Sanjuro refuses one from a newer database. One made
  before the update does restore, so a backup to go back with is made before updating. That goes for the
  `before-restore-*.zip` that a restore leaves, too.

## What changes in the container

- **The supervisor always runs.** With `SANJURO_BACKGROUND=web` the server runs without it today. It takes over choosing the
  version and running migrations from `entrypoint.sh`.
- **A version says how it's started.** The web server's command moves from `entrypoint.sh` into Sanjuro's code, so a release
  can change it. The supervisor and what it asks of a version are the launcher, with a version number that rises only when that
  changes. It stays small and uses only the standard library.
- **`flask` commands run the version that's running.** `docker compose exec` skips the entrypoint, so `flask` in the image
  becomes a small script that picks the version first.
- **`SANJURO_MEDIA_DIR`** says where the videos are. Today it's the `media` folder beside the code, and a downloaded
  version's code is somewhere else. The image sets it to `/app/media`, so nobody has to change anything. `bin/dev` keeps
  `media` in the checkout.
- **`compose.yaml` for people without a checkout** uses the published image. `bin/deploy` still builds from the checkout.
- **`SANJURO_SELF_UPDATE=0`** removes the button, for those who only want to update by pulling images. New versions are still
  announced.

Under `bin/dev` there's no supervisor, so there's no button.

**Updates don't change the image itself**: Debian, Python and FFmpeg stay as they were, security fixes included. The
**Updates** page says how old the image is, and suggests pulling a new one after six months.

## Without Docker

The same supervisor runs under systemd, with `/data` wherever `SANJURO_DATA_DIR` says. It needs no rights beyond its own data
folder. What such a computer's image has to do besides (drives, the network, its system's updates) is a plan of its own.

## Safety

- Only admins can check, update or see the page, and commands can do the same: `flask update check` and `flask update install`.
- The SHA-256 comes from the same place as the file. It catches a damaged download, not someone who has taken over the project's
  GitHub account. Plugins have the same limit. Signing releases with a key kept elsewhere would close it, and can be added later.
- Releases are made immutable on GitHub before the first one, so a published file can't be replaced.

## Pages and sizes

The **Updates** page is one of the back office's quick jobs, so it gets the full layout rule: phones, tablets and desktops, one
column, 44 px targets. Mockups come before it's built. While
Sanjuro is stopped, the **Updates** page stays in the browser, asks until the server answers, and says so if that takes over ten
minutes.

There are no API endpoints for updating: the API is for watching, and scans, backups and plugins have none either.

## Table scans and approvals

None. The newest version and the state of an update are files. Copying the database is a file copy with both processes stopped
and SQLite's log merged into it, not a query.

## Order of work

Each step is a pull request.

- [ ] **1. Locked packages** and Python 3.13 in the tests.
- [ ] **2. `SANJURO_MEDIA_DIR`.**
- [ ] **3. Releases:** the workflow, `release.json`, the published image, `compose.yaml` for it, and the README. Then the first
      release, 0.2.0.
- [ ] **4. The supervisor:** choosing a version, trying it, confirming it and going back. Tested with real processes, as the
      supervisor is now: a version that doesn't start, one whose migration fails, one that dies after 10 seconds, a full disk,
      changes still in SQLite's log, both when copying and when going back, and being killed at every step.
- [ ] **5. Downloading and the commands,** `flask update check` and `flask update install`.
- [ ] **6. Mockups, then the pages:** **Overview**'s notice and **Updates**. `docs/api.md` says what apps get during an update.
- [ ] **7. Rehearse** from one real release to the next in Docker, on Intel and ARM, with a copy of a real library's database.
      Include a release that fails on purpose.

The first release that can update itself is the one with step 6. Servers with an earlier one get there by pulling its image.

## Decided on 2026-12-29

- **Servers look for new versions by themselves,** once a day, with a switch to turn it off. It's the first outside request a
  new server makes without anyone asking: the plugin list is only asked for daily once a plugin is installed.
- **The first release is 0.2.0,** so it can't be mistaken for today's 0.1.0. 1.0.0 waits until updating has been through a few
  releases.
