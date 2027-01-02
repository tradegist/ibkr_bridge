"""Tests for the project-specific CLI helpers in ``cli/__init__.py``."""

import contextlib
import io
import os
import re
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from cli import PROJECT_DIR, call_bridge_api, get_cli_env, get_vnc_allowed_ips
from cli.core import config, pre_sync_checks
from cli.core.sync import _test_subprocess_env


class TestGetCliEnv(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project_dir = Path(tmp.name)

    def _get(self, **env_vars: str) -> str:
        """Call the getter in a throwaway project directory, and check it loads nothing."""
        config = unittest.mock.Mock(project_dir=self.project_dir)
        with unittest.mock.patch.dict(os.environ, env_vars, clear=True), \
             unittest.mock.patch("cli.core._config", config):
            cli_env = get_cli_env()
            self.assertEqual(dict(os.environ), env_vars)
        return cli_env

    def test_default_is_read_from_the_env_files(self) -> None:
        for name in (".env", ".env.droplet"):
            with self.subTest(name=name):
                path = self.project_dir / name
                path.write_text("API_TOKEN=production\nDEFAULT_CLI_ENV=local\n")
                self.assertEqual(self._get(), "local")
                self.assertEqual(self._get(CLI_ENV="prod"), "prod")
                path.unlink()

    def test_leftover_bridge_env_in_an_env_file_exits(self) -> None:
        for name in (".env", ".env.droplet"):
            with self.subTest(name=name):
                path = self.project_dir / name
                path.write_text("BRIDGE_ENV=local\n")
                with self.assertRaises(SystemExit) as raised:
                    self._get(CLI_ENV="local")
                self.assertIn("BRIDGE_ENV was renamed to CLI_ENV", str(raised.exception))
                path.unlink()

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

    def test_leftover_bridge_env_exits_even_when_another_variable_is_set(self) -> None:
        others: list[dict[str, str]] = [{}, {"CLI_ENV": "local"}, {"DEFAULT_CLI_ENV": "local"}]
        for other in others:
            with self.subTest(other=other), self.assertRaises(SystemExit) as raised:
                self._get(BRIDGE_ENV="local", **other)
            self.assertIn("BRIDGE_ENV was renamed to CLI_ENV", str(raised.exception))

    def test_empty_bridge_env_is_ignored(self) -> None:
        self.assertEqual(self._get(BRIDGE_ENV="", CLI_ENV="local"), "local")


class TestMakefileResolveEnv(unittest.TestCase):
    """The Makefile's ``_RESOLVE_ENV``, run by a probe target that only prints its result."""

    def _resolve(self, *make_args: str, **env_vars: str) -> subprocess.CompletedProcess[str]:
        probe = (
            f"include {PROJECT_DIR / 'Makefile'}\n"
            "probe-cli-env:\n"
            "\t@$(_RESOLVE_ENV) echo \"env=$$env\"\n"
        )
        # _LOAD_ENV_FILES is emptied so that the result does not depend on the
        # developer's own env files.
        return subprocess.run(
            ["make", "-f", "-", "probe-cli-env", "_LOAD_ENV_FILES=", *make_args],
            input=probe, capture_output=True, text=True, check=False,
            cwd=tempfile.gettempdir(), env={"PATH": os.environ["PATH"], **env_vars},
        )

    def test_env_argument_selects_the_stack(self) -> None:
        result = self._resolve("ENV=local")
        self.assertEqual((result.returncode, result.stdout), (0, "env=local\n"), result.stderr)

    def test_leftover_bridge_env_exits_even_when_env_is_given(self) -> None:
        cases: list[list[str]] = [[], ["ENV=local"]]
        for make_args in cases:
            with self.subTest(make_args=make_args):
                result = self._resolve(*make_args, BRIDGE_ENV="local")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn("BRIDGE_ENV was renamed to CLI_ENV", result.stderr)

    def test_empty_bridge_env_is_ignored(self) -> None:
        result = self._resolve(BRIDGE_ENV="", CLI_ENV="local")
        self.assertEqual((result.returncode, result.stdout), (0, "env=local\n"), result.stderr)


class TestDeployRefusesAnApiTokenThatCouldBeGuessed(unittest.TestCase):
    """Nothing slows down whoever tries tokens against the droplet, and one places orders."""

    def _run(self, **env_vars: str) -> tuple[bool, str]:
        """Run the checks ``sync`` and ``deploy`` start with.

        Returns whether the command would go on, and what was printed as an error.
        """
        goes_on = False
        stderr = io.StringIO()
        with unittest.mock.patch.dict(os.environ, env_vars, clear=True), \
             contextlib.redirect_stderr(stderr), \
             contextlib.suppress(SystemExit), pre_sync_checks():
            goes_on = True
        return goes_on, stderr.getvalue()

    def test_long_token_passes(self) -> None:
        self.assertEqual(self._run(API_TOKEN="0123456789abcdef" * 2), (True, ""))

    def test_token_that_is_not_set_is_not_looked_at(self) -> None:
        """Whether it is required is checked elsewhere (``required_env``)."""
        self.assertEqual(self._run(), (True, ""))
        self.assertEqual(self._run(API_TOKEN=" "), (True, ""))

    def test_short_token_stops_the_command_and_is_not_repeated(self) -> None:
        # The bridge strips the token, so the spaces do not count.
        goes_on, error = self._run(API_TOKEN=" short-and-easy-to-guess-0123456 ")
        self.assertFalse(goes_on)
        self.assertIn("API_TOKEN is shorter than 32 characters", error)
        self.assertNotIn("31", error)
        self.assertNotIn("short-and-easy", error)


class TestDeployRefusesAVncAllowListThatCaddyWouldRefuse(unittest.TestCase):
    """Caddy does not start with an entry it cannot read, and it serves the API too."""

    def _run(self, allowed_ips: str) -> tuple[bool, str]:
        """Run the checks ``sync`` and ``deploy`` start with.

        Returns whether the command would go on, and what was printed as an error.
        """
        goes_on = False
        stderr = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"VNC_ALLOWED_IPS": allowed_ips}, clear=True), \
             contextlib.redirect_stderr(stderr), \
             contextlib.suppress(SystemExit), pre_sync_checks():
            goes_on = True
        return goes_on, stderr.getvalue()

    def test_addresses_and_ranges_of_both_families_pass(self) -> None:
        allowed_ips = " 203.0.113.7  198.51.100.0/24 2001:db8::1 2001:db8::/32 "
        self.assertEqual(self._run(allowed_ips), (True, ""))

    def test_ranges_of_every_address_pass(self) -> None:
        self.assertEqual(self._run("0.0.0.0/0 ::/0"), (True, ""))

    def test_list_that_is_not_set_or_empty_passes(self) -> None:
        self.assertEqual(self._run(""), (True, ""))
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(get_vnc_allowed_ips(), [])

    def test_getter_returns_the_entries(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"VNC_ALLOWED_IPS": "203.0.113.7 2001:db8::/32"}):
            self.assertEqual(get_vnc_allowed_ips(), ["203.0.113.7", "2001:db8::/32"])

    def test_entry_that_caddy_cannot_read_stops_the_command_and_is_not_repeated(self) -> None:
        cases = {
            "192.0.2": "Entry 1",
            "192.0.2.7 vnc.example.com": "Entry 2",
            "192.0.2.7,198.51.100.9": "Entry 1",
            "192.0.2.7 198.51.100.0/33": "Entry 2",
            "203.0.113.0/255.255.255.0": "Entry 1",
            "192.0.2.7 203.0.113.7/032": "Entry 2",
        }
        for allowed_ips, position in cases.items():
            with self.subTest(allowed_ips=allowed_ips):
                goes_on, error = self._run(allowed_ips)
                self.assertFalse(goes_on)
                self.assertIn(f"{position} of VNC_ALLOWED_IPS is not an IP address", error)
                for entry in allowed_ips.split():
                    self.assertNotIn(entry, error)


# A variable that Compose fills in: ``${NAME}``, ``${NAME:-default}`` or ``$NAME``,
# in either case. ``$$`` is an escaped dollar sign, not a variable.
_COMPOSE_VARIABLE = r"(?<!\$)\$\{?([A-Za-z_][A-Za-z0-9_]*)"


class TestPreDeployTestsGetNoProductionValue(unittest.TestCase):
    """``sync`` loads ``.env``, then runs the unit and the E2E tests."""

    def test_no_variable_of_the_compose_files_reaches_them(self) -> None:
        """Compose prefers an exported variable to ``--env-file .env.test``.

        With the production login, the E2E gateway takes over the droplet's
        IBKR session.
        """
        names = {
            name
            for file in ("docker-compose.yml", "docker-compose.test.yml")
            for name in re.findall(_COMPOSE_VARIABLE, (PROJECT_DIR / file).read_text())
        }
        self.assertLessEqual({"TWS_USERID", "TWS_PASSWORD", "API_TOKEN"}, names)
        production = dict.fromkeys(names, "production")
        with unittest.mock.patch.dict(os.environ, {"PATH": "/bin", **production}, clear=True):
            self.assertEqual(_test_subprocess_env(config()), {"PATH": "/bin"})

    def test_the_cli_own_credentials_do_not_reach_them(self) -> None:
        credentials = {"DO_API_TOKEN": "production", "VNC_BASIC_AUTH_HASH": "production"}
        with unittest.mock.patch.dict(os.environ, credentials, clear=True):
            self.assertEqual(_test_subprocess_env(config()), {})


class TestCallBridgeApi(unittest.TestCase):
    def _called_url(self, cli_env: str) -> str:
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        with unittest.mock.patch.dict(
            os.environ,
            {"API_TOKEN": "test-token", "SITE_DOMAIN": "trade.example.com"},
            clear=True,
        ), unittest.mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
            call_bridge_api("/ibkr/order", cli_env=cli_env, data={"quantity": 1})
        request = urlopen.call_args.args[0]
        return str(request.full_url)

    def test_local_calls_the_local_stack(self) -> None:
        self.assertEqual(self._called_url("local"), "http://localhost:15101/ibkr/order")

    def test_prod_calls_the_site_domain(self) -> None:
        self.assertEqual(self._called_url("prod"), "https://trade.example.com/ibkr/order")

    def test_unknown_env_exits_before_any_request(self) -> None:
        with unittest.mock.patch("urllib.request.urlopen") as urlopen, \
             self.assertRaises(SystemExit):
            call_bridge_api("/ibkr/order", cli_env="locl")
        urlopen.assert_not_called()
