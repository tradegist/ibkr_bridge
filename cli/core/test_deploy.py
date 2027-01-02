"""Tests for the basic auth hash that shared mode writes into the VNC snippet."""

import contextlib
import io
import os
import subprocess
import unittest
import unittest.mock
from pathlib import Path

from cli import PROJECT_DIR
from cli.core.deploy import _compute_vnc_basic_auth_hash, _deploy_caddy_snippets


class TestComputeVncBasicAuthHash(unittest.TestCase):
    def _run(self, **env_vars: str) -> tuple[unittest.mock.MagicMock, str]:
        """Compute the hash with a faked ``htpasswd``; return the fake and the hash."""
        result = subprocess.CompletedProcess([], 0, stdout="user:$2y$hash\n")
        with unittest.mock.patch.dict(os.environ, env_vars, clear=True), \
             unittest.mock.patch("shutil.which", return_value="/usr/sbin/htpasswd"), \
             unittest.mock.patch("subprocess.run", return_value=result) as run:
            _compute_vnc_basic_auth_hash()
            return run, os.environ["VNC_BASIC_AUTH_HASH"]

    def test_each_guess_costs_more_than_with_the_default_of_htpasswd(self) -> None:
        """The default cost of htpasswd, 5, allows hundreds of guesses a second.

        14 is the cost of ``caddy hash-password``, which standalone mode uses.
        """
        run, hash_ = self._run(VNC_SERVER_PASSWORD="a-password")
        command = run.call_args.args[0]
        self.assertEqual(command, ["htpasswd", "-nBi", "-C", "14", "user"])
        self.assertEqual(hash_, "$2y$hash")

    def test_password_is_not_an_argument(self) -> None:
        """Any user of the machine can list the arguments of a process."""
        run, _ = self._run(VNC_SERVER_PASSWORD="a-password")
        self.assertNotIn("a-password", " ".join(run.call_args.args[0]))
        self.assertEqual(run.call_args.kwargs["input"], "a-password\n")

    def test_hash_that_is_already_set_is_kept(self) -> None:
        run, hash_ = self._run(VNC_SERVER_PASSWORD="a-password", VNC_BASIC_AUTH_HASH="$2y$mine")
        run.assert_not_called()
        self.assertEqual(hash_, "$2y$mine")


class TestVncSnippetGetsTheHash(unittest.TestCase):
    """``make deploy`` and ``make sync S=caddy`` both write the snippets with this function."""

    def test_hash_of_the_password_is_written_and_not_the_password(self) -> None:
        uploaded: dict[str, str] = {}

        def scp(local: str, remote: str, ip: str) -> None:
            uploaded[remote] = Path(local).read_text()

        env_vars = {"VNC_DOMAIN": "vnc.example.com", "VNC_SERVER_PASSWORD": "a-password"}
        result = subprocess.CompletedProcess([], 0, stdout="user:$2y$hash\n")
        with unittest.mock.patch.dict(os.environ, env_vars, clear=True), \
             unittest.mock.patch("shutil.which", return_value="/usr/sbin/htpasswd"), \
             unittest.mock.patch("subprocess.run", return_value=result), \
             unittest.mock.patch("cli.core.deploy.ssh_cmd"), \
             unittest.mock.patch("cli.core.deploy.scp_file", side_effect=scp), \
             contextlib.redirect_stdout(io.StringIO()):
            _deploy_caddy_snippets("1.2.3.4", PROJECT_DIR / "infra" / "caddy")
        snippet = uploaded["/opt/caddy-shared/domains/ibkr-vnc.caddy.incoming"]
        self.assertIn("admin $2y$hash", snippet)
        self.assertNotIn("a-password", snippet)
