"""About Sanjuro as JSON: its version and license, and the licenses of what it and the installed plugins use. For
every account, with or without a profile picked. The web's About pages read the same (`web/pages/about.py`)."""

from functools import wraps

from flask import g, jsonify

from ..common import api_bp
from ..pages import about as data
from .common import error


def signed_in(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.principal.is_authenticated:
            return error(401, "signed_out")
        return view(*args, **kwargs)

    return wrapped


@api_bp.get("/about")
@signed_in
def about():
    return jsonify(data.about())


@api_bp.get("/about/license")
@signed_in
def own_license():
    return jsonify(data.own_license())


@api_bp.get("/about/core-licenses")
@signed_in
def core_licenses():
    return jsonify(data.core_licenses())


@api_bp.get("/about/plugin-licenses")
@signed_in
def plugin_licenses():
    return jsonify(data.plugin_licenses())


@api_bp.get("/about/license-text/<owner>")
@api_bp.get("/about/license-text/<owner>/<key>")
@signed_in
def license_text(owner, key=None):
    found = data.license_text(owner, key)
    return jsonify(found) if found is not None else error(404)
