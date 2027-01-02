"""Secret files: files the droplet needs that must not travel with the source.

A project lists them through three ``CoreConfig`` fields (``secret_dir``,
``secret_files_fn``, ``check_droplet_secret_files_fn``). Every command that
starts services on the droplet then does the same three things, in this order:

1. ``find_secret_files()``: check the local files, before anything is
   transferred or provisioned.
2. ``check_droplet_secret_files()``: compare them with the files the droplet
   has, before anything is transferred to it.
3. ``push_secret_files()``: send them, before the services start.

All three do nothing in a project, or a configuration, without secret files.

``push_env_file()`` sends ``.env``, which every project has.
"""

import shlex
import subprocess

from cli.core import config, die, scp_file, ssh_cmd


def find_secret_files() -> list[str]:
    """Return the names of the files to push, in order. Exits when one is not usable."""
    cfg = config()
    if not cfg.secret_files_fn:
        return []
    if not cfg.secret_dir:
        raise RuntimeError("CoreConfig.secret_files_fn needs CoreConfig.secret_dir")
    return cfg.secret_files_fn()


def check_droplet_secret_files(droplet_ip: str, *, strict_host_check: bool = True) -> None:
    """Exit when the droplet has files that the local ones must not replace.

    Also exits when the droplet cannot be asked: no answer never counts as
    "the droplet has none".
    """
    cfg = config()
    if not find_secret_files() or not cfg.check_droplet_secret_files_fn:
        return
    try:
        cfg.check_droplet_secret_files_fn(droplet_ip, strict_host_check)
    except subprocess.CalledProcessError as exc:
        die(f"Could not read which secret files the droplet has (ssh exited with status "
            f"{exc.returncode}). Nothing was replaced")


def push_env_file(droplet_ip: str, *, strict_host_check: bool = True) -> None:
    """Send ``.env`` to a file that only root can read: it holds every password.

    The file is made private before the copy, so its content never is readable
    by others: ``scp`` keeps the mode of a file that exists, and gives a new one
    the mode of the local file.
    """
    remote_path = f"{config().remote_dir}/.env"
    quoted_path = shlex.quote(remote_path)
    ssh_cmd(droplet_ip, f"umask 077 && touch {quoted_path} && chmod 600 {quoted_path}",
            strict_host_check=strict_host_check)
    scp_file(config().project_dir / ".env", remote_path, droplet_ip,
             strict_host_check=strict_host_check)


def push_secret_files(droplet_ip: str, *, strict_host_check: bool = True) -> None:
    """Send the files. Each one appears on the droplet complete, or not at all."""
    cfg = config()
    names = find_secret_files()
    if not names:
        return
    print("Pushing secret files to droplet...")
    remote_dir = f"{cfg.remote_dir}/{cfg.secret_dir}"
    quoted_dir = shlex.quote(remote_dir)
    ssh_cmd(droplet_ip, f"mkdir -p {quoted_dir} && chmod 700 {quoted_dir}",
            strict_host_check=strict_host_check)
    for name in names:
        incoming = f"{remote_dir}/.{name}.incoming"
        scp_file(cfg.project_dir / cfg.secret_dir / name, incoming, droplet_ip,
                 strict_host_check=strict_host_check)
        ssh_cmd(droplet_ip,
                f"chmod 600 {shlex.quote(incoming)} && "
                f"mv -f {shlex.quote(incoming)} {shlex.quote(f'{remote_dir}/{name}')}",
                strict_host_check=strict_host_check)
