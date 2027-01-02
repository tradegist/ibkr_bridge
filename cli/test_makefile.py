"""Tests for the commands written in the Makefile itself, not in ``cli/``."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from cli import PROJECT_DIR


class TestComposeCommands(unittest.TestCase):
    def test_every_compose_command_names_its_files(self) -> None:
        """Left out, Compose takes them from a ``COMPOSE_FILE`` line of ``.env``."""
        makefile = (PROJECT_DIR / "Makefile").read_text()
        without_comments = re.sub(r"^#.*$", "", makefile, flags=re.MULTILINE)
        commands = re.findall(r"docker compose [^&|;\n]*", without_comments)
        self.assertTrue(any("start ib-gateway" in command for command in commands), commands)
        for command in commands:
            with self.subTest(command=command):
                self.assertRegex(command, r"^docker compose -f docker-compose\.yml ")


class TestE2eUpStopsWhenTheStackDoesNotStart(unittest.TestCase):
    """``make e2e-up`` with every command faked: Compose, curl and sleep."""

    def _run(self, gateway_log: str) -> subprocess.CompletedProcess[str]:
        """Run the target with an ``up`` that fails and a gateway that logged *gateway_log*."""
        with tempfile.TemporaryDirectory() as tmp:
            commands = {
                "fake-compose": f'case "$1" in up) exit 1 ;; logs) echo "{gateway_log}" ;; esac',
                "curl": "exit 7",
                "sleep": "exit 0",
            }
            for name, script in commands.items():
                path = Path(tmp) / name
                path.write_text(f"#!/bin/sh\n{script}\n")
                path.chmod(0o755)
            env_file = Path(tmp) / "env.test"
            env_file.touch()
            return subprocess.run(
                ["make", "e2e-up", "E2E_COMPOSE=fake-compose", f"E2E_ENV={env_file}"],
                capture_output=True, text=True, check=False, cwd=PROJECT_DIR,
                env={"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"},
            )

    def test_does_not_wait_for_a_stack_that_did_not_start(self) -> None:
        result = self._run(gateway_log="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERROR: the E2E stack did not start", result.stdout)
        self.assertNotIn("Waiting for IB Gateway", result.stdout)

    def test_still_names_a_session_conflict(self) -> None:
        """The gateway then exits before it is healthy, which makes ``up`` fail."""
        result = self._run(gateway_log="IBC: Existing session detected")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERROR: Session conflict", result.stdout)
        self.assertNotIn("Waiting for IB Gateway", result.stdout)


class TestE2eRunShowsWhyTheBridgeDidNotRestart(unittest.TestCase):
    """``make e2e-run`` with Compose, Python and sleep faked."""

    def _run(self, compose_exit_status: int) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as tmp:
            commands = {
                "fake-compose": f"echo written by compose >&2\nexit {compose_exit_status}",
                "fake-python": "echo the tests ran",
                "sleep": "exit 0",
            }
            for name, script in commands.items():
                path = Path(tmp) / name
                path.write_text(f"#!/bin/sh\n{script}\n")
                path.chmod(0o755)
            return subprocess.run(
                ["make", "e2e-run", "E2E_COMPOSE=fake-compose", "PYTHON=fake-python"],
                capture_output=True, text=True, check=False, cwd=PROJECT_DIR,
                env={"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"},
            )

    def test_failure_prints_what_compose_wrote_and_runs_no_test(self) -> None:
        result = self._run(compose_exit_status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("written by compose", result.stdout)
        self.assertIn("ERROR: the bridge container did not restart", result.stdout)
        self.assertNotIn("the tests ran", result.stdout)

    def test_success_keeps_compose_quiet_and_runs_the_tests(self) -> None:
        result = self._run(compose_exit_status=0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("written by compose", result.stdout + result.stderr)
        self.assertIn("the tests ran", result.stdout)


class TestDropletTargetsLoadTheEnvFiles(unittest.TestCase):
    """The targets that read ``.env`` in a shell, with a stand-in ``ssh`` and made-up files."""

    def test_value_with_a_space_prints_no_shell_error(self) -> None:
        """A shell takes what follows the space for a command, and says that it does not exist."""
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp)
            (project_dir / ".env").write_text("VNC_ALLOWED_IPS=203.0.113.7 198.51.100.0/24\n")
            (project_dir / ".env.droplet").write_text("DROPLET_IP=1.2.3.4\nSSH_KEY=made-up-key\n")
            ssh = project_dir / "ssh"
            ssh.write_text('#!/bin/sh\necho "ssh $*"\n')
            ssh.chmod(0o755)
            for target in ("gateway", "ssh", "logs", "stats"):
                with self.subTest(target=target):
                    result = subprocess.run(
                        ["make", "-f", str(PROJECT_DIR / "Makefile"), target, "ENV=prod"],
                        capture_output=True, text=True, check=False, cwd=project_dir,
                        env={"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"},
                    )
                    self.assertEqual((result.returncode, result.stderr), (0, ""))
                    self.assertTrue(
                        result.stdout.startswith("ssh -i made-up-key root@1.2.3.4"), result.stdout,
                    )


class TestMarkdownFormat(unittest.TestCase):
    def test_skips_a_tracked_file_that_was_deleted(self) -> None:
        """git still lists it until the deletion is staged, and Prettier fails on it."""
        makefile = (PROJECT_DIR / "Makefile").read_text()
        commands = re.findall(r"^.*\$\(PRETTIER\) .*$", makefile, flags=re.MULTILINE)
        self.assertTrue(commands)
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(" --no-error-on-unmatched-pattern", command)
