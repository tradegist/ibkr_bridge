"""Which env files each stack reads.

    prod    .env and .env.droplet, through ``cli.core.load_env()``
    local   .env.local and nothing else, so that no production value reaches it
"""

from pathlib import Path

from cli.core import config, die, load_env

LOCAL_ENV_FILE = ".env.local"
_LOCAL_ENV_TEMPLATE = "env_examples/env.local"

# docker-compose.yml refuses to run without these, whatever services are started.
REQUIRED_LOCAL_VARS = (
    "TWS_USERID", "TWS_PASSWORD", "VNC_SERVER_PASSWORD", "API_TOKEN", "VNC_DOMAIN", "SITE_DOMAIN",
)


def read_env_file(path: Path) -> dict[str, str]:
    """Return the variables an env file sets, without loading them. Empty if there is no file."""
    if not path.exists():
        return {}
    variables: dict[str, str] = {}
    for line in path.read_text().splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and not name.startswith("#"):
            variables[name.strip()] = value.strip()
    return variables


def load_local_env() -> None:
    """Load .env.local into ``os.environ``. Exits if it lacks what the local stack needs."""
    path = config().project_dir / LOCAL_ENV_FILE
    if not path.exists():
        die(f"{LOCAL_ENV_FILE} not found: the local stack reads its settings from it. "
            f"Run: cp {_LOCAL_ENV_TEMPLATE} {LOCAL_ENV_FILE}")
    variables = read_env_file(path)
    missing = [name for name in REQUIRED_LOCAL_VARS if not variables.get(name)]
    if missing:
        die(f"{LOCAL_ENV_FILE} does not set {', '.join(missing)}. The local stack reads no other "
            f"env file: set them there ({_LOCAL_ENV_TEMPLATE} says what each one is).")
    load_env(path)


def load_env_of_stack(stack: str) -> None:
    """Load the env files of the stack a command targets, and of no other."""
    if stack == "local":
        load_local_env()
    else:
        load_env()
