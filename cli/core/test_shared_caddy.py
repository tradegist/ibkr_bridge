"""``make sync S=caddy`` in shared mode, where Caddy belongs to the host project."""

import contextlib
import io
import itertools
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from cli.core import config
from cli.core.deploy import (
    _CADDY_NOT_RUNNING,
    _SNIPPETS_REFUSED,
    _install_snippets_command,
)
from cli.core.test_secret_files import StartServicesTestCase

# Not the name that Caddy reads: see TestInstallSnippetsCommand.
_SENT_SNIPPET = "/opt/caddy-shared/domains/app.caddy.incoming"


class TestSyncCaddyInSharedMode(StartServicesTestCase):
    def setUp(self) -> None:
        super().setUp()
        config().service_map = {"web": "web", "proxy": "caddy", "caddy": "caddy"}
        # Undone by the patch of the whole environment in the parent's setUp.
        os.environ.update({"APP_DOMAIN": "app.example.com", "SSH_KEY": "/keys/test"})
        self.record_remote_steps("cli.core.deploy")
        self.uploaded: dict[str, str] = {}
        self.download_fails = False
        self.deployed_subdir = "domains"
        self.deployed_snippet = "{$APP_DOMAIN} {\n  # deployed\n}\n"
        # What is checked out on this machine: not what the droplet runs.
        self._write_snippet(self.project_dir / "infra" / "caddy" / "domains",
                            "{$APP_DOMAIN} {\n  # local\n}\n")

    def _write_snippet(self, snippet_dir: Path, content: str) -> None:
        snippet_dir.mkdir(parents=True, exist_ok=True)
        (snippet_dir / "app.caddy").write_text(content)

    def _fake_download(self, cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        """Stand in for the ``scp`` that reads the droplet's copy of ``infra/caddy``."""
        self.assertEqual(cmd[:-1], [
            "scp", "-r", "-q", "-i", "/keys/test", "root@1.2.3.4:/opt/test-project/infra/caddy",
        ])
        self.steps.append("download")
        if self.download_fails:
            raise subprocess.CalledProcessError(1, cmd)
        self._write_snippet(Path(cmd[-1]) / "caddy" / self.deployed_subdir, self.deployed_snippet)
        return subprocess.CompletedProcess(cmd, 0)

    def _sync(self, *services: str, local_files: bool = False) -> None:
        def scp(local: str | Path, remote: str, ip: str) -> None:
            self.steps.append(f"scp {remote}")
            self.uploaded[remote] = Path(local).read_text()

        with unittest.mock.patch("cli.core.sync.subprocess.run", side_effect=self._fake_download), \
             unittest.mock.patch("cli.core.deploy.scp_file", side_effect=scp):
            self.run_sync(services=list(services), local_files=local_files)

    def _started(self) -> list[str]:
        """Return what follows ``up -d`` in each command that starts containers."""
        return [step.split(" up -d ")[1] for step in self.steps if " up -d" in step]

    def test_host_caddy_gets_the_new_values_and_no_container_restarts(self) -> None:
        """Without a service name, ``docker compose up`` would recreate them all."""
        self._sync("caddy")
        self.assertEqual(self._started(), [])
        self.assertEqual(self.uploaded, {_SENT_SNIPPET: "app.example.com {\n  # deployed\n}\n"})
        self.assertLess(self.step_index(f"scp {_SENT_SNIPPET}"), self.step_index("caddy reload"))

    def test_local_files_are_sent_before_the_snippets_are_read_back(self) -> None:
        """With LOCAL_FILES=1, the way to put a changed snippet online."""
        self._sync("caddy", local_files=True)
        self.assertEqual(self._started(), [])
        order = [self.step_index(step)
                 for step in ("rsync", "download", f"scp {_SENT_SNIPPET}", "caddy reload")]
        self.assertEqual(order, sorted(order))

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

    def test_droplet_snippet_cannot_read_a_variable_that_no_local_snippet_reads(self) -> None:
        """Whoever can write on the droplet would receive any local secret."""
        os.environ["DO_API_TOKEN"] = "made-up-token"
        placeholders = ("{$DO_API_TOKEN}", "{$DO_API_TOKEN:none}", "{$DO_API_TOKEN:-none}")
        for subdir, placeholder in itertools.product(("sites", "domains"), placeholders):
            with self.subTest(subdir=subdir, placeholder=placeholder):
                self.steps.clear()
                self.uploaded.clear()
                self.deployed_subdir = subdir
                self.deployed_snippet = f"{{$APP_DOMAIN}} {{\n  # {placeholder}\n}}\n"
                with contextlib.redirect_stderr(io.StringIO()) as stderr, \
                     self.assertRaises(SystemExit):
                    self._sync("caddy")
                self.assertIn("read DO_API_TOKEN, which no local snippet reads", stderr.getvalue())
                # Before the other remedy, which would send files older than the droplet's.
                self.assertIn("update them (`git pull`)", stderr.getvalue())
                self.assertIn("make sync LOCAL_FILES=1 S=caddy", stderr.getvalue())
                self.assertNotIn("made-up-token", stderr.getvalue())
                self.assertEqual(self.uploaded, {})
                self.assertFalse([step for step in self.steps if "caddy reload" in step])

    def test_each_failure_of_the_reload_says_which_snippets_are_in_place(self) -> None:
        for status, message in (
            (_SNIPPETS_REFUSED, "The former snippets are back in place"),
            (_CADDY_NOT_RUNNING, "The new snippets are in place, but nothing has checked them"),
        ):
            with self.subTest(status=status), \
                 unittest.mock.patch("cli.core.deploy._install_snippets_command",
                                     side_effect=subprocess.CalledProcessError(status, "ssh")), \
                 contextlib.redirect_stderr(io.StringIO()) as stderr, \
                 self.assertRaises(SystemExit):
                self._sync("caddy")
            self.assertIn(message, stderr.getvalue())

    def test_lost_connection_is_not_taken_for_an_answer_of_caddy(self) -> None:
        self.failing_step = "caddy reload"
        with self.assertRaises(subprocess.CalledProcessError):
            self._sync("caddy")

    def _sync_warnings(self) -> str:
        """Sync Caddy with a local snippet that reads an allow-list; return stderr."""
        self._write_snippet(
            self.project_dir / "infra" / "caddy" / "domains",
            "{$APP_DOMAIN} {\n  allow {$APP_ALLOWED_IPS:everyone}\n}\n",
        )
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self._sync("caddy")
        return stderr.getvalue()

    def test_variable_that_the_deployed_snippet_does_not_read_gets_a_warning(self) -> None:
        """The command would report success while every address still gets in."""
        os.environ["APP_ALLOWED_IPS"] = "203.0.113.7"
        warnings = self._sync_warnings()
        self.assertIn("WARNING: not applied: APP_ALLOWED_IPS.", warnings)
        self.assertIn("make sync LOCAL_FILES=1 S=caddy", warnings)
        self.assertNotIn("203.0.113.7", warnings)
        # The values that the deployed snippet does read are applied all the same.
        self.assertEqual(self.uploaded, {_SENT_SNIPPET: "app.example.com {\n  # deployed\n}\n"})

    def test_no_warning_when_every_value_is_applied(self) -> None:
        with self.subTest("not set"):
            self.assertEqual(self._sync_warnings(), "")
        with self.subTest("read by the deployed snippet, with another default"):
            os.environ["APP_ALLOWED_IPS"] = "203.0.113.7"
            self.deployed_snippet = "{$APP_DOMAIN} {\n  allow {$APP_ALLOWED_IPS}\n}\n"
            self.assertEqual(self._sync_warnings(), "")
            self.assertIn("allow 203.0.113.7", self.uploaded[_SENT_SNIPPET])

    def test_deploy_sends_the_local_snippets(self) -> None:
        self.run_shared_deploy()
        self.assertIn(_SENT_SNIPPET, self.copies)
        self.assertLess(self.step_index(" up -d"), self.step_index("caddy reload"))


class TestInstallSnippetsCommand(unittest.TestCase):
    """Runs the real command in a shell, with a stand-in for ``docker``."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.snippets = self.root / "caddy shared"  # A space: the paths must be quoted.
        self.snippets.mkdir()
        self.existing = self.snippets / "existing.caddy"
        self.existing.write_text("former")
        self.added = self.snippets / "added.caddy"
        for path in (self.existing, self.added):
            path.with_name(f"{path.name}.incoming").write_text("new")
        docker = self.root / "bin" / "docker"
        docker.parent.mkdir()
        docker.write_text(
            '#!/bin/sh\n'
            'if [ "$1" = ps ]; then echo "$CADDY_NAME"; exit 0; fi\n'
            'echo "$@" > "$RELOADED_WITH"\n'
            'cat "$SNIPPETS"/*.caddy >> "$RELOADED_WITH"\n'
            'exit "$RELOAD_STATUS"\n'
        )
        docker.chmod(0o755)

    def _install(self, caddy_name: str = "host-caddy-1", reload_status: int = 0) -> int:
        command = _install_snippets_command([str(self.existing), str(self.added)])
        return subprocess.run(["sh", "-c", command], check=False, env={
            "PATH": f"{self.root / 'bin'}:/usr/bin:/bin",
            "CADDY_NAME": caddy_name,
            "RELOAD_STATUS": str(reload_status),
            "RELOADED_WITH": str(self.root / "reloaded"),
            "SNIPPETS": str(self.snippets),
        }).returncode

    def _in_place(self) -> dict[str, str]:
        return {path.name: path.read_text() for path in self.snippets.iterdir()}

    def test_accepted_snippets_stay(self) -> None:
        self.assertEqual(self._install(), 0)
        self.assertEqual(self._in_place(), {"existing.caddy": "new", "added.caddy": "new"})
        # Caddy was asked about the new files, in the container that was found.
        self.assertEqual(
            (self.root / "reloaded").read_text(),
            "exec host-caddy-1 caddy reload --config /etc/caddy/Caddyfile\nnewnew",
        )

    def test_refused_snippets_are_undone(self) -> None:
        """Left there, they would stop Caddy from starting again, for every project."""
        self.assertEqual(self._install(reload_status=1), _SNIPPETS_REFUSED)
        self.assertEqual(self._in_place(), {"existing.caddy": "former"})

    def test_without_a_running_caddy_the_new_snippets_stay(self) -> None:
        """The former ones can be what stopped it: putting them back would block the repair."""
        self.assertEqual(self._install(caddy_name=""), _CADDY_NOT_RUNNING)
        self.assertEqual(self._in_place(), {"existing.caddy": "new", "added.caddy": "new"})
