.PHONY: help install install-backend install-client install-frontend \
	test test-backend test-client test-frontend \
	dev-backend dev-frontend dev-agent dev-mcp \
	build docker-build docker-run test-certs clean
.DEFAULT_GOAL := help

# Machine-specific targets (deploy hosts, extra push remotes) live in
# Makefile.local, which is gitignored. See Makefile.local.example.

# KSeF API to talk to. Defaults to the test environment — never point a dev
# server at production; the backend refuses to start if you try with KSEFCIO_DEV.
KSEF_API_URL ?= https://api-test.ksef.mf.gov.pl/v2

# Bind address for the dev backend. 0.0.0.0 so it is reachable from outside a
# container; override with DEV_HOST=127.0.0.1 to keep it on loopback.
# (The frontend already binds 0.0.0.0 via vite.config.ts.)
DEV_HOST ?= 0.0.0.0

# Where gen-test-certs.sh writes the self-signed test identities.
CERTS_DIR ?= test-certs

help: ## Show this help
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*?## "; w = 12} { k[NR] = $$1; v[NR] = $$2; if (length($$1) > w) w = length($$1) } \
		     END { for (i = 1; i <= NR; i++) printf "  \033[36m%-*s\033[0m %s\n", w, k[i], v[i] }'

install: install-backend install-client install-frontend ## Install all dependencies

install-backend: ## Install backend dependencies
	cd backend && uv sync

install-client: ## Install agent/MCP client dependencies
	cd client && uv sync

install-frontend: ## Install frontend dependencies
	cd frontend && npm install

test: test-backend test-client test-frontend ## Run all test suites

test-backend: ## Run backend tests
	cd backend && uv run pytest

test-client: ## Run agent/MCP client tests
	cd client && uv run pytest

test-frontend: ## Run frontend tests
	cd frontend && npm test

dev-backend: ## Run the FastAPI dev server (dev mode, test KSeF API)
	cd backend && KSEFCIO_DEV=1 KSEF_API_URL=$(KSEF_API_URL) \
		uv run fastapi dev --host $(DEV_HOST) src/ksefcio/main.py

dev-frontend: ## Run the Vite dev server
	cd frontend && npm run dev

dev-agent: ## Run the local credential agent (CERT=... KEY=... [DAEMON=1] [SOCKET=...])
	@if [ -z "$(CERT)" ] || [ -z "$(KEY)" ]; then \
		echo "Usage: make dev-agent CERT=path/to/cert.pem KEY=path/to/key.pem [DAEMON=1] [SOCKET=path]"; \
		exit 2; \
	fi
	cd client && uv run ksefcio-agent --cert $(CERT) --key $(KEY) \
		$(if $(SOCKET),--socket $(SOCKET),) \
		$(if $(DAEMON),--daemon,)

dev-mcp: ## Run the MCP stdio shim (BACKEND=... [SOCKET=...] [INSECURE=1])
	@if [ -z "$(BACKEND)" ]; then \
		echo "Usage: make dev-mcp BACKEND=https://your-ksefcio [SOCKET=path] [INSECURE=1]"; \
		exit 2; \
	fi
	cd client && uv run ksefcio-mcp --backend $(BACKEND) \
		$(if $(SOCKET),--socket $(SOCKET),) \
		$(if $(INSECURE),--insecure,)

build: install-frontend ## Typecheck and build the frontend bundle
	cd frontend && npm run build

docker-build: ## Build the deployable Docker image
	docker compose build

docker-run: docker-build ## Build and run the container locally
	docker compose up

test-certs: ## Generate self-signed certs for the test identities (api-test only)
	./scripts/gen-test-certs.sh $(CERTS_DIR)

clean: ## Remove build artifacts, virtualenvs and local databases
	rm -rf backend/.venv backend/*.db client/.venv frontend/node_modules frontend/dist
	find . -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
	find . -name .pytest_cache -type d -prune -exec rm -rf {} + 2>/dev/null || true

-include Makefile.local
