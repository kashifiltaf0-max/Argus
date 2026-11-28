PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin

.PHONY: help venv install install-dev test lint fmt validate-cards run-mock run-live clean

help:
	@echo "make install     - create venv and install the package (with dev extras)"
	@echo "make test        - run the test suite"
	@echo "make lint        - run ruff, mypy, and card schema validation"
	@echo "make run-mock    - start an offline run (no credentials needed)"
	@echo "make run-live    - start a run against the real target (.env required)"

venv:
	$(PY) -m venv $(VENV)
	$(BIN)/pip install --upgrade pip

install: venv
	$(BIN)/pip install -e ".[dev]"

install-dev: install

test:
	$(BIN)/pytest

lint:
	$(BIN)/ruff check argus
	$(BIN)/mypy argus
	$(BIN)/python -m argus.recon.card_check

validate-cards:
	$(BIN)/python -m argus.recon.card_check

fmt:
	$(BIN)/ruff format argus

run-mock:
	$(BIN)/argus run --mock

run-live:
	$(BIN)/argus run --live

clean:
	rm -rf build dist *.egg-info .pytest_cache .ruff_cache .mypy_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
