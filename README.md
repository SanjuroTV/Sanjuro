# Sanjuro

A self-hosted video library. Point it at a folder of videos and it scans them into a browsable library of movies,
series and other videos that plays in the browser, on phones, tablets and desktops.

![Home: Continue watching, My List and For you](docs/screenshots/home.png)

More in [Screenshots](docs/screenshots.md), and on [Sanjuro's website](https://sanjurotv.github.io/).

## What it does

- **Scans** probe each file with FFmpeg, guess titles, series and episodes from paths, find chapters and subtitles,
  and make stills. Metadata follows its file by fingerprint, so it survives moves, renames and rescans.
- **Browse** Home, Movies and Series, by genre, director, cast or any field of your own, and search everything.
  Pick up where you left off in **Continue watching**, save movies, episodes and whole series to **My List**, and
  keep **playlists** of your own (hand-ordered, or smart ones built from rules).
- **Profiles**: several people on one account, as on a streaming service, each with their own history, resume
  points, My List and playlists. Profiles can have a color or a picture.
- **Plugins** add features, and an admin picks which to install. For example, **Ratings &
  recommendations** suggests titles from what people like and finish, and **Captions** makes subtitles for videos without
  any (speech to text, on the server).
- **Library** (for editors and admins): edit metadata one video at a time or in bulk, define your own fields,
  set import rules by path, choose a frame as a custom image, and arrange Home's, Movies' and Series' rows and
  **shelves**.
- **Accounts** with roles and permissions. Sign-up can be open, or closed with admins adding accounts.
- **Updates** to install a new version of Sanjuro from the browser. If it doesn't work, the old one is put back.
- **Backup & restore** to move metadata, playlists, shelves, history and settings between servers.
- **A JSON API** ([docs/api.md](docs/api.md)) for other clients, returning what the web's pages show.

Built with Flask, SQLAlchemy on SQLite, Alembic and Jinja.

## Running it

Sanjuro runs in Docker, on Linux or a Mac. Install [Docker](https://docs.docker.com/get-started/get-docker/) if you don't have it, then
paste this in a terminal:

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/SanjuroTV/launcher/master/install.sh)"
```

It asks where your videos are, shows you what it's about to do, and starts Sanjuro once you press Y. Run it again to change the folder
with your videos, the port or the time zone. New versions are installed from the browser.
[The launcher's page](https://github.com/SanjuroTV/launcher#running-sanjuro) has the other settings, and the steps for setting it up by
hand.

A new server opens on a welcome page: set up a new library (its first account is the admin), or restore a backup from another Sanjuro.
Scans start from **Library → Overview → Scan now** (the account menu opens Library).

## Working on it

To change Sanjuro's code, run it without Docker. This isn't meant for a server. You need Python 3.13 or newer, and FFmpeg (for
`ffprobe` and stills).

```sh
ln -s /path/to/videos media   # the folder to scan
# or: export SANJURO_MEDIA_DIR=/path/to/videos
bin/dev run                   # sets up .venv, migrates, and serves on http://127.0.0.1:8080
```

`bin/dev help` lists the other tasks.

## Tests

```sh
bin/dev test
```

GitHub Actions runs them on every pull request and every push to `master`, on Python 3.13, which servers run.

## Deploying a build of your own

To run this checkout on a server, instead of a release:

```sh
bin/deploy --media /path/to/videos myhost   # the first time
bin/deploy myhost                             # updates
```

This copies the working tree to the host over SSH, builds the image there and starts it on port 8080.
`bin/deploy --help` lists the options. [AGENTS.md](AGENTS.md) covers running it by hand with
`docker compose`, settings, admin commands and moving data between servers.

## License

Sanjuro is licensed under the [Apache License 2.0](LICENSE). What it uses, and under which licenses, is on its
**About** page (the account menu), along with what each installed plugin uses.
