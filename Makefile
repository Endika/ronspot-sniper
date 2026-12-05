CONFIG ?= ~/.ronspot/config.toml
RUN := uv run --locked

.PHONY: install lint format format-check types test test-cov mutation check tick dry-run status report

install:
	uv sync --locked

lint:
	$(RUN) ruff check .
	node --check tools/capture.mjs

format:
	$(RUN) ruff check --fix .
	$(RUN) ruff format .

format-check:
	$(RUN) ruff format --check .

types:
	$(RUN) mypy

test:
	$(RUN) pytest -q

test-cov:
	$(RUN) pytest --cov --cov-report=term-missing

# MUTANTS narrows the run to some mutmut name globs; the mutants left out are "not checked".
# A timeout counts as caught, as in mutmut's own score.
mutation:
	$(RUN) mutmut run $(MUTANTS)
	test -z "$$($(RUN) mutmut results | grep -v -e ': not checked$$' -e ': timeout$$')"

check: lint format-check types test

tick:
	$(RUN) ronspot-sniper --config $(CONFIG)

dry-run:
	$(RUN) ronspot-sniper --config $(CONFIG) --dry-run

status:
	$(RUN) ronspot-sniper --config $(CONFIG) --status

report:
	$(RUN) ronspot-sniper --config $(CONFIG) --report
