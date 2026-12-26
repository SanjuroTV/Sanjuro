"""The library's rules and queries (`sanjuro.library`) load without the web layer (`sanjuro.web`)."""

import subprocess
import sys
from pathlib import Path

import sanjuro.library


def test_the_library_loads_without_the_web_layer():
    modules = sorted(p.stem for p in Path(sanjuro.library.__file__).parent.glob("*.py") if p.stem != "__init__")
    script = (
        "import importlib, sys\n"
        f"for name in {modules!r}:\n"
        "    importlib.import_module('sanjuro.library.' + name)\n"
        "print(sorted(m for m in sys.modules if m.startswith('sanjuro.web')))\n"
    )
    loaded = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True).stdout.strip()
    assert loaded == "[]"


def test_importing_the_web_package_loads_no_views():
    script = "import sys, sanjuro.web.util\nprint(sorted(m for m in sys.modules if m.startswith('sanjuro.web')))"
    loaded = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True).stdout.strip()
    assert loaded == "['sanjuro.web', 'sanjuro.web.util']"


def _imports(path):
    """Every module a file imports, lazy imports inside functions included, as absolute names."""
    import ast

    parts = path.with_suffix("").relative_to(Path(sanjuro.library.__file__).parent.parent.parent).parts
    package = list(parts[:-1]) if parts[-1] != "__init__" else list(parts[:-1])
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join(base + ([node.module] if node.module else []))
            found.update(f"{module}.{alias.name}" for alias in node.names)
            found.add(module)
    return found


def test_each_layer_imports_only_the_layers_below_it():
    """Infrastructure (models, db, ids, settings, fold) → library → web; auth sits beside the library and may use
    `web.util` only. No lazy import gets around it."""
    root = Path(sanjuro.library.__file__).parent.parent
    infra = ["models.py", "db.py", "public_ids.py", "settings.py", "fold.py", "config.py", "runs.py"]
    rules = [
        ([root / name for name in infra if (root / name).exists()], ("sanjuro.library", "sanjuro.web", "sanjuro.backup", "sanjuro.auth")),
        (sorted((root / "library").glob("*.py")), ("sanjuro.web",)),
        (sorted((root / "backup").glob("*.py")), ("sanjuro.web",)),
    ]
    wrong = []
    for files, forbidden in rules:
        for path in files:
            for module in _imports(path):
                if module.startswith(forbidden):
                    wrong.append(f"{path.relative_to(root)} imports {module}")
    for path in sorted((root / "auth").glob("*.py")):
        wrong += [f"{path.relative_to(root)} imports {m}" for m in _imports(path) if m.startswith("sanjuro.web") and not m.startswith("sanjuro.web.util")]
    assert wrong == []


def test_no_module_reaches_into_another_s_private_names():
    """A name another module uses is public: no `from x import _name`, no `module._name`."""
    import ast

    root = Path(sanjuro.library.__file__).parent.parent
    wrong = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text())
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                modules.update(alias.asname or alias.name for alias in node.names)
                wrong += [f"{path.relative_to(root)}: {alias.name}" for alias in node.names if alias.name.startswith("_") and not alias.name.startswith("__")]
            elif isinstance(node, ast.Import):
                modules.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in modules
                and node.attr.startswith("_") and not node.attr.startswith("__") and node.attr != "_get_current_object"
            ):
                wrong.append(f"{path.relative_to(root)}: {node.value.id}.{node.attr}")
    assert wrong == []


def test_page_data_imports_no_views():
    """`web/pages` is what pages show, as data: the HTML views (`web/browse`) and the API render it, so it
    imports neither, nor any other route module."""
    root = Path(sanjuro.library.__file__).parent.parent
    views = ("sanjuro.web.browse", "sanjuro.web.manage", "sanjuro.web.admin", "sanjuro.web.api", "sanjuro.web.images")
    wrong = [
        f"{path.relative_to(root)} imports {module}"
        for path in sorted((root / "web" / "pages").glob("*.py"))
        for module in _imports(path)
        if module.startswith(views)
    ]
    assert wrong == []


def test_the_api_and_the_browse_pages_import_neither_the_other():
    """`web/api` and `web/browse` both render `web/pages`; neither reaches into the other."""
    root = Path(sanjuro.library.__file__).parent.parent
    wrong = []
    for package, other in (("api", "sanjuro.web.browse"), ("browse", "sanjuro.web.api")):
        for path in sorted((root / "web" / package).glob("*.py")):
            wrong += [f"{path.relative_to(root)} imports {m}" for m in _imports(path) if m.startswith(other)]
    assert wrong == []
