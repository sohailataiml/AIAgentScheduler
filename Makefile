# Yuno developer entry points.
#
# Every target delegates to a cross-platform Node script or to Docker Compose so
# the same commands work on Linux, macOS, and Windows. If `make` is unavailable
# (typical on Windows), run the equivalent `pnpm run <target>` shown next to each
# target below.

COMPOSE := docker compose --env-file .env -f infra/compose.yaml

.PHONY: setup up up-fg down logs migrate seed poller test test-api test-web e2e lint typecheck format build contracts check

setup:            ## pnpm run setup      - install dependencies, create .env
	node scripts/setup.mjs

up:               ## pnpm run up         - the whole stack: migrated, seeded, running
	$(COMPOSE) up --build -d

up-fg:            ## pnpm run up:fg      - same as `up`, attached to the terminal
	$(COMPOSE) up --build

down:             ## pnpm run down       - stop services, keep volumes
	$(COMPOSE) down

logs:             ## pnpm run logs       - tail all service logs
	$(COMPOSE) logs -f

migrate:          ## pnpm run migrate    - apply Alembic migrations (also runs on `up`)
	$(COMPOSE) run --rm migrate

seed:             ## pnpm run seed       - demo data and templates (also runs on `up`; idempotent)
	$(COMPOSE) run --rm seed

poller:           ## Telegram long polling, for local development without a public HTTPS URL.
                  ## Never run this while a webhook is registered - Telegram refuses getUpdates.
	$(COMPOSE) --profile poller up -d telegram-poller

test:             ## pnpm run test       - backend + frontend tests
	node scripts/py.mjs -m pytest
	pnpm --filter @yuno/web run test

test-api:
	node scripts/py.mjs -m pytest

test-web:
	pnpm --filter @yuno/web run test

e2e:              ## pnpm run e2e        - Playwright end-to-end tests
	pnpm --filter @yuno/web run e2e

lint:             ## pnpm run lint       - Ruff + ESLint
	node scripts/py.mjs -m ruff check .
	node scripts/py.mjs -m ruff format --check .
	pnpm --filter @yuno/web run lint

typecheck:        ## pnpm run typecheck  - mypy + tsc
	node scripts/py.mjs -m mypy yuno
	pnpm --filter @yuno/contracts run typecheck
	pnpm --filter @yuno/web run typecheck

format:
	node scripts/py.mjs -m ruff format .
	pnpm --filter @yuno/web run format

build:            ## pnpm run build      - production builds
	pnpm --filter @yuno/contracts run build
	pnpm --filter @yuno/web run build

contracts:        ## pnpm run contracts  - regenerate the OpenAPI TypeScript client
	node scripts/generate-contracts.mjs

check: lint typecheck test build
