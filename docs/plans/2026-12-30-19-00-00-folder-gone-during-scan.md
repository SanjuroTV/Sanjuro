# When the videos' folder goes away during a scan

A drive can be unplugged, or a network folder drop out, while a scan is reading it. The scan should stop and mark nothing missing.

Status: **proposed**. Nothing is built.

## Today

- A scan doesn't start when the videos' folder isn't there (`scanning.content_root`).
- Once it has started, a folder that can't be opened is skipped without a word (`scan._list`). At the end of a full scan, every video that
  wasn't seen is marked missing, and leaves the library.
- The next full scan finds them again. But a file that stays missing for 30 days is deleted with its metadata, so a scan mustn't guess.
- A scan of only the changed folders marks files missing too, as it finishes each folder.

It can happen on any server whose videos are on a USB drive or a network folder. The Raspberry Pi image makes it more likely, as
people unplug the drive to add videos.

## Design

**A scan remembers which folder it started with:** the device and the number that the system knows it by, not only its path. The path isn't
enough, because an empty folder can be left where the drive was.

**It looks again before it believes that something is gone:**

- when a folder can't be opened
- before it marks anything missing, or forgets a folder

| What it finds | What it does |
|---|---|
| The videos' folder is the same one, and the folder inside it is gone | As today: its files are marked missing |
| The videos' folder is gone, can't be read, or is another one | The scan stops |
| A folder inside it is there but can't be read | Its files, and those in its subfolders, stay as they are, and the scan's errors name it |

**A scan that stops this way has failed,** and says why: "The videos' folder went away during the scan. Nothing was marked missing." What it
found until then is kept, and the next scan goes on from there. It doesn't count as the full scan of that night, so one is tried again.

What it costs: one look at the videos' folder for each batch of folders, and nothing for each file.

## Table scans and approvals

None expected. Whether a folder is still there is asked of the disk, not the database, and files are marked missing with today's queries and
indexes. Leaving out the folders that couldn't be read goes by folder: any query that needs is checked with `EXPLAIN QUERY PLAN`.

## Tasks

- [ ] Tests that take the folder away halfway through a full scan and a scan of changed folders: removed, replaced by an empty one, and
      unreadable. Each fails today.
- [ ] A scan remembers its folder, and looks again as above.
- [ ] A folder inside that can't be read keeps its files.
- [ ] The words on the scan's page, on phones, tablets and desktops.
- [ ] Try it with a real drive, unplugged during a scan.
