# QuietFlow — dev convenience targets for macOS/Linux.
# Windows users: use the .bat files (setup.bat / run.bat).
PY  ?= python3
VENV := .venv
VPY  := $(VENV)/bin/python

.PHONY: help install test selfcheck run docker-test clean

help:
	@echo "make install     - create .venv and install runtime deps"
	@echo "make test        - run the hermetic unit test suite (stdlib unittest)"
	@echo "make selfcheck   - run the installer self-check"
	@echo "make run         - run QuietFlow from source (GUI; Windows-first)"
	@echo "make docker-test - run the test suite in a clean container"
	@echo "make clean       - remove caches and build artifacts"

install:
	$(PY) -m venv $(VENV)
	$(VPY) -m pip install --upgrade pip
	$(VPY) -m pip install -r requirements.txt

# Tests are hermetic, so the system Python works even without the venv.
test:
	$(PY) -m unittest discover -s tests -t . -v

selfcheck:
	$(VPY) -m app.install selfcheck

run:
	$(VPY) main.py

docker-test:
	docker build -t quietflow-test . && docker run --rm quietflow-test

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache build dist
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
