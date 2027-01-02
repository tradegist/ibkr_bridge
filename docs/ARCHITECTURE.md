# IBKR Bridge — Architecture

Descriptive overview of how the system fits together. **Enforceable rules** live in `CLAUDE.md` files (root + per-directory) and their Copilot mirrors. This document is reference material for humans and for Claude when asked architectural questions — it is not auto-loaded into every conversation.

## System overview

Six Docker containers in a single Compose stack on a DigitalOcean droplet:

| Service              | Role                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ib-gateway`         | IB Gateway (Java) — TWS API on 4003/4004, VNC on 5900. Image: `ghcr.io/gnzsnz/ib-gateway`. `restart: unless-stopped`. `AUTO_RESTART_TIME` (default `11:30 PM`) — IBC restarts IB Gateway daily at that time, reusing the session so the restart skips 2FA; the first restart after Sunday 01:00 ET each week needs a full 2FA login. After the weekly session expiry, the container exits needing 2FA; `monitor-gateway` stops it (breaking the restart loop) and sends an alert. Healthcheck uses an RFB banner probe (reads `RFB 003.xxx` from port 5900) rather than a TCP-only check — x11vnc accumulates CLOSE_WAIT sockets and accepts TCP connections while being unable to serve clients. |
| `bridge`             | Python REST/WS API — connects to Gateway via `ib_async`, exposes `/ibkr/order`, `/ibkr/trades`, `/ibkr/ws/events`, `/health`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `novnc`              | Browser-based VNC client for 2FA and Gateway monitoring. RFB-banner health check. Browser auto-retries on disconnect.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `caddy`              | Reverse proxy with automatic HTTPS (Let's Encrypt). Routes API and VNC traffic.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `gateway-controller` | Alpine + Docker CLI — HTTP endpoints to start/check the Gateway via Docker socket. Runs a background `monitor-gateway` daemon that sends Resend email alerts on unexpected ib-gateway exits. On 2FA exits, stops the restarted container (breaking `restart: unless-stopped`) and sends a "needs 2FA" alert.                                                                                                                                                                                                                                                                                                                                                                                      |
| `autoheal`           | Watches containers labelled `autoheal=true` and restarts them when unhealthy. Restarts `novnc` when VNC backend is unreachable.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |

All secrets are injected via `.env` → `environment:` in `docker-compose.yml`. Caddy reads `SITE_DOMAIN` and `VNC_DOMAIN` from env vars. On a developer's machine, `.env.local` takes the place of `.env`.

## Project file structure

```
env_examples/                      # Env var templates used by setup
  env                              # → .env (app config; `make setup` copies this file)
  env.droplet                      # → .env.droplet (CLI-only config)
  env.local                        # → .env.local (local stack config)
  env.test                         # → .env.test (E2E test config)
docker-compose.yml                 # All services (ib-gateway, bridge, novnc, caddy, gateway-controller, autoheal)
docker-compose.shared.yml          # Shared-mode overlay (disables Caddy)
docker-compose.shared-network.yml  # Marks SHARED_NETWORK as external
docker-compose.local.yml           # Local dev override (direct port access, no TLS)
docker-compose.test.yml            # Test stack override (paper mode, no Caddy/noVNC)
cli/
  __init__.py                      # Project-specific CoreConfig, helpers, call_bridge_api
  __main__.py                      # Entry point (lazy dispatch via importlib)
  env_files.py                     # Which env files each stack reads
  check_local_env.py               # Check that .env.local is complete
  order.py                         # Place an order via CLI
  core/                            # Project-agnostic (reusable across projects)
    __init__.py                    # CoreConfig dataclass, generic helpers
    deploy.py destroy.py pause.py resume.py sync.py
    sanity_check.py                # Post-deploy check (droplet state summarized by claude)
    secret_files.py                # Push secret files (shared with relayport, unused here)
services/
  shared/                          # Reserved for future cross-project shared types
    __init__.py                    # Comment-only stub; currently no models
  bridge/                          # REST + WS API service (the only service)
    main.py                        # Entrypoint (IB connection + HTTP server)
    bridge_models.py               # Pydantic models + Literal aliases (single source of truth)
    client/                        # IB Gateway client package
      __init__.py                  # IBClient (connection, reconnect, watchdog, event wiring, reconcile)
      event_hub.py                 # EventHub (pub/sub + ring buffer for WS replay)
      log_redaction.py             # Log formatter that masks IBKR account IDs
      orders.py                    # OrdersNamespace (place orders)
      trades.py                    # TradesNamespace (list trades + fills)
    bridge_routes/                 # HTTP + WS API + colocated unit tests
      __init__.py                  # Route orchestrator (create_routes)
      constants.py                 # AUTH_PREFIX + aiohttp AppKeys (client, hub, WS state)
      health.py                    # GET /health
      middlewares.py               # Auth middleware (Bearer, HMAC-safe)
      test_middlewares.py          # Unit tests for auth middleware behavior
      order_place.py               # POST /ibkr/order
      test_order_place.py          # Unit tests for order route
      trades_list.py               # GET /ibkr/trades
      test_trades_list.py          # Unit tests for trades route
      ws_events.py                 # GET /ibkr/ws/events
      test_ws_events.py            # Unit tests for WS events route
    tests/e2e/                     # E2E tests (require Docker stack)
      conftest.py                  # httpx fixtures + preflight check
      test_smoke.py
      test_ws_events.py
    Dockerfile
    requirements.txt
infra/
  caddy/
    Caddyfile                      # Reverse proxy config (SITE_DOMAIN + VNC_DOMAIN)
    docker-entrypoint.sh           # Hashes VNC_SERVER_PASSWORD → VNC_BASIC_AUTH_HASH, starts Caddy
    sites/
      ibkr-bridge.caddy            # SITE_DOMAIN API routes
    domains/
      ibkr-vnc.caddy               # VNC_DOMAIN routes (noVNC + gateway-controller, basic auth)
  gateway-controller/              # CGI container for Gateway lifecycle + crash monitor
    Dockerfile
    entrypoint.sh                  # Starts monitor-gateway in background, then execs httpd
    start-gateway.sh               # CGI: start ib-gateway container
    gateway-status.sh              # CGI: check ib-gateway status
    monitor-gateway.sh             # Background daemon: watches docker events, sends Resend alerts
  novnc/
    index.html                     # Custom noVNC landing page
terraform/
  main.tf variables.tf outputs.tf cloud-init.sh
schema_gen.py                      # JSON Schema generator (Pydantic → JSON Schema)
gen_ts_barrels.py                  # TS barrel generator (parses types.d.ts → index.d.ts)
gen_python_types.py                # Python types generator (bridge_models.py → models.py + __init__.py)
types/
  typescript/                      # @tradegist/ibkr-bridge-types npm package
    index.d.ts                     # Hand-maintained barrel (exports IbkrBridgeHttp namespace)
    package.json
    tsconfig.json                  # Used by `make typecheck`
    http/
      index.d.ts                   # Auto-generated barrel
      types.d.ts                   # Auto-generated from bridge_models.py SCHEMA_MODELS
      types.schema.json            # Intermediate JSON Schema
  python/                          # ibkr-bridge-types PyPI package
    pyproject.toml
    ibkr_bridge_types/
      __init__.py                  # Auto-generated barrel
      models.py                    # Auto-generated from bridge_models.py
docs/
  runbooks/
    vnc-pending.md
  ARCHITECTURE.md                  # This file
  INSTRUCTION_FILES.md             # Sync contract for CLAUDE.md ↔ Copilot mirrors
```

## Bridge service internals

- **`services/bridge/main.py`** — binds the aiohttp HTTP server **before** calling `client.connect()`. The order matters: `/health` is reachable while the Gateway is down or during reconnection. Installs SIGTERM/SIGINT handlers first. On a signal it cancels the IB task, calls `IBClient.shutdown()` (disconnect, no reconnect), then `runner.cleanup()`, whose `on_shutdown` hook closes every WS subscriber with close code 1001. All of this fits inside Docker's 10s stop grace period.
- **`services/bridge/client/__init__.py`** — `IBClient` owns connection lifecycle (exponential backoff `INITIAL_RETRY_DELAY=10` to `MAX_RETRY_DELAY=300`, auto-reconnect via `disconnectedEvent`, 30-second watchdog, `shutdown()` for process exit) and the `_broadcast_exec_ids: dict[str, datetime]` dedupe map.
- **`services/bridge/client/event_hub.py`** — pub/sub: ring buffer (`collections.deque`) of last `WS_BUFFER_SIZE` events (default 500), per-subscriber `asyncio.Queue`, `broadcast()` stamps a monotonic `seq` plus the per-process `bridgeId`, `replay(from_seq)` returns events with `seq > from_seq`. `bridge_routes/ws_events.py:select_replay` decides what a connecting client is replayed, based on `last_seq` + `bridge_id` (none without `last_seq`).
- **`services/bridge/client/log_redaction.py`** — `AccountRedactingFormatter` masks IBKR account IDs in every rendered log line, tracebacks included. `ib_async` logs whole `Position` / `PortfolioItem` / `Trade` / `Fill` objects at INFO and WARNING, and their reprs carry the account. `main.py` installs the formatter on the only log handler; any new handler must use it too.
- **`services/bridge/client/orders.py`** + **`services/bridge/client/trades.py`** — domain namespaces. Each receives the `ib_async.IB` instance, keeping domain logic isolated from connection management.
- **`services/bridge/bridge_routes/`** — HTTP API. `constants.py` defines `AUTH_PREFIX = "/ibkr"`, plus the `aiohttp.web.AppKey`s: `client_key` and `hub_key` for the shared `IBClient` and `EventHub`, `ws_heartbeat_key` and `ws_connections_key` for the WebSocket handler. Middleware uses `AUTH_PREFIX` to decide which requests need a Bearer token.
- **`services/bridge/bridge_models.py`** — single source of truth for all public Pydantic models and `Literal` type aliases (`Action`, `OrderType`, `SecType`, `TimeInForce`, `ExecSide`). Every type listed in `schema_gen.py:SCHEMA_MODELS` is regenerated to TS + Python type packages via `make types`.

## IB Gateway event wiring

Before `client.connect()`, `IBClient.subscribe_events()` registers four `ib_async` callbacks on the `IB` object:

- `execDetailsEvent` — live same-user fills.
- `commissionReportEvent` — live commission reports (`ib_async` finds the fill by `execId`, then its trade by `permId`).
- `positionEvent` — triggers cross-user reconcile.
- `connectedEvent` — arms the initial-sync gate.

All survive reconnects because they live on the `IB` object (created once in `__init__`).

### Cross-user fill reconciliation

`ib_async` only emits `execDetailsEvent` for **live** fills (`isLive=True` gate in `wrapper.execDetails`) and only emits `commissionReportEvent` when the trade is in `permId2Trade`. Neither is true for orders placed by a _different_ IBKR user on the same account (e.g. mobile login as User B while the bridge runs as User A).

To surface those fills, `_on_position` schedules `_reconcile_executions`, which calls `reqExecutionsAsync()` and **manually broadcasts** each returned `Fill` as `commissionReportEvent` with `source="reconciled"`. Key safeguards:

- **Concurrent positionEvents are coalesced** (single in-flight task).
- **Initial-sync gate** (`INITIAL_SYNC_GRACE_SECONDS=1.0`, armed by `connectedEvent`) suppresses reconciles during the post-connect position flood. The pending `_mark_synced` timer is tracked on `self._sync_timer` and **cancelled on every reconnect** so a rapid disconnect/reconnect inside the grace window doesn't let a stale timer open the gate during the next connection's position flood.
- **`on_disconnect` closes the gate** and cancels the pending timer and any in-flight reconcile. `connectAsync` replays positions _before_ `connectedEvent` fires, so a gate left open from the previous session would let the reconnect's position flood schedule a reconcile mid-handshake.
- **Settle delay** (`RECONCILE_SETTLE_SECONDS=1.0`) lets the matching commission report land on the same `Fill` before reading.
- **Per-fill failure isolation** — each `_broadcast_fill` call is wrapped in its own try/except. An execId is added to `_broadcast_exec_ids` **only after a successful broadcast**, so a fill that raised is eligible for retry on the next reconcile.

### execId dedupe map

`IBClient._broadcast_exec_ids: dict[str, datetime]` maps every broadcast `commissionReportEvent` execId to its fill timestamp.

- **Both the live and reconcile paths gate on this map** — `_on_commission_report` checks first and drops duplicates (a slow live commissionReport arriving after reconcile won the race won't double-emit).
- **`execDetailsEvent` deliberately does NOT populate the map** — only commissionReport gates reconcile. This handles the edge case where the live commissionReport callback never fires (e.g. `permId2Trade` gate fails for completed external orders): reconcile is still free to fill the gap.
- **The map is NOT cleared on reconnect** — a transient same-day reconnect must not re-emit fills as `source="reconciled"`. IB execIds are globally unique (the prefix encodes day/account/client), so stale entries from prior IB sessions cannot collide.

### Bounded memory

`_prune_stale_exec_ids` runs at the start of every reconcile and drops entries older than `DEDUPE_RETENTION` (2 days). Memory ceiling: ~`fills_per_day × 2` entries (~80 bytes each). `_record_broadcast` normalises stored timestamps to **tz-aware UTC** so the prune's `t < cutoff` comparison cannot raise `TypeError: can't compare offset-naive and offset-aware datetimes`.

### WS event format

Every WS event uses `WsEnvelope` — a discriminated union (TypeAlias) over the `type` field:

- `WsStatusEnvelope` (`type`, `seq`, `bridgeId`, `timestamp`) for `connected` / `disconnected`. No `source` field.
- `WsFillEnvelope` (`type`, `seq`, `bridgeId`, `timestamp`, `fill`, `source`, `isBookTrade`) for `execDetailsEvent` / `commissionReportEvent`. `source` is `"live"` for push callbacks or `"reconciled"` for the positionEvent → reqExecutions path. `isBookTrade` is `true` for reconciled executions that never received a CommissionReport — IBKR books option assignments, exercises, and expiries this way — and `false` otherwise.

In Python, `WsEnvelope` is a `TypeAlias` (not a class). Consumers validating raw dicts must use `TypeAdapter(WsEnvelope).validate_python(data)` — `WsEnvelope.model_validate(...)` will not work. In TypeScript, narrowing on `type` gives full type safety.

## Models — two locations

| File                               | Domain                                                        | Status                                |
| ---------------------------------- | ------------------------------------------------------------- | ------------------------------------- |
| `services/shared/__init__.py`      | Cross-project shared types (future `IbkrBridge` TS namespace) | Reserved; currently no models defined |
| `services/bridge/bridge_models.py` | All bridge HTTP + WS types (`IbkrBridgeHttp` TS namespace)    | Single source of truth                |

When shared types are added to `services/shared/`, register them under a new `"shared"` entry in `schema_gen.py:SCHEMA_MODELS`, create `types/typescript/shared/`, and update the hand-maintained `types/typescript/index.d.ts` barrel to export `IbkrBridge`.

## Public model inventory

Generated under the `IbkrBridgeHttp` namespace:

| Model                    | Direction | Description                                                                          |
| ------------------------ | --------- | ------------------------------------------------------------------------------------ |
| `PlaceOrderPayload`      | Inbound   | `POST /ibkr/order` request body (contract + order)                                   |
| `ContractPayload`        | Inbound   | Contract fields (symbol, secType, exchange, currency, primaryExchange)               |
| `OrderPayload`           | Inbound   | Order fields (action, qty, type, price, tif, outsideRth)                             |
| `PlaceOrderResponse`     | Outbound  | Order placement result (status, orderId, etc.)                                       |
| `HealthResponse`         | Outbound  | `GET /health` response                                                               |
| `ListTradesResponse`     | Outbound  | `GET /ibkr/trades` response (array of TradeDetail)                                   |
| `TradeDetail`            | Outbound  | Order + status + fills                                                               |
| `FillDetail`             | Outbound  | Single execution fill within a trade                                                 |
| `WsEnvelope`             | Outbound  | Discriminated union: `WsStatusEnvelope \| WsFillEnvelope`                            |
| `WsStatusEnvelope`       | Outbound  | Connection status (`type`, `seq`, `bridgeId`, `timestamp`)                           |
| `WsFillEnvelope`         | Outbound  | Fill event (`type`, `seq`, `bridgeId`, `timestamp`, `fill`, `source`, `isBookTrade`) |
| `WsFill`                 | Outbound  | Fill payload (contract + execution + commissionReport)                               |
| `WsContract`             | Outbound  | Mirrors `ib_async.Contract` (2.1.0)                                                  |
| `WsExecution`            | Outbound  | Mirrors `ib_async.Execution` (2.1.0)                                                 |
| `WsCommissionReport`     | Outbound  | Mirrors `ib_async.CommissionReport` (2.1.0)                                          |
| `WsComboLeg`             | Outbound  | Mirrors `ib_async.ComboLeg` (2.1.0)                                                  |
| `WsDeltaNeutralContract` | Outbound  | Mirrors `ib_async.DeltaNeutralContract` (2.1.0)                                      |

Literal type aliases exported alongside the models: `Action`, `ExecSide`, `OrderType`, `SecType`, `TimeInForce`, `WsEventType`, `WsEventSource`.

Note: `TradeDetail.action` and `TradeDetail.orderType` are `str` (not the constrained Literals) because IB Gateway returns values beyond our aliases for existing orders (`STP`, `TRAIL`, etc.).

## Deployment modes

Controlled by `DEPLOY_MODE` in `.env.droplet` (CLI-only; the CLI also accepts it in `.env` for backwards compatibility — see `cli/core/__init__.py::deploy_mode`):

- **Standalone** — Terraform creates a fresh droplet + firewall + reserved IP; CLI rsyncs + pushes `.env` + brings the stack up.
- **Shared** — multiple projects share a single droplet and one Caddy. Set `SHARED_NETWORK` in `.env`. CLI applies `docker-compose.shared.yml` (disables Caddy) + `docker-compose.shared-network.yml` (joins the external network). `make deploy` and `make sync S=caddy` also copy this project's Caddy snippets to `/opt/caddy-shared/`, where the host's Caddy reads them.

See [cli/CLAUDE.md](../cli/CLAUDE.md) for the full deploy/sync rules and rsync invariants.

## Authentication

- `/ibkr/*` endpoints require `Authorization: Bearer <API_TOKEN>` (HMAC-safe via `hmac.compare_digest`, on bytes: a token outside ASCII is a 401).
- `/health` is unauthenticated — used for monitoring and load-balancer checks.
- WebSocket: `GET /ibkr/ws/events` uses the same auth (path matches `AUTH_PREFIX`); pass the bearer token in the upgrade request headers.

## Local development

- `.venv` is the project's virtual environment (`make setup` creates it from Homebrew Python).
- `ibkr-bridge.pth` adds `services/bridge/` to `sys.path` so `from bridge_models import ...`, `from client import ...`, `from bridge_routes import ...` work without `PYTHONPATH`.
- `docker-compose.local.yml` adds `:ro` bind mounts so local source shadows the image's COPY'd files — code changes are visible on container restart, no rebuild.
- The local stack reads `.env.local` and no other env file, so it logs in to its own (paper) account and never takes over the droplet's IBKR session.
- `DEFAULT_CLI_ENV` in `.env.droplet` selects local vs prod for `make sync`, `make logs`, `make stats` and `make order`.

## Auto-loaded vs on-demand instructions (this repo's setup)

This repo splits AI instruction files into these layers:

| Layer                             | Location                         | When loaded by Claude                               |
| --------------------------------- | -------------------------------- | --------------------------------------------------- |
| **Always-on rules**               | Root `CLAUDE.md`                 | Every session                                       |
| **Directory-scoped rules**        | `<dir>/CLAUDE.md`                | On demand, when Claude reads a file in that subtree |
| **Playbooks**                     | `.claude/skills/<name>/SKILL.md` | Only when the skill is invoked                      |
| **Architecture prose** (this doc) | `docs/ARCHITECTURE.md`           | Not auto-loaded — read on demand via Read/Grep      |

The same split is mirrored to GitHub Copilot via `.github/copilot-instructions.md` (universal) and `.github/instructions/*.instructions.md` (path-scoped with `applyTo:` frontmatter). See [docs/INSTRUCTION_FILES.md](INSTRUCTION_FILES.md) for the maintenance contract.
