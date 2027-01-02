"""IBKR Bridge CLI — project-specific configuration.

Sets up CoreConfig and exposes IBKR Bridge-specific helpers used by
project-specific commands (order).
"""

import ipaddress
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from cli.core import CoreConfig, config, die, env, set_config
from cli.env_files import read_env_file

PROJECT_DIR = Path(__file__).resolve().parent.parent
PROJECT_NAME = "ibkr-bridge"
REMOTE_DIR = f"/opt/{PROJECT_NAME}"


# ── IBKR Bridge-specific helpers ────────────────────────────────────

def _compose_env() -> dict[str, str]:
    """Compute derived env vars for docker compose commands."""
    return {}


def _droplet_size() -> str:
    override = os.environ.get("DROPLET_SIZE", "")
    if override:
        return override
    heap = int(env("JAVA_HEAP_SIZE", "768"))
    if heap <= 1024:
        return "s-1vcpu-2gb"
    elif heap <= 3072:
        return "s-2vcpu-4gb"
    elif heap <= 6144:
        return "s-4vcpu-8gb"
    else:
        return "s-8vcpu-16gb"


# The characters API_TOKEN needs: nothing limits the guesses against a bearer
# route, and this token places orders. `openssl rand -hex 16` gives 32.
# The name leaves out "token" because the error below prints this number, and
# CodeQL takes a constant named after a token for a secret that is logged.
MIN_UNGUESSABLE_LENGTH = 32


def check_api_token_is_long_enough() -> None:
    """Exit when the droplet's API_TOKEN is short enough to be guessed.

    One that is not set is not looked at: whether it is required is checked
    elsewhere (``required_env``). The message gives neither the value nor its
    length.

    VNC_SERVER_PASSWORD is left out on purpose: this length is for a token that
    only programs read. A person types that password, on a phone too, and VNC
    itself uses its first 8 characters only.
    """
    length = len(env("API_TOKEN", "").strip())
    if 0 < length < MIN_UNGUESSABLE_LENGTH:
        die(
            f"API_TOKEN is shorter than {MIN_UNGUESSABLE_LENGTH} characters, and anyone can "
            "try values against the droplet: use a random one, such as the output of "
            "`openssl rand -hex 32` — check .env"
        )


def _is_address_or_range_for_caddy(entry: str) -> bool:
    """Return whether Caddy can read an entry as an IP address or a CIDR range.

    Python also reads a range with a netmask (``/255.255.255.0``) and a prefix
    length with leading zeros (``/024``). Caddy refuses both.
    """
    try:
        ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return False
    _, slash, prefix_length = entry.partition("/")
    return not slash or re.fullmatch(r"0|[1-9][0-9]*", prefix_length) is not None


def get_vnc_allowed_ips() -> list[str]:
    """Return the addresses and ranges that may reach the VNC domain. Empty: everyone may.

    Read from VNC_ALLOWED_IPS, a list separated by spaces. Exits on an entry
    that is not an IP address or a CIDR range: Caddy refuses a config with such
    an entry, and a Caddy that does not start takes the API down too. The
    message names the entry by its position, not by its value.
    """
    entries = env("VNC_ALLOWED_IPS", "").split()
    for position, entry in enumerate(entries, start=1):
        if not _is_address_or_range_for_caddy(entry):
            die(
                f"Entry {position} of VNC_ALLOWED_IPS is not an IP address or a CIDR range. "
                "Separate the entries with spaces and give a range its prefix length, not a "
                "netmask, as in `203.0.113.7 198.51.100.0/24` — check .env"
            )
    return entries


def _pre_sync_hook() -> list[str]:
    """Validate env vars before sync; return warnings that must not block it."""
    check_api_token_is_long_enough()
    get_vnc_allowed_ips()
    return []


_LOCAL_API_BASE_URL = "http://localhost:15101"
_CLI_ENVS = ("local", "prod")


def _validate_cli_env(value: str, source: str) -> str:
    if value not in _CLI_ENVS:
        raise SystemExit(f"Invalid {source}={value!r} — must be one of: {', '.join(_CLI_ENVS)}")
    return value


def get_cli_env() -> str:
    """Return the stack a CLI command targets: ``local`` or ``prod``.

    Read from CLI_ENV (set per command by ``make <target> ENV=...``), then
    DEFAULT_CLI_ENV in .env.droplet, in .env or in the environment, then
    ``prod``. Any other value exits: a typo must not send a command
    (``make order`` places a real order) to the droplet. For the same reason a
    leftover BRIDGE_ENV, CLI_ENV's old name, exits instead of being ignored.

    Reads the two files without loading them: the answer decides which env
    files the command loads (``env_files.load_env_of_stack``).
    """
    project_dir = config().project_dir
    droplet_env = read_env_file(project_dir / ".env.droplet")
    app_env = read_env_file(project_dir / ".env")
    if any(
        variables.get("BRIDGE_ENV", "").strip()
        for variables in (os.environ, droplet_env, app_env)
    ):
        raise SystemExit("BRIDGE_ENV was renamed to CLI_ENV — unset it and set CLI_ENV instead")
    for name, variables in (
        ("CLI_ENV", os.environ),
        ("DEFAULT_CLI_ENV", droplet_env),
        ("DEFAULT_CLI_ENV", app_env),
        ("DEFAULT_CLI_ENV", os.environ),
    ):
        value = variables.get(name, "").strip()
        if value:
            return _validate_cli_env(value, source=name)
    return "prod"


def call_bridge_api(
    path: str, *, cli_env: str, method: str = "POST", data: object = None,
) -> object:
    """Call the bridge HTTP API and return the parsed JSON body.

    *cli_env* (``local`` or ``prod``) is the stack to call: the one whose env
    files the caller loaded.
    """
    if _validate_cli_env(cli_env, source="cli_env") == "local":
        url = f"{_LOCAL_API_BASE_URL}{path}"
    else:
        domain = env("SITE_DOMAIN")
        url = f"https://{domain}{path}"
    token = env("API_TOKEN")
    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if body:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        content = e.read().decode()
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            die(f"Request failed ({e.code}): {content}")


# ── CoreConfig for IBKR Bridge project ─────────────────────────────

_CONFIG = CoreConfig(
    project_name=PROJECT_NAME,
    project_dir=PROJECT_DIR,
    terraform_vars={
        "do_token": "DO_API_TOKEN",
        "java_heap_size": "JAVA_HEAP_SIZE",
        "droplet_size": "DROPLET_SIZE",
        "vnc_domain": "VNC_DOMAIN",
        "site_domain": "SITE_DOMAIN",
    },
    required_env=[
        "DO_API_TOKEN", "TWS_USERID", "TWS_PASSWORD",
        "VNC_SERVER_PASSWORD", "API_TOKEN",
        "VNC_DOMAIN", "SITE_DOMAIN",
    ],
    service_map={
        "gateway": "ib-gateway",
        "ib-gateway": "ib-gateway",
        "novnc": "novnc",
        "vnc": "novnc",
        "caddy": "caddy",
        "relay": "bridge",
        "bridge": "bridge",
        "controller": "gateway-controller",
        "gateway-controller": "gateway-controller",
    },
    post_deploy_message="Open the VNC URL and complete 2FA",
    post_resume_message="Open https://{VNC_DOMAIN} to complete 2FA",
    compose_env_fn=_compose_env,
    size_selector_fn=_droplet_size,
    route_prefixes=["/ibkr"],
    # What the unit and E2E tests of a deploy must not inherit from .env and
    # .env.droplet. Compose prefers an exported variable to --env-file, so the
    # E2E gateway would log in with the production account, not .env.test's.
    # Every variable of docker-compose.yml belongs here (cli/test_cli.py).
    test_env_strip=[
        "TWS_USERID", "TWS_PASSWORD", "TRADING_MODE", "AUTO_RESTART_TIME",
        "JAVA_HEAP_SIZE", "TIME_ZONE",
        "VNC_SERVER_PASSWORD", "VNC_BASIC_AUTH_USER", "VNC_BASIC_AUTH_HASH",
        "VNC_ALLOWED_IPS", "VNC_DOMAIN", "SITE_DOMAIN",
        "API_TOKEN", "WS_BUFFER_SIZE", "WS_MAX_SUBSCRIBERS", "WS_HEARTBEAT_INTERVAL",
        "LOG_LEVEL",
        "RESEND_API_KEY", "ALERT_REPORT_EMAIL_TO", "ALERT_EMAIL_FROM",
        "COMPOSE_PROJECT_NAME", "SHARED_NETWORK",
        "DO_API_TOKEN",
    ],
    pre_sync_hook=_pre_sync_hook,
)

set_config(_CONFIG)
