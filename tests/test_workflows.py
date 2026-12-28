"""GitHub requires one job of a pull request, `check`, which waits for the others in tests.yml."""

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "tests.yml"


def test_the_required_check_waits_for_every_job():
    jobs = re.split(r"^  ([\w-]+):$", TESTS.read_text(encoding="utf-8").split("\njobs:\n")[1], flags=re.M)
    jobs = dict(zip(jobs[1::2], jobs[2::2], strict=True))
    needs = re.search(r"^    needs: \[(.+)\]$", jobs.pop("check"), re.M)[1].split(", ")
    assert "test" in jobs and sorted(needs) == sorted(jobs)
