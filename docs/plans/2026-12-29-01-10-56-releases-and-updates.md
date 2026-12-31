# Releases, and Sanjuro updating itself

Sanjuro gets numbered releases. A small program, the **launcher**, downloads one when a server starts for the first time, and
installs a newer one when an admin asks for it. It works the same in a Docker container and on a computer that runs Sanjuro
without Docker, such as the ready-made image for the Raspberry Pi, which has a repository and a plan of its own: `Pijuro`.

Status: **in use** since 0.2.0, published on 2026-12-30. Steps 1 to 7 are done, and most of step 8.

## Today

- There are no releases. `pyproject.toml` says 0.1.0 whatever the code is, and a server runs whatever was deployed to it.
- Everyone builds the Docker image themselves, from a checkout, and Sanjuro's code is part of it.
- The image installs the newest Python packages that fit on the day it's built, so two builds of the same code can differ.
- Plugins can be updated from a page. Sanjuro can't.

## Design in short

1. The published Docker image has Python, FFmpeg and the launcher, but not Sanjuro. It rarely changes.
2. At the first start the launcher downloads the newest release into the data folder and starts it.
3. **Update** has the launcher install a newer one beside it, copy the database, and switch.
4. If the new version doesn't start properly, the launcher puts back the old one, with its database.

So there's one way for a version to get onto a server, and one place where versions are. Pulling a newer image never changes
which Sanjuro runs.

| Other way | Why not |
|---|---|
| Each release has an image with Sanjuro in it, and can be downloaded into the data folder too | Two places to look for the newest version. Pulling an image would change the database with no copy of it and no way back |
| Give Sanjuro Docker's socket, so it replaces its own container | Whoever controls Docker controls the host. It also does nothing for servers without Docker |
| A second container that does it | It needs the same socket, and is one more thing to set up |
| Install the new version over the old one | There's nothing to go back to when it fails. One similar application was checked: it does this, in Docker too |

What it costs: a server's first start needs the internet, and an image's tag doesn't say which Sanjuro runs. Later starts work
offline. Code that Sanjuro's own processes could change adds little risk: plugins' code is already downloaded into the data
folder and run. The launcher isn't in the data folder, so it can't be changed from there.

## Two repositories

The launcher and the published image end up in a repository of their own, `launcher`. They change for other reasons than
Sanjuro does, have numbers of their own, and computers without Docker need the launcher too.

| Repository | What's in it |
|---|---|
| `Sanjuro` | The app and its releases, `bin/deploy`, and a short Dockerfile for a build of one's own: the published image with the checkout's code and packages added |
| `launcher` | The launcher and its tests, the published image and its workflow, and the `compose.yaml` people use |

**They're built together first.** Steps 3 to 5 change both sides at once, so until step 6 the launcher is in this repository, in
a folder of its own, `launcher/`. It imports nothing of Sanjuro's and Sanjuro imports nothing of it, and a test checks that. It moves out
before the first image is published, so nobody has to follow it from one place to another.

**After that, a change to how they work together** goes into the launcher first, with a new launcher version, and an image with
it. Then a Sanjuro release may ask for that version. A launcher keeps running the versions of Sanjuro that ask for an older one.

**Each tests its own side,** when it changes. The launcher's tests use a small stand-in app that can be told to fail at any step,
and one run installs the newest real release. Sanjuro's check that it answers what the launcher asks of a version.

The launcher's repository carries the same rules on privacy and commit messages as the plugins' do.

## A release

The version is `pyproject.toml`'s. A pull request raises it, and pushing the tag `vX.Y.Z` runs a **Release** workflow, which
stops if the tag and the version differ or the tests fail. It publishes:

| What | Contents |
|---|---|
| `sanjuro-X.Y.Z.zip` | The code, its migrations, `alembic.ini`, `pyproject.toml`, `LICENSE` and `requirements.txt` |
| `release.json` | What a server needs to know before it downloads anything (below) |
| Release notes | Written by hand, for the people who run servers: `docs/releases/X.Y.Z.md` |

`release.json` has:

- the version, its date, its notes as plain text, and the file's name, size and SHA-256. It has no address: the launcher puts that together
  from the version, so a `release.json` can't send a server elsewhere
- the Python versions it runs on, and the oldest FFmpeg
- the launcher version it needs
- its plugin API version

**Packages are locked.** `requirements.txt` lists exact versions with their hashes, and everything installs from it. All of
today's packages come ready-made for Intel and ARM on Python 3.13 (checked 2026-12-29: 34 packages, 10 MB). The tests
check that this stays true, since a server never compiles anything.

**One Python everywhere.** Sanjuro moves from 3.12 to 3.13 before anything is published, and that's the only one it's tested on:
the image has it, and so does the system that small computers will run. The plugins' workflows move first, as they install Sanjuro.

### Withdrawing a bad release

The release before it is made the newest again on GitHub, so servers that don't have the bad one aren't offered it, and new
ones don't start with it.

**A server that already runs it stays on it,** as its database may have moved on. When the version it runs is newer than the
newest release, **Updates** says that it was withdrawn and that a fixed one will be offered. The fix is always a release with a
higher number.

## The image

`ghcr.io/sanjurotv/sanjuro`, for Intel and ARM, 64-bit. It has numbers of its own, which have nothing to do with Sanjuro's:

- **`1.0`, `1.1`:** Debian's, Python's and FFmpeg's fixes, or a change to the launcher.
- **`2`:** a new Python, after 3.13. `compose.yaml` names `1`, so nobody gets a new Python by surprise. Release notes say when to move.

The `launcher` repository's workflow builds it when a tag such as `v1.1` is pushed there. It's rebuilt by hand for security fixes: updating
Sanjuro doesn't bring those. **Updates** says how old the image is, and suggests pulling a new one after six months. For that, the image sets
`SANJURO_IMAGE` (its number, `1.1`) and `SANJURO_IMAGE_BUILT` (the day it was built, `2027-01-15`).

**A new Python needs the packages again.** They're kept for each Python, so after a move to image `2` the launcher downloads
them for the version that's installed. If that version doesn't run on this Python, nothing is changed: the page says to go back
to image `1`, update Sanjuro, and then move.

## The launcher

It's `docker/supervise.py` grown up, in Python too: it still starts the web server and background work, starts background work again when it
ends, and stops both with the container. It now also installs versions, chooses which one runs, runs its migrations, and goes
back when one fails. A fault in it takes a new image to fix, so it stays small, uses only Python's standard library and pip, and
knows as little of Sanjuro as it can:

- **A version says how it's started.** The web server's command moves from `entrypoint.sh` into Sanjuro's code, so a release
  can change it.
- **What it asks of a version has a number,** the launcher version, which rises only when that changes.
- **It always runs,** also with `SANJURO_BACKGROUND=web`, where the server runs without a supervisor today. The setting keeps
  its meaning: background work runs in the web server's process, and the launcher has only that one to start.

### What Sanjuro asks of it

The web server and `flask update install` talk to the launcher through a socket in the data folder, `/data/app/launcher.sock`,
which only Sanjuro's own user can open, as with `sanjuro/channel.py`. It takes one request: install this version, with this
SHA-256. There's no way to give it an address or a path. It reads the newest `release.json` itself, from the address it knows, and
refuses when the version or the SHA-256 isn't the one there. How it's going is read from `state.json`.

That an admin asked is checked by the page, as the launcher can't know who's signed in. So the socket protects against mistakes,
not against code that already runs as Sanjuro, such as a plugin's: that can write to the data folder anyway. The most
it can do here is install the newest release.

### Where versions live

```
/data/app/state.json                 which version runs, which is being tried, which came before, how it's going
/data/app/release.json               the newest release, as last heard
/data/app/0.3.0/code                 a version
/data/app/0.3.0/packages-3.13        its Python packages, for this Python
/data/app/before-0.3.0.db            the database as it was before that update
/data/app/stopping                   Sanjuro is about to be stopped for an update: nothing new may start
/data/app/unconfirmed                the version that runs is still being tried: nobody gets in
```

`state.json` is a file, not a setting, because going back replaces the database. The running version and the one before it are
kept, and older ones are deleted.

### Which one runs

1. **A build of one's own,** when the image has Sanjuro's code in it. `bin/deploy` and `docker compose build` make such images,
   from the published one, with the checkout's code and packages added. What someone deploys by hand always runs.
2. **Otherwise the one `state.json` names.**
3. **Otherwise it's a new server:** the newest release is installed. `SANJURO_VERSION=0.3.0` asks for another one, and only
   counts here.

**An older version must not run on a newer database.** That can happen when someone goes from a build of their own to a release,
or back by hand. Before it runs a version's migrations, the launcher has that version look at the database: a revision that isn't
among its own migrations is from a newer one (`migrate.known`, which restoring a backup uses too). Sanjuro then doesn't start and
changes nothing, and the page and the log say so.

### A new server

The launcher downloads the release, checks it and installs its packages, showing a page of its own meanwhile (below). Without
internet, or when something fails, the page and the log say what's wrong, and it tries again: after a minute at first, up to
every half hour. Nothing half-installed is ever started. Then it starts Sanjuro, which opens on **Welcome** as today.

A computer that comes with Sanjuro can have a version in its data folder already, so its first start needs no internet.

### Its page

While Sanjuro isn't running, the launcher answers on its port: a plain page that says "Installing Sanjuro" or "Updating Sanjuro",
how far it is, or what's wrong, and asks again every few seconds. It has everything in one file and loads nothing. It never shows
paths, addresses or a log, since anyone on the network can open it. The API gets
`{"error": "updating", "message"}` with 503 and `Retry-After`, as other 503s.

The image's health check counts installing and updating as healthy, since some tools restart a container that isn't.

## Finding out about a new version

A server reads `release.json` from the newest release, at an address that never changes. The request says nothing about the
server beyond the User-Agent that every outside call has. It asks once a day by itself, unless an admin turns that off on
**Updates**. The answer is kept in the data folder, so no page waits for it.
After an answer it can't use, it asks again in an hour.

An admin sees a new version on Library's **Overview**, where plugin updates are already announced, and on a new **Updates**
page. **Check now** asks right away.

**A server that runs a build of its own** doesn't ask and isn't offered anything, since what it would install wouldn't run.
**Updates** says that this is such a build and that it's updated by deploying again. `flask update install` says the same.
Under `bin/dev` there's no launcher, and it's the same there.

## Updating

**Before the button is offered**, the page checks what it can and says what's in the way:

- The image is too old for it: "This version needs a newer Docker image", with the commands to pull it.
- A plugin wouldn't work with the new plugin API: it's named, and the admin can go on without it.
- There isn't room for the download and a copy of the database, with 1 GB left over.
- A backup is being made or restored, or something else is being installed.

It also says that Sanjuro will be away for a few minutes and whether anyone is watching.

**Then** Sanjuro asks the launcher for the version that was shown, by its number and SHA-256, and the launcher:

1. downloads the file, checks its SHA-256 and unpacks it, and installs its packages from pypi.org as plugins' are: ready-made
   only, with hashes. When it asks for the same ones as the version that runs, they're copied from there
2. tries it in a process of its own, on an empty data folder made for it: it runs its migrations there and loads. It never sees
   this server's data
3. asks Sanjuro to get ready to stop. If a backup or a restore is running, or a plugin is being installed, the update ends here
   and says so. Otherwise none can start from then on (`app/stopping`). Then it writes in `state.json` that the version is to be tried, and that the
   database hasn't been copied yet
4. stops both processes, then copies the database. SQLite keeps the latest changes in a log beside it (`sanjuro.db-wal`), so the
   log is merged into the database first; if that can't be done, the update stops here. The copy is made under another name,
   checked, written out to the disk and renamed, and only then does `state.json` say that it's there
5. runs the new version's migrations, Sanjuro's and then each installed plugin's, as every start does, and starts it
6. **confirms** it when the web server answers and has stayed up for 30 seconds, and so has background work where it has a process
   of its own.

**If 1, 2 or 3 fails**, nothing has changed, and Sanjuro was up all along.

**If 4, 5 or 6 fails**, the launcher starts the old version again. If `state.json` says that this update's copy is there, it first
puts it back, and deletes `sanjuro.db-wal` and `sanjuro.db-shm`, or SQLite would add the new version's changes to it.

Either way **Updates** says that it failed and why. The version isn't offered again by itself, but an admin can retry it.

**A plugin whose migrations fail** doesn't undo the update. It's turned off and says why, as at any start today.

**If the power goes out**, the next start reads `state.json`. A version that was being tried and never confirmed is undone in
the same way. No migration runs before `state.json` says that this update's copy is there, so without that the database is as
it was, and stays. The copy from the update before is never put back by itself. Going back can be interrupted too: it starts over
at the next start, from the same copy.

What people and apps get meanwhile:

| Steps | Pages | The API |
|---|---|---|
| 1 to 3, downloading and trying | Everything works | Everything works |
| 4 and 5, Sanjuro is stopped | The launcher's page; **Updates**, where it's open, goes on showing the steps | `503 updating` |
| 6, confirming | A page that says it's making sure that everything works, for admins too; **Updates** as above | `503 updating` |

**The outage in step 6 is there from the first request.** Before it runs anything of the new version, the launcher makes
`app/unconfirmed`, which each process looks for as it starts. It's an outage of its own kind beside a restore's and an admin's
(`sanjuro/outage.py`): nobody gets in, admins neither, and background work waits. Once the version is confirmed, the launcher
says so in `state.json`, then deletes the file, and the outage ends: while there's one, it's looked for at each request. An admin's own outage
is still on after it. Only the launcher's check gets an answer, from `/up`, which shows nothing but that Sanjuro is up.

So nobody can change anything that going back would lose. For a moment, as the port passes from one to the other, a connection
can be refused. `docs/api.md` will tell apps to keep trying then, as they do after a 503.

### Going back later, by hand

Once a version is confirmed there's no way back from a page: the copy of the database would drop everything done since. The copy
stays until the next update, for going back by hand, and `AGENTS.md` will say how, and this:

- **It's the database as it was just before the update,** and nothing changes it afterwards, not even restoring a backup.
  Going back to it drops everything since, a restored backup included.
- **A backup made after the update may not restore on the older version.** Sanjuro refuses one from a newer database. One made
  before the update does restore, so a backup to go back with is made before updating. That goes for the
  `before-restore-*.zip` that a restore leaves, too.

## What else changes in the container

- **`flask` commands use the version that's running.** `docker compose exec` skips the entrypoint, so `flask` in the image
  becomes a small script that finds the version first. On a server that has none yet, it says to start it first.
- **`SANJURO_MEDIA_DIR`** says where the videos are. Today it's the `media` folder beside the code, and a version's code is now
  somewhere else. The image sets it to `/app/media`, so nobody has to change anything. `bin/dev` keeps `media` in the checkout.
- **The README's way to run Sanjuro** becomes the `launcher` repository's `compose.yaml`, with the published image and no checkout.
  It says that pulling an image doesn't update Sanjuro.
- **`bin/deploy` works as it does now,** but the host downloads the published image the first time, as it does Python's today.

## Without Docker

The same launcher runs under systemd, with `/data` wherever `SANJURO_DATA_DIR` says. It needs no rights beyond its own data
folder. What such a computer's image has to do besides (drives, the network, its system's updates) is a plan of its own.

## Safety

- Only admins can check, update or see **Updates**. `flask update check` and `flask update install` do the same from the host.
- The SHA-256 comes from the same place as the file. It catches a damaged download, not someone who has taken over the project's
  GitHub account. Plugins have the same limit. Signing releases with a key kept elsewhere would close it, and can be added later;
  the launcher would check it, so it needs a new image.
- Releases are made immutable on GitHub before the first one, so a published file can't be replaced.

## Pages and sizes

**Updates** is one of the back office's quick jobs, and the launcher's page can be seen by anyone, so both get the full layout
rule: phones, tablets and desktops, one column, 44 px targets. Mockups of both come before they're built.

There are no API endpoints for updating: the API is for watching, and scans, backups and plugins have none either.

## Table scans and approvals

None. The newest version and the state of an update are files. Copying the database is a file copy with both processes stopped
and SQLite's log merged into it, not a query.

## Order of work

Each step is a pull request, and brings `AGENTS.md` (above all **Deploying**), the README and `docs/` in line with what it changes.

- [x] **1. Locked packages,** and Python 3.13 instead of 3.12.
- [x] **2. `SANJURO_MEDIA_DIR`.**
- [x] **3. The launcher, in `launcher/`, runs a build of one's own:** it takes over from `entrypoint.sh` and `supervise.py`, and a version says how
      it's started. For a server that's deployed by hand, nothing changes.
- [x] **4. Installing:** the **Release** workflow and `release.json`, a new server's first start, and the launcher's page after
      its mockup.
- [x] **5. Updating and going back,** with `flask update check` and `flask update install`. Tested with real processes, as the
      supervisor is now: a version that doesn't start, one whose migration fails, one that dies after 10 seconds, a full disk, no
      internet, a database from a newer version, a request for a version that isn't the newest, a backup or a restore that starts during the download, changes still in SQLite's log, both when copying and when going back, and being killed at every step.
- [x] **6. The launcher's own repository, the image and the first release, 0.2.0:** `launcher/` moved out with its tests, and the
      image's workflow and `compose.yaml` are there. The short Dockerfile and the README stay here. Image 1.0 and release 0.2.0 were published on 2026-12-30.
- [x] **7. Mockups, then the pages:** **Overview**'s notice and **Updates**, and asking once a day. `docs/api.md` says what apps get
      during an update. Built before step 6, so the first release has the button.
- [ ] **8. Rehearse** from one real release to the next in Docker, on Intel and ARM, with a copy of a real library's database.
      Include a release that fails on purpose. Done on Intel: from 0.2.0 to 0.2.1 on a copy of a real library, then on the server itself, and
      on to 0.2.2. Done on ARM with releases made for trying, on an empty server, one of which failed and went back. Left: ARM from one
      published release to the next.

Steps 4 and 5 are tried with releases from a folder, before anything is published.

## Added after the first release

These were built on 2026-12-30 without a plan of their own.

- **One command sets up a server** (`install.sh` in `launcher`), on Linux and a Mac. It asks where the videos are, shows the time zone and the port it found, and
  changes nothing before Y is pressed. It never looks for folders by itself, as a Mac then warns about it, and never installs Docker, which is
  large and not ours to install: without it, it says so and stops. There's none for Windows. People run it straight from
  `master`, so merging a change publishes it.
- **Background work's reads end with each turn** (0.2.1). The daily checks had kept a read of the database open for good, so SQLite's log beside it grew until a
  restart, and turning a check off did nothing until then.
- **Updates stays open for the whole update** (0.2.2). While Sanjuro is away it shows the last two steps itself, which it brought along. When something goes
  wrong it leaves for the launcher's page, which explains it. Everyone else sees the launcher's page, as before.
- **Unchanged packages aren't downloaded again** (image 1.1). They're copied from the version that runs, so each version still has its own.

## Decided on 2026-12-29

- **The image doesn't have Sanjuro in it.** The launcher installs it, so there's one way in for the first version and for updates.
- **The launcher and the image get a repository of their own,** at the start of step 6.
- **Servers look for new versions by themselves,** once a day, with a switch to turn it off. It's the first outside request a
  running server makes without anyone asking: the plugin list is only asked for daily once a plugin is installed.
- **Python 3.13 is the oldest supported and the only one tested.**
- **The first release is 0.2.0,** so it can't be mistaken for today's 0.1.0. 1.0.0 waits until updating has been through a few
  releases.
