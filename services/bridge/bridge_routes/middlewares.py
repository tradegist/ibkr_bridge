"""Authentication middleware for the IBKR Bridge API."""

import hmac
import logging
import os

from aiohttp import web
from aiohttp.typedefs import Handler

from bridge_routes.constants import AUTH_PREFIX

log = logging.getLogger("routes")


def get_api_token() -> str:
    return os.environ.get("API_TOKEN", "").strip()


def _encode_header(value: str) -> bytes:
    """Return the bytes of a header's value, as they were sent.

    ``hmac.compare_digest`` raises for text with a character outside ASCII,
    which a header can hold, so tokens are compared as bytes. aiohttp decodes
    a header with ``surrogateescape``: a byte that is not UTF-8 becomes a
    character that a plain ``encode()`` refuses.
    """
    return value.encode("utf-8", "surrogateescape")


@web.middleware
async def auth_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Verify Bearer token on all routes under AUTH_PREFIX."""
    if request.path.startswith(f"{AUTH_PREFIX}/"):
        api_token = get_api_token()
        if not api_token:
            log.error("API_TOKEN not configured — rejecting request")
            return web.json_response({"error": "Server misconfigured"}, status=500)
        auth = request.headers.get("Authorization", "")
        if not hmac.compare_digest(_encode_header(auth), _encode_header(f"Bearer {api_token}")):
            return web.json_response({"error": "Unauthorized"}, status=401)
    return await handler(request)
