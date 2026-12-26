# =========================================================
#  Mubashir AI Trading Bot — Makefile
#  Usage: make run | make dashboard | make bot | make setup
# =========================================================

.PHONY: run dashboard bot setup install clean test help

PYTHON := python3

# ── Default: start everything ─────────────────────────────
run:
	@$(PYTHON) run.py

# ── Start only the dashboard ──────────────────────────────
dashboard:
	@$(PYTHON) run.py --dashboard-only

# ── Start only the trading bot ────────────────────────────
bot:
	@$(PYTHON) run.py --bot-only

# ── Fast restart (skip dep install) ──────────────────────
restart:
	@$(PYTHON) run.py --skip-install

# ── One-time setup (install inside venv) ──────────────────
setup:
	@$(PYTHON) -m venv venv
	@venv/bin/pip install --upgrade pip
	@venv/bin/pip install -r trading_bot/requirements.txt
	@venv/bin/pip install -e .
	@echo "\n✅  Setup complete. Run: make run\n"

# ── Install package in editable mode ─────────────────────
install:
	@venv/bin/pip install -e .

# ── Run tests ─────────────────────────────────────────────
test:
	@venv/bin/python -m pytest trading_bot/tests/ -v

# ── Clean build artifacts ─────────────────────────────────
clean:
	@find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	@find . -name "*.pyc" -delete 2>/dev/null || true
	@rm -rf *.egg-info build dist

# ── Show help ─────────────────────────────────────────────
help:
	@echo ""
	@echo "  make run         — Start dashboard + bot (auto-installs deps)"
	@echo "  make dashboard   — Start only the dashboard"
	@echo "  make bot         — Start only the trading bot"
	@echo "  make restart     — Fast restart, skip dep check"
	@echo "  make setup       — First-time setup"
	@echo "  make test        — Run test suite"
	@echo "  make clean       — Remove pyc / build files"
	@echo ""
