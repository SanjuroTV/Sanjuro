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
