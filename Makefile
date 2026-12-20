.PHONY: setup collect watch live report calibrate scorecard check mcp ask brief serve test clean help

VENV    := .venv
PY      := $(VENV)/bin/python
PIP     := $(VENV)/bin/pip

help:
	@echo "Tragent"
	@echo ""
	@echo "  make setup     create venv + install dependencies"
	@echo "  make collect   one-off fetch, enrich, analyse      (~3 min cold)"
	@echo "  make watch     stay live — poll continuously, Ctrl-C to stop"
	@echo "  make live      is the watcher keeping up?"
	@echo "  make report    print the current market view       (no API key)"
	@echo "  make calibrate test driver coefficients against realised prices"
	@echo "  make scorecard does the sector ranking actually predict returns?"
	@echo "  make mcp       run as an MCP server (use from Claude Code — no API key)"
	@echo "  make check     verify the API key and price a run   (~$0.001)"
	@echo "  make brief     agent-written daily brief           (needs API key)"
	@echo "  make ask Q='your question'"
	@echo "  make serve     REST API on :8100, docs at /docs"
	@echo "  make test      offline end-to-end smoke test"
	@echo "  make clean     drop the database and caches"

setup: $(VENV)/bin/activate
	@test -f .env || (cp .env.example .env && echo "created .env — add ANTHROPIC_API_KEY for the agent layer")

$(VENV)/bin/activate: requirements.txt
	python3 -m venv $(VENV)
	$(PIP) install --upgrade pip -q
	$(PIP) install -r requirements.txt -q
	@touch $(VENV)/bin/activate

collect: setup
	$(PY) scripts/collect.py

watch: setup
	$(PY) scripts/watch.py

live: setup
	@$(PY) -c "import json; \
from app.database import init_db, SessionLocal; \
init_db(); \
from app.api.routes import live as _l; \
db = SessionLocal(); \
print(json.dumps(_l(db), indent=2, default=str)); \
db.close()"

report: setup
	$(PY) scripts/report.py

calibrate: setup
	$(PY) scripts/calibrate.py

scorecard: setup
	$(PY) scripts/scorecard.py

ask: setup
	@test -n "$(Q)" || (echo "usage: make ask Q='your question'"; exit 1)
	$(PY) scripts/ask.py "$(Q)"

mcp: setup
	$(PY) -m app.mcp_server

check: setup
	$(PY) scripts/ask.py --check

brief: setup
	$(PY) scripts/ask.py --brief

serve: setup
	$(VENV)/bin/uvicorn app.main:app --reload --port 8100

test: setup
	$(PY) scripts/smoke_test.py

clean:
	rm -f tragent.db tragent.db-shm tragent.db-wal
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
