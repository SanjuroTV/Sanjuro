"""What a plugin's files may hold, checked without running any of them: `flask plugins check`, `flask plugins pack`, and
the tests of the plugins here. It finds honest mistakes. It isn't a security check: a plugin is Python running in the
server."""

import ast
import re
from pathlib import Path

# What plugins reach only through the API: its sessions, `run_tool`, `run_child`, `fetch` and services (a lock is
# fine; a thread is started only by the core).
BANNED = {
    "sqlite3", "subprocess", "threading.Thread", "socket", "urllib.request", "urllib.error", "http.client", "requests",
    "multiprocessing",
}  # fmt: skip
# Flask's render in the plugin's scope, where the core's layout can't read what it needs.
RENDERERS = {"flask.render_template", "flask.render_template_string"}
OUTSIDE = re.compile(r"https?://")
# A plain link someone clicks: nothing is fetched until they do.
LINK = re.compile(r'<a\b[^>]*\bhref="https://[^"]*"')


def imports(path, package):
    """Every module the file imports, by its full name. `package`: the full name of the package the file is in."""
    parts, found = package.split("."), set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = parts[: len(parts) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def is_program(path):
    """Whether a module is run by itself (`Plugin.children`), not imported into the server."""
    return bool(re.search(r"""^if __name__ == ["']__main__["']:""", path.read_text(encoding="utf-8"), re.M))


def problems(folder, package, name):
    """What's wrong with the package in `folder` (`package`, its full name) of the plugin `name`: `["file: what"]`."""
    folder, found = Path(folder), []

    def wrong(path, what):
        found.append(f"{path.relative_to(folder).as_posix()}: {what}")

    for path in sorted(folder.rglob("*.py")):
        inside = path.relative_to(folder).parts[:-1]
        try:
            if is_program(path):
                continue
            modules = imports(path, ".".join([package, *inside]))
        except (SyntaxError, ValueError) as error:
            wrong(path, f"can't be read as Python: {error}")
            continue
        if inside[:1] == ("migrations",):
            continue  # Alembic runs them, in the scope of the plugin's own tables
        for module in sorted(modules):
            own = module == package or module.startswith(package + ".")
            if own or module == "sanjuro" or module == "sanjuro.plugin_api" or module.startswith("sanjuro.plugin_api."):
                continue
            if module.startswith(("sanjuro.plugins.", "tests.plugins.", "sanjuro_")):
                wrong(path, f"imports another plugin, {module}")
            elif module.startswith("sanjuro."):
                wrong(path, f"imports {module}; of Sanjuro, only sanjuro.plugin_api is for plugins")
            elif any(module == b or module.startswith(b + ".") for b in BANNED):
                wrong(path, f"imports {module}; the plugin API has what replaces it")
            elif module in RENDERERS:
                wrong(path, "renders with Flask; use sanjuro.plugin_api.web.render_template")
    templates = folder / "templates"
    for path in sorted(templates.rglob("*.html")):
        body = path.read_text(encoding="utf-8")
        if path.relative_to(templates).parts[0] != name:
            wrong(path, f"templates go in templates/{name}/, so they can't be taken for another's")
        if "<style" in body or " style=" in body:
            wrong(path, "has styles of its own; they go in the plugin's stylesheet")
        if "<script" in body:
            wrong(path, "has a script; scripts are files, put in with `script` from _plugins.html")
        if OUTSIDE.search(LINK.sub("", body)):
            wrong(path, "names an outside address; a page loads nothing from outside the server")
    for path in sorted((folder / "static").rglob("*.js")):
        if OUTSIDE.search(path.read_text(encoding="utf-8")):
            wrong(path, "names an outside address; a page loads nothing from outside the server")
    for path in sorted((folder / "static").rglob("*.css")):
        for what in style_problems(path.read_text(encoding="utf-8"), name):
            wrong(path, what)
    return found


def style_problems(css, name):
    """A plugin's stylesheet is on every page while it's on, so each of its rules is about its own classes
    (`.<name>-…`), and it loads nothing."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found = []
    if re.search(r"@import|@font-face", css) or re.search(r"url\(\s*['\"]?(?!#|data:)", css):
        found.append("loads something; a stylesheet has only rules")
    own = re.compile(rf"\.{re.escape(name)}(?![A-Za-z0-9_])")
    # `[in a block whose insides aren't selectors]`, a level for each `{`.
    levels = [False]
    for text, mark in re.findall(r"([^{};]*)([{};])", css):
        selector = " ".join(text.split())
        if mark == "}":
            if len(levels) > 1:
                levels.pop()
        elif mark == "{":
            if selector.startswith("@"):
                levels.append(selector.startswith("@keyframes"))
                if selector.startswith("@keyframes") and not selector.split()[-1].startswith(name):
                    found.append(f"{selector}: its name must start with {name}")
                continue
            if not levels[-1]:
                for part in _parts(selector):
                    if not own.search(part):
                        found.append(f"{part}: every rule must name one of the plugin's own classes (.{name}-…)")
            levels.append(True)
    return found


def _parts(selector):
    """A selector list's selectors: split at its commas, but not those inside `:is(…)`."""
    parts, depth, last = [], 0, 0
    for at, character in enumerate(selector):
        depth += (character == "(") - (character == ")")
        if character == "," and depth == 0:
            parts.append(selector[last:at].strip())
            last = at + 1
    return [*parts, selector[last:].strip()]
