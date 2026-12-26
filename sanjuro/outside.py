"""Calls to outside services (OMDb, TVmaze, …), which features someone turns on make in the background or on
request; a page never waits on one it didn't ask for. One way out: `get`, with the server's User-Agent, a timeout
and a size limit; an https address is never followed to one that isn't. Tests put their own transport in `OUTSIDE_TRANSPORT`."""

import urllib.error
import urllib.request

from flask import current_app

USER_AGENT = "Sanjuro (self-hosted video library)"
MAX_BYTES = 8 * 1024 * 1024


class _StaysSecure(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url.startswith("https:") and not newurl.startswith("https:"):
            raise urllib.error.URLError("it leads from https to an address without it")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_StaysSecure)


def urllib_transport(url, timeout, headers=None):
    """`(status, headers, body)` for a GET. Raises OSError (and its kin) when there's no answer at all."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, */*", **(headers or {})})
    try:
        with _opener.open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read(MAX_BYTES)
    except urllib.error.HTTPError as error:
        return error.code, {k.lower(): v for k, v in (error.headers or {}).items()}, error.read(MAX_BYTES)


def get(url, timeout, headers=None):
    transport = current_app.config.get("OUTSIDE_TRANSPORT") or urllib_transport
    return transport(url, timeout, headers)
