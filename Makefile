.PHONY: up down test migrate lint

up:
	docker compose up --build

down:
	docker compose down

migrate:
	docker compose run --rm api alembic upgrade head

test:
	cd apps/api && pytest -q

lint:
	cd apps/api && ruff check .
