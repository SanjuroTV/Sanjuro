# When the videos' folder goes away during a scan

A drive can be unplugged, or a network folder drop out, while a scan is reading it. The scan should stop, and mark nothing missing because of it.

Status: **built**, and tried with a USB drive on a Raspberry Pi.

## Before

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
| The videos' folder is the same one, and a folder inside it can't be read | As today, the same as one that's gone. There are 30 days to put it right before anything is deleted |

**An empty videos' folder counts as not there, when the library has videos.** Remembering the folder only protects the scan that's running: the next
one would start on the empty folder that was left, and mark everything missing. So no scan starts on one, whether the watcher, the nightly
scan or a person starts it, and the watcher's look for changes doesn't either. Hidden files don't count. The page says to connect the drive, or,
for someone who did empty the folder, to add a video and scan again. A new library may start with an empty folder, as before.

**A drive connected inside the videos' folder isn't covered,** such as one at `media/usb`. When only that drive goes away, the videos' folder is
still the same one, so the drive's videos are marked missing, as today. The next full scan after it's back finds them again, and there
are 30 days for that.

**A scan that stops this way has failed,** and says why: "The videos' folder went away during the scan, so the scan stopped. Videos it
hadn't checked yet were left as they were." What it found until then is kept, and the next scan goes on from there.

- **A full scan** marks files missing only at its end, so one that stops has marked none.
- **A scan of only the changed folders** marks them as it finishes each folder. Those it finished while the videos' folder was still the same
  one keep their marks, which are right: the folder was there, and the files weren't. It marks nothing after that.

**The nightly scan is tried again the same night,** after 5 minutes, then 10, 20 and 40, then every hour, until 08:00. It's for two cases:

- **It couldn't start, because the folder wasn't there.** That was already tried again, every 5 minutes. Only the longer waits were new.
- **It stopped, because the folder went away.** That wasn't tried again: the watcher notes when it starts a full scan
  (`scan_full_started`), and `nightly_due` allows no other that night. So the transaction that ends such a scan takes that note back.

A scan that someone stopped, or that failed for another reason, isn't tried again, as today.

The first full scan that the watcher starts on a server (`first_due`) works the same. It has no hours, and the same note makes it wait a day
today. With the note taken back it's tried again with these waits, at any hour.

How many times it was tried, and when to try next, are kept in a setting of their own. `nightly_due` and `first_due` wait for that time, as the
watcher also wakes for other things in between. A full scan that finishes clears it.

An admin who doesn't want to wait starts a scan by hand. Once that finishes, there's nothing left to try again that night.

What it costs: one look at the videos' folder for each batch of folders, and nothing for each file.

## Table scans and approvals

None. Whether the folder is still there is asked of the disk, not the database, and files are marked missing and deleted with today's queries
and indexes. When the folder is empty, whether the library has files takes a seek for each status, on `ix_media_files_status_path`.
The watcher's note and the tries are two rows of the settings, each read and written by its key.

## Tasks

- [x] Tests that take the folder away halfway through a full scan and a scan of changed folders: removed, replaced by an empty one, and
      unreadable. Each fails today.
- [x] No scan or look starts on an empty folder when the library has videos.
- [x] A scan remembers its folder, and looks again as above.
- [x] A scan of changed folders keeps the marks of the folders it had finished, and makes no more: a test that takes the folder away between two.
- [x] The watcher tries again, waiting longer each time, when its full scan stopped this way or couldn't start because the folder wasn't
      there, and in no other case. Tests: the waits in both cases, a folder that comes back the same night, one that doesn't, a scan that
      someone stopped, and the first full scan.
- [x] The words on the scan's page, on phones, tablets and desktops.
- [x] A file that's being read when the folder goes away isn't recorded as unplayable. It would have stayed so once the folder was back, as
      the file itself hasn't changed. Found by trying it with a real disk.
- [x] Try it with a real disk, a mounted disk image that's taken away during a scan: the scan stops, nothing is marked missing, and the
      next scan finds everything.
- [x] Try it with a USB drive on a Raspberry Pi: one that went away during a scan stopped it, nothing was marked, and the next scan found the rest.
