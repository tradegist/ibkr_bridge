"""Unit tests for auth middleware."""

import asyncio
import os
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from bridge_routes.middlewares import auth_middleware


async def _ok_handler(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


class TestAuthMiddleware(AioHTTPTestCase):
    """Auth middleware rejects requests when API_TOKEN is empty or wrong."""

    async def get_application(self) -> web.Application:
        app = web.Application(middlewares=[auth_middleware])
        app.router.add_get("/health", _ok_handler)
        app.router.add_get("/ibkr/order", _ok_handler)
        return app

    @patch.dict(os.environ, {"API_TOKEN": "test-token"})
    async def test_health_bypasses_auth(self) -> None:
        resp = await self.client.request("GET", "/health")
        self.assertEqual(resp.status, 200)

    @patch.dict(os.environ, {"API_TOKEN": "test-token"})
    async def test_missing_auth_header(self) -> None:
        resp = await self.client.request("GET", "/ibkr/order")
        self.assertEqual(resp.status, 401)

    @patch.dict(os.environ, {"API_TOKEN": "test-token"})
    async def test_invalid_token(self) -> None:
        resp = await self.client.request(
            "GET", "/ibkr/order",
            headers={"Authorization": "Bearer wrong-token"},
        )
        self.assertEqual(resp.status, 401)

    async def _get_status_line(self, authorization: bytes) -> bytes:
        """Send the header's bytes as they are, which an HTTP client library does not."""
        reader, writer = await asyncio.open_connection(self.server.host, self.server.port)
        try:
            writer.write(
                b"GET /ibkr/order HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
                b"Authorization: " + authorization + b"\r\n\r\n"
            )
            return await reader.readline()
        finally:
            writer.close()
            await writer.wait_closed()

    @patch.dict(os.environ, {"API_TOKEN": "test-token"})
    async def test_token_outside_ascii_is_a_wrong_token(self) -> None:
        """Anyone can send one: it must not end as a 500 with a traceback in the log."""
        for name, token in (("UTF-8", b"\xc3\xa9"), ("not UTF-8", b"\xe9")):
            with self.subTest(name), self.assertNoLogs(level="ERROR"):
                status_line = await self._get_status_line(b"Bearer " + token)
                self.assertEqual(status_line, b"HTTP/1.1 401 Unauthorized\r\n")

    @patch.dict(os.environ, {"API_TOKEN": "valid-token"})
    async def test_valid_token(self) -> None:
        resp = await self.client.request(
            "GET", "/ibkr/order",
            headers={"Authorization": "Bearer valid-token"},
        )
        self.assertEqual(resp.status, 200)

    @patch.dict(os.environ, {"API_TOKEN": ""})
    async def test_empty_api_token_rejects_all(self) -> None:
        """Empty API_TOKEN must return 500, not silently accept empty Bearer."""
        resp = await self.client.request(
            "GET", "/ibkr/order",
            headers={"Authorization": "Bearer "},
        )
        self.assertEqual(resp.status, 500)
        body = await resp.json()
        self.assertIn("misconfigured", body["error"])

    @patch.dict(os.environ, {"API_TOKEN": ""})
    async def test_empty_api_token_health_still_works(self) -> None:
        """Health endpoint works even when API_TOKEN is empty."""
        resp = await self.client.request("GET", "/health")
        self.assertEqual(resp.status, 200)


if __name__ == "__main__":
    unittest.main()
