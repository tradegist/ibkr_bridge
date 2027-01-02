# IBKR Bridge

REST API bridge to Interactive Brokers — place orders and list trades via HTTP, backed by the [IB Gateway](https://www.interactivebrokers.com/en/trading/ibgateway-stable.php). Deployed to a DigitalOcean droplet with a single `make deploy`.

> [!WARNING]
> This project is under active development and not yet ready for prime time. You're welcome to use it, but expect frequent breaking changes.

## Why This Project?

Interacting with IBKR programmatically normally requires maintaining a persistent TWS or Gateway connection and speaking the IB API protocol. This project wraps that complexity behind a simple REST API:

- **Place orders** via `POST /ibkr/order` with a JSON body
- **List trades** via `GET /ibkr/trades` — session trades + completed orders, deduplicated
- **Stream fills** via `GET /ibkr/ws/events` — WebSocket events, with replay on reconnect
- **Health check** via `GET /ibkr/health` — see connection status and trading mode
- **Automatic reconnection** — exponential backoff + watchdog, survives Gateway restarts
- **Browser-based 2FA** — noVNC container provides browser access to the Gateway GUI for authentication
- **Gateway lifecycle control** — start the Gateway container and check its state from a web endpoint, without SSH

All deployed behind **Caddy** with automatic HTTPS, on a single DigitalOcean droplet.

> **Looking for trade fill polling and webhook delivery?** See [relayport](https://github.com/tradegist/relayport) — the companion project that collects fills from your broker accounts (IBKR through the Flex Web Service, and Kraken) and forwards them to your webhook URL. It can also listen to this bridge's [WebSocket event stream](#websocket-event-stream) to receive IBKR fills in real time.

## Table of Contents

- [API Endpoints](#api-endpoints)
- [Architecture](#architecture)
- [Quick Start](#quick-start)
  - [Shared deploy](#shared-deploy)
  - [Local development](#local-development)
- [Configuration](#configuration)
- [Domains & HTTPS](#domains--https)
- [Droplet Sizing](#droplet-sizing)
- [Commands](#commands)
- [Post-Deploy Sanity Check](#post-deploy-sanity-check)
- [Pause & Resume](#pause--resume)
- [Testing](#testing)
- [TypeScript Types](#typescript-types)
- [Python Types](#python-types)
- [Project Structure](#project-structure)
- [Security](#security)
- [Current Status](#current-status)

## API Endpoints

All `/ibkr/*` endpoints except `/ibkr/health` require an `Authorization: Bearer <API_TOKEN>` header.

#### Place an order

```
POST /ibkr/order
```

```json
{
  "contract": {
    "symbol": "AAPL",
    "secType": "STK",
    "exchange": "SMART",
    "currency": "USD"
  },
  "order": {
    "action": "BUY",
    "totalQuantity": 10,
    "orderType": "LMT",
    "lmtPrice": 150.0,
    "tif": "DAY"
  }
}
```

Response:

```json
{
  "status": "PreSubmitted",
  "orderId": 684196618,
  "action": "BUY",
  "symbol": "AAPL",
  "totalQuantity": 10,
  "orderType": "LMT",
  "lmtPrice": 150.0
}
```

#### List trades

```
GET /ibkr/trades
```

Returns session trades + completed orders, deduplicated by permanent order ID:

```json
{
  "trades": [
    {
      "orderId": 684196618,
      "action": "BUY",
      "totalQuantity": 10,
      "orderType": "LMT",
      "lmtPrice": 150.0,
      "tif": "DAY",
      "symbol": "AAPL",
      "secType": "STK",
      "exchange": "SMART",
      "currency": "USD",
      "status": "Filled",
      "filled": 10,
      "remaining": 0,
      "avgFillPrice": 149.95,
      "fills": [
        {
          "execId": "0001f4e8.67890abc.01.01",
          "time": "2026-04-10T10:30:00",
          "exchange": "ISLAND",
          "side": "BOT",
          "shares": 10,
          "price": 149.95,
          "commission": 1.0,
          "commissionCurrency": "USD",
          "realizedPNL": 0.0
        }
      ]
    }
  ]
}
```

#### Health check

```
GET /ibkr/health
```

Returns `{"connected": true, "tradingMode": "paper"}`. No auth required.

> **Note:** Caddy rewrites `/ibkr/health` to `/health` upstream. When accessing the bridge directly (e.g. `http://localhost:15101`), use `GET /health`.

#### WebSocket event stream

```
GET /ibkr/ws/events
```

Streams real-time trade execution events over WebSocket. Requires `Authorization: Bearer <API_TOKEN>` (sent as HTTP header during the upgrade handshake).

Query parameters (both optional):

- `last_seq` — highest `seq` the client has already processed. **Omit it to receive live events only** — no replay. Must be a non-negative integer, otherwise the upgrade is rejected with `400`.
- `bridge_id` — the `bridgeId` of the events that `last_seq` came from.

Replay rules:

| `last_seq` | `bridge_id`                         | Replayed                                                                                             |
| ---------- | ----------------------------------- | ---------------------------------------------------------------------------------------------------- |
| absent     | any                                 | nothing — live events only                                                                           |
| `N`        | absent, or this bridge's `bridgeId` | buffered events with `seq > N`                                                                       |
| `N`        | a different `bridgeId`              | every buffered event — the bridge restarted since the client's last session and `seq` restarted at 1 |

`seq` restarts at 1 whenever the bridge process restarts, so clients should persist `last_seq` **together with** `bridgeId` and send both when reconnecting.

Events are JSON envelopes wrapping bridge metadata (`type`, `seq`, `bridgeId`, `timestamp`, and on fill events `source`) around an inner `fill` payload whose nested `contract` / `execution` / `commissionReport` fields mirror `ib_async` 2.1.0 exactly:

```json
{
  "type": "commissionReportEvent",
  "seq": 42,
  "bridgeId": "4f1c2b9e8d7a4c3b9a0e1f2d3c4b5a69",
  "timestamp": "2026-04-11T10:30:00+00:00",
  "source": "live",
  "isBookTrade": false,
  "fill": {
    "contract": {
      "secType": "STK",
      "conId": 265598,
      "symbol": "AAPL",
      "exchange": "SMART",
      "primaryExchange": "NASDAQ",
      "currency": "USD",
      "..."
    },
    "execution": {
      "execId": "0001f4e8.67890abc.01.01",
      "time": "2026-04-11T10:30:00+00:00",
      "acctNumber": "UXXXXXXX",
      "exchange": "ISLAND",
      "side": "BOT",
      "shares": 10.0,
      "price": 149.95,
      "permId": 684196618,
      "cumQty": 10.0,
      "avgPrice": 149.95,
      "..."
    },
    "commissionReport": {
      "execId": "0001f4e8.67890abc.01.01",
      "commission": 1.0,
      "currency": "USD",
      "realizedPNL": 0.0,
      "yield_": 0.0,
      "yieldRedemptionDate": 0
    },
    "time": "2026-04-11T10:30:00+00:00"
  }
}
```

Event types:

- `execDetailsEvent` — fill executed (preliminary, may lack commission). Only emitted for live, same-user fills.
- `commissionReportEvent` — fill with commission data (confirmed). Emitted for live same-user fills **and** for fills surfaced by the cross-user reconcile path (see below).
- `connected` — bridge connected to IB Gateway
- `disconnected` — bridge lost IB Gateway connection

Each fill event carries a `source` field indicating provenance:

- `"live"` — emitted by ib_async's push callbacks (real-time, same-user fills)
- `"reconciled"` — emitted by the position-triggered `reqExecutions` path (typically cross-user fills, e.g. orders placed from the mobile app)

Fill events also carry an `isBookTrade` boolean: `true` when the execution was surfaced via reconcile and no CommissionReport ever arrived for it — IBKR books option assignments, exercises, and expiries this way (they are not live executions, so no report is generated). Consumers can use it to reconcile these fills against the same event arriving through other channels (e.g. Flex reports, which identify them differently). `false` for all normal fills.

Status events (`connected` / `disconnected`) carry only `type`, `seq`, `bridgeId`, and `timestamp` — no `fill` or `source` field. The `WsEnvelope` TypeScript type is a discriminated union over `type`, so consumers narrow with a single `if (env.type === "commissionReportEvent") { ... }` and TypeScript guarantees `env.fill` and `env.source` are present.

Features:

- **Cross-user fill detection** — when a position changes (including from orders placed by another IBKR user on the same account, e.g. from the mobile app), the bridge calls `reqExecutions` and broadcasts each new fill as `commissionReportEvent` with `source: "reconciled"`. This complements the live callbacks, which IB only fires for fills the bridge's own user placed.
- **Server-side execId dedupe** — the bridge tracks every broadcast `execId` (keyed to its fill timestamp) and emits each fill at most once. Both the live and the reconcile broadcast paths check the dedupe map _before_ emitting, so whichever path wins the race wins — the other drops silently. The map persists across reconnects (a transient connection blip never re-broadcasts today's fills) and is pruned at the start of every reconcile to drop entries older than 2 days — bounding memory to roughly `fills_per_day × 2` entries.
- **Replay on reconnect** — pass `?last_seq=N&bridge_id=…` to receive buffered events the client missed (see the replay rules above)
- **Ring buffer** — last 500 events buffered server-side (configurable via `WS_BUFFER_SIZE`)
- **Graceful shutdown** — on `SIGTERM` (e.g. `docker compose stop` / redeploy) the bridge disconnects from IB Gateway, queues a final `disconnected` status event, and closes every subscriber with close code `1001` (Going Away) within a few seconds
- **Up to 10 simultaneous subscribers** (configurable via `WS_MAX_SUBSCRIBERS`)
- **Zombie detection** — server sends WebSocket pings every 30s (configurable via `WS_HEARTBEAT_INTERVAL`)

#### Gateway control (VNC domain)

```
POST /gateway/cgi-bin/start-gateway    # Start the ib-gateway container
GET  /gateway/cgi-bin/gateway-status   # Check ib-gateway container state
```

These endpoints are served on the **VNC domain** (not `SITE_DOMAIN`), accessible via the gateway-controller container. The entire VNC domain is protected by HTTP Basic Auth (username defaults to `admin`, password is `VNC_SERVER_PASSWORD`). Caddy needs a bcrypt hash of that password. In standalone mode the Caddy container computes it when it starts. In shared mode `make deploy` and `make sync S=caddy` compute it with `htpasswd` (see [VNC basic auth hash](#vnc-basic-auth-hash)).

## Architecture

```
┌──────────────────────────────────────────────────────────┐
│  DigitalOcean Droplet                                    │
│                                                          │
│  ┌──────────────────────────────────────────────┐        │
│  │  caddy (reverse proxy + auto HTTPS)          │        │
│  │  trade.example.com → bridge:5000             │        │
│  │  vnc.example.com   → novnc:8080              │        │
│  │  vnc.example.com/gateway/* → controller:9000 │        │
│  │  Ports: 80 (HTTP→redirect), 443 (HTTPS)      │        │
│  └───────┬─────────────┬─────────────┬──────────┘        │
│          │             │             │                   │
│  ┌───────▼──────┐ ┌────▼─────┐ ┌─────▼──────────────┐    │
│  │  bridge      │ │  novnc   │ │ gateway-controller │    │
│  │  REST API    │ │  Browser │ │ Start/status via   │    │
│  │  Orders +    │ │  VNC GUI │ │ Docker socket      │    │
│  │  Trades      │ │          │ │                    │    │
│  └───────┬──────┘ └─────┬────┘ └────────────────────┘    │
│          │              │                                │
│  ┌───────▼──────────────▼──────┐                         │
│  │  ib-gateway                 │                         │
│  │  IBKR Gateway (Java)        │                         │
│  │  TWS API on ports 4003/4004 │                         │
│  │  VNC on port 5900           │                         │
│  └─────────────────────────────┘                         │
│                                                          │
│  Firewall: SSH from deployer IP only                     │
│  HTTP/HTTPS open (Caddy auto-redirects HTTP → HTTPS)     │
└──────────────────────────────────────────────────────────┘
```

Six containers in a single Docker network:

- **`ib-gateway`** — [IB Gateway](https://www.interactivebrokers.com/en/trading/ibgateway-stable.php) running in Docker via [gnzsnz/ib-gateway-docker](https://github.com/gnzsnz/ib-gateway-docker). Exposes the TWS API (port 4003 live / 4004 paper) and VNC (port 5900) for 2FA authentication. Configured with `AUTO_RESTART_TIME` (default `11:30 PM` in `TIME_ZONE`, `America/New_York` by default, overridable): IBC restarts IB Gateway daily at that time, reusing the session so the restart skips 2FA. `restart: unless-stopped` keeps the container running across these daily restarts. Once a week the first restart after Sunday 01:00 ET needs a full login with a 2FA approval — with the default, Sunday 11:30 PM ET — so pick a restart time you can approve it at.
- **`bridge`** — Python aiohttp service that connects to the Gateway via [ib_async](https://github.com/ib-api-reloaded/ib_async) and exposes the REST API. Handles auto-reconnection with exponential backoff and a periodic watchdog.
- **`novnc`** — [noVNC](https://novnc.com/) browser-based VNC client for accessing the Gateway GUI. Used for 2FA authentication and monitoring. Auto-reconnects in the browser on unclean disconnect.
- **`caddy`** — [Caddy 2](https://caddyserver.com/) reverse proxy with automatic HTTPS via Let's Encrypt. Routes API traffic to the bridge, VNC traffic to noVNC.
- **`gateway-controller`** — Lightweight CGI container with Docker socket access. Provides HTTP endpoints to start/check the Gateway container without SSH. Also runs a background monitor that watches for ib-gateway exits: on a 2FA timeout it stops the restarted container (preventing an infinite restart loop) and sends an alert email prompting you to authenticate via VNC; on any other unexpected exit it sends a crash alert.
- **`autoheal`** — Watches containers labelled `autoheal=true` and restarts them when they become unhealthy. Used to restart `novnc` when the VNC backend is unreachable.

## Quick Start

### Prerequisites

- Python 3.11 or later
- [Node.js](https://nodejs.org/) — `make deploy` runs the type checks and the linter first, and both use `npx`
- `rsync` and `curl`
- [Terraform](https://developer.hashicorp.com/terraform/install) (standalone mode)
- [Docker Compose v2](https://docs.docker.com/compose/install/) (the Go rewrite, `docker compose`), for the local and E2E stacks
- A [DigitalOcean API token](https://cloud.digitalocean.com/account/api/tokens) (standalone mode)
- Two domain names (see [Domains & HTTPS](#domains--https))
- An IBKR account (paper or live)

### Steps

```bash
# 1. Clone and configure
git clone https://github.com/tradegist/ibkr_bridge.git
cd ibkr_bridge
make setup        # Create .venv, install dependencies, and copy env templates
# Edit .env with your IB credentials, domains, and API token
# Edit .env.droplet with your deployment config (DEPLOY_MODE, DO_API_TOKEN, etc.)

# 2. Deploy (from the main branch, with no uncommitted changes)
make deploy
# Add the DROPLET_IP it prints to .env.droplet, and point both domains to that IP

# 3. Complete 2FA
# Open https://vnc.example.com in your browser and authenticate

# 4. Verify connection
curl -s https://trade.example.com/ibkr/health | python3 -m json.tool
# Should show: {"connected": true, "tradingMode": "paper"}

# 5. Place a test order (paper mode)
make order Q=1 SYM=AAPL T=MKT

# 6. Tear down when done
make destroy
```

### Shared deploy

Use shared mode (`DEPLOY_MODE=shared`) when ibkr_bridge runs on a droplet that is already hosting another project (e.g. relayport). Caddy is provided by the host — ibkr_bridge deploys Caddy snippets to `/opt/caddy-shared/` and connects to the host's shared Docker network.

```bash
# Set in .env.droplet (CLI-only config)
DEPLOY_MODE=shared
DROPLET_IP=1.2.3.4        # provided by the host project owner
SSH_KEY=~/.ssh/shared-key # provided by the host project owner

# Set in .env (pushed to the droplet so Compose can expand it)
SHARED_NETWORK=relay-net  # must match the host project's network name

make deploy
```

#### VNC basic auth hash

In shared mode, `make deploy` and `make sync S=caddy` template the Caddy snippet with a bcrypt hash derived from `VNC_SERVER_PASSWORD`. How it is computed depends on your OS:

**macOS** — `htpasswd` is built-in. Both commands compute the hash automatically, nothing to do.

**Linux** — install `htpasswd` first, then both commands handle the rest:

```bash
apt install apache2-utils   # Debian/Ubuntu
```

**Windows** — `htpasswd` is not available. Pre-compute the hash in Git Bash or WSL and add it to `.env` before running either command:

```bash
htpasswd -nbB -C 14 admin yourpassword
# Output: admin:$2y$14$...
# Copy only the hash part (after "admin:") into .env:
VNC_BASIC_AUTH_HASH=$2y$14$...
```

### Local development

Run the stack locally without TLS or Caddy. It has its own settings in [`.env.local`](#envlocal--local-stack-never-pushed) and reads nothing from `.env`, so it never logs in to your production account:

```bash
make local-up     # build and start all services (the first run creates .env.local for you to fill in)
make local-down   # stop and remove
```

Endpoints after startup:

| Service            | URL                                           |
| ------------------ | --------------------------------------------- |
| REST API           | http://localhost:15101/health                 |
| VNC                | http://localhost:15100                        |
| Gateway controller | http://localhost:15102/cgi-bin/gateway-status |

These ports listen on `127.0.0.1` only: another device on your network cannot open them.

#### Updating the local stack after code changes

`docker-compose.local.yml` adds read-only bind mounts that shadow the baked-in image files with your local source tree. Code changes are visible on container restart — no rebuild needed:

```bash
make sync ENV=local          # restart all containers
```

`make local-up` is only needed for the initial build or after changing `.env.local`, `requirements.txt` or the Dockerfile.

## Configuration

Configuration is split into two files to separate container config from CLI-only deployment config. A third, `.env.local`, replaces both for the local stack, and a fourth, `.env.test`, is only for the [E2E tests](#e2e-tests).

`make setup` copies the templates from `env_examples/` automatically on first run, except `env.test`: copy that one yourself.

### `.env` — app config (pushed to server, injected into containers)

| Variable                | Required    | Default                 | Description                                                                                                                                                                                                                                                                                                                                                                            |
| ----------------------- | ----------- | ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `TWS_USERID`            | Yes         | —                       | IBKR username                                                                                                                                                                                                                                                                                                                                                                          |
| `TWS_PASSWORD`          | Yes         | —                       | IBKR password                                                                                                                                                                                                                                                                                                                                                                          |
| `VNC_SERVER_PASSWORD`   | Yes         | —                       | Password for VNC access to the Gateway GUI, and of the VNC domain's basic auth. Use a long random one: VNC itself uses its first 8 characters only                                                                                                                                                                                                                                     |
| `TRADING_MODE`          | No          | `paper`                 | `paper` or `live`                                                                                                                                                                                                                                                                                                                                                                      |
| `VNC_DOMAIN`            | Yes         | —                       | Domain for VNC access (e.g. `vnc.example.com`)                                                                                                                                                                                                                                                                                                                                         |
| `SITE_DOMAIN`           | Yes         | —                       | Domain for the REST API (e.g. `trade.example.com`)                                                                                                                                                                                                                                                                                                                                     |
| `API_TOKEN`             | Yes         | —                       | Bearer token for `/ibkr/*` endpoints (`openssl rand -hex 32`). `make sync` and `make deploy` refuse one under 32 characters                                                                                                                                                                                                                                                            |
| `JAVA_HEAP_SIZE`        | No          | `768`                   | IB Gateway Java heap in MB. Determines auto-selected droplet size.                                                                                                                                                                                                                                                                                                                     |
| `TIME_ZONE`             | No          | `America/New_York`      | Timezone (tz database format)                                                                                                                                                                                                                                                                                                                                                          |
| `AUTO_RESTART_TIME`     | No          | `11:30 PM`              | Daily IB Gateway restart time (`HH:MM AM/PM`, in `TIME_ZONE`). Daily restarts reuse the session (no 2FA), but the first restart after Sunday 01:00 ET each week needs a full login with a 2FA approval — pick a time you can approve it on Sunday, outside your trading hours. Changing it recreates the `ib-gateway` container (2FA on deploy).                                       |
| `VNC_BASIC_AUTH_USER`   | No          | `admin`                 | Username for VNC domain basic auth                                                                                                                                                                                                                                                                                                                                                     |
| `VNC_BASIC_AUTH_HASH`   | No          | auto-computed           | Bcrypt hash for VNC basic auth. Read in shared mode only, where it is derived from `VNC_SERVER_PASSWORD` via `htpasswd` by `make deploy` and `make sync S=caddy`. Set it yourself only where `htpasswd` is not available (see [VNC basic auth hash](#vnc-basic-auth-hash)).                                                                                                            |
| `VNC_ALLOWED_IPS`       | No          | everyone                | IP addresses and CIDR ranges that may reach the VNC domain, separated by spaces (e.g. `203.0.113.7 198.51.100.0/24`). Any other address is dropped before the password is asked. See [VNC allow-list](#vnc-allow-list).                                                                                                                                                                |
| `WS_BUFFER_SIZE`        | No          | `500`                   | Ring buffer size for WebSocket event replay on client reconnect                                                                                                                                                                                                                                                                                                                        |
| `WS_MAX_SUBSCRIBERS`    | No          | `10`                    | Maximum simultaneous WebSocket subscribers                                                                                                                                                                                                                                                                                                                                             |
| `WS_HEARTBEAT_INTERVAL` | No          | `30`                    | WebSocket ping interval in seconds for zombie connection detection                                                                                                                                                                                                                                                                                                                     |
| `LOG_LEVEL`             | No          | `INFO`                  | Bridge log level: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. `DEBUG` leaves out `ib_async`'s raw API messages, which contain account balances                                                                                                                                                                                                                                  |
| `SHARED_NETWORK`        | Shared mode | —                       | Docker network name for cross-project communication (e.g. `relay-net`). Set it in `.env` rather than `.env.droplet`: only `.env` is pushed to the droplet, where a manual `docker compose` command needs it. Required when `DEPLOY_MODE=shared`. The CLI idempotently creates this network on the droplet and applies `docker-compose.shared-network.yml` to mark it `external: true`. |
| `RESEND_API_KEY`        | No          | —                       | [Resend](https://resend.com) API key. Required to enable crash alerting.                                                                                                                                                                                                                                                                                                               |
| `ALERT_REPORT_EMAIL_TO` | No          | —                       | Recipient address for crash alert emails. Required to enable crash alerting.                                                                                                                                                                                                                                                                                                           |
| `ALERT_EMAIL_FROM`      | No          | `onboarding@resend.dev` | Sender address for alert emails. Must be a domain verified in your Resend account. Defaults to Resend's shared address if unset.                                                                                                                                                                                                                                                       |

### `.env.droplet` — developer machine only (never pushed to server)

The name reflects its origin (droplet infrastructure config) but its scope is broader: any var that belongs on the developer's machine rather than the server lives here — deployment credentials, SSH keys, and local CLI preferences like `DEFAULT_CLI_ENV`.

| Variable          | Required | Default              | Description                                                                                                                                           |
| ----------------- | -------- | -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `DEPLOY_MODE`     | Yes      | —                    | `standalone` (own droplet via Terraform) or `shared` (deploy to existing droplet)                                                                     |
| `DO_API_TOKEN`    | Yes\*    | —                    | DigitalOcean API token (standalone mode only). `deploy`, `pause`, `resume` and `destroy` need it; `sync` does not, so you can remove it between uses. |
| `DROPLET_IP`      | Yes\*    | —                    | Droplet IP (from Terraform output in standalone; provided by host in shared)                                                                          |
| `SSH_KEY`         | No       | `~/.ssh/ibkr-bridge` | SSH key path — **shared mode only**. In standalone, Terraform auto-generates the key; never set this.                                                 |
| `DROPLET_SIZE`    | No       | (auto)               | Override droplet size slug (e.g. `s-1vcpu-2gb`). When set, ignores `JAVA_HEAP_SIZE` for sizing.                                                       |
| `DEFAULT_CLI_ENV` | No       | `prod`               | Default CLI target: `prod` (HTTPS via `SITE_DOMAIN`) or `local` (localhost:15101)                                                                     |

\* `DO_API_TOKEN` is required for standalone mode only. `DROPLET_IP` is not needed for the first standalone deploy: `make deploy` prints the IP at the end, and you add it here yourself. In shared mode the host provides it.

### `.env.local` — local stack (never pushed)

The only env file of the local stack: `make local-up`, and every command with `ENV=local`. Nothing in `.env` or `.env.droplet` reaches it, except that `DEFAULT_CLI_ENV` still picks the stack a command targets. `make setup` and `make local-up` create it from `env_examples/env.local` when it is missing; the local commands stop and name what it lacks.

| Variable                     | Template value | Description                                                                                                                                                                                           |
| ---------------------------- | -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `TWS_USERID`, `TWS_PASSWORD` | (empty)        | Login of an IBKR **paper** account. The gateway takes the session over from any other using the same username, so do not use the droplet's login, or the one of `.env.test` while the E2E stack runs. |
| `TRADING_MODE`               | `paper`        | With `live`, orders placed through the local stack are real                                                                                                                                           |
| `VNC_SERVER_PASSWORD`        | (empty)        | Password of the local VNC page                                                                                                                                                                        |
| `API_TOKEN`                  | (empty)        | Bearer token of the local `/ibkr/*` endpoints (`openssl rand -hex 32`)                                                                                                                                |
| `VNC_DOMAIN`, `SITE_DOMAIN`  | `unused`       | Not used locally, but `docker-compose.yml` refuses to start without them                                                                                                                              |

Any other variable of `.env` can be added. Run `make local-up` after a change.

## Domains & HTTPS

Two domain names are **required**. Caddy uses them to automatically provision TLS certificates from Let's Encrypt.

### Setup

1. Point both domains to the droplet's reserved IP as **A records**:
   ```
   trade.example.com  A  1.2.3.4
   vnc.example.com    A  1.2.3.4
   ```
2. Set them in `.env`:
   ```
   SITE_DOMAIN=trade.example.com
   VNC_DOMAIN=vnc.example.com
   ```
3. Start the stack — Caddy will automatically obtain and renew the certificates.

Caddy answers with `Strict-Transport-Security: max-age=31536000` for both hosts (not for their subdomains): after a first visit, a browser refuses plain HTTP for them for a year. It also removes the `Server` header of the services' answers.

In shared mode the host project's Caddy answers. The VNC domain keeps both settings, which are part of the snippet that `make deploy` and `make sync S=caddy` write there. `SITE_DOMAIN` is a site block of the host project: add the two `header` lines of `infra/caddy/Caddyfile` there by hand, if it does not have them. The domains of other projects on the same Caddy are not covered.

## Droplet Sizing

The droplet size is auto-selected based on `JAVA_HEAP_SIZE`:

| Heap (MB) | Droplet        | RAM   |
| --------- | -------------- | ----- |
| ≤ 1024    | `s-1vcpu-2gb`  | 2 GB  |
| ≤ 3072    | `s-2vcpu-4gb`  | 4 GB  |
| ≤ 6144    | `s-4vcpu-8gb`  | 8 GB  |
| > 6144    | `s-8vcpu-16gb` | 16 GB |

Override with `DROPLET_SIZE` in `.env.droplet` to use a specific slug regardless of heap size.

## Commands

All operations are available via `make`. Run `make help` to see the full list:

```
  make deploy      Deploy infrastructure (Terraform + Docker) [SKIP_POST_CHECK=1]
  make destroy     Permanently destroy all infrastructure
  make pause       Snapshot droplet + delete (save costs)
  make resume      Restore droplet from snapshot
  make setup       Create .venv and install all dependencies
  make sync        Push .env + restart (S=service B=1 LOCAL_FILES=1 SKIP_E2E=1 SKIP_POST_CHECK=1 ENV=local)
  make sanity-check-deployment  Run claude sanity check against the droplet
  make order       Place a stock order (Q=qty SYM=symbol T=type [P=price] [CUR=] [EX=] [TIF=] [RTH=1] [ENV=local])
  make types       Regenerate TypeScript + Python types from Pydantic models
  make test        Run unit tests (pytest)
  make typecheck   Run mypy strict type checking
  make lint        Run ruff linter (FIX=1 to auto-fix) + Prettier on the Markdown files
  make markdown-format  Format the Markdown files (Prettier, rewrites files)
  make e2e         Run E2E tests (starts/stops stack automatically)
  make e2e-up      Start E2E test stack (ib-gateway + bridge)
  make e2e-run     Run E2E tests (stack must be up)
  make e2e-down    Stop and remove E2E test stack
  make local-up    Start full stack locally (no TLS, direct port access)
  make local-down  Stop local stack
  make logs        Stream logs (S=service ENV=local)
  make stats       Show container resource usage (ENV=local)
  make gateway     Start IB Gateway + show connection status
  make ssh         SSH into the droplet
  make help        Show available commands
```

The deployment commands and `order` can also be run through the Python CLI, with `python3 -m cli <command>`:

```bash
python3 -m cli deploy
python3 -m cli sync bridge
python3 -m cli order 10 AAPL MKT              # BUY 10 AAPL at market
python3 -m cli order -5 TSLA LMT 250.00       # SELL 5 TSLA at $250 limit
python3 -m cli pause
python3 -m cli resume
python3 -m cli destroy
```

`make` examples:

```bash
make deploy                            # provision droplet + start containers
make sync                              # push .env + restart all services
make sync S=bridge                     # push .env + restart bridge only
make sync B=1                          # push .env + rebuild images + restart
make sync LOCAL_FILES=1                # rsync files + rebuild + restart (full deploy)
make order Q=10 SYM=AAPL T=MKT        # BUY 10 AAPL at market
make order Q=-5 SYM=TSLA T=LMT P=250  # SELL 5 TSLA limit $250
make order Q=1 SYM=AAPL T=LMT P=150 TIF=GTC         # GTC order
make order Q=1 SYM=AAPL T=LMT P=150 RTH=1            # Allow outside RTH
make order Q=100 SYM=SAP T=MKT CUR=EUR EX=IBIS       # European exchange
make test                              # run unit tests
make typecheck                         # strict mypy checking
make lint                              # run ruff linter + format the Markdown files
make logs                              # stream service logs (droplet)
make logs S=bridge ENV=local           # stream local bridge logs
```

### Log size

Each container keeps at most five log files of 10 MB (`x-log-limits` in `docker-compose.yml`), so the logs reach back only that far and cannot fill the disk. A limit applies when a container is created: from the next deploy.

### VNC allow-list

The VNC domain shows the Gateway's screen and restarts the Gateway, and only you use it. Set `VNC_ALLOWED_IPS` in `.env` to the addresses you reach it from:

```bash
VNC_ALLOWED_IPS=203.0.113.7 198.51.100.0/24
```

- Entries are IP addresses or CIDR ranges (`/24`, not a netmask), separated by spaces. `make sync` and `make deploy` refuse an entry that is neither.
- Caddy closes the HTTPS connection of any other address without an answer, before it asks for the password. Port 80 still redirects every address to HTTPS.
- Without the variable, every address reaches the password prompt, as before.
- List your IPv4 addresses, and give `VNC_DOMAIN` no AAAA record. The Docker network has no IPv6, so Caddy sees every client that connects over IPv6 as the network's own gateway address: a client's IPv6 address in the list matches nobody. Never list that gateway address, which would let in every IPv6 client.
- The address is the one of the connection itself: behind a proxy such as Cloudflare's, it is the proxy's.
- The weekly 2FA approval goes through this domain: list every place you approve it from, or use a VPN with a fixed address.
- If your address changes and the page no longer opens, update `.env` and run `make sync S=caddy`. It goes through SSH, which this list does not touch, and it does not restart the Gateway.
- The list needs Caddy files that read it. If the last deploy is older than this setting, send them once with `make sync LOCAL_FILES=1 S=caddy`. In shared mode `make sync S=caddy` warns when `VNC_ALLOWED_IPS` is not applied.

### Which service to sync

After changing a variable in `.env`, restart only the affected service. Restarting `ib-gateway` needs a new 2FA approval.

| Variable                                           | Service                     | Command                                  |
| -------------------------------------------------- | --------------------------- | ---------------------------------------- |
| `API_TOKEN`                                        | bridge                      | `make sync S=bridge`                     |
| `TRADING_MODE`                                     | bridge, ib-gateway          | `make sync`                              |
| `WS_*`, `LOG_LEVEL`                                | bridge                      | `make sync S=bridge`                     |
| `TWS_USERID/PASSWORD`                              | ib-gateway                  | `make sync S=gateway`                    |
| `AUTO_RESTART_TIME`, `TIME_ZONE`, `JAVA_HEAP_SIZE` | ib-gateway                  | `make sync S=gateway`                    |
| `VNC_SERVER_PASSWORD`                              | ib-gateway, caddy\*         | `make sync S="gateway caddy"`            |
| `VNC_BASIC_AUTH_USER`                              | caddy\*                     | `make sync S=caddy`                      |
| `VNC_ALLOWED_IPS`                                  | caddy\*                     | `make sync S=caddy`                      |
| `SITE_DOMAIN`                                      | caddy\*                     | `make sync S=caddy`                      |
| `VNC_DOMAIN`                                       | caddy\*, gateway-controller | `make sync S="caddy gateway-controller"` |
| `RESEND_API_KEY`                                   | gateway-controller          | `make sync S=gateway-controller`         |
| `ALERT_REPORT_EMAIL_TO`                            | gateway-controller          | `make sync S=gateway-controller`         |
| `ALERT_EMAIL_FROM`                                 | gateway-controller          | `make sync S=gateway-controller`         |
| Multiple or unsure                                 | all                         | `make sync`                              |

\* In shared mode Caddy belongs to the host project. `S=caddy` then writes the values into the snippets that the host's Caddy reads and reloads it, without restarting any container. The reload closes the WebSocket connections open through that Caddy (VNC, event streams, those of other projects): clients must reconnect. Name it: `make sync` alone does not do it. `SITE_DOMAIN` is set in the host project instead.

Like for the other services, `S=caddy` uses the files of the last deploy. To send a changed Caddy file too, add `LOCAL_FILES=1`.

### Syncing code changes

#### Local stack

When `DEFAULT_CLI_ENV=local` (or `ENV=local`), `make sync` restarts all containers. Bind mounts in `docker-compose.local.yml` ensure code changes are picked up automatically:

```bash
make sync              # restart (when DEFAULT_CLI_ENV=local)
make sync ENV=local    # explicit override
```

#### Remote droplet

`make sync` only pushes `.env` and restarts containers. When you change Python code, Dockerfiles, or Compose config, use `LOCAL_FILES=1`:

```bash
make sync LOCAL_FILES=1
```

This runs a pre-deploy pipeline (branch check → clean tree → typecheck → lint → clean tree again, since lint formats files → unit tests → E2E tests → rsync → rebuild → [sanity check](#post-deploy-sanity-check)). The E2E tests need `.env.test`, the only env file they get their values from; skip them with `SKIP_E2E=1`. `make deploy` runs the same checks without the E2E tests.

## Post-Deploy Sanity Check

After `make sync LOCAL_FILES=1` and `make deploy`, the CLI runs a best-effort sanity check that SSHes into the droplet, captures `docker compose ps` and recent logs (`docker compose logs --since 5m --tail 100` — `--tail` is per service, total capped at 50,000 characters before sending), then pipes the captured text via stdin to the local `claude` CLI for summarization into a one-line `[GREEN|YELLOW|RED]` verdict. Claude runs as a pure text summarizer (no tool access) — SSH/docker invocation happens from Python, so there's no agent-driven shell execution.

The check is best-effort: missing `claude` binary, SSH failure, network/auth/rate-limit errors, or a 60s timeout each produce a one-line warning and never abort the deploy. Opt out via `SKIP_POST_DEPLOY_CHECK=1`, `--skip-post-check`, or `make sync SKIP_POST_CHECK=1` / `make deploy SKIP_POST_CHECK=1`.

Run on demand without syncing — **ignores both opt-outs** since you explicitly invoked it:

```bash
make sanity-check-deployment
```

## Pause & Resume

To stop billing for the droplet without losing state (standalone mode only, with `DO_API_TOKEN` set in `.env.droplet`):

```bash
make pause       # snapshot droplet + delete
make resume      # restore from snapshot + reassign IP
```

**Costs while paused:**

- Droplet: **$0** (deleted)
- Snapshot: ~$0.06/GB/month
- Reserved IP: **$5/month** while unassigned (free when assigned)

After resume, open the VNC URL to complete 2FA — the Gateway needs re-authentication.

## Testing

```bash
make test        # run unit tests (pytest)
make typecheck   # strict mypy checking
make lint        # run ruff linter (FIX=1 to auto-fix), and Prettier on the Markdown files
```

`make lint` **formats** every Markdown file of the repo (`make markdown-format`, with the settings in `.prettierrc`, which an editor that formats on save applies too) — it rewrites files, so run it before you commit. CI runs lint, typecheck and tests and then fails if any tracked file changed.

### E2E tests

E2E tests run against a local Docker stack (`docker-compose.test.yml`) with the IB Gateway and bridge service. **Paper account credentials are required** — real orders are placed in paper mode.

```bash
make e2e          # start stack → run tests → stop stack (unless it was already up)
make e2e-up       # start test stack (waits up to 240s for Gateway connection)
make e2e-run      # run E2E tests (stack must be up)
make e2e-down     # stop and remove test stack
```

- Credentials live in `.env.test` (gitignored). Template: `env_examples/env.test`.
- `make e2e-run` restarts the `bridge` container to pick up code changes from volume mounts.
- Test bridge runs on `localhost:15010` with token `test-token`.
- Gateway startup takes 30–120 seconds (Java + IBKR authentication). The `e2e-up` target waits up to 240 seconds and detects session conflicts (another TWS/Gateway using the same credentials), and stops at once when Docker cannot build or start the stack.

## TypeScript Types

API types are available as a TypeScript package under `types/typescript/`:

```
types/typescript/
  index.d.ts                 # Top-level barrel (hand-maintained; namespace map)
  package.json               # @tradegist/ibkr-bridge-types
  tsconfig.json              # Used by `make typecheck`
  http/
    index.d.ts               # Auto-generated barrel (re-exports every public type)
    types.d.ts               # Auto-generated from bridge_models.py SCHEMA_MODELS
    types.schema.json        # Intermediate JSON Schema
```

Everything under `http/` is regenerated by `make types`. The discriminated union `WsEnvelope` is emitted automatically by the JSON Schema → TypeScript pipeline — no hand-edited union aliases.

Usage:

```typescript
import type { IbkrBridgeHttp } from "@tradegist/ibkr-bridge-types";

const req: IbkrBridgeHttp.PlaceOrderPayload = {
  contract: { symbol: "AAPL", secType: "STK", exchange: "SMART", currency: "USD" },
  order: { action: "BUY", totalQuantity: 10, orderType: "MKT" },
};

const resp: IbkrBridgeHttp.PlaceOrderResponse = ...;
const trades: IbkrBridgeHttp.ListTradesResponse = ...;
```

Types are auto-generated from the Pydantic models via `make types`. The package is not yet published to npm.

## Python Types

The same types are available as standalone Pydantic models in the `ibkr-bridge-types` package, under `types/python/`. `make types` regenerates it too. The package is not yet published to PyPI.

```python
from ibkr_bridge_types import PlaceOrderPayload, WsEnvelope
from pydantic import TypeAdapter

# WsEnvelope is a union, not a class: validate it with a TypeAdapter
event = TypeAdapter(WsEnvelope).validate_python(data)
```

## Project Structure

```
├── Makefile                       # CLI shortcuts (make deploy, make order, etc.)
├── cli/                           # Python CLI (replaces shell scripts)
│   ├── __init__.py                # Project-specific config (CoreConfig, helpers)
│   ├── __main__.py                # Entry point (python3 -m cli <command>)
│   ├── env_files.py               # Which env files each stack reads
│   ├── check_local_env.py         # Check that .env.local is complete
│   ├── order.py                   # Place an order via CLI
│   └── core/                      # Project-agnostic (reusable across projects)
│       ├── __init__.py            # CoreConfig dataclass, generic helpers
│       ├── deploy.py              # Standalone (Terraform) or shared (rsync + compose)
│       ├── destroy.py             # Terraform destroy
│       ├── pause.py               # Snapshot + delete droplet
│       ├── resume.py              # Restore from snapshot
│       ├── sanity_check.py        # Post-deploy check (droplet state summarized by claude)
│       ├── secret_files.py        # Push secret files (shared with relayport, unused here)
│       └── sync.py                # rsync files + pre-deploy checks + restart
├── env_examples/                  # Configuration templates (make setup copies them to .<name>)
│   ├── env                        # App config template (.env)
│   ├── env.droplet                # CLI-only deployment config template (.env.droplet)
│   ├── env.local                  # Local stack config template (.env.local)
│   └── env.test                   # E2E test config template (.env.test, copied by hand)
├── docker-compose.yml                # Container orchestration (6 services)
├── docker-compose.shared.yml         # Shared-mode overlay (disables Caddy)
├── docker-compose.shared-network.yml # Marks SHARED_NETWORK as external (CLI pre-creates)
├── docker-compose.local.yml          # Local dev override (direct port access, no TLS)
├── docker-compose.test.yml           # E2E test override (paper mode, no Caddy/noVNC)
├── services/
│   ├── shared/                    # Reserved for cross-project types (no models yet)
│   └── bridge/
│       ├── Dockerfile             # Python 3.11 (slim)
│       ├── requirements.txt       # ib_async, aiohttp, httpx, pydantic
│       ├── main.py                # Entrypoint (IB connection + HTTP server)
│       ├── bridge_models.py       # Pydantic models (request/response types)
│       ├── client/                # IB Gateway client
│       │   ├── __init__.py        # IBClient (connection, reconnection, watchdog, fill reconcile)
│       │   ├── event_hub.py       # EventHub (pub/sub broadcast + ring buffer for WS replay)
│       │   ├── log_redaction.py   # Log formatter that masks IBKR account IDs
│       │   ├── orders.py          # OrdersNamespace (place orders)
│       │   └── trades.py          # TradesNamespace (list trades + fills)
│       ├── bridge_routes/         # HTTP API
│       │   ├── __init__.py        # Route orchestrator (create_routes)
│       │   ├── constants.py       # Shared constants (AUTH_PREFIX, aiohttp AppKeys)
│       │   ├── health.py          # GET /health handler
│       │   ├── middlewares.py     # Auth middleware (Bearer token, HMAC-safe)
│       │   ├── order_place.py     # POST /ibkr/order handler
│       │   ├── trades_list.py     # GET /ibkr/trades handler
│       │   └── ws_events.py       # GET /ibkr/ws/events WebSocket handler
│       └── tests/e2e/             # E2E tests
│           ├── conftest.py        # httpx fixtures (api + anon_api)
│           ├── test_smoke.py      # Health + auth smoke tests
│           └── test_ws_events.py  # WebSocket events and replay (places paper orders)
├── infra/
│   ├── caddy/
│   │   ├── Caddyfile              # Reverse proxy config (SITE_DOMAIN + VNC_DOMAIN)
│   │   ├── docker-entrypoint.sh   # Hashes VNC_SERVER_PASSWORD → VNC_BASIC_AUTH_HASH
│   │   ├── sites/
│   │   │   └── ibkr-bridge.caddy  # SITE_DOMAIN API routes (/ibkr/order, /ibkr/trades, /ibkr/ws/events, /ibkr/health)
│   │   └── domains/
│   │       └── ibkr-vnc.caddy    # VNC_DOMAIN routes (noVNC + gateway-controller, basic auth)
│   ├── gateway-controller/
│   │   ├── Dockerfile             # Alpine + docker CLI for container control
│   │   ├── entrypoint.sh          # Starts monitor-gateway in background, then execs httpd
│   │   ├── start-gateway.sh       # CGI: start ib-gateway container
│   │   ├── gateway-status.sh      # CGI: check ib-gateway status
│   │   └── monitor-gateway.sh     # Background daemon: watch for unexpected exits, send Resend alert
│   └── novnc/
│       └── index.html             # Custom noVNC landing page
├── terraform/
│   ├── main.tf                    # Droplet, firewall, reserved IP, SSH key
│   ├── variables.tf               # Terraform variables
│   ├── outputs.tf                 # Droplet IP, VNC URL, Site URL, SSH key
│   └── cloud-init.sh             # Swap file, Docker install + project directory
├── docs/                          # Architecture, AI instruction files, runbooks
├── schema_gen.py                  # JSON Schema generator (Pydantic → JSON Schema)
├── gen_ts_barrels.py              # TypeScript barrel generator
├── gen_python_types.py            # Python types generator
└── types/
    ├── typescript/                # @tradegist/ibkr-bridge-types npm package
    │   ├── index.d.ts             # Barrel: exports IbkrBridgeHttp namespace
    │   ├── package.json
    │   └── http/                  # IbkrBridgeHttp namespace
    │       ├── index.d.ts
    │       └── types.d.ts         # Generated from bridge_models.py SCHEMA_MODELS
    └── python/                    # ibkr-bridge-types PyPI package
        └── ibkr_bridge_types/
```

## Security

- Firewall restricts SSH (22) to the deployer's IP only
- HTTP/HTTPS open (Caddy auto-redirects HTTP → HTTPS, and tells browsers to use HTTPS only for a year: `Strict-Transport-Security`)
- All `/ibkr/*` endpoints except `/ibkr/health` require a Bearer token (HMAC-safe comparison)
- Empty `API_TOKEN` returns HTTP 500 (prevents `hmac.compare_digest("", "")` bypass)
- `make sync` and `make deploy` refuse an `API_TOKEN` under 32 characters. Nothing limits the number of guesses, on the API or on the VNC domain
- The answers of the services do not say what runs them (no `Server` header through Caddy)
- Every container's log has a size limit, and every image is named by its digest
- The VNC domain is behind HTTP Basic Auth, and the VNC session itself is password-protected (`VNC_SERVER_PASSWORD` for both)
- With `VNC_ALLOWED_IPS`, the VNC domain answers the listed addresses only (see [VNC allow-list](#vnc-allow-list))
- No credentials stored in the repository

## Current Status

- [x] Terraform infrastructure (droplet, firewall, SSH key, reserved IP)
- [x] Docker Compose orchestration (6 containers)
- [x] IB Gateway connection with auto-reconnect + watchdog
- [x] Place orders (market + limit, with TIF and outside-RTH support)
- [x] List trades (session + completed, deduplicated)
- [x] WebSocket event stream (replay on reconnect, fills from other users of the account)
- [x] Gateway lifecycle control (start/status via HTTP)
- [x] Browser-based VNC for 2FA
- [x] HTTPS via Caddy + Let's Encrypt
- [x] Makefile CLI (`make deploy`, `make order`, etc.)
- [x] TypeScript and Python type packages (`@tradegist/ibkr-bridge-types` and `ibkr-bridge-types`, not yet published)
- [x] E2E tests against paper account
- [x] Deploy modes: standalone (Terraform) + shared (existing droplet)
- [x] Crash alerting via email (Resend) — 2FA timeouts stop the container + send alert, unexpected exits send a crash alert
- [x] VNC auto-reconnect — browser retries on disconnect, no manual refresh needed
- [ ] Cancel order endpoint
