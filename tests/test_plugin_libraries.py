"""The Python packages a plugin brings for its own programs: what may be asked for, downloading them with the real pip (from a
folder here, never the network), who gets them, and what's shown meanwhile."""

import hashlib
import json
import sys
import zipfile
from datetime import timedelta

import pytest

from sanjuro import background, licenses
from sanjuro.db import get_db
from sanjuro.plugin_api import AccessDenied, run_child
from sanjuro.plugin_host import context, installer, libraries, lifecycle, packages, registry, state, trial

from .conftest import new_client, signup

CODE = '''
from sanjuro.plugin_api import Component, Plugin, Queue

QUEUE = Queue(name="jobs", label="Jobs", verb="Working", description="", subjects=("video",), process=lambda *a: None,
              describe=lambda *a: {}, reasons=(), when="anytime")
PLUGIN = Plugin(name="brings", label="Brings", version="VERSION", description="Has a library.", package=__name__, api="1.2",
                libraries="to count, about 1 KB", children=("program",), queues=(QUEUE,), license="MIT",
                components=(Component("Counting", "Counts", "MIT", package="counting"),))
'''
PROGRAM = '''
if __name__ == "__main__":
    import counting
    print(counting.TOTAL)
'''


def wheel(folder, name="counting", number="1.0", license="MIT", total=42, needs=()):
    """A package's wheel, and its line in a requirements.txt."""
    folder.mkdir(parents=True, exist_ok=True)
    path, info = folder / f"{name}-{number}-py3-none-any.whl", f"{name}-{number}.dist-info"
    files = {
        f"{name}.py": f"TOTAL = {total}\n",
        f"{info}/METADATA": "\n".join([
            "Metadata-Version: 2.4", f"Name: {name}", f"Version: {number}", f"License-Expression: {license}", *(f"Requires-Dist: {n}" for n in needs),
        ]) + "\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/licenses/LICENSE": f"The license of {name}.",
    }  # fmt: skip
    record = "".join(f"{f},,\n" for f in [*files, f"{info}/RECORD"])
    with zipfile.ZipFile(path, "w") as z:
        for inside, body in {**files, f"{info}/RECORD": record}.items():
            z.writestr(inside, body)
    return f"{name}=={number} --hash=sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}\n"


def checkout(folder, asked, version="1.0.0"):
    package = folder / "sanjuro_brings"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(CODE.replace("VERSION", version))
    (package / "program.py").write_text(PROGRAM)
    if asked is not None:
        (folder / "requirements.txt").write_text(asked)
    return folder


@pytest.fixture
def site(make_app, tmp_path):
    """A server with the plugin, from its checkout, on. Its pip finds packages in a folder."""
    wheels = tmp_path / "wheels"
    checkout(tmp_path / "checkout", wheel(wheels))
    app = make_app(PLUGIN_PATH=[str(tmp_path / "checkout")], PLUGIN_LIBRARIES_ARGS=["--no-index", "--find-links", str(wheels)])
    app.config["NIGHTLY"] = True  # as a server that does background work; set now, so none starts here
    app.wheels, app.asked = wheels, tmp_path / "checkout" / "requirements.txt"
    signup(app.test_client(), "alice")
    libraries._failed.clear()
    with app.app_context():
        lifecycle.install("brings")
        yield app
    libraries._failed.clear()


def page(app, address="/admin/plugins"):
    found = new_client(app, "alice").get(address).get_data(as_text=True)
    get_db().rollback()  # the page read in this test's context, whose session stays open
    return found


def run_program():
    ctx = context("brings")
    with ctx.scope():
        return run_child([sys.executable, "-m", "sanjuro_brings.program"], lambda: False, lambda _line: None)


HASH = "--hash=sha256:" + "0" * 64


@pytest.mark.parametrize(
    ("line", "fine"),
    [
        (f"a==1.0 {HASH}", True), (f"a[x]==1.0 ; python_version > '3' \\\n    {HASH} \\\n    {HASH}\n    # via b\n\n# c\n", True),
        ("a==1.0", False), (f"a>=1.0 {HASH}", False), (f"a==1.* {HASH}", False), (f"a {HASH}", False), (f"a==1.0,<2 {HASH}", False),
        (f"a @ https://x.example/a.whl {HASH}", False), ("--index-url https://x.example/", False), ("-r other.txt", False), ("./a", False),
        (f"a==1.0 {HASH} --config-settings=x=y", False), (f"a==1.0 --hash=md5:{'0' * 32}", False), ("", False), ("# none\n", False),
        (f"a==1.0 {HASH}\n--extra-index-url https://x.example/", False),
    ],
)  # fmt: skip
def test_what_may_be_asked_for(tmp_path, line, fine):
    (tmp_path / "requirements.txt").write_text(line)
    if fine:
        assert [r.name for r in packages.requirements(tmp_path)] == ["a"]
    else:
        with pytest.raises(packages.BadPackage):
            packages.requirements(tmp_path)


def test_its_programs_get_them_and_the_server_doesnt(site):
    assert libraries.missing("brings") and not context("brings").has_libraries
    with pytest.raises(RuntimeError, match="aren’t downloaded yet"):
        run_program()
    assert libraries.SERVICE.step(site) == libraries.LOOK_S
    assert context("brings").has_libraries and run_program() == ["42"]
    with pytest.raises(ImportError):
        import counting  # noqa: F401
    with pytest.raises(AccessDenied), context("brings").scope():
        run_child([sys.executable, "-m", "counting"], lambda: False, lambda _line: None)
    home = libraries.root() / "brings"
    assert [p.name for p in home.iterdir() if p.is_dir()] == [libraries.folder("brings").name]  # nothing left behind


def test_what_it_says_meanwhile(site, monkeypatch):
    from sanjuro.queues import pages, registry as queues, runner

    bound = queues.get("brings.jobs")
    assert "Waiting for its libraries to be downloaded" in page(site)
    assert runner.decide(get_db(), bound) == "libraries"
    assert "Waiting for its libraries to be downloaded" in page(site, "/plugins/brings/queue")
    seen = []

    def pip(asked, work, should_stop, began):
        (work / "libraries").mkdir()
        (work / "a.whl").write_bytes(b"0" * 3_000_000)
        (work / "libraries" / "unpacked").write_bytes(b"0" * 5_000_000)
        seen.append(libraries.waiting("brings"))

    monkeypatch.setattr(libraries, "_pip", pip)
    libraries.SERVICE.step(site)
    assert seen == [("Downloading its libraries: 3 MB so far", False)]
    assert libraries.waiting("brings") is None and "libraries" not in page(site)
    assert runner.decide(get_db(), bound) == "run" and pages.status_line(get_db(), bound)[1] is None


def test_a_failure_is_shown_and_tried_again(site, monkeypatch):
    good = site.asked.read_text()
    site.asked.write_text(good.replace(good[-10:-1], "0" * 9))  # another file than the one it names
    wait = libraries.SERVICE.step(site)
    assert 50 < wait <= 60 and libraries.missing("brings")
    assert "Its libraries couldn’t be downloaded: the server’s log says why. It’s tried again at " in page(site)
    with pytest.raises(libraries.Failed) as failed:
        libraries.download("brings")
    assert "HASHES" in "".join(failed.value.__cause__.__notes__)
    asked = []
    monkeypatch.setattr(libraries, "download", lambda name, stop: asked.append(name) or (_ for _ in ()).throw(libraries.Failed("no")))
    libraries.SERVICE.step(site)
    assert asked == []  # not before its time
    now = libraries.utcnow()
    monkeypatch.setattr(libraries, "utcnow", lambda: now + timedelta(minutes=2))
    assert 290 < libraries.SERVICE.step(site) <= 300 and asked == ["brings"]
    lifecycle.disable("brings")
    libraries.SERVICE.step(site)
    assert libraries._failed == {}  # turning it off and on tries at once
    lifecycle.enable("brings")
    monkeypatch.undo()
    site.asked.write_text(good)
    libraries.SERVICE.step(site)
    assert not libraries.missing("brings")


def test_it_stops_when_turned_off_or_short_of_space(site, monkeypatch):
    with pytest.raises(libraries.Stopped):
        libraries.download("brings", lambda: True)
    monkeypatch.setattr(libraries, "LEAVE_FREE", 1 << 80)
    with pytest.raises(libraries.Failed, match="free space"):
        libraries.download("brings")
    assert [p for p in (libraries.root() / "brings").iterdir() if p.is_dir()] == []
    lifecycle.disable("brings")
    monkeypatch.setattr(libraries, "download", lambda *a: pytest.fail("it's off"))
    libraries.SERVICE.step(site)


def test_another_version_has_the_same_or_its_own(site):
    first = libraries.download("brings")
    checkout(site.asked.parent, None, "1.1.0")
    assert libraries.folder("brings") == first
    site.asked.write_text(wheel(site.wheels, number="2.0", total=7))
    assert libraries.missing("brings")
    second = libraries.download("brings")
    assert second != first and not first.exists() and run_program() == ["7"]
    lifecycle.uninstall("brings")
    assert not (libraries.root() / "brings").exists()


def test_everything_it_needs_has_to_be_named(site):
    site.asked.write_text(wheel(site.wheels, needs=("more",)))
    wheel(site.wheels, name="more")
    with pytest.raises(libraries.Failed):
        libraries.download("brings")


def test_their_licenses(site, monkeypatch):
    plugin = registry.available()["brings"]
    assert [(u.name, u.version) for u in licenses.plugin_uses(plugin)] == [("Counting", "")]
    site.asked.write_text(wheel(site.wheels, needs=("more",)) + wheel(site.wheels, name="more", license="LicenseRef-Odd") + wheel(site.wheels, name="extra"))
    folder = libraries.download("brings")
    uses = licenses.plugin_uses(plugin)
    assert [(u.name, u.version, u.read()) for u in uses] == [("Counting", "1.0", "The license of counting."), ("more", "1.0", "The license of more.")]
    assert licenses.brought_problems(plugin, folder) == [
        "Brings: more is under LicenseRef-Odd, which nobody has looked at yet", "extra is installed, but on no list",
    ]  # fmt: skip


def test_the_command(site):
    cli = site.test_cli_runner()
    assert "brings no Python packages" in cli.invoke(args=["plugins", "libraries", "example"]).output
    done = cli.invoke(args=["plugins", "libraries", "brings"])
    assert done.exit_code == 0 and done.output.strip() == str(libraries.folder("brings"))


def test_its_approved_and_says_so_first(site):
    said = packages.describe(registry.available()["brings"])
    assert "Downloads the Python packages its own programs use from pypi.org: to count, about 1 KB" in [i["text"] for i in said["access"]]
    from sanjuro.plugin_host.manifest import in_short

    assert "online" in [kind for kind, _words, _line in in_short(said)]


def test_its_file_brings_them(make_app, tmp_path):
    app = make_app()
    folder = checkout(tmp_path / "checkout", wheel(tmp_path / "wheels"))
    done = app.test_cli_runner().invoke(args=["plugins", "pack", str(folder), "--out", str(tmp_path)])
    assert done.exit_code == 0, done.output
    path = tmp_path / "brings-1.0.0.zip"
    with zipfile.ZipFile(path) as z:
        assert z.read("requirements.txt") == (folder / "requirements.txt").read_bytes()
        assert any(i["key"] == "libraries" for i in json.loads(z.read("plugin.json"))["access"])
    with app.app_context():
        installer.install(path)
        assert (packages.current(app.config["PLUGIN_CODE"], "brings") / "requirements.txt").is_file()
        assert state.recorded("brings").state == "enabled"


@pytest.mark.parametrize("asked", [None, "counting"])
def test_one_that_says_one_thing_and_brings_another_is_refused(make_app, tmp_path, asked):
    app = make_app()
    folder = checkout(tmp_path / "checkout", asked)
    with pytest.raises(trial.Failed, match="requirements.txt"):
        trial.run("look", "brings", config=app.config, folder=folder)


def test_a_failed_child_s_last_lines_are_in_the_log(app):
    with app.app_context(), pytest.raises(RuntimeError) as failed:
        background.run_child([sys.executable, "-c", "import sys; sys.exit('one\\ntwo')"], lambda: False, lambda _line: None)
    assert (str(failed.value), failed.value.__notes__) == ("two", ["one\ntwo"])
