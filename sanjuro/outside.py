"""Calls to outside services (OMDb, TVmaze, …), which features someone turns on make in the background or on
request; a page never waits on one it didn't ask for. One way out: `get`, with the server's User-Agent, a timeout
and a size limit. Tests put their own transport in `OUTSIDE_TRANSPORT`."""

import urllib.error
import urllib.request

from flask import current_app

USER_AGENT = "Sanjuro (self-hosted video library)"
MAX_BYTES = 8 * 1024 * 1024


def urllib_transport(url, timeout):
    """`(status, headers, body)` for a GET. Raises OSError (and its kin) when there's no answer at all."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json, */*"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310  (https URLs callers build)
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read(MAX_BYTES)
    except urllib.error.HTTPError as error:
        return error.code, {k.lower(): v for k, v in (error.headers or {}).items()}, error.read(MAX_BYTES)


def get(url, timeout):
    transport = current_app.config.get("OUTSIDE_TRANSPORT") or urllib_transport
    return transport(url, timeout)
