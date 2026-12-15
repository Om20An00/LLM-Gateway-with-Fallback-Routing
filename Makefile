.PHONY: install run test demo bench up down docs
PY ?= python3
VENV = .venv
BIN = $(VENV)/bin

install:            ## create venv + install deps
	$(PY) -m venv $(VENV) && $(BIN)/pip install -q -r requirements-dev.txt
run:                ## start the gateway on :8000 (Swagger at /docs)
	$(BIN)/uvicorn app.main:app --reload --port 8000
test:               ## run the test-suite
	$(BIN)/pytest -q
demo:               ## guided feature tour (gateway must be running)
	$(BIN)/python -m scripts.demo
bench:              ## measure throughput/overhead/ratelimiter/cache/failover -> docs/BENCHMARKS.md
	$(BIN)/python -m scripts.benchmark
up:                 ## full stack: gateway + Redis + Prometheus + Grafana + Jaeger
	docker compose up --build -d
down:
	docker compose down
docs:               ## regenerate docs/openapi.json
	$(BIN)/python -m scripts.export_openapi
