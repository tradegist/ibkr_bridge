"""Tests for the project-specific CLI helpers in ``cli/__init__.py``."""

import os
import unittest
import unittest.mock

from cli import call_bridge_api, get_cli_env


class TestGetCliEnv(unittest.TestCase):
    def _get(self, **env_vars: str) -> str:
        with unittest.mock.patch.dict(os.environ, env_vars, clear=True):
            return get_cli_env()

    def test_defaults_to_prod(self) -> None:
        self.assertEqual(self._get(), "prod")

    def test_default_cli_env_is_used(self) -> None:
        self.assertEqual(self._get(DEFAULT_CLI_ENV="local"), "local")

    def test_cli_env_wins_over_the_default(self) -> None:
        self.assertEqual(self._get(CLI_ENV="local", DEFAULT_CLI_ENV="prod"), "local")

    def test_value_is_stripped(self) -> None:
        self.assertEqual(self._get(CLI_ENV=" local "), "local")

    def test_unknown_value_exits_and_names_the_variable(self) -> None:
        """A typo must not fall through to the droplet."""
        for name in ("CLI_ENV", "DEFAULT_CLI_ENV"):
            with self.subTest(name=name), self.assertRaises(SystemExit) as raised:
                self._get(**{name: "locl"})
            self.assertIn(f"Invalid {name}='locl'", str(raised.exception))


class TestCallBridgeApi(unittest.TestCase):
    def _called_url(self, **env_vars: str) -> str:
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        with unittest.mock.patch.dict(
            os.environ,
            {"API_TOKEN": "test-token", "SITE_DOMAIN": "trade.example.com", **env_vars},
            clear=True,
        ), unittest.mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
            call_bridge_api("/ibkr/order", data={"quantity": 1})
        request = urlopen.call_args.args[0]
        return str(request.full_url)

    def test_local_calls_the_local_stack(self) -> None:
        self.assertEqual(
            self._called_url(CLI_ENV="local"), "http://localhost:15101/ibkr/order",
        )

    def test_prod_calls_the_site_domain(self) -> None:
        self.assertEqual(
            self._called_url(CLI_ENV="prod"), "https://trade.example.com/ibkr/order",
        )

    def test_unknown_env_exits_before_any_request(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"CLI_ENV": "locl"}, clear=True), \
             unittest.mock.patch("urllib.request.urlopen") as urlopen, \
             self.assertRaises(SystemExit):
            call_bridge_api("/ibkr/order")
        urlopen.assert_not_called()
