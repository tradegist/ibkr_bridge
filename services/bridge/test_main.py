"""Unit tests for main.py — logging setup and graceful shutdown on SIGTERM."""

import asyncio
import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import main
from client import IBClient


class TestGetLogLevel(unittest.TestCase):
    def test_defaults_to_info(self) -> None:
        with patch.dict(os.environ):
            os.environ.pop("LOG_LEVEL", None)
            self.assertEqual(main.get_log_level(), "INFO")

    def test_value_is_stripped_and_case_insensitive(self) -> None:
        with patch.dict(os.environ, {"LOG_LEVEL": " debug "}):
            self.assertEqual(main.get_log_level(), "DEBUG")

    def test_unknown_level_exits(self) -> None:
        with (
            patch.dict(os.environ, {"LOG_LEVEL": "verbose"}),
            self.assertRaisesRegex(SystemExit, "Invalid LOG_LEVEL='VERBOSE'"),
        ):
            main.get_log_level()


class TestWireLogger(unittest.TestCase):
    """LOG_LEVEL must never turn on ib_async's raw API message log."""

    def _logged(self, log_level: str) -> str:
        """Import main in a fresh interpreter and return what it logs.

        Logging is configured at import, and pytest's own root handlers
        turn basicConfig into a no-op in this process.
        """
        script = (
            "import logging, main\n"
            "logging.getLogger('ib-client').debug('bridge-debug')\n"
            "logging.getLogger('ib_async.client').debug('wire-debug')\n"
            "logging.getLogger('ib_async.client').info('wire-info')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=Path(main.__file__).parent,
            env={**os.environ, "LOG_LEVEL": log_level},
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stderr

    def test_debug_leaves_out_raw_messages(self) -> None:
        out = self._logged("DEBUG")
        self.assertIn("bridge-debug", out)
        self.assertIn("wire-info", out)
        self.assertNotIn("wire-debug", out)

    def test_higher_level_still_applies(self) -> None:
        self.assertNotIn("wire-info", self._logged("WARNING"))


class TestGracefulShutdown(unittest.IsolatedAsyncioTestCase):
    """amain() must stop cleanly on SIGTERM instead of waiting for SIGKILL."""

    async def asyncSetUp(self) -> None:
        self.ib_started = asyncio.Event()
        self.ib_cancelled = False
        self.client = MagicMock(spec=IBClient)
        self.client.ib = MagicMock()
        # Port 0: bind an ephemeral port, no clash with a running bridge.
        self.enterContext(patch.dict(os.environ, {"API_PORT": "0"}))
        self.enterContext(patch.object(main, "IBClient", return_value=self.client))
        self.enterContext(patch.object(main, "run_ib", new=self._fake_run_ib))

    async def _fake_run_ib(self, client: IBClient) -> None:
        self.ib_started.set()
        try:
            await asyncio.Event().wait()  # connected forever
        except asyncio.CancelledError:
            self.ib_cancelled = True
            raise

    async def _start(self) -> "asyncio.Task[None]":
        task = asyncio.get_running_loop().create_task(main.amain())
        # run_ib starts after the signal handlers are installed.
        async with asyncio.timeout(5):
            await self.ib_started.wait()
        return task

    async def test_sigterm_stops_bridge(self) -> None:
        task = await self._start()
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, timeout=5)
        self.assertTrue(self.ib_cancelled)
        self.client.shutdown.assert_called_once()

    async def test_ib_task_failure_still_shuts_down(self) -> None:
        async def failing_run_ib(client: IBClient) -> None:
            raise RuntimeError("boom")

        with (
            patch.object(main, "run_ib", new=failing_run_ib),
            self.assertRaisesRegex(RuntimeError, "boom"),
        ):
            async with asyncio.timeout(5):
                await main.amain()
        self.client.shutdown.assert_called_once()


if __name__ == "__main__":
    unittest.main()
