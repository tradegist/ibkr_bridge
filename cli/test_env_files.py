"""Tests for ``env_files.py``: no production value may reach the local stack.

Everything runs in a throwaway project directory with made-up env files, never
on those of the developer.
"""

import argparse
import contextlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from dataclasses import replace
from pathlib import Path

from cli import PROJECT_DIR, order
from cli.core import config, set_config
from cli.env_files import REQUIRED_LOCAL_VARS, load_env_of_stack, load_local_env, read_env_file

_LOCAL_TEMPLATE = PROJECT_DIR / "env_examples/env.local"
_PRODUCTION = "production-value"
_COMPOSE_FILES = ("docker-compose.yml", "docker-compose.local.yml")
# What the docker command needs of the environment, which each test empties.
_DOCKER_ENV = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}


def _has_docker_compose() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0


def _write_production_env_files(project_dir: Path) -> None:
    """Set every variable of the templates, commented out ones included, to one marker."""
    for name in ("env", "env.droplet"):
        template = (PROJECT_DIR / "env_examples" / name).read_text()
        variables = re.findall(r"^(?:# ?)?([A-Z][A-Z0-9_]*)=", template, re.MULTILINE)
        (project_dir / f".{name}").write_text(
            "".join(f"{variable}={_PRODUCTION}\n" for variable in variables)
        )


class EnvFilesTestCase(unittest.TestCase):
    """A project directory with production env files, and an empty environment."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project_dir = Path(tmp.name)
        self.addCleanup(set_config, config())
        set_config(replace(config(), project_dir=self.project_dir))
        _write_production_env_files(self.project_dir)
        env = unittest.mock.patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def write_local_env(self, **changes: str) -> None:
        """Write .env.local: the template filled in, with *changes*."""
        values = read_env_file(_LOCAL_TEMPLATE)
        values |= {name: f"local-{name}" for name, value in values.items() if not value}
        values |= changes
        (self.project_dir / ".env.local").write_text(
            "".join(f"{name}={value}\n" for name, value in values.items())
        )

    def error_of_load_local_env(self) -> str:
        printed = io.StringIO()
        with contextlib.redirect_stderr(printed), self.assertRaises(SystemExit):
            load_local_env()
        return printed.getvalue()


class TestLoadEnvOfStack(EnvFilesTestCase):
    def test_local_loads_only_the_local_file(self) -> None:
        self.write_local_env()
        load_env_of_stack("local")
        self.assertEqual(dict(os.environ), read_env_file(self.project_dir / ".env.local"))

    def test_prod_does_not_load_the_local_file(self) -> None:
        self.write_local_env(ONLY_LOCAL="1")
        load_env_of_stack("prod")
        self.assertEqual(os.environ["API_TOKEN"], _PRODUCTION)
        self.assertNotIn("ONLY_LOCAL", os.environ)


class TestLoadLocalEnv(EnvFilesTestCase):
    def test_missing_file_says_how_to_create_it(self) -> None:
        self.assertIn("cp env_examples/env.local .env.local", self.error_of_load_local_env())

    def test_every_missing_variable_is_named(self) -> None:
        shutil.copy(_LOCAL_TEMPLATE, self.project_dir / ".env.local")
        error = self.error_of_load_local_env()
        self.assertIn(
            "does not set TWS_USERID, TWS_PASSWORD, VNC_SERVER_PASSWORD, API_TOKEN.", error,
        )
        self.assertNotIn(_PRODUCTION, error)

    def test_variable_of_the_shell_does_not_count(self) -> None:
        """It would hide what the next shell lacks."""
        self.write_local_env(API_TOKEN="")
        os.environ["API_TOKEN"] = "exported"
        self.assertIn("does not set API_TOKEN.", self.error_of_load_local_env())

    def test_required_variables_are_those_of_the_compose_file(self) -> None:
        compose = (PROJECT_DIR / "docker-compose.yml").read_text()
        self.assertEqual(set(REQUIRED_LOCAL_VARS), set(re.findall(r"\$\{(\w+):\?", compose)))


class TestOrder(EnvFilesTestCase):
    _ARGS = argparse.Namespace(
        quantity=1, symbol="AAPL", order_type="MKT", limit_price=None,
        currency="USD", exchange="SMART", tif="DAY", outside_rth=False,
    )

    def test_local_order_goes_to_the_local_stack_with_its_token(self) -> None:
        self.write_local_env()
        os.environ["CLI_ENV"] = "local"
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        with unittest.mock.patch("urllib.request.urlopen", return_value=response) as urlopen, \
             contextlib.redirect_stdout(io.StringIO()):
            order.run(self._ARGS)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://localhost:15101/ibkr/order")
        self.assertEqual(request.get_header("Authorization"), "Bearer local-API_TOKEN")

    def test_local_order_is_not_sent_without_a_local_env_file(self) -> None:
        os.environ["CLI_ENV"] = "local"
        with unittest.mock.patch("urllib.request.urlopen") as urlopen, \
             contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            order.run(self._ARGS)
        urlopen.assert_not_called()


class TestLocalEnvFile(unittest.TestCase):
    def test_template_trades_on_paper_and_holds_no_login_or_token(self) -> None:
        variables = read_env_file(_LOCAL_TEMPLATE)
        self.assertEqual(variables["TRADING_MODE"], "paper")
        for name in ("TWS_USERID", "TWS_PASSWORD", "VNC_SERVER_PASSWORD", "API_TOKEN"):
            self.assertEqual(variables[name], "", name)

    def test_is_gitignored(self) -> None:
        """The rsync of ``make sync`` skips only what .gitignore lists."""
        self.assertIn(".env.local", (PROJECT_DIR / ".gitignore").read_text().splitlines())


class TestMakefile(EnvFilesTestCase):
    """The local targets, run with a stand-in ``docker`` that records how it was called."""

    def setUp(self) -> None:
        super().setUp()
        self.write_local_env()
        shutil.copy(PROJECT_DIR / "Makefile", self.project_dir)
        self.calls = self.project_dir / "calls"
        docker = self.project_dir / "bin/docker"
        docker.parent.mkdir()
        docker.write_text(f'#!/bin/sh\n{{ echo "docker $*"; env; }} >> "{self.calls}"\n')
        docker.chmod(0o755)

    def test_every_local_target_gives_compose_only_the_local_file(self) -> None:
        # PYTHON=true: check-local-env would look in the real project directory.
        # The exported API_TOKEN takes the value of any file the recipe loads.
        env = {"PATH": f"{self.project_dir / 'bin'}:{_DOCKER_ENV['PATH']}", "API_TOKEN": "exported"}
        for target in ("local-up", "local-down", "sync", "logs", "stats"):
            with self.subTest(target=target):
                self.calls.write_text("")
                result = subprocess.run(
                    ["make", target, "ENV=local", "PYTHON=true"],
                    cwd=self.project_dir, env=env, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.calls.read_text()
                compose_calls = re.findall(r"^docker compose .*$", calls, re.MULTILINE)
                self.assertEqual(len(compose_calls), 1, calls)
                self.assertIn(" --env-file .env.local ", compose_calls[0])
                self.assertIn("API_TOKEN=exported", calls)
                self.assertNotIn(_PRODUCTION, calls)

    def test_local_order_is_given_to_the_cli_as_local_without_a_production_value(self) -> None:
        """Without CLI_ENV=local the CLI follows DEFAULT_CLI_ENV: the order goes to the droplet."""
        python = self.project_dir / "bin/python"
        python.write_text(f'#!/bin/sh\n{{ echo "python $*"; env; }} >> "{self.calls}"\n')
        python.chmod(0o755)
        result = subprocess.run(
            ["make", "order", "ENV=local", "Q=1", "SYM=AAPL", "T=MKT", f"PYTHON={python}"],
            cwd=self.project_dir, env={"PATH": _DOCKER_ENV["PATH"], "API_TOKEN": "exported"},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text()
        self.assertEqual(re.findall(r"^python .*$", calls, re.MULTILINE), ["python -m cli order 1 AAPL MKT"])
        self.assertIn("\nCLI_ENV=local\n", calls)
        self.assertIn("API_TOKEN=exported", calls)
        self.assertNotIn(_PRODUCTION, calls)


class TestLocalComposeFile(unittest.TestCase):
    def test_every_port_is_published_on_this_machine_only(self) -> None:
        """The API places orders, and the VNC page controls the gateway."""
        compose_file = (PROJECT_DIR / "docker-compose.local.yml").read_text()
        published_ports = re.findall(r'^\s+- "([^"]*\d+:\d+)"$', compose_file, re.MULTILINE)
        self.assertEqual(len(published_ports), 3)
        for published_port in published_ports:
            self.assertTrue(published_port.startswith("127.0.0.1:"), published_port)


@unittest.skipUnless(_has_docker_compose(), "needs Docker Compose")
class TestLocalStack(EnvFilesTestCase):
    """What Compose makes of the files. Starts nothing, and needs no running Docker."""

    def test_no_production_value_reaches_a_service(self) -> None:
        for name in _COMPOSE_FILES:
            shutil.copy(PROJECT_DIR / name, self.project_dir)
        self.write_local_env()
        makefile = (PROJECT_DIR / "Makefile").read_text()
        (command,) = re.findall(r"^LOCAL_COMPOSE = (.*)$", makefile, re.MULTILINE)
        result = subprocess.run(
            [*command.replace("$(LOCAL_ENV)", ".env.local").split(), "--profile", "*", "config"],
            cwd=self.project_dir, env=_DOCKER_ENV, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(" TWS_USERID: local-TWS_USERID", result.stdout)
        self.assertIn(" API_TOKEN: local-API_TOKEN", result.stdout)
        self.assertNotIn(_PRODUCTION, result.stdout)
