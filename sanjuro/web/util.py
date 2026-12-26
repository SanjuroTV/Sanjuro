"""Helpers every blueprint's views share."""

from urllib.parse import urlsplit

from flask import flash, jsonify, redirect, request


def safe_next(target):
    """`target` when it's a path on this site, else None.

    Browsers read a backslash as a slash, so `/\\evil.example` would leave the site like `//evil.example`;
    control characters can hide either. Anything with a scheme or a host is refused too.
    """
    if not target or not target.startswith("/") or target.startswith("//"):
        return None
    if "\\" in target or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


def local_next(fallback):
    """The form's `next` (else the query string's), when it's a path on this site; else `fallback`.

    Pages send the page they were opened on, so an action can go back there.
    """
    return safe_next(request.form.get("next")) or safe_next(request.args.get("next")) or fallback


def autosaving():
    """Whether the request is a settings form saving itself (`static/js/autosave.js` sends `X-Autosave`)."""
    return request.headers.get("X-Autosave") == "1"


def saved(to, errors=None, fields=None, message="Saved."):
    """A settings form's answer once what was valid is saved. To the page's script: JSON, `errors` by field name
    (each field refused, and why) and `fields` (what to show in a field instead of what was typed, such as a key
    shown masked). To a form posted without script: each reason and the `message` as flash messages, and a
    redirect to `to`."""
    errors = errors or {}
    if autosaving():
        return jsonify(errors=errors, fields=fields or {})
    for why in errors.values():
        flash(why)
    if not errors and message:
        flash(message)
    return redirect(to)
