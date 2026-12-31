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
| A folder inside it is there but can't be read | Its files, and those in its subfolders, stay as they are: none is marked missing, and none that was missing already is deleted. The scan's errors name the folder if the library has files in it |

**A scan that stops this way has failed,** and says why: "The videos' folder went away during the scan. Nothing was marked missing." What it
found until then is kept, and the next scan goes on from there.

**The nightly scan is tried again the same night.** Today it isn't: the watcher notes when it starts one (`scan_full_started`), and starts no other
that night, even if it failed. That stays so for a scan that someone stopped, or that failed for another reason. When the watcher's own scan
stops because the folder went away, that note is taken back in the transaction that ends the scan. The watcher looks again after five
minutes, as it does when a scan was refused, until the folder is back or the night's hours are over, at 08:00. A new server's first full scan,
when the watcher starts it, is tried again the same way, at any hour.

What it costs: one look at the videos' folder for each batch of folders, and nothing for each file.

## Table scans and approvals

None expected. Whether a folder is still there is asked of the disk, not the database. Two queries change, both at the end of a full scan, and
only when a folder couldn't be read:

| Query | Today | Then |
|---|---|---|
| Files to mark missing (`_mark_missing`) | `status = ? AND last_seen_at < ?`, on `ix_media_files_status_seen` | The same range, without the files in those folders |
| Files missing for 30 days, to delete (`_purge`) | `status = 'missing' AND path > ?`, on `ix_media_files_status_path` | The same range, without the files in those folders |

- "Without" is a condition on `folder_id` that's checked on the rows in the range. Tried with `EXPLAIN QUERY PLAN` on the same table and
  indexes: both stay a `SEARCH` on the index they use today. A file with no folder on record is handled as today.
- The subfolders of a folder that couldn't be read come from `_subtrees`, by `parent_id IN (...)` on `ix_media_folders_parent`.
- A scan of only the changed folders never finishes a folder it couldn't read, so its query (`_mark_missing_in`, on `ix_media_files_folder`) stays.

The query-plan tests cover the two when they're built.

## Tasks

- [ ] Tests that take the folder away halfway through a full scan and a scan of changed folders: removed, replaced by an empty one, and
      unreadable. Each fails today.
- [ ] A scan remembers its folder, and looks again as above.
- [ ] A folder inside that can't be read keeps its files, in both queries, with their plans tested.
- [ ] The watcher tries again when its full scan stopped this way, and only then: tests for a folder that comes back the same night, one that
      doesn't, a scan that someone stopped, and a new server's first scan.
- [ ] The words on the scan's page, on phones, tablets and desktops.
- [ ] Try it with a real drive, unplugged during a scan.
