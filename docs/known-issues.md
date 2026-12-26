# Known issues

Problems we know about and have decided not to fix for now, usually because they're someone else's bug. Each says
when to look at it again.

## iPhones on iOS 27 don't play a video that has English captions

**Status:** known, not addressed (2026-12-06). **Revisit:** on or after 2027-01-06. If Apple hasn't fixed it by
then, work around it here (see Resolutions).

### What happens

On a real iPhone running iOS 27 (seen on 27.2), the watch page shows a crossed-out play button and the video never
plays. It happens in every iOS browser (Safari, Firefox, Chrome all use Safari's engine), and with our player or
iOS's own controls alike. The video fails with `MEDIA_ERR_SRC_NOT_SUPPORTED` (error 4) about a second into loading,
before anything is tapped.

The trigger is a `<track>` whose language is English (`srclang="en"`, also `en-GB`, `eng`, `EN`) on the `<video>`
when it starts loading. Every video with English captions is affected, whether Sanjuro made them (Library →
Captions) or they were imported. Videos without captions, or with captions in other languages, play.

### What we checked (2026-12-06, an iPhone on iOS 27.2)

- A 20-second test clip plays; the same clip with a one-line English caption file fails.
- A track pointing at a caption file that doesn't exist fails the same way: the phone fails before it asks for
  the file. The caption file's contents, `default`, and the server's responses make no difference.
- The same video and captions marked `und`, `ja`, or with no `srclang` play.
- Adding the track once the video can play works, and so do captions added with `addTextTrack()` and `VTTCue`
  with no `<track>` element.
- The iOS 17 and 26.5 simulators play everything, and so do desktop browsers. Others report it only on real
  devices; one found it went away after removing extra languages under Settings → General → Language & Region,
  and suspects iOS 27's own subtitle feature.

Our Cosmos episodes stopped playing on the iPhone when their captions were made (2026-12-01 to 12-02), which is
how this came up.

### Resolutions, if Apple doesn't fix it

1. Leave out `srclang` (or write `und`) on English tracks in the watch page's `subtitle_tracks` macro
   (`templates/browse/watch.html`). Smallest change, works with any player. The label still says English; the
   page loses only the language hint, which browsers use to pick a track for you (our `default` already does).
2. Add the tracks after the video's `loadedmetadata`, as other projects do. Keeps the language right, but
   player.js reads the tracks once at start and would need to take tracks added later.
3. Read the VTT and add cues with `addTextTrack()` / `VTTCue`, no `<track>` at all. Most code; such tracks can't
   be removed again.

Whichever it is, limit it to English tracks, and keep it until a fixed iOS has been out a while.

### References

- Reproduction with the language findings (iOS 27.2, iPhone 16 and 17):
  https://github.com/t-kigi/video-issue-for-new-iphone-and-iOS27
- video.js, "iOS: Any `<track>` Child Makes `<video>` Fail with MEDIA_ERR_SRC_NOT_SUPPORTED (Code 4)", open:
  https://github.com/videojs/video.js/issues/9648
- A site's fix, adding the track once the video has its metadata (iOS 27.0.1):
  https://github.com/bagrat/shroom/pull/164
- The same on iPadOS 27 beta, fixed the same way: https://github.com/tubearchivist/tubearchivist/issues/1196
- No WebKit bug number or fixed iOS version had been published as of 2026-12-06. Search https://bugs.webkit.org
  for "track" and "MEDIA_ERR_SRC_NOT_SUPPORTED" when revisiting.

## Up next can skip episodes in a hand-ordered collection that has an episode twice

**Status:** known, not addressed (2026-12-06). **Revisit:** on or after 2027-03-06, or sooner if someone runs
into it.

### What happens

In a hand-ordered collection that has a series as one entry and one of that series' episodes as another entry of
its own, Up next on the watch page can skip the rest of the series when it loads more. Autoplay skips the same
episodes.

For example, with these entries in this order:

1. the series *Long Show* (episodes 1–30)
2. *Long Show* episode 11, on its own
3. a movie

Watching episode 1, Up next opens with episodes 2–11. The next ones it loads are only the movie: episodes 12–30 are
skipped. Listed in one go, it would be episodes 2–30, then episode 11 again, then the movie. Letting episode 11
autoplay does the same: its Up next is the movie.

Series, sets and smart collections aren't affected: a video has only one place in them.

### Why

Up next in a hand-ordered collection starts from where the video is (`collection_follow` in
`library/contexts.py`): its own entry if it has one, otherwise its series' entry. A video in both counts as being
at its own entry. Each further page of Up next continues from the last video shown (`up_next_page` in
`web/pages/watch.py`), and so does autoplay, so neither knows that episode 11 was reached through the series.

### Resolution

Have the cursor say which entry its last video came from, and continue from that entry: the rest of the series,
then the entries after it. That's a cursor carrying the entry, and a way into the hand-ordered code that starts
from a given entry. It adds no new kinds of reads. Autoplay would need the same (the entry passed along with the
next video, as `?in=` is), or Up next and what plays next would disagree.
