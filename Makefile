# Requires DATABASE_URL / MIGRATIONS_DATABASE_URL in the environment (see .env.example).
BASE_URL ?= http://localhost:8000
CREDS    ?= .secrets/credentials.json

.PHONY: install migrate status credentials run replay smoke test test-docker up down

install:      ; pip install -r requirements-dev.txt
migrate:      ; python -m app.migrate
status:       ; python -m app.migrate --status
credentials:  ; python -m scripts.provision_credentials --out $(CREDS)
run:          ; uvicorn --factory app.main:app_factory --port 8000
replay:       ; python -m scripts.replay --base-url $(BASE_URL) --credentials $(CREDS) --file fixtures/events.jsonl
smoke:        ; python -m scripts.smoke --base-url $(BASE_URL) --credentials $(CREDS)
test:         ; python -m pytest -s
# Tests against the compose Postgres instead of embedded pgserver:
test-docker:  ; TEST_DATABASE_URL=postgresql://synq:$${LOCAL_PG_PASSWORD:-local-only-change-me}@localhost:5432/synq python -m pytest -s
up:           ; docker compose up --build -d
down:         ; docker compose down -v
