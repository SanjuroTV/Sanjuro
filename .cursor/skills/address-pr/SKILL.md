---
name: address-pr
description: >-
  Works through the review comments on a pull request: summarizes each
  finding, ranks it by severity with a suggested fix, then fixes them,
  asking first when a fix isn't obvious, and commits the fixes
  to the branch. Use when the user asks to address, go through, answer
  or fix a PR's review comments or feedback.
---

# Address a pull request's review

Two steps, with a stop between them: report the findings, then fix them once the user says to.

## Read the review

- Fetch every comment, from people and bots alike: the reviews' bodies (`gh pr view <n> --json reviews,comments`)
  and the line comments (`gh api repos/<owner>/<repo>/pulls/<n>/comments`).
- Check each one against the code before believing it. A comment on code that has changed since is checked
  against the code as it is now. Say so when a finding is wrong, and why.
- Comments that share one cause are one finding.

## Report the findings

In the chat, most severe first, under **High**, **Medium** and **Low**. For each finding:

- what's wrong and where (a link to the file and line), and who raised it;
- what goes wrong, for whom, when;
- the fix you'd make.

High breaks a feature, loses or shows wrong data, or shows something to someone who shouldn't see it. Medium is a
real fault with a workaround or a narrow trigger, or a broken project rule with consequences (personal details in
the repo). Low is an estimate, a wording or a document that's off.

Then stop. Nothing changes until the user says to go on.

## Fix them

- Fix every finding whose fix is obvious. When it's less than obvious (more than one reasonable way, a design or
  product choice, something hard to undo), ask first, with the options and the one you'd pick, and go on with
  the rest meanwhile.
- Give each fix a test when a test can show it. Look at what a person sees: render the page or the player and
  check it in a browser, as for comps.
- The project's rules apply as for any change. Run `bin/dev lint` and the whole suite (`bin/dev test -rs`).

## Commit, and ask before pushing

- Commit the fixes as new commits on the branch, not by amending the ones already in the pull request (see
  `commit-messages`). Each message says what changed, not "address review". Ask before pushing.
- When a finding is that personal details reached the repo, take them out of the branch's history too, not only
  out of the latest version of the file.
- Taking something out of the history is the one fix that rewrites pushed commits. Keep the branch as it was,
  locally, as `<branch>-before-review`, until the new one is pushed. Ask before force-pushing
  (`--force-with-lease`), and say that GitHub can still show the old commits to anyone with their addresses for a
  while.
- Once the fixes are pushed, resolve the review thread of each comment whose finding was fixed. Leave a thread
  open when its fix isn't pushed, when it was answered without a fix (the finding was wrong, or the user chose
  not to fix it), or when it's waiting for the user. Threads and their ids come from GraphQL, with each one's first
  comment to match it to the finding:
  `gh api graphql -f query='query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){pullRequest(number:$n){reviewThreads(first:100){nodes{id isResolved comments(first:1){nodes{databaseId path body}}}}}}}' -F o=<owner> -F r=<repo> -F n=<n>`,
  then for each: `gh api graphql -f query='mutation($t:ID!){resolveReviewThread(input:{threadId:$t}){thread{isResolved}}}' -F t=<thread id>`.
- Report each finding and what was done about it (fixed and resolved, or why it's still open), the tests run and
  their result, and what waits for the user.
