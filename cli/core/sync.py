import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from cli.core import (
    CoreConfig,
    config,
    die,
    ensure_shared_network,
    env,
    is_shared,
    load_env,
    pre_sync_checks,
    scp_file,
    shared_network,
    shared_network_compose_env,
    shared_network_compose_flag,
    ssh_cmd,
    ssh_key_path,
)
from cli.core.sanity_check import post_deploy_sanity_check
from cli.core.secret_files import check_droplet_secret_files, push_secret_files


def _test_subprocess_env(cfg: CoreConfig) -> dict[str, str]:
    """Build the env for pre-deploy test subprocesses.

    ``load_env()`` populates ``os.environ`` from ``.env`` so the CLI can do
    its own work, but those values include real production credentials
    (Resend keys, webhook URLs, etc.). Test subprocesses inherit ``os.environ``
    by default, so a test bug that reaches the real code path can emit real
    external IO. Strip the names listed in ``cfg.test_env_strip`` to make that
    impossible regardless of test author mistakes.
    """
    return {k: v for k, v in os.environ.items() if k not in cfg.test_env_strip}


def _uncommitted_changes(cfg: CoreConfig) -> str:
    """Return git's short status of the working tree, empty when it is clean."""
    return subprocess.run(
        ["git", "status", "--porcelain"],
        capture_output=True, text=True, check=True, cwd=cfg.project_dir,
    ).stdout.rstrip()


def _run_checks(skip_e2e: bool) -> None:
    """Run pre-deploy checks: branch, clean tree (before and after lint), typecheck,
    lint, tests, E2E, build.
    """
    cfg = config()

    # Must be on main branch
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True, text=True, check=True, cwd=cfg.project_dir,
    ).stdout.strip()
    if branch != "main":
        die(f"Cannot sync: on branch '{branch}', switch to 'main' first")

    # Working tree must be clean
    if _uncommitted_changes(cfg):
        die("Cannot sync: uncommitted changes — commit or stash first")

    test_env = _test_subprocess_env(cfg)

    print("Running type checks...")
    subprocess.run(["make", "typecheck"], check=True, cwd=cfg.project_dir, env=test_env)

    print("Running linter...")
    subprocess.run(["make", "lint"], check=True, cwd=cfg.project_dir, env=test_env)

    # `make lint` formats files: rsync would ship them as rewritten, under the
    # SHA of a commit that does not contain them.
    rewritten = _uncommitted_changes(cfg)
    if rewritten:
        die("Cannot sync: files changed while the checks ran (`make lint` formats files) "
            f"— commit them first:\n{rewritten}")

    print("Running unit tests...")
    subprocess.run(["make", "test"], check=True, cwd=cfg.project_dir, env=test_env)

    if skip_e2e:
        print("Skipping E2E tests (--skip-e2e)")
    else:
        print("Running E2E tests...")
        subprocess.run(["make", "e2e"], check=True, cwd=cfg.project_dir, env=test_env)

    # Last check, and still before anything is transferred or provisioned:
    # a build that fails must leave the droplet untouched.
    if cfg.build_artifacts_fn:
        print("Building artifacts...")
        cfg.build_artifacts_fn()


def _artifact_dirs(cfg: CoreConfig) -> list[str]:
    """Return ``cfg.artifact_dirs`` as clean relative paths, each verified.

    Every entry must be an existing directory inside the project: a missing
    one means the build did not run or did not produce it, and shipping
    nothing would leave the droplet building images from stale output.
    """
    project_dir = cfg.project_dir.resolve()
    rel_dirs: list[str] = []
    for entry in cfg.artifact_dirs:
        path = (project_dir / entry).resolve()
        if not path.is_relative_to(project_dir) or path == project_dir:
            die(f"artifact_dirs entry {entry!r} is not a directory inside the project")
        if not path.is_dir():
            die(f"Build output {entry!r} not found — the build step did not produce it")
        rel_dirs.append(path.relative_to(project_dir).as_posix())
    return rel_dirs


def _sync_local_files(droplet_ip: str, *, strict_host_check: bool = True) -> None:
    """Rsync project files, then the built artifact directories, to the droplet."""
    cfg = config()

    if not shutil.which("rsync"):
        die("rsync is required for --local-files "
            "(install via: brew install rsync / apt install rsync)")

    # Checked before the first transfer, so a missing build never leaves the
    # droplet with new source next to old build output.
    artifact_dirs = _artifact_dirs(cfg)

    host_check = "yes" if strict_host_check else "no"
    rsh = f"ssh -i {ssh_key_path()} -o StrictHostKeyChecking={host_check}"
    print("Syncing files to droplet...")
    cmd = [
        "rsync", "-az", "--delete",
        "-e", rsh,
        "--filter", ":- .gitignore",
        "--exclude", ".git/",
        "--exclude", ".env",
        "--exclude", ".env.droplet",
        "--exclude", ".env.test",
        "--exclude", ".deployed-sha",
        # Without its own exclude, --delete could remove it from the droplet.
        *(["--exclude", f"/{cfg.secret_dir}/"] if cfg.secret_dir else []),
        f"{cfg.project_dir}/",
        f"root@{droplet_ip}:{cfg.remote_dir}/",
    ]
    subprocess.run(cmd, check=True)

    # Build output is gitignored, so the rsync above did not send it. Send
    # it on every sync, never "only when it changed": whether that rsync's
    # --delete also removed the previous deploy's copy depends on the rsync
    # implementation (macOS's openrsync removes it, since the .gitignore
    # rules are not applied on the receiving side).
    for rel_dir in artifact_dirs:
        print(f"Syncing build output: {rel_dir}/")
        remote_path = f"{cfg.remote_dir}/{rel_dir}"
        ssh_cmd(droplet_ip, f"mkdir -p {shlex.quote(remote_path)}",
                strict_host_check=strict_host_check)
        subprocess.run(
            [
                "rsync", "-az", "--delete",
                "-e", rsh,
                f"{cfg.project_dir}/{rel_dir}/",
                f"root@{droplet_ip}:{remote_path}/",
            ],
            check=True,
        )

    # Write deployed commit SHA for traceability
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True, cwd=cfg.project_dir,
    ).stdout.strip()
    ssh_cmd(droplet_ip, f"echo '{sha}' > {cfg.remote_dir}/.deployed-sha")
    print(f"Deployed commit: {sha[:12]}")


def _update_shared_caddy(droplet_ip: str) -> None:
    """Fill in this project's Caddy snippets again and reload the host project's Caddy.

    The snippets are the droplet's copy, from the last command that sent files:
    like for any other service, a sync without --local-files changes values of
    ``.env`` only. The local files can be those of a branch nobody reviewed.
    They are only compared with the droplet's copy, in both directions.

    Whoever can write on the droplet can change that copy, and the environment
    of this command holds every local secret: a variable that no local snippet
    reads stops the command before anything is filled in. The other way round,
    a variable that is set but that the copy does not read gets a warning: its
    value changes nothing.
    """
    # Not at the top of the file: deploy.py imports this module.
    from cli.core.deploy import _deploy_caddy_snippets, _snippet_variables

    print("Updating the Caddy snippets with the values of .env...")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            subprocess.run(
                ["scp", "-r", "-q", "-i", ssh_key_path(),
                 f"root@{droplet_ip}:{config().remote_dir}/infra/caddy", tmp],
                check=True,
            )
        except subprocess.CalledProcessError:
            die("Could not read the Caddy files of the last deploy from the droplet (error "
                "above). If this project was never deployed there, run `make deploy`.")
        deployed_dir = Path(tmp) / "caddy"
        deployed_variables = _snippet_variables(deployed_dir)
        local_variables = _snippet_variables(config().project_dir / "infra" / "caddy")
        unexpected = deployed_variables - local_variables
        if unexpected:
            die(f"The Caddy snippets on the droplet read {', '.join(sorted(unexpected))}, which "
                "no local snippet reads. Nothing was filled in: it could send a local secret to "
                "the droplet. If the local files are older than the last deploy, update them "
                "(`git pull`) and run this command again. Otherwise somebody changed the snippets "
                "on the droplet, or the local ones no longer read it: to replace the droplet's "
                "with the local ones, run `make sync LOCAL_FILES=1 S=caddy`.")
        _deploy_caddy_snippets(droplet_ip, deployed_dir)
    not_applied = sorted(
        name for name in local_variables - deployed_variables if env(name, ""))
    if not_applied:
        print(f"WARNING: not applied: {', '.join(not_applied)}. The Caddy snippets of the last "
              "deploy, which this command uses, do not read every variable that the local ones "
              "read. To send the local ones, run `make sync LOCAL_FILES=1 S=caddy`.",
              file=sys.stderr)


def run(args: argparse.Namespace) -> None:
    load_env()
    cfg = config()

    droplet_ip = env("DROPLET_IP")
    with pre_sync_checks():
        _sync(args, cfg, droplet_ip)


def _sync(args, cfg, droplet_ip):
    profiles = cfg.compose_profiles()
    check_droplet_secret_files(droplet_ip)

    if args.local_files:
        _run_checks(args.skip_e2e)
        _sync_local_files(droplet_ip)
    elif shared_network_compose_flag():
        # `make sync` (without --local-files) doesn't rsync project files, so
        # the shared-network overlay must be pushed explicitly. With
        # --local-files the rsync above has already pushed the same file.
        scp_file(
            cfg.project_dir / "docker-compose.shared-network.yml",
            f"{cfg.remote_dir}/docker-compose.shared-network.yml",
            droplet_ip,
        )

    build = "--build " if (args.build or args.local_files) else ""

    # Assemble compose overlays: shared-mode (disable Caddy) and/or shared-network
    # (mark relay-net as external). Either may apply independently — e.g. a
    # standalone host project still uses the shared-network overlay when it sets
    # SHARED_NETWORK so it joins the same externally-managed network.
    if is_shared() and not shared_network():
        die("SHARED_NETWORK must be set (in .env or .env.droplet) when "
            "DEPLOY_MODE=shared — it names the Docker network shared with "
            "the host project.")
    overlays = ""
    if is_shared():
        overlays += "-f docker-compose.shared.yml "
    overlays += shared_network_compose_flag()
    # Always named: left out, Compose takes them from a COMPOSE_FILE in .env.
    compose_files = f"-f docker-compose.yml {overlays}"

    print("Pushing .env to droplet...")
    scp_file(cfg.project_dir / ".env", f"{cfg.remote_dir}/.env", droplet_ip)

    push_secret_files(droplet_ip)

    ensure_shared_network(droplet_ip)

    compose_env = cfg.compose_env()
    net_env = shared_network_compose_env()

    if not args.services:
        print(f"{'Rebuilding + restarting' if build else 'Restarting'} all services...")
        ssh_cmd(droplet_ip,
                f"cd {cfg.remote_dir} && {compose_env}{net_env}"
                f"COMPOSE_PROFILES='{profiles}' "
                f"docker compose {compose_files}up -d {build}--force-recreate")
    else:
        services = []
        for name in args.services:
            svc = cfg.service_map.get(name)
            if not svc:
                valid = ", ".join(sorted(set(cfg.service_map.keys())))
                die(f"Unknown service: {name}\nValid names: {valid}")
            services.append(svc)

        # In shared mode Caddy is the host project's: it has no container here.
        update_shared_caddy = is_shared() and "caddy" in services
        if update_shared_caddy:
            services = [svc for svc in services if svc != "caddy"]

        # Without a service name, `up` would recreate every container.
        if services:
            svc_str = " ".join(services)
            print(f"{'Rebuilding + restarting' if build else 'Restarting'}: {svc_str}...")
            ssh_cmd(droplet_ip,
                    f"cd {cfg.remote_dir} && {compose_env}{net_env}"
                    f"COMPOSE_PROFILES='{profiles}' "
                    f"docker compose {compose_files}up -d {build}--force-recreate {svc_str}")

        if update_shared_caddy:
            _update_shared_caddy(droplet_ip)

    if args.local_files:
        post_deploy_sanity_check(droplet_ip, skip_flag=args.skip_post_check)

    print("Done.")
