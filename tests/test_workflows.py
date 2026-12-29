"""GitHub requires one job of a pull request, `check`, which waits for the others in tests.yml."""

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "tests.yml"


def test_the_required_check_waits_for_every_job():
    jobs = re.split(r"^  ([\w-]+):$", TESTS.read_text(encoding="utf-8").split("\njobs:\n")[1], flags=re.M)
    jobs = dict(zip(jobs[1::2], jobs[2::2], strict=True))
    check = jobs.pop("check")
    needs = set(re.search(r"^    needs: \[(.+)\]$", check, re.M)[1].split(", "))
    assert "test" in jobs
    left_out = sorted(set(jobs) - needs)
    assert not left_out, f"`check` in tests.yml doesn't wait for: {', '.join(left_out)}. Add it to `needs`."
    # Without it, a job that fails has `check` skipped, and GitHub takes a skipped check for a passed one.
    assert re.search(r"^    if: always\(\)$", check, re.M), "`check` in tests.yml needs `if: always()`"


def test_a_command_on_one_line_is_valid_yaml():
    """`: ` in a plain value makes the whole file invalid, and GitHub then runs none of its jobs and says so nowhere on the pull request."""
    for path in TESTS.parent.glob("*.yml"):
        values = re.findall(r"^\s*(?:- )?run: (?![|>\"'])(.+)$", path.read_text(encoding="utf-8"), re.M)
        broken = [value for value in values if re.search(r":\s", value)]
        assert not broken, f"{path.name}: put this in a `run: |` block: {broken}"
