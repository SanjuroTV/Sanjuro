"""About Sanjuro: its version and license, what the core uses, and what each installed plugin says it uses. Plain
data, for the web's About pages and the API.

Reads nothing from the database: the lists come from the packages installed here and the plugins' manifests, once per
process (`sanjuro.licenses`), and which plugins are installed from this process's memory (`plugin_host.state`).
"""

from ... import licenses
from ...plugin_host import registry, state


# Whose list something is on, in a license's address: the core's, or a plugin's by its name. The same thing can be on
# two lists with two texts.
CORE = "core"


def _software(item, owner):
    return {
        "owner": owner, "key": item.key, "name": item.name, "version": item.version, "license": item.license, "what": item.what,
        "about": item.about, "url": item.url, "license_url": item.license_url,
    }  # fmt: skip


def about():
    return {"name": "Sanjuro", "version": licenses.version(), "license": licenses.LICENSE}


def own_license():
    return {"license": licenses.LICENSE, "text": licenses.own_text()}


def core_licenses():
    """`{"families": [{"key", "label", "count"}], "software": [...]}`: groups in the page's order, software by name,
    each with its group's key (`family`)."""
    software = [{**_software(item, CORE), "family": item.family} for item in licenses.core()]
    counted = [
        {"key": key, "label": label, "count": sum(item["family"] == key for item in software)}
        for key, label in licenses.FAMILIES
    ]
    return {"families": [f for f in counted if f["count"]], "software": software}


def plugin_licenses():
    """`{"plugins": [...]}`: each installed plugin, on or off, by its label, with its own license and what it uses.
    One that says nothing of licenses isn't here; an admin sees so on Plugins → Manage."""
    found = []
    for name, plugin in registry.available().items():
        if not state.installed(name) or not (plugin.license or plugin.components):
            continue
        found.append({
            "name": name,
            "label": plugin.label,
            "version": plugin.version,
            "license": plugin.license,
            "license_url": plugin.license_url,
            "with_sanjuro": registry.bundled(name) and plugin.license == licenses.LICENSE,
            "uses": [_software(item, name) for item in licenses.plugin_uses(plugin)],
        })
    return {"plugins": sorted(found, key=lambda p: p["label"].lower())}


def license_text(owner, key=None):
    """`{"name", "license", "url", "license_url", "text"}`: one license in full, of the software `key` on `owner`'s
    list, or without a key, the plugin's own. `text` is empty when it came without one. None for what isn't listed."""
    plugin = registry.available().get(owner)
    if owner == CORE:
        listed = licenses.core()
    elif plugin is not None and state.installed(owner):
        listed = licenses.plugin_uses(plugin)
    else:
        return None
    if key is None:
        if plugin is None or not plugin.license:
            return None
        return {
            "name": plugin.label, "license": plugin.license, "url": "", "license_url": plugin.license_url,
            "text": licenses.plugin_text(plugin),
        }  # fmt: skip
    item = next((item for item in listed if item.key == key), None)
    if item is None:
        return None
    return {
        "name": item.name, "license": item.license, "url": item.url, "license_url": item.license_url, "text": item.read(),
    }  # fmt: skip
