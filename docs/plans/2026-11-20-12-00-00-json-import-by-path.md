# JSON import matches files by path

## Problem

JSON import matched each object to a video by `video_id`. Ids are handed out by
each install's own scans, so an export from one server applied to another wrote
each video's metadata onto whichever video had the same number there: a film's
title could land on another series' episode, still showing its own thumbnail. The preview listed changes by id only, so the mismatch wasn't
visible before applying.

## Design

- An object with a `path` is matched to the video whose file has that path.
  `video_id` is ignored for it. Objects without `path` still match by
  `video_id`, so hand-written files keep working.
- A path this library doesn't have is skipped and listed in the preview (and by
  `flask library import`), not an error: libraries on two servers rarely hold
  exactly the same files.
- An empty or non-text `path` is an error. Two objects naming the same video
  (by path or id) is an error, as before.
- The preview and the CLI show each change's file path instead of its id.

## Tasks

- [x] `jsonio.plan_import`: resolve paths to video ids; return skipped paths.
- [x] Web preview: show paths, list skipped files; update the import hint.
- [x] CLI import: print paths and skipped files.
- [x] Tests: cross-install ids, skipped paths, path errors, query plan.

## Table scans and approvals

None. The path lookup is
`SELECT media_files.path, videos.id FROM media_files JOIN videos ON videos.file_id = media_files.id WHERE media_files.path IN (...)`,
in chunks of 500 paths:

    SEARCH media_files USING COVERING INDEX sqlite_autoindex_media_files_1 (path=?)
    SEARCH videos USING COVERING INDEX sqlite_autoindex_videos_1 (file_id=?)

Checked on the real library and on an empty, analyzed database
(`test_path_lookup_seeks`). The videos are then read once by primary key, with
their files joined, as before.
