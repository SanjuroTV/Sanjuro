# Deferred decisions

Changes we've talked about and put off until the open questions are answered. Each says what exists today, what
was proposed and what needs deciding. When one is taken up, it gets a plan in `docs/plans/` and leaves this list.

## Start a series or set over, not just the episode

**Raised:** 2026-12-07.

### Today

Every "from the beginning" action only opens a video at 0:00 (`?from=start`, `web/browse/watch.py`); nothing is
cleared. The saved place stays until the new viewing overwrites it, so backing out at once changes nothing.

- Episode or movie: Start over (watch page ⋯), Play from the beginning (a card's ⋮), "Start S01E04 over" (series
  page ⋯).
- Set: "Play from the start" (set page ⋯) plays its first entry from 0:00. The other entries keep their progress
  and Watched marks.
- Series: only the one episode; there's no way to start the whole series over.
- The only reset is Remove from Continue watching / Remove from history (`history_remove`): one video's progress,
  and its series' and set's resume points if they point at it (`resume.forget`).

### Proposed

For a series or a set, Start over asks first, in a small dialog: **Just S01E04** / **The whole series (clears 23
watched episodes)** / Cancel. The whole-series choice deletes this profile's progress for every episode of the
series (or video in the set) and its resume point, then plays the first one. Afterwards the series page offers
"Start watching · S01E01", the episodes lose their bars and Watched marks, and Continue watching drops them.

Reading the episodes is a range on the series' own index (`ix_videos_series`; for a set, its entries), one series
at a time, so no table scan. A long series is deleted in bounded batches.

### To decide

1. **Watch history:** does the whole-series choice also take the episodes out of Watch history, or only reset
   progress? History feeds For you and Because you liked (what's been finished).
2. **Ratings:** kept, presumably: a rating is about the series, not how far someone got.
3. **Where it's asked:** the series and set pages' ⋯, and Play from the beginning in the ⋮ of an episode card or
   of a movie in a set. A movie outside a set wouldn't ask.
4. **The episode choice:** keep it as today (play from 0:00, nothing cleared until watched), or clear that
   episode's progress at once?

## A profile's default spoken language

**Raised:** 2026-12-11, with profile preferences (`docs/plans/2026-12-11-18-35-04-profile-preferences.md`).

### Today

A file plays its own default audio track. The scan records each file's audio tracks and their language tags
(`probe.audio_tracks`), but nothing lets a viewer pick one, and nothing remembers a language.

### Proposed

A **Spoken language** preference on the Preferences page: "The video's original" (the default), or a language.
The server would pick the first audio track tagged with it, as it picks the subtitle track. The player would
switch to it, and an **Audio** panel beside **Subtitles** would offer the others for that video only.

### To decide

- **Browsers:** only Safari can switch a file's audio track from a page (`video.audioTracks`). Elsewhere the
  server would have to send a copy of the file with that track as its default, made on request or ahead of
  time, which is costly. Or the preference would work only in Safari and in apps, and the page would say so.
- **Whether it's worth it yet:** on the one library checked (2026-12-11), hardly any file had more than one
  audio track, and none had a second language.

## Let some background tasks go on while something plays

**Raised:** 2026-12-19, when background work moved to a process of its own.

### Today

Outside the nightly window, nightly queues stop within seconds of someone pressing play and start again after ten
minutes without playback. Inside the window they run whoever is watching. The second process doesn't change why they
stop: the transcriber and ffmpeg were always programs of their own, and what they share with playback is the
processor and the disk. A pause costs a seek preview all it had done; captions pick up where they were.

### Proposed

Keep the pause for what reads whole videos (Seek previews, Intros & credits). Let Captions and More like this go on.

### To decide

1. **Does it slow playback?** Time 2 MB reads of a video, on a server whose videos are on spinning disks, with each
   task running and without.
2. **Where it's said:** a queue's own setting in its manifest, or one choice in Background tasks.

## Turn problem plugins off by themselves

**Raised:** 2026-12-28.

### Today

A plugin that can't be loaded, needs another plugin API, or whose migrations fail is off, and Manage says why. A version
the plugin directory blocks is turned off once the server's copy of the list says so. When a plugin's part of a page fails,
the page goes on without it, and the failure is logged and shown on Manage. Otherwise a plugin stays on until an admin
turns it off there or with `flask plugins disable NAME`. Its data stays each time.

### Proposed

1. **Repeated errors:** a plugin that keeps failing is turned off. Admins are told why, and can turn it on again.
2. **Slowness:** each plugin's part of a page is timed, and one that's slow again and again is treated the same way. This
   doesn't rescue a page that's completely stuck: that part never returns to be timed.
3. **Safe mode:** a setting starts Sanjuro without any plugins, for one that crashes or hangs it as it starts. After a few
   starts that fail, Sanjuro uses it by itself.

The first and the third come first. What admins see needs mockups.

### To decide

1. **How many failures, in how long,** and whether background work counts the same as pages.
2. **How slow is too slow,** on a small server as well as a fast one.
3. **Leaving safe mode:** whether an admin does it, or Sanjuro tries the plugins again, perhaps one at a time.
