"""``make sync S=caddy`` in shared mode, where Caddy belongs to the host project."""

import contextlib
import io
import os
import subprocess
import unittest.mock
from pathlib import Path

from cli.core import config
from cli.core.test_secret_files import StartServicesTestCase

_SNIPPET = "/opt/caddy-shared/domains/app.caddy"


class TestSyncCaddyInSharedMode(StartServicesTestCase):
    def setUp(self) -> None:
        super().setUp()
        config().service_map = {"web": "web", "proxy": "caddy", "caddy": "caddy"}
        # Undone by the patch of the whole environment in the parent's setUp.
        os.environ.update({"APP_DOMAIN": "app.example.com", "SSH_KEY": "/keys/test"})
        self.record_remote_steps("cli.core.deploy")
        self.uploaded: dict[str, str] = {}
        self.download_fails = False
        # What is checked out on this machine: not what the droplet runs.
        self._write_snippet(self.project_dir / "infra" / "caddy", "{$APP_DOMAIN} {\n  # local\n}\n")

    def _write_snippet(self, caddy_dir: Path, content: str) -> None:
        (caddy_dir / "domains").mkdir(parents=True)
        (caddy_dir / "domains" / "app.caddy").write_text(content)

    def _fake_download(self, cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        """Stand in for the ``scp`` that reads the droplet's copy of ``infra/caddy``."""
        self.assertEqual(cmd[:-1], [
            "scp", "-r", "-q", "-i", "/keys/test", "root@1.2.3.4:/opt/test-project/infra/caddy",
        ])
        if self.download_fails:
            raise subprocess.CalledProcessError(1, cmd)
        self._write_snippet(Path(cmd[-1]) / "caddy", "{$APP_DOMAIN} {\n  # deployed\n}\n")
        return subprocess.CompletedProcess(cmd, 0)

    def _sync(self, *services: str) -> None:
        def scp(local: str | Path, remote: str, ip: str) -> None:
            self.steps.append(f"scp {remote}")
            self.uploaded[remote] = Path(local).read_text()

        with unittest.mock.patch("cli.core.sync.subprocess.run", side_effect=self._fake_download), \
             unittest.mock.patch("cli.core.deploy.scp_file", side_effect=scp):
            self.run_sync(services=list(services))

    def _started(self) -> list[str]:
        """Return what follows ``up -d`` in each command that starts containers."""
        return [step.split(" up -d ")[1] for step in self.steps if " up -d" in step]

    def test_host_caddy_gets_the_new_values_and_no_container_restarts(self) -> None:
        """Without a service name, ``docker compose up`` would recreate them all."""
        self._sync("caddy")
        self.assertEqual(self._started(), [])
        self.assertEqual(self.uploaded, {_SNIPPET: "app.example.com {\n  # deployed\n}\n"})
        self.assertLess(self.step_index(f"scp {_SNIPPET}"), self.step_index("caddy reload"))

    def test_other_services_of_the_command_restart_without_caddy(self) -> None:
        self._sync("proxy", "web")
        self.assertEqual(self._started(), ["--force-recreate web"])
        self.assertLess(self.step_index(" up -d"), self.step_index("caddy reload"))

    def test_host_caddy_is_left_alone_when_it_is_not_named(self) -> None:
        for services in ((), ("web",)):
            with self.subTest(services=services):
                self.steps.clear()
                self._sync(*services)
                self.assertEqual(len(self._started()), 1)
                self.assertFalse([step for step in self.steps if "caddy reload" in step])
                self.assertEqual(self.uploaded, {})

    def test_standalone_mode_restarts_its_own_caddy(self) -> None:
        os.environ.update({"DEPLOY_MODE": "standalone", "SHARED_NETWORK": ""})
        self._sync("caddy")
        self.assertEqual(self._started(), ["--force-recreate caddy"])
        self.assertEqual(self.uploaded, {})

    def test_droplet_without_the_files_gets_a_clear_error_and_no_reload(self) -> None:
        self.download_fails = True
        with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit):
            self._sync("caddy")
        self.assertIn("Could not read the Caddy files of the last deploy", stderr.getvalue())
        self.assertFalse([step for step in self.steps if "caddy reload" in step])

    def test_deploy_sends_the_local_snippets(self) -> None:
        self.run_shared_deploy()
        self.assertIn(_SNIPPET, self.copies)
        self.assertLess(self.step_index(" up -d"), self.step_index("caddy reload"))
