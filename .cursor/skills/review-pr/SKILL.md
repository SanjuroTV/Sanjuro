---
name: review-pr
description: >-
  Reviews a pull request and leaves a comment on each relevant line of the
  diff. Use when the user asks to review a PR, a pull request, or a GitHub
  pull request URL.
---

# Review a pull request

When asked to review a PR, anchor every issue to the line that has it. A general comment is only for what has no line.

The review is those comments on the pull request. A write-up that exists only in the chat, or one comment that lists
the issues with their file names, is not the review.

## Anchor each issue

- One issue per comment, on the line to change. It says what is wrong, what goes wrong because of it, and what to
  change.
- `path` is the file, `line` is the line in the new file, and `side` is `RIGHT`. An issue with a deleted line uses the
  old line and `side` `LEFT`. For a run of lines, the start line is the first and `line` the last, on the same side.
- Take line numbers from the files at the pull request's head, not by counting in the diff, and check that the line
  says what the comment is about.
- GitHub takes only lines the diff includes. When the issue is in code the diff doesn't show, anchor it to the changed
  line that causes it or relies on it, and name the other place in the comment.
- The same issue in several places is one comment, on the first, naming the others.
- An issue someone already commented on isn't raised again.
- A missing test goes on the code that needs it. A doc that's now wrong goes on the line that made it wrong.

## What isn't anchored

Only what no changed line stands for: the approach as a whole, the pull request's description or commits, something
missing that no changed line relates to. These go together in the review's body, or the summary comment.

"It's minor", "it's a question" and "I'm not sure" aren't reasons to leave an issue unanchored. Don't repeat the
anchored issues in the body, and don't list what looks good: say how many comments there are, or that nothing was found.

## Leave the comments

- **With `gh`** (on someone's computer): submit one review, event `COMMENT`, with every comment in it
  (`gh api repos/<owner>/<repo>/pulls/<n>/reviews --input <file>`; `start_line` and `start_side` for a run of lines).
  `commit_id` is the pull request's head SHA. Reply in the chat with the review link.
- **In a GitHub workflow**: call `mcp__github_inline_comment__create_inline_comment` once per issue, with
  `confirmed: true` (`startLine` for a run of lines). What isn't anchored goes in the summary comment.
- If GitHub refuses a line, find the right one and try again. Only when none fits does the issue go in the body, with
  its file and line.

Do not approve the pull request or request changes unless the user asked for that.
