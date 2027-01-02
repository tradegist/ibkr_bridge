import argparse
import ipaddress
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from cli.core import (
    config,
    deploy_mode,
    die,
    ensure_shared_network,
    env,
    load_env,
    pre_sync_checks,
    require_env,
    scp_file,
    shared_network_compose_env,
    shared_network_compose_flag,
    ssh_cmd,
    ssh_key_path,
    terraform,
)
from cli.core.sanity_check import post_deploy_sanity_check
from cli.core.secret_files import (
    check_droplet_secret_files,
    find_secret_files,
    push_secret_files,
)
from cli.core.sync import _run_checks, _sync_local_files


def _deploy_standalone(skip_post_check):
    """Deploy via Terraform (own droplet), then rsync files and start services."""
    cfg = config()

    for cmd in ["terraform", "curl", "rsync"]:
        if not shutil.which(cmd):
            die(f"'{cmd}' is required but not installed.")

    require_env(*cfg.required_env)

    find_secret_files()
    _run_checks(skip_e2e=True)

    # Export TF_VAR_* for Terraform only when a source env var is present.
    # Leaving TF_VAR_* unset allows Terraform variable defaults/validation to work.
    for tf_name, env_key in cfg.terraform_vars.items():
        tf_var_key = f"TF_VAR_{tf_name}"
        env_value = os.environ.get(env_key)
        if env_value:
            os.environ[tf_var_key] = env_value
        else:
            os.environ.pop(tf_var_key, None)

    terraform("init", "-input=false")

    # If DROPLET_IP is set to a valid IP, a reserved IP from a previous
    # deployment exists on the DO account. Re-import it so Terraform reuses
    # it instead of creating a new one. Skip placeholder/invalid values.
    existing_ip = os.environ.get("DROPLET_IP", "").strip()
    try:
        if ipaddress.ip_address(existing_ip).version != 4:
            existing_ip = ""
    except ValueError:
        existing_ip = ""
    if existing_ip:
        try:
            state = terraform("state", "list", capture=True).stdout
        except subprocess.CalledProcessError:
            state = ""
        if "digitalocean_reserved_ip.bridge" not in state:
            print(f"Importing existing reserved IP {existing_ip}...")
            terraform("import", "digitalocean_reserved_ip.bridge", existing_ip)

    terraform("apply", "-auto-approve", "-input=false")

    droplet_ip = terraform("output", "-raw", "droplet_ip", capture=True).stdout.strip()

    # Save SSH key for subsequent sync/ssh commands
    key = terraform("output", "-raw", "ssh_private_key", capture=True).stdout
    key_path = Path(ssh_key_path())
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(key)
    key_path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 600

    # Terraform keeps an existing droplet, which may have secret files already.
    check_droplet_secret_files(droplet_ip, strict_host_check=False)

    # Rsync project files to the droplet (skip host key check — new droplet)
    _sync_local_files(droplet_ip, strict_host_check=False)

    # Push .env with secrets
    print("Pushing .env to droplet...")
    scp_file(cfg.project_dir / ".env", f"{cfg.remote_dir}/.env", droplet_ip)

    push_secret_files(droplet_ip)

    ensure_shared_network(droplet_ip)

    # Start the stack
    profiles = cfg.compose_profiles()
    compose_env = cfg.compose_env()
    # A standalone host project still uses the shared-network overlay when it
    # sets SHARED_NETWORK, so it joins the same externally-managed network as
    # downstream shared projects.
    net_overlay = shared_network_compose_flag()
    net_env = shared_network_compose_env()
    # Always named: left out, Compose takes them from a COMPOSE_FILE in .env.
    compose_files = f"-f docker-compose.yml {net_overlay}"
    print("Starting services...")
    ssh_cmd(droplet_ip,
            f"cd {cfg.remote_dir} && {compose_env}{net_env}"
            f"COMPOSE_PROFILES='{profiles}' "
            f"docker compose {compose_files}up -d --build")

    print()
    print("=" * 44)
    print("  Deployment complete!")
    print("=" * 44)
    print()
    print(f"  Droplet IP:  {droplet_ip}")
    print(f"  SSH key:     {key_path}")
    print()
    print("  Next steps:")
    print(f"  1. Add DROPLET_IP={droplet_ip} to .env.droplet")
    if cfg.post_deploy_message:
        print(f"  2. {cfg.post_deploy_message}")
    print()

    post_deploy_sanity_check(droplet_ip, skip_flag=skip_post_check)


# The folders of infra/caddy whose snippets go to the host's Caddy.
_SNIPPET_DIRS = ("sites", "domains")

# ``{$NAME}``, ``{$NAME:default}`` or ``{$NAME:-default}`` in a Caddy snippet.
_SNIPPET_PLACEHOLDER = re.compile(r'\{\$([A-Z_][A-Z0-9_]*)(?::-?([^}]*))?\}')


def _snippet_variables(caddy_dir: Path) -> set[str]:
    """Return the names of the variables that the Caddy snippets of *caddy_dir* read."""
    return {
        match.group(1)
        for subdir in _SNIPPET_DIRS
        for snippet in (caddy_dir / subdir).glob("*.caddy")
        for match in _SNIPPET_PLACEHOLDER.finditer(snippet.read_text())
    }


def _template_caddy_snippet(src: Path) -> str:
    """Pre-template a Caddy snippet by substituting {$VAR} and {$VAR:-default} placeholders.

    This is the CLI's own pre-templating step, run before snippets are uploaded to Caddy.
    Supports both bash-style ``{$VAR:-default}`` and Caddy-native ``{$VAR:default}``
    (single colon) — both are substituted here so Caddy never needs to expand them at
    runtime (the Caddy container does not have access to the CLI's env vars).

    Substitutes each ``{$NAME}`` with the corresponding environment variable.
    ``{$NAME:-default}`` / ``{$NAME:default}`` uses the default when the env var is unset or empty.
    Raises if any required var (no default) is not set.
    """
    content = src.read_text()
    refs = _SNIPPET_PLACEHOLDER.findall(content)
    if not refs:
        return content
    missing = [m.group(1) for m in _SNIPPET_PLACEHOLDER.finditer(content) if m.group(2) is None and not os.environ.get(m.group(1))]
    if missing:
        die(f"Caddy snippet {src.name} references undefined env vars: "
            f"{', '.join(missing)}\nSet them in .env before deploying.")

    def _sub(m: re.Match) -> str:
        name, default = m.group(1), m.group(2) or ""
        return os.environ.get(name) or default

    return _SNIPPET_PLACEHOLDER.sub(_sub, content)


def _validate_site_snippet_routes(content: str, snippet_name: str, prefixes: list[str]) -> None:
    """Ensure all ``handle`` paths in a site snippet start with one of *prefixes*.

    Prevents a misconfigured snippet from shadowing other projects'
    routes on the shared Caddy instance.
    """
    for match in re.finditer(r'^\s*handle\s+(\S+)', content, re.MULTILINE):
        path = match.group(1)
        if not any(path.startswith(f"{p}/") for p in prefixes):
            allowed = ", ".join(f"'{p}/*'" for p in prefixes)
            die(f"Snippet {snippet_name}: handle path '{path}' does not start "
                f"with any project prefix ({allowed}). All site snippet routes "
                f"must be namespaced under a project prefix to avoid collisions.")


# Exit statuses of the command below. ssh itself uses 255, and a shell 1, 2 and 126 up.
_SNIPPETS_REFUSED = 10
_CADDY_NOT_RUNNING = 11


def _install_snippets_command(paths: list[str]) -> str:
    """Return the shell command that puts ``<path>.incoming`` in place of each path.

    Caddy reads all the snippets or none: one that it refuses would stop it from
    starting again, with the domains of every project on the droplet. So when a
    running Caddy refuses the new ones, the command puts the former ones back.
    Without a running Caddy it keeps the new ones: the former ones can be what
    stopped it. It is one command, so a lost connection cannot stop it halfway.
    """
    files = " ".join(shlex.quote(path) for path in paths)
    return f"""set -e
for f in {files}; do
  rm -f "$f.previous"
  if [ -e "$f" ]; then cp -p "$f" "$f.previous"; fi
done
for f in {files}; do mv -f "$f.incoming" "$f"; done
caddy=$(docker ps --filter label=com.docker.compose.service=caddy --filter status=running \
  --format '{{{{.Names}}}}' | head -1)
status=0
if [ -z "$caddy" ]; then
  status={_CADDY_NOT_RUNNING}
elif ! docker exec "$caddy" caddy reload --config /etc/caddy/Caddyfile; then
  status={_SNIPPETS_REFUSED}
  for f in {files}; do
    if [ -e "$f.previous" ]; then mv -f "$f.previous" "$f"; else rm -f "$f"; fi
  done
fi
for f in {files}; do rm -f "$f.previous"; done
exit $status"""


def _deploy_caddy_snippets(droplet_ip: str, caddy_dir: Path) -> None:
    """Copy the Caddy snippets of *caddy_dir* to /opt/caddy-shared/ and reload Caddy."""
    cfg = config()
    _compute_vnc_basic_auth_hash()  # Sets the login that the VNC snippet needs in os.environ.
    remote_paths: list[str] = []

    ssh_cmd(droplet_ip,
            "mkdir -p " + " ".join(f"/opt/caddy-shared/{subdir}" for subdir in _SNIPPET_DIRS))

    for subdir in _SNIPPET_DIRS:
        src_dir = caddy_dir / subdir
        if not src_dir.is_dir():
            continue
        for snippet in src_dir.glob("*.caddy"):
            templated = _template_caddy_snippet(snippet)
            if subdir == "sites" and cfg.route_prefixes:
                _validate_site_snippet_routes(
                    templated, snippet.name, cfg.route_prefixes)
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".caddy", delete=False,
            ) as tmp:
                tmp.write(templated)
                tmp_path = tmp.name
            remote_path = f"/opt/caddy-shared/{subdir}/{snippet.name}"
            try:
                # Caddy imports *.caddy only: it does not read this name.
                scp_file(tmp_path, f"{remote_path}.incoming", droplet_ip)
            finally:
                os.unlink(tmp_path)
            remote_paths.append(remote_path)
            print(f"  Sent snippet: {subdir}/{snippet.name}")

    if not remote_paths:
        return
    print("Putting the snippets in place and reloading Caddy...")
    try:
        ssh_cmd(droplet_ip, _install_snippets_command(remote_paths))
    except subprocess.CalledProcessError as exc:
        if exc.returncode == _SNIPPETS_REFUSED:
            die("Caddy did not accept its configuration with the new snippets (error above). "
                "The former snippets are back in place, and Caddy still runs with its former "
                "configuration: no new value is applied. If the error names a value of .env, "
                "correct it and run this command again.")
        if exc.returncode == _CADDY_NOT_RUNNING:
            die("No Caddy container is running on the droplet. The new snippets are in place, "
                "but nothing has checked them: start the host project's Caddy and read its logs.")
        raise


# The cost of a guess against the configured user name: the default of
# htpasswd, 5, allows hundreds a second, and each step doubles the work.
# 14 is what standalone mode gets from `caddy hash-password` (Caddy 2.11), so
# the two modes protect the password equally. Caddy remembers the result for
# a password, so a right one pays on the first request only.
_VNC_BCRYPT_COST = 14


def _compute_vnc_basic_auth_hash() -> None:
    """Compute VNC_BASIC_AUTH_HASH from VNC_SERVER_PASSWORD if not already set.

    Uses ``htpasswd`` (macOS built-in, part of apache2-utils on Linux) to
    produce a bcrypt hash. No-ops silently if the hash is already set, if
    VNC_SERVER_PASSWORD is absent, or if htpasswd is unavailable — snippet
    templating will surface the missing var with a clear message if needed.
    """
    if not os.environ.get("VNC_BASIC_AUTH_USER", "").strip():
        os.environ["VNC_BASIC_AUTH_USER"] = "admin"
    if os.environ.get("VNC_BASIC_AUTH_HASH", "").strip():
        return
    password = os.environ.get("VNC_SERVER_PASSWORD", "").strip()
    if not password:
        return
    if not shutil.which("htpasswd"):
        return
    # htpasswd outputs "user:hash" — extract just the hash.
    # Password is passed via stdin (not argv) to avoid leaking it in process listings.
    try:
        result = subprocess.run(
            ["htpasswd", "-nBi", "-C", str(_VNC_BCRYPT_COST), "user"],
            input=f"{password}\n",
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError:
        die("htpasswd failed to generate VNC auth hash — check that htpasswd is installed correctly.")
    os.environ["VNC_BASIC_AUTH_HASH"] = result.stdout.strip().split(":", 1)[1]


def _deploy_shared(skip_post_check):
    """Deploy to an existing shared droplet (no Terraform)."""

    cfg = config()
    droplet_ip = env("DROPLET_IP")
    profiles = cfg.compose_profiles()

    check_droplet_secret_files(droplet_ip)

    _run_checks(skip_e2e=True)
    _sync_local_files(droplet_ip)

    print("Pushing .env to droplet...")
    scp_file(cfg.project_dir / ".env", f"{cfg.remote_dir}/.env", droplet_ip)

    push_secret_files(droplet_ip)

    ensure_shared_network(droplet_ip)

    compose_env = cfg.compose_env()
    # In shared mode SHARED_NETWORK must be set (it's how this project reaches
    # the host project's Caddy), so the shared-network overlay always applies.
    net_overlay = shared_network_compose_flag()
    if not net_overlay:
        die("SHARED_NETWORK must be set (in .env or .env.droplet) when "
            "DEPLOY_MODE=shared — it names the Docker network shared with "
            "the host project.")
    net_env = shared_network_compose_env()
    print("Starting services (shared mode)...")
    ssh_cmd(droplet_ip,
            f"cd {cfg.remote_dir} && {compose_env}{net_env}"
            f"COMPOSE_PROFILES='{profiles}' "
            f"docker compose -f docker-compose.yml -f docker-compose.shared.yml "
            f"{net_overlay}up -d --build --force-recreate")

    _deploy_caddy_snippets(droplet_ip, cfg.project_dir / "infra" / "caddy")

    print()
    print("=" * 44)
    print("  Shared deployment complete!")
    print("=" * 44)
    print()

    post_deploy_sanity_check(droplet_ip, skip_flag=skip_post_check)


def run(args: argparse.Namespace) -> None:
    load_env()

    mode = deploy_mode()

    with pre_sync_checks():
        if mode == "standalone":
            _deploy_standalone(args.skip_post_check)
        else:
            _deploy_shared(args.skip_post_check)
