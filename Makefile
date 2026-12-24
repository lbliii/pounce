# Pounce Makefile
# Wraps uv commands for Python 3.14t

PYTHON_VERSION ?= 3.14t
VENV_DIR ?= .venv

.PHONY: all help setup install verify-personas test lint format format-check ty preflight graphify-baseline clean build publish release gh-release

all: help

help:
	@echo "Pounce Development CLI"
	@echo "======================"
	@echo "Python Version: $(PYTHON_VERSION)"
	@echo ""
	@echo "Available commands:"
	@echo "  make setup      - Create virtual environment with Python $(PYTHON_VERSION)"
	@echo "  make install    - Install dependencies in development mode"
	@echo "  make test       - Run the test suite"
	@echo "  make verify-personas - Run persona verification checks (CHIRP=..., FURATENA=... adds downstream serving checks)"
	@echo "  make lint       - Run lint, diagnostics, and architecture gates"
	@echo "  make format     - Run ruff formatter"
	@echo "  make format-check - Check ruff formatting"
	@echo "  make ty         - Run ty type checker"
	@echo "  make preflight  - Fast gates: ruff, format, import ratchets, ty, diagnostics"
	@echo "  make graphify-baseline - Regenerate docs/audit/graphify-baseline.md"
	@echo "  make build      - Build distribution packages"
	@echo "  make publish    - Publish to PyPI (uses .env for token)"
	@echo "  make release   - Build and publish in one step"
	@echo "  make gh-release - Create GitHub release (triggers PyPI via workflow), uses site release notes"
	@echo "  make clean      - Remove venv, build artifacts, and caches"

setup:
	@echo "Creating virtual environment with Python $(PYTHON_VERSION)..."
	uv venv --python $(PYTHON_VERSION) $(VENV_DIR)

install:
	@echo "Installing dependencies..."
	@if [ ! -d "$(VENV_DIR)" ]; then \
		echo "Error: $(VENV_DIR) not found. Run 'make setup' first."; \
		exit 1; \
	fi
	@bash -c 'source "$(VENV_DIR)/bin/activate" && uv sync --active --group dev --frozen'

test:
	uv run python -m pytest -q --tb=short

verify-personas:
	PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py appdev
	PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py operator
	PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py security
	PYTHON_GIL=0 uv run --no-sync python scripts/verify/persona_checks.py downstream $(if $(CHIRP),--chirp $(CHIRP),) $(if $(FURATENA),--furatena $(FURATENA),)

lint:
	uv run ruff check .
	bash scripts/check_silent_exceptions.sh src/pounce
	uv run python scripts/lint_raise_messages.py
	uv run lint-imports --config .importlinter

format:
	uv run ruff format .

format-check:
	uv run ruff format --check .

ty:
	uv run ty check src/pounce

preflight:
	uv run ruff check .
	uv run ruff format --check .
	uv run python scripts/check_dependency_imports.py
	uv run python scripts/check_internal_imports.py
	uv run ty check src/pounce
	bash scripts/check_silent_exceptions.sh src/pounce
	uv run python scripts/lint_raise_messages.py
	@echo "Preflight passed"

graphify-baseline:
	uv run python scripts/graphify_baseline.py --package src/pounce --graphify --out docs/audit/graphify-baseline.md

# =============================================================================
# Build & Release
# =============================================================================

build:
	@echo "Building distribution packages..."
	rm -rf dist/
	uv build
	@echo "✓ Built:"
	@ls -la dist/

publish:
	@echo "Publishing to PyPI..."
	@if [ -f .env ]; then \
		export $$(cat .env | xargs) && uv publish; \
	else \
		echo "Warning: No .env file found, trying without token..."; \
		uv publish; \
	fi

release: build publish
	@echo "✓ Release complete"

# Create GitHub release from site release notes; triggers python-publish workflow → PyPI
# Strips YAML frontmatter (--- ... ---) from notes before passing to gh
gh-release:
	@VERSION=$$(python3 scripts/release_metadata.py version); \
	PROJECT=$$(python3 scripts/release_metadata.py name); \
	NOTES="site/content/releases/$$VERSION.md"; \
	if [ ! -f "$$NOTES" ]; then echo "Error: $$NOTES not found"; exit 1; fi; \
	echo "Creating release v$$VERSION for $$PROJECT..."; \
	git push origin main 2>/dev/null || true; \
	git push origin v$$VERSION 2>/dev/null || true; \
	awk '/^---$$/{c++;next}c>=2' "$$NOTES" | gh release create v$$VERSION \
		--title "$$PROJECT $$VERSION" \
		-F -; \
	echo "✓ GitHub release v$$VERSION created (PyPI publish will run via workflow)"

# =============================================================================
# Cleanup
# =============================================================================

clean:
	rm -rf $(VENV_DIR)
	rm -rf build/ dist/ *.egg-info src/*.egg-info
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".ruff_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".ty_cache" -exec rm -rf {} + 2>/dev/null || true
