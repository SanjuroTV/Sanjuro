"""A release's notes as they're shown: what changed, and nothing else. Most are written by GitHub, which adds who made each
change and where, who's new, and the address of the full changelog; that address becomes a link."""

import re

# "- Faster by @maya in https://github.com/…/pull/2"
BY = re.compile(r"\s+by @\S+ in https://github\.com/\S+/pull/\d+$")
# "* @maya made their first contribution in https://github.com/…/pull/2"
NEW = re.compile(r"[-*+]\s+@\S+ made their first contribution in https://github\.com/\S+/pull/\d+$")
FULL = re.compile(r"\*{0,2}Full Changelog\*{0,2}:\s*(\S+)$", re.IGNORECASE)
HEADING = re.compile(r"#+\s+")
APOSTROPHE = str.maketrans("’", "'")


def parts(text, file_url):
    """What changed, as `[("list", [line, …]) or ("text", line)]`: its bullets and lines, without the marks for headings and
    bold. The full changelog's address is left out when it's a link of its own (`changelog`)."""
    found, lines = [], [line for line in map(str.strip, text.splitlines()) if line]
    for line, after in zip(lines, [*lines[1:], ""]):
        heading = HEADING.match(line)
        title = line[heading.end():].translate(APOSTROPHE).casefold() if heading else ""
        if title == "what's changed" or changelog(line, file_url) or re.fullmatch(r"<!--.*-->", line):
            continue
        if NEW.match(line) or (title == "new contributors" and NEW.match(after)):
            continue
        line = BY.sub("", HEADING.sub("", line, count=1) if heading else line).replace("**", "")
        bullet = re.match(r"[-*+]\s+(.+)", line)
        if bullet is None:
            found.append(("text", line))
        elif found and found[-1][0] == "list":
            found[-1][1].append(bullet[1])
        else:
            found.append(("list", [bullet[1]]))
    return found


def changelog(text, file_url):
    """The full changelog's address, or "": only one in the repository the release's file (`file_url`) is from."""
    repository = re.match(r"https://github\.com/[^/?#]+/[^/?#]+/(?=releases/)", file_url)
    for line in text.splitlines():
        full = FULL.match(line.strip())
        if full and repository and re.match(re.escape(repository[0]) + r"(compare|commits)/[\w.-]+$", full[1]):
            return full[1]
    return ""


def plain(text, file_url):
    """What changed, for a terminal."""
    return "\n".join("\n".join(f"- {line}" for line in what) if kind == "list" else what for kind, what in parts(text, file_url))
