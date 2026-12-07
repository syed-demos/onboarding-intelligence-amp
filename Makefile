# Two commands for a local demo: make setup && make demo
# Any other Python is fine: make setup PY=python3
PY ?= python3.12
VENV := .venv
PYTHON := $(VENV)/bin/python
PIP := $(VENV)/bin/pip

.PHONY: setup demo reset test

setup:
	$(PY) -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt
	$(PYTHON) scripts/fetch_models.py
	$(PYTHON) data/generate.py

demo:
	$(PYTHON) -m app.run

reset:
	rm -rf data/uploads
	$(PYTHON) data/generate.py

test:
	$(PYTHON) -m pytest -q
