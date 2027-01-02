---
applyTo: "infra/**,docker-compose*.yml"
---

# `infra/` — Infrastructure backbone

Caddy reverse proxy + Gateway controller + noVNC frontend. No business logic.

For the Gateway controller specifics, see `infra-gateway-controller.instructions.md`.

## Caddy Snippet Structure

The Caddyfile uses `import` directives to compose routing from snippet files:

```
infra/caddy/
  Caddyfile              # Shell: imports from sites/, domains/, and shared dirs
  docker-entrypoint.sh   # Hashes VNC_SERVER_PASSWORD → VNC_BASIC_AUTH_HASH, then starts Caddy
  sites/
    ibkr-bridge.caddy    # SITE_DOMAIN route handlers (/ibkr/order, /ibkr/trades, /ibkr/ws/events, /ibkr/health)
  domains/
    ibkr-vnc.caddy       # VNC_DOMAIN routes (noVNC + gateway-controller, basic auth)
```

- **`sites/*.caddy`** contain `handle` blocks imported inside the `{$SITE_DOMAIN}` site definition. Routes must be prefixed with the project name (`/ibkr/*`) to avoid collisions across shared projects.
- **`domains/*.caddy`** contain full site blocks for additional domains (e.g. `{$VNC_DOMAIN}`).
- This structure allows multiple projects to share a single Caddy instance on the same droplet.

## Shared mode deploys

Shared projects deploy snippets to `/opt/caddy-shared/` on the droplet (not into the host project's directory). The host Caddy mounts:

- `./infra/caddy/sites/` → `/etc/caddy/sites/` (host project's own routes)
- `./infra/caddy/domains/` → `/etc/caddy/domains/` (host project's domain blocks)
- `/opt/caddy-shared/sites/` → `/etc/caddy/shared-sites/` (shared projects' routes)
- `/opt/caddy-shared/domains/` → `/etc/caddy/shared-domains/` (shared projects' domains)

During a shared deploy, and by `make sync S=caddy`, snippet files are **templated** — all `{$VAR}` placeholders are replaced with literal env var values from the shared project's `.env` before Caddy reads it. This avoids requiring the host Caddy container to have the shared project's env vars.

## Headers of every public site block (MANDATORY)

Each site block of this project (`{$SITE_DOMAIN}` in `Caddyfile`, `{$VNC_DOMAIN}` in `domains/ibkr-vnc.caddy`) starts with these two directives, and a new one needs them too:

```
header Strict-Transport-Security "max-age=31536000"
header -Server
```

- **Two directives, never one `header { … }` block.** A deletion waits until the answer is written, and it makes the whole block wait: an error that Caddy answers itself (a 502 when the bridge is down) would go out without the first header.
- **No `includeSubDomains`, no `preload`**: other projects can be served under the parent domain.
- `-Server` removes what the services send (`Python/3.x aiohttp/x`). An answer that Caddy writes itself (a 502, the 401 of the basic auth) still says `Server: Caddy`, without a version.
- **Shared mode:** the VNC block takes its headers along with its snippet, but the `{$SITE_DOMAIN}` block belongs to the host project, which has to add the two lines itself. Never add them to `sites/*.caddy`: they would cover this project's routes only. Blocks that other projects put in `shared-domains/` are theirs.

`cli/test_caddy_config.py` checks the two blocks, and fails on a site block it does not know.

## Critical invariant: keep `route_prefixes` in sync

**When adding a new route under a new prefix (`infra/caddy/sites/*.caddy`), always update `route_prefixes` in `cli/__init__.py` in the same commit.** The CLI's `_validate_site_snippet_routes` checks every `handle` directive against `route_prefixes` during shared deploy — if a new snippet's prefix isn't listed, shared deployments abort.

Current `route_prefixes` (no trailing slashes — validation uses `startswith(f"{prefix}/")`):

```python
route_prefixes=["/ibkr"]
```

A single `/ibkr` prefix covers `/ibkr/order`, `/ibkr/trades`, `/ibkr/ws/events`, and any future `/ibkr/*` endpoints. Only add a new prefix entry if you introduce a fundamentally new top-level segment (e.g. `/v2`).

## VNC basic auth

- The entire VNC domain is protected by HTTP Basic Auth. Caddy's `basic_auth` directive uses a bcrypt hash of `VNC_SERVER_PASSWORD`. In standalone mode `infra/caddy/docker-entrypoint.sh` generates it at container startup. In shared mode this project's Caddy does not run: `make deploy` and `make sync S=caddy` generate it with `htpasswd`, at a cost of 14, the same as `caddy hash-password` gives in standalone mode (`_VNC_BCRYPT_COST` in `cli/core/deploy.py`, which says what that number limits), or take `VNC_BASIC_AUTH_HASH` from `.env`, and write it into the snippet.
- Username defaults to `admin`; override via `VNC_BASIC_AUTH_USER` env var.

## VNC allow-list

- `VNC_ALLOWED_IPS` (IP addresses and CIDR ranges, separated by spaces) names who reaches the VNC domain. `domains/ibkr-vnc.caddy` aborts the HTTPS connection of any other address; port 80 still redirects every address to HTTPS. Without the variable everyone is allowed: the default is `0.0.0.0/0 ::/0`.
- **`basic_auth` stays inside the second `handle` of that snippet.** At the top of the site Caddy runs `basic_auth` before `handle` and `abort`, whatever the order in the file, and would check the password of an address that is not allowed.
- **The default is written twice and must stay the same**: in the snippet (`{$VNC_ALLOWED_IPS:0.0.0.0/0 ::/0}`, which the CLI fills in for shared mode) and in `docker-compose.yml`. Compose must never hand Caddy an empty variable: Caddy then ignores the default of the snippet, and a matcher without a range lets no one in.
- Caddy does not start with an entry it cannot read, and it serves the API too: `get_vnc_allowed_ips()` in `cli/__init__.py` stops `make sync` and `make deploy` on one. `cli/test_caddy_config.py` checks the three points above.
- **An IPv6 address in the list matches nobody.** The Compose network has no IPv6, so Docker passes an IPv6 connection on from the network's gateway address, and Caddy sees that address instead of the client's. `VNC_DOMAIN` therefore needs to have no AAAA record when the list is set. Never list the gateway address: it would let in every IPv6 client.

## noVNC

- `infra/novnc/index.html` is a custom landing page served by the `theasp/novnc` image.
- The noVNC container has a healthcheck (RFB banner probe to `ib-gateway:5900` — reads the `RFB 003.xxx` string, not just TCP-open).
- Browser auto-retries on disconnect; `autoheal` restarts the container when the VNC backend is unreachable.
