"""Templates live with the views that render them, and every reference between them resolves."""

import ast
import re
from pathlib import Path

from jinja2 import nodes

import sanjuro

ROOT = Path(sanjuro.__file__).parent
FOLDER = {"browse": "browse/", "manage": "manage/", "admin": "admin/"}


def test_each_package_renders_its_own_templates():
    """`web/browse/` renders `templates/browse/`, and so on; the image chooser renders `templates/images/`."""
    wrong = []
    for path in sorted((ROOT / "web").rglob("*.py")):
        package = path.relative_to(ROOT / "web").parts[0]
        folder = FOLDER.get(package, "images/" if path.name == "images.py" else None)
        if folder is None:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[\w/]+\.html", node.value):
                if not node.value.startswith(folder):
                    wrong.append(f"{path.relative_to(ROOT)}: {node.value}")
    assert wrong == []


def test_every_extends_include_and_import_resolves(app):
    """A page the tests never render can't hide a broken path or a macro that moved away."""
    env = app.jinja_env
    names = set(env.list_templates(extensions=["html"]))
    exported = {}
    for name in names:
        tree = env.parse(env.loader.get_source(env, name)[0])
        exported[name] = {m.name for m in tree.find_all(nodes.Macro)} | {
            target.name for node in tree.body if isinstance(node, nodes.Assign) for target in [node.target] if isinstance(target, nodes.Name)
        }
    problems = []
    for name in sorted(names):
        tree = env.parse(env.loader.get_source(env, name)[0])
        for node in tree.find_all((nodes.Extends, nodes.Include, nodes.Import, nodes.FromImport)):
            if not isinstance(node.template, nodes.Const):
                continue
            target = node.template.value
            if target not in names:
                problems.append(f"{name}: {target} doesn't exist")
            elif isinstance(node, nodes.FromImport):
                for item in node.names:
                    imported = item[0] if isinstance(item, tuple) else item
                    if imported not in exported[target]:
                        problems.append(f"{name}: {target} has no {imported}")
    assert problems == []
    assert not any(name.startswith("library/") for name in names)
