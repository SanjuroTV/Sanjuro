"""A second plugin, for the tests that need two: only a settings page. `tests/plugins/example` has the rest."""

from flask import Blueprint

from sanjuro.plugin_api import NavItem, Plugin
from sanjuro.plugin_api.web import superuser_required

NAME = "second"


def _blueprint():
    bp = Blueprint(NAME, __name__)

    @bp.route("/settings")
    @superuser_required
    def settings():
        return "Nothing to set."

    return bp


PLUGIN = Plugin(
    name=NAME,
    label="Second",
    version="1",
    description="Another plugin beside the example, for the tests.",
    license="Apache-2.0",
    package=__name__,
    nav=(NavItem(NAME, "Second", f"{NAME}.settings", "admin"),),
    settings_page=f"{NAME}.settings",
    blueprint=_blueprint,
)
