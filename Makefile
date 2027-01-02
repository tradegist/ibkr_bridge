.PHONY: setup deploy destroy pause resume sync sanity-check-deployment order types test typecheck lint markdown-format e2e e2e-up e2e-run e2e-down check-local-env local-up local-down logs stats gateway ssh help

PROJECT = ibkr-bridge
PYTHON ?= .venv/bin/python3
# Pin tool versions so `make types`, `make typecheck` and `make lint` are
# deterministic across machines/CI.
# Bumping these is an explicit, reviewable change.
JSON2TS_VERSION = 15.0.4
TYPESCRIPT_VERSION = 5.6.3
# The version relayport uses: bump it in both repos together.
PRETTIER_VERSION = 3.10.3
JSON2TS = npx --yes -p json-schema-to-typescript@$(JSON2TS_VERSION) json2ts
TSC = npx --yes -p typescript@$(TYPESCRIPT_VERSION) tsc
PRETTIER = npx --yes -p prettier@$(PRETTIER_VERSION) prettier
E2E_ENV = .env.test
E2E_COMPOSE = docker compose -f docker-compose.yml -f docker-compose.test.yml -p $(PROJECT)-test --env-file $(E2E_ENV)
E2E_COMPOSE_DOWN = docker compose -f docker-compose.yml -f docker-compose.test.yml -p $(PROJECT)-test --env-file $(E2E_ENV)
# The only env file of the local stack (see env_examples/env.local).
LOCAL_ENV = .env.local
# --env-file is what Compose fills the ${VAR} of the compose files from. Left
# out, it reads .env, and the local gateway logs in to the production account.
LOCAL_COMPOSE = docker compose -f docker-compose.yml -f docker-compose.local.yml --env-file $(LOCAL_ENV)
_LOAD_ENV_FILES = for f in .env .env.droplet; do if [ -f "$$f" ]; then . "./$$f" >/dev/null 2>&1; fi; done;
# Sets $$env to the stack a target works on. The production files are loaded in
# a subshell, so that none of their values stays in the recipe's shell: Compose
# prefers an exported variable to its --env-file.
_RESOLVE_ENV = env="$$($(_LOAD_ENV_FILES) if [ -n "$$BRIDGE_ENV" ]; then echo "BRIDGE_ENV was renamed to CLI_ENV: unset it and use ENV=local or ENV=prod instead" >&2; exit 1; fi; echo "$${CLI_ENV:-$${DEFAULT_CLI_ENV:-prod}}")" || exit 1; [ -n "$(ENV)" ] && env="$(ENV)"; case "$$env" in local|prod) ;; *) echo "Invalid ENV / CLI_ENV / DEFAULT_CLI_ENV '$$env': must be local or prod" >&2; exit 1 ;; esac;

help: ## Show available commands
	@grep -E '^[a-zA-Z0-9_-]+:.*##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-12s %s\n", $$1, $$2}'

setup: ## Create .venv and install all dependencies
	@test -d .venv || python3 -m venv .venv
	.venv/bin/pip install -r requirements-dev.txt -r services/bridge/requirements.txt
	@echo "$(CURDIR)/services/bridge" > $$(find .venv/lib -name site-packages -type d)/$(PROJECT).pth
	@for f in env env.droplet env.local; do \
		[ -f ".$$f" ] || { cp env_examples/$$f .$$f && echo "  Created .$$f from env_examples/$$f — fill in your values"; }; \
	done
	@[ -f .env.test ] || echo "  NOTE: .env.test not auto-created — cp env_examples/env.test .env.test and set real paper-account TWS_* values before running E2E tests."

deploy: ## Deploy infrastructure (Terraform + Docker) [SKIP_POST_CHECK=1]
	$(PYTHON) -m cli deploy $(if $(SKIP_POST_CHECK),--skip-post-check)

destroy: ## Permanently destroy all infrastructure
	$(PYTHON) -m cli destroy

pause: ## Snapshot droplet + delete (save costs)
	$(PYTHON) -m cli pause

resume: ## Restore droplet from snapshot
	$(PYTHON) -m cli resume

sanity-check-deployment: ## Run the claude sanity check against the droplet
	$(PYTHON) -m cli sanity-check-deployment

sync: ## Push .env + restart (S=service B=1 LOCAL_FILES=1 SKIP_E2E=1 SKIP_POST_CHECK=1 ENV=local)
	@$(_RESOLVE_ENV) \
	if [ "$$env" = "local" ]; then \
		$(PYTHON) -m cli check-local-env || exit 1; \
		$(LOCAL_COMPOSE) restart; \
	else \
		$(PYTHON) -m cli sync $(S) $(if $(LOCAL_FILES),--local-files) $(if $(B),--build) $(if $(SKIP_E2E),--skip-e2e) $(if $(SKIP_POST_CHECK),--skip-post-check); \
	fi

order: ## Place a stock order (e.g. make order Q=2 SYM=TSLA T=MKT [P=] [CUR=EUR] [EX=LSE] [TIF=GTC] [RTH=1] [ENV=local])
	@$(_RESOLVE_ENV) \
	CLI_ENV=$$env $(PYTHON) -m cli order $(Q) $(SYM) $(T) $(P) $(if $(CUR),--currency $(CUR)) $(if $(EX),--exchange $(EX)) $(if $(TIF),--tif $(TIF)) $(if $(RTH),--outside-rth)

types: ## Regenerate TypeScript + Python types from Pydantic models
	PYTHONPATH=services/bridge $(PYTHON) schema_gen.py bridge_models > types/typescript/http/types.schema.json
	$(JSON2TS) types/typescript/http/types.schema.json > types/typescript/http/types.d.ts
	@echo "Generated types/typescript/http/types.d.ts"
	$(PYTHON) gen_ts_barrels.py
	$(PYTHON) gen_python_types.py

test: ## Run unit tests
	PYTHONPATH=.:services/bridge $(PYTHON) -m pytest -v

typecheck: ## Run mypy strict type checking
	MYPYPATH=services/bridge $(PYTHON) -m mypy services/bridge/
	$(PYTHON) -m mypy services/shared/
	$(PYTHON) -m mypy schema_gen.py gen_python_types.py gen_ts_barrels.py
	$(PYTHON) -m mypy --follow-imports=silent cli/order.py cli/env_files.py cli/check_local_env.py cli/conftest.py cli/test_caddy_config.py cli/test_cli.py cli/test_container_images.py cli/test_container_logs.py cli/test_env_files.py cli/test_makefile.py cli/core/secret_files.py cli/core/test_compose_files.py cli/core/test_deploy.py cli/core/test_secret_files.py cli/core/test_shared_caddy.py cli/core/test_sync.py
	$(PYTHON) -m mypy types/python/ibkr_bridge_types/
	$(TSC) --noEmit -p types/typescript/

lint: markdown-format ## Run ruff linter (use FIX=1 to auto-fix) + format the Markdown files (Prettier)
	$(PYTHON) -m ruff check services/bridge/ services/shared/ cli/ schema_gen.py gen_python_types.py gen_ts_barrels.py types/python/ibkr_bridge_types/ $(if $(FIX),--fix)
	@if grep -rn '__all__' services/ types/ cli/ --include='*.py'; then echo "ERROR: __all__ is banned — use explicit re-exports"; exit 1; fi

# Every Markdown file that git tracks or would track. With the settings of
# .prettierrc, which an editor that formats on save applies too. git still lists
# a tracked file that was deleted or renamed without staging it: Prettier must
# skip it, not fail.
markdown-format: ## Format the Markdown files (Prettier, rewrites files)
	@git ls-files -z --cached --others --exclude-standard -- '*.md' \
		| xargs -0 $(PRETTIER) --write --log-level warn --no-error-on-unmatched-pattern

e2e-up: ## Start E2E test stack (ib-gateway + bridge, paper account)
	@test -f $(E2E_ENV) || { echo "ERROR: $(E2E_ENV) not found — copy env_examples/env.test to .env.test and fill in credentials"; exit 1; }
	@if curl -sf http://localhost:15010/health | grep -q '"connected": true'; then \
		echo "Stack already running and connected"; \
	else \
		stop_on_session_conflict() { \
			if $(E2E_COMPOSE) logs ib-gateway 2>&1 | grep -q "Existing session detected"; then \
				echo "ERROR: Session conflict — another session is using these credentials."; \
				echo "       Close TWS/Gateway elsewhere, then retry."; \
				exit 1; \
			fi; \
		}; \
		$(E2E_COMPOSE) up -d --build || { \
			stop_on_session_conflict; \
			echo "ERROR: the E2E stack did not start: see the error of Docker above."; \
			echo "       Gateway logs: $(E2E_COMPOSE) logs ib-gateway"; \
			exit 1; \
		}; \
		echo "Waiting for IB Gateway connection (up to 240s)..."; \
		connected=false; \
		for i in $$(seq 1 80); do \
			stop_on_session_conflict; \
			gw_status=$$($(E2E_COMPOSE) ps ib-gateway --format '{{.State}}' 2>/dev/null); \
			if [ "$$gw_status" = "exited" ]; then \
				echo "ERROR: ib-gateway exited unexpectedly. Check logs:"; \
				echo "       $(E2E_COMPOSE) logs ib-gateway"; \
				exit 1; \
			fi; \
			if curl -sf http://localhost:15010/health | grep -q '"connected": true'; then \
				connected=true; \
				echo "Bridge connected to IB Gateway"; break; \
			fi; \
			sleep 3; \
		done; \
		if [ "$$connected" != "true" ]; then \
			echo "ERROR: bridge did not connect to IB Gateway within 240s"; \
			echo "       Check logs: $(E2E_COMPOSE) logs"; \
			exit 1; \
		fi; \
	fi

e2e-down: ## Stop and remove E2E test stack
	$(E2E_COMPOSE_DOWN) down

e2e-run: ## Run E2E tests (stack must be up)
	@compose_output=$$($(E2E_COMPOSE) restart bridge 2>&1) || { \
		printf '%s\n' "$$compose_output"; \
		echo "ERROR: the bridge container did not restart: see the error of Docker above."; \
		exit 1; \
	}; \
	sleep 3
	$(PYTHON) -m pytest services/bridge/tests/e2e/ -v

e2e: ## Run E2E tests (starts/stops stack automatically)
	@test -f $(E2E_ENV) || { echo "ERROR: $(E2E_ENV) not found — copy env_examples/env.test to .env.test and fill in credentials"; exit 1; }
	@was_up=false; \
	if curl -sf http://localhost:15010/health | grep -q '"connected": true'; then \
		was_up=true; \
	fi; \
	$(MAKE) e2e-up && $(MAKE) e2e-run; ret=$$?; \
	if [ "$$was_up" = "false" ]; then $(MAKE) e2e-down; fi; \
	exit $$ret

$(LOCAL_ENV):
	@cp env_examples/env.local $@
	@echo "  Created $@ from env_examples/env.local — fill in your values"

# Creates $(LOCAL_ENV) when it is missing. An existing one is never changed: the
# check names what it lacks.
check-local-env: $(LOCAL_ENV)
	@$(PYTHON) -m cli check-local-env

local-up: check-local-env ## Start full stack locally (no TLS, direct port access)
	$(LOCAL_COMPOSE) up -d --build
	@echo ""
	@echo "  REST API: http://localhost:15101/health"
	@echo "  VNC:      http://localhost:15100"
	@echo ""

local-down: check-local-env ## Stop local stack
	$(LOCAL_COMPOSE) down

logs: ## Stream service logs (S=service ENV=local)
	@$(_RESOLVE_ENV) \
	if [ "$$env" = "local" ]; then \
		$(PYTHON) -m cli check-local-env || exit 1; \
		$(LOCAL_COMPOSE) logs -f $(S); \
	else \
		$(_LOAD_ENV_FILES) \
		[ -n "$$DROPLET_IP" ] || { echo "Error: DROPLET_IP not set — run 'make deploy' first"; exit 1; }; \
		ssh -i $${SSH_KEY:-~/.ssh/$(PROJECT)} root@$$DROPLET_IP \
			"cd /opt/$(PROJECT) && docker compose -f docker-compose.yml logs -f --tail=200 $(S)"; \
	fi

stats: ## Show container resource usage
	@$(_RESOLVE_ENV) \
	if [ "$$env" = "local" ]; then \
		$(PYTHON) -m cli check-local-env || exit 1; \
		docker stats --no-stream $$($(LOCAL_COMPOSE) ps -q); \
	else \
		$(_LOAD_ENV_FILES) \
		[ -n "$$DROPLET_IP" ] || { echo "Error: DROPLET_IP not set — run 'make deploy' first"; exit 1; }; \
		ssh -i $${SSH_KEY:-~/.ssh/$(PROJECT)} root@$$DROPLET_IP \
			"docker stats --no-stream"; \
	fi

gateway: ## Start IB Gateway container + show connection status
	@$(_LOAD_ENV_FILES) \
	[ -n "$$DROPLET_IP" ] || { echo "Error: DROPLET_IP not set — run 'make deploy' first"; exit 1; }; \
	ssh -i $${SSH_KEY:-~/.ssh/$(PROJECT)} root@$$DROPLET_IP \
		"cd /opt/$(PROJECT) && docker compose -f docker-compose.yml start ib-gateway && sleep 5 && curl -sf http://localhost:15101/health | python3 -m json.tool"

ssh: ## SSH into droplet
	@$(_LOAD_ENV_FILES) \
	[ -n "$$DROPLET_IP" ] || { echo "Error: DROPLET_IP not set — run 'make deploy' first"; exit 1; }; \
	ssh -i $${SSH_KEY:-~/.ssh/$(PROJECT)} root@$$DROPLET_IP
