.PHONY: up down worker console test migrate lint console-install console-test console-lint

up:
	docker compose up --build -d

worker:
	docker compose --profile worker up -d --build worker

console:
	docker compose --profile console up -d --build console

down:
	docker compose down

migrate:
	docker compose run --rm api alembic upgrade head

test:
	cd apps/api && pytest -q
	cd sdk/python && pytest -q

lint:
	cd apps/api && ruff check .
	cd sdk/python && ruff check .

console-install:
	cd apps/console && npm ci

console-test:
	cd apps/console && npm test

console-lint:
	cd apps/console && npm run lint
	cd apps/console && npm run typecheck
