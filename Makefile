.PHONY: up down worker test migrate lint

up:
	docker compose up --build -d

worker:
	docker compose --profile worker up -d --build worker

down:
	docker compose down

migrate:
	docker compose run --rm api alembic upgrade head

test:
	cd apps/api && pytest -q

lint:
	cd apps/api && ruff check .
