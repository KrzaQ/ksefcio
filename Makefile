.PHONY: dev-backend dev-frontend dev-agent dev-mcp test-certs client-install client-test backend-test test build clean

# Bind address for the dev backend. 0.0.0.0 so it is reachable from outside a
# container; override with DEV_HOST=127.0.0.1 to keep it on loopback.
# (The frontend already binds 0.0.0.0 via vite.config.ts.)
DEV_HOST ?= 0.0.0.0

dev-backend:
	cd backend && KSEFCIO_DEV=1 KSEF_API_URL=$${KSEF_API_URL:-https://api-test.ksef.mf.gov.pl/v2} uv run fastapi dev --host $(DEV_HOST) src/ksefcio/main.py

dev-frontend:
	cd frontend && npm run dev

# Self-signed certs for the fake test identities (api-test only; see PLAN.md).
test-certs:
	./scripts/gen-test-certs.sh

dev-agent:
	@if [ -z "$(CERT)" ] || [ -z "$(KEY)" ]; then \
		echo "Usage: make dev-agent CERT=path/to/cert.pem KEY=path/to/key.pem [DAEMON=1] [SOCKET=path]"; \
		exit 2; \
	fi
	cd client && uv run ksefcio-agent --cert $(CERT) --key $(KEY) \
		$(if $(SOCKET),--socket $(SOCKET),) \
		$(if $(DAEMON),--daemon,)

dev-mcp:
	@if [ -z "$(BACKEND)" ]; then \
		echo "Usage: make dev-mcp BACKEND=https://your-ksefcio [SOCKET=path] [INSECURE=1]"; \
		exit 2; \
	fi
	cd client && uv run ksefcio-mcp --backend $(BACKEND) \
		$(if $(SOCKET),--socket $(SOCKET),) \
		$(if $(INSECURE),--insecure,)

client-install:
	cd client && uv sync

client-test:
	cd client && uv run pytest

backend-test:
	cd backend && uv run pytest

frontend-test:
	cd frontend && npm test

test: backend-test client-test frontend-test

build:
	docker compose build

clean:
	rm -rf backend/.venv backend/*.db frontend/node_modules frontend/dist client/.venv

-include Makefile.local
