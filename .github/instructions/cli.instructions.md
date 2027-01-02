---
applyTo: "cli/**,Makefile,docker-compose*.yml,env_examples/**,terraform/**"
---

# `cli/` — Operator CLI

Stdlib-only Python CLI for deploying and operating the bridge stack. Invoked via `python3 -m cli <command>` or `make`.

## Sibling project mirror (CRITICAL)

Any change to `cli/core/deploy.py`, `cli/core/destroy.py`, or `cli/core/sync.py` must be mirrored in `relayport` in the same session — and vice versa. Includes Terraform state management, reserved-IP handling, rsync exclusions, env-file push logic, and compose startup commands.

## Makefile must mirror CLI arguments

- When adding a new parameter to a `cli/` command, always add the corresponding `$(if $(VAR),--flag $(VAR))` to the Makefile target so `make <target> VAR=value` works.
- **CLI parameters that are optional in the Makefile must be named flags (`--currency`, `--exchange`), never positional args.** When the Makefile uses `$(if $(VAR),...)`, omitting `VAR` omits the entire argument — if the CLI parameter is positional, downstream args shift into the wrong position and get silently misparsed.

## Environment files

Configuration is split into four env files to separate concerns:

- **`.env`** — Server/runtime config that the bridge container reads: `TWS_USERID`, `TWS_PASSWORD`, `API_TOKEN`, `VNC_SERVER_PASSWORD`, `SITE_DOMAIN`, `VNC_DOMAIN`, `JAVA_HEAP_SIZE`, `TRADING_MODE`, plus `SHARED_NETWORK` when shared-mode (kept here so a manual `docker compose up` on the droplet finds it). **Pushed to the droplet** by `make sync` / `make deploy` via `scp`.
- **`.env.droplet`** — CLI-only deployment config, **never pushed** to the droplet (excluded from rsync, never `scp`'d). Holds `DEPLOY_MODE`, `DO_API_TOKEN`, `DROPLET_IP`, `SSH_KEY`, `DROPLET_SIZE`, `DEFAULT_CLI_ENV`. Only read by `cli/` and the Makefile. `DEPLOY_MODE` _may_ also be set in `.env` (CLI loads both into `os.environ`, see `cli/core/__init__.py::deploy_mode`), but the templated home is `.env.droplet`.
- **`.env.local`** — Everything the local stack reads: none of the other files reaches it. Never pushed. See "Local development" below.
- **`.env.test`** — E2E test config (paper-account TWS credentials). Used only in `docker-compose.test.yml`.

Templates live in `env_examples/`. `make setup` auto-copies `env_examples/env` → `.env`, `env_examples/env.droplet` → `.env.droplet` and `env_examples/env.local` → `.env.local` if missing. **`.env.test` is intentionally not auto-created** — `make setup` only prints a NOTE; the operator must `cp env_examples/env.test .env.test` and set real paper credentials before running E2E.

## Local development

- **`.venv`** is the project's virtual environment. Created by `make setup` using Homebrew Python.
- **Auto-activation** via a `chpwd` hook in `~/.zshrc`.
- **`make setup`** creates `.venv` (if missing), installs all deps (`requirements-dev.txt` + `services/bridge/requirements.txt`), and writes a `.pth` file (`ibkr-bridge.pth`) adding `services/bridge/` to `sys.path` so `from bridge_models import ...`, `from client import ...`, `from bridge_routes import ...` work without `PYTHONPATH`.
- **`.venv/` is gitignored.**
- **`docker-compose.local.yml`** adds bind mounts that shadow the `COPY`'d files in the image with your local source tree (`:ro`). Code changes are visible on container restart — no rebuild needed.
- **The local stack reads `.env.local` and nothing else (MANDATORY).** No value of `.env` or `.env.droplet` may reach it: with the production login, the local gateway takes over the droplet's IBKR session and `make order ENV=local` trades on that account. `cli/test_env_files.py` checks this with made-up files. Three things keep it true:
  - `--env-file .env.local` in every Compose command, through `LOCAL_COMPOSE` in the Makefile: never spell the command out elsewhere. Left out, Compose reads `.env`.
  - `env_files.load_env_of_stack(stack)` in every CLI command that can target the local stack, instead of `load_env()`.
  - `_RESOLVE_ENV` loads the production files in a subshell, only to read `DEFAULT_CLI_ENV`. Compose prefers an exported variable to its env file, so no other value may stay in the recipe's shell.
- **`.env.local` must set every variable `docker-compose.yml` marks `:?`** (`REQUIRED_LOCAL_VARS` in `cli/env_files.py`). `check-local-env` stops every local target when one is missing and names it. `make local-up` and `make local-down` create a missing file from the template, and never change an existing one.
- **The template (`env_examples/env.local`) sets `TRADING_MODE=paper` and leaves the login, the API token and the VNC password empty.** A value published in the repo would be known to everyone, and the token places orders.
- **The local stack publishes its ports on `127.0.0.1` only (MANDATORY).** The API places orders and the VNC page controls the gateway: a port of `docker-compose.local.yml` written without the `127.0.0.1:` prefix listens on every network interface. `cli/test_env_files.py` checks every port of the file. Another project's container reaches the local bridge through the `relay-local` network (`bridge:5000`), or through `host.docker.internal` on Docker Desktop.
- **`make sync` respects `DEFAULT_CLI_ENV`.** `local` → restart local compose stack (a changed `.env.local` needs `make local-up`, which recreates the containers). `prod` (default) → full CLI sync to the droplet. Override per-command with `ENV=local` or `ENV=prod`.
- **`make logs` also respects `DEFAULT_CLI_ENV`.** `make logs S=bridge` streams local container logs when local, droplet logs when prod.
- **The target stack is read in one place and validated.** `cli.get_cli_env()` returns `local` or `prod` from `CLI_ENV` (set per command by the Makefile from `ENV=`), then `DEFAULT_CLI_ENV` (`.env.droplet`, `.env`, then the environment), then `prod`; any other value exits, and `_RESOLVE_ENV` in the Makefile rejects it too. Both also reject a non-empty `BRIDGE_ENV`, the old name of `CLI_ENV`. A typo must never fall through to the droplet — `make order` places a real order. `call_bridge_api(cli_env=…)` calls that stack's HTTP API.

## CoreConfig (project-specific values)

`cli/__init__.py` constructs the `CoreConfig` that `cli/core/*` reads. Current values:

- **`route_prefixes=["/ibkr"]`** — single prefix, no trailing slash. Validation uses `path.startswith(f"{prefix}/")`, so `/ibkr` covers `/ibkr/order`, `/ibkr/trades`, `/ibkr/ws/events`, etc.
- **`required_env`** — `DO_API_TOKEN`, `TWS_USERID`, `TWS_PASSWORD`, `VNC_SERVER_PASSWORD`, `API_TOKEN`, `VNC_DOMAIN`, `SITE_DOMAIN`. Currently enforced for standalone deploy when any required var is missing or empty; `sync` and shared deploy do not validate this list.
- **`pre_sync_hook`** — `check_api_token_is_long_enough()` stops `make sync` and `make deploy` when `API_TOKEN` is set and under 32 characters: nothing limits the guesses against a bearer route, and this token places orders. The message gives neither the value nor its length. A value that is not set is `required_env`'s concern. The local and E2E stacks are not checked. `VNC_SERVER_PASSWORD` is left out on purpose: this length is for a token that only programs read, a person types that password, and VNC itself uses its first 8 characters only. Any other secret that a public route compares belongs in the hook. It also calls `get_vnc_allowed_ips()`, which stops on an entry of `VNC_ALLOWED_IPS` that is not an IP address or a CIDR range: Caddy does not start with one. The message names the entry by its position, not its value.
- **`test_env_strip`** — every variable of `docker-compose.yml`, plus the CLI's own credentials. `sync` and `deploy` load `.env` before they run the tests, and Compose prefers an exported variable to `--env-file .env.test`: one that is missing here reaches the E2E stack, and with the production login the E2E gateway takes over the droplet's IBKR session. `cli/test_cli.py` fails when a compose file gains a variable that is not in the list.
- **`service_map`** — maps CLI aliases to compose service names (`{"gateway": "ib-gateway", "ib-gateway": "ib-gateway", "novnc": "novnc", "vnc": "novnc", "caddy": "caddy", "relay": "bridge", "bridge": "bridge", "controller": "gateway-controller", "gateway-controller": "gateway-controller"}`). Used by `make sync S=<alias>` only: `make logs` passes `S` to Compose as is, so it needs the real service name (`ib-gateway`, not `gateway`). Aliases are intentional ergonomic shortcuts (e.g. `vnc` → `novnc`, `gateway` → `ib-gateway`).
- **`terraform_vars`** — maps env var names to Terraform variable names for `TF_VAR_*` export.

When adding a new service: extend `service_map` (alias + container name), `route_prefixes` (if it has a Caddy route), `required_env` (if it has an auth token), and the relevant terraform vars.

## Deployment modes

Controlled by `DEPLOY_MODE` in `.env.droplet` (required, validated before any deploy or sync). The CLI also accepts `DEPLOY_MODE` in `.env` for backwards compatibility, but the templated home is `.env.droplet`.

### Standalone Mode (`DEPLOY_MODE=standalone`)

- Set `DO_API_TOKEN` in `.env.droplet` (CLI-only — never pushed to the droplet). `make deploy` runs Terraform to create a droplet + firewall + reserved IP, then the CLI rsyncs project files, pushes `.env`, and runs `docker compose up -d --build`.
- Terraform only creates infrastructure — cloud-init creates a 2 GB swap file, installs Docker and creates the project directory. The CLI handles all file transfer and service startup.
- **`cloud-init.sh` only runs when a droplet is created.** The droplet resource sets `lifecycle { ignore_changes = [user_data] }` because DigitalOcean can't change `user_data` in place — without it, any edit to `cloud-init.sh` would make the next `make deploy` (`terraform apply -auto-approve`) destroy and recreate the droplet. Apply cloud-init changes to an existing droplet by hand over SSH.
- After deploy, add `DROPLET_IP` from terraform output to `.env.droplet` for `make sync`.
- `DO_API_TOKEN` can be removed after a deploy for security. `make sync` does not need it, but `deploy`, `pause`, `resume` and `destroy` do.

### Shared Mode (`DEPLOY_MODE=shared`)

- Set `DROPLET_IP` and `SSH_KEY` in `.env.droplet` (CLI-only — never pushed) and `SHARED_NETWORK` in `.env` (no `DO_API_TOKEN` needed). `SHARED_NETWORK` is **required** — CLI fails fast with a clear error if unset. Keeping it in `.env` (rather than `.env.droplet`) means a manual `docker compose up` on the droplet — bypassing the CLI — also finds it via Compose env-file interpolation.
- `make deploy` rsyncs files, pushes `.env`, ensures the shared Docker network exists on the droplet, and starts services with `docker-compose.shared.yml` + `docker-compose.shared-network.yml` overlays.
- `docker-compose.shared.yml` disables Caddy (the host project runs it). `docker-compose.shared-network.yml` marks the shared network as `external: true`.
- `make deploy` also templates the Caddy snippets, copies them to `/opt/caddy-shared/` and reloads the host project's Caddy. **`make sync S=caddy` pushes `.env` and the secret files, like every sync, then does only that**, and restarts no container, so the Gateway needs no new 2FA approval. Alone it is enough after changing `VNC_ALLOWED_IPS` or `VNC_BASIC_AUTH_USER`. Other containers read the password and the domain too: after changing `VNC_SERVER_PASSWORD` run `make sync S="gateway caddy"`, which restarts the Gateway (new 2FA approval), and after changing `VNC_DOMAIN` run `make sync S="caddy gateway-controller"`. `S=caddy` fills in the droplet's copy of the snippets, from the last command that sent files, never the local files: for a changed snippet add `LOCAL_FILES=1`. **It stops when the droplet's copy reads a variable that no local snippet reads (MANDATORY)**: the CLI's environment holds every local secret, `.env.droplet` included, and whoever can write on the droplet can change that copy. It warns about each variable that is set and that the local snippets read but the droplet's copy does not: its value is not applied. **When Caddy refuses the new snippets, both commands put the former ones back (MANDATORY)**: a refused one left in `/opt/caddy-shared/` would stop Caddy from starting again, for every project on the droplet. `make sync` without `S`, or with other services only, leaves the host's Caddy alone.
- `make sync` uses both overlays automatically.

### Shared Network (`SHARED_NETWORK`)

- Base `docker-compose.yml` uses `name: ${SHARED_NETWORK:-${COMPOSE_PROJECT_NAME}_default}` on the default network. Unset → isolated project-scoped network, under the name Compose gives it by default. The fallback must not be empty: Compose v5 passes an empty name on to Docker, which refuses it. Set → CLI **always** applies `docker-compose.shared-network.yml`, adding `external: true` on top.
- `SHARED_NETWORK` may live in either `.env` or `.env.droplet`. The CLI loads both and explicitly injects `SHARED_NETWORK='<value>'` into the remote `docker compose` command env via `shared_network_compose_env()`. Shell-env precedence beats the droplet's `.env`. `.env` is recommended since it's the only file scp'd to the droplet.
- **The CLI is the network owner.** Before `docker compose up`, `cli/core/__init__.py::ensure_shared_network` runs `docker network inspect <name> >/dev/null 2>&1 || docker network create <name>` on the droplet. Idempotent. Removes any ordering dependency between projects.
- **Running `docker compose up` manually on the droplet bypasses the CLI's overlay assembly** and falls back to the base `name:` only, re-introducing the "network was not created for project X" warning. Always go through `make sync` / `make deploy`.

## Droplet sizing

- Droplet size is auto-selected based on `JAVA_HEAP_SIZE` (IB Gateway's Java heap). Higher heap = larger droplet.
- Override with `DROPLET_SIZE` in `.env.droplet` to use a specific slug regardless of heap.
- `cli/__init__.py::_droplet_size()` implements the sizing logic. `cli/core/resume.py` uses `cfg.droplet_size()` which delegates to the same function.

| Heap (MB) | Droplet        | RAM   |
| --------- | -------------- | ----- |
| ≤ 1024    | `s-1vcpu-2gb`  | 2 GB  |
| ≤ 3072    | `s-2vcpu-4gb`  | 4 GB  |
| ≤ 6144    | `s-4vcpu-8gb`  | 8 GB  |
| > 6144    | `s-8vcpu-16gb` | 16 GB |

## Post-Deploy Sanity Check

- After every `make sync LOCAL_FILES=1` and `make deploy`, the CLI runs a best-effort sanity check: SSHes into the droplet from Python (using the existing `ssh_cmd` helper), captures `docker compose ps` + recent logs (`--since 5m --tail 100` — note `--tail` is **per service**, so the total is capped to 50,000 characters before being sent to claude), then pipes the captured text via stdin to `claude --print --model claude-sonnet-4-6` for summarization. Claude runs with **no tools** — pure text-in / text-out, so there's no permission bypass and no risk of agent-driven shell execution.
- **Best-effort only.** Failures never abort the deploy. Skipped gracefully when: `claude` CLI not on PATH, SSH fails, network/auth/rate-limit errors (non-zero exit), or the claude call hangs (60s timeout).
- **Opt-out:** `SKIP_POST_DEPLOY_CHECK=1` env var, `--skip-post-check` CLI flag, or `make sync SKIP_POST_CHECK=1` / `make deploy SKIP_POST_CHECK=1`.
- Plain `make sync` (without `LOCAL_FILES=1`) does not trigger the check — only file-syncing deploys do.
- **Run on demand:** `make sanity-check-deployment` (or `python3 -m cli sanity-check-deployment`) runs the same check without a sync/deploy. Useful for ad-hoc "is the droplet OK right now?" probes. **Ignores `SKIP_POST_DEPLOY_CHECK` and `--skip-post-check`** — the operator explicitly invoked the command, so both opt-outs are bypassed; only `claude not on PATH` will skip.

## Tests

- **Unit tests follow the `services/` conventions** (`services.instructions.md`, "Test File Convention"): colocated with the code (`core/sync.py` → `core/test_sync.py`), `unittest.mock` scoped to the test. `cli` is in pytest's `testpaths`, so `make test` runs them.
- **Do not name a command module `test_*.py`:** pytest would import it as a test module.
- **Three test files check files of the repository, not a CLI module**: `test_caddy_config.py` (the headers of each public site block, and the allow-list of the VNC domain), `test_container_images.py` (every image names a digest, and Dependabot reads every Dockerfile) and `test_container_logs.py` (every service limits its log). They are here because they need the standard library only.

## Build & Deploy commands

```bash
make deploy    # Standalone: Terraform | Shared: rsync + compose
make sync      # Push .env to droplet + restart services
make sync LOCAL_FILES=1  # rsync files + rebuild + restart + claude sanity check
make sync SKIP_POST_CHECK=1  # skip the post-deploy claude sanity check
make destroy   # Terraform destroy
make pause     # Snapshot + delete droplet (save costs)
make resume    # Restore from snapshot
make sanity-check-deployment  # Run the claude sanity check against the droplet
make order Q=10 SYM=AAPL T=MKT  # Place an order
make e2e       # Run E2E tests (starts/stops stack)
make lint      # Run ruff linter (FIX=1 to auto-fix) + Prettier on the Markdown files (rewrites files)
```

Direct CLI:

```bash
python3 -m cli deploy
python3 -m cli sync --local-files
python3 -m cli order 10 AAPL MKT
python3 -m cli order -5 TSLA LMT 250.00
```

## Deployment Model (MANDATORY)

- **`make sync LOCAL_FILES=1` uses rsync** to transfer files from the local working tree to `/opt/ibkr-bridge/` on the droplet. Does NOT use git on the droplet — no clone, no deploy keys, no GitHub access needed from the server.
- **Guards:** Must be on `main` branch with a clean working tree. Ensures rsync deploys a known committed state. `_run_checks` looks at the tree again after `make lint`, which formats files: if any changed, the deploy stops and names them, to be committed first.
- **`--delete` flag:** rsync removes files on the droplet that no longer exist locally. Correct for renames/deletions, dangerous for server-generated files.
- **Invariant: the project directory (`/opt/ibkr-bridge/`) contains only source files.** No service or container may write into the project directory. All runtime-generated data (databases, caches, certificates) MUST use Docker named volumes (e.g. `caddy-data:/data`). Docker volumes live under `/var/lib/docker/volumes/`, safe from rsync `--delete`.
- **When adding new runtime data**, create a Docker named volume in `docker-compose.yml` and mount it. Never write to a path inside `/opt/ibkr-bridge/`.
- **`.deployed-sha`** is the only server-side file inside the project directory. Written by `cli/core/sync.py` after each `--local-files` sync; excluded from rsync `--delete`. Records the deployed commit SHA.
- **rsync exclusions:** `.git/`, `.env`, `.env.droplet`, `.env.test`, `.deployed-sha`, and everything in `.gitignore`, which is what keeps `.env.local` off the droplet.
- **Built artifacts — `CoreConfig.build_artifacts_fn` + `artifact_dirs`.** A generic hook shared with `relayport` (which ships its web console bundle this way); **unused here**, both default to off. When set, `_run_checks` runs the build as its last step — before anything is transferred or provisioned — and `_sync_local_files` sends each listed gitignored directory with its own rsync after the main one. Nothing is built on the droplet.
- **Secret files — `CoreConfig.secret_dir`, `secret_files_fn`, `check_droplet_secret_files_fn`** (`core/secret_files.py`). A generic hook shared with `relayport` (which pushes its encryption key this way); **unused here**, all default to off. When set, deploy, sync and resume check the local files, compare them with the droplet's before anything is transferred, and push them before the services start.
- **`pre_sync_hook` runs on `make sync` and `make deploy`**, through `cli.core.pre_sync_checks`, which prints its warnings last.

## Docker

- **Every command that starts services on the droplet names its compose files (MANDATORY)**, `-f docker-compose.yml` even when there is no overlay. Left out, Compose takes them from a `COMPOSE_FILE` line of the droplet's `.env`, which could start the services with `docker-compose.local.yml`. `cli/core/test_compose_files.py` checks `sync`, both deploys, `resume` and `compose_invocation()`: add a new such command there. `cli/test_makefile.py` checks every Compose command of the Makefile (`make gateway`, `make logs`).
- **Never use `env_file:` in service definitions.** Always declare each env var explicitly in the `environment:` block with `${VAR}` interpolation. Prevents `.env` from leaking across compose override files.
- **Every service limits its log (MANDATORY)**: `logging: *log-limits` in `docker-compose.yml`, five files of 10 MB. Docker's default keeps every line, and a request from anyone writes one. No other compose file may set or reset `logging`. `cli/test_container_logs.py` checks both.
- **`.dockerignore` uses an allowlist** (`*` then `!services/bridge/**`). Tests, `__pycache__`, and the Dockerfile itself are re-excluded.
- The bridge Dockerfile uses directory COPYs (`COPY services/bridge/client/ ./client/`, `COPY services/bridge/bridge_routes/ ./bridge_routes/`) so new files are picked up automatically.
- **Never nest bind mounts in compose override files.** Docker auto-creates empty host directories to back nested mount points, shadowing real content on restart. Mount at separate paths outside `/app` instead.
