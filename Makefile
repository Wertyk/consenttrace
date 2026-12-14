RUN = uv run --no-env-file
SCRIPTS = infra/sentry/scripts

.PHONY: check fmt test smoke sentry-up sentry-start sentry-bootstrap sentry-status sentry-down sentry-lint

check: sentry-lint
	$(RUN) bash -n infra/tau2-data.sh
	$(RUN) ruff check
	$(RUN) ruff format --check
	$(RUN) ty check
	$(RUN) lint-imports
	$(RUN) pytest

fmt:
	$(RUN) ruff check --fix
	$(RUN) ruff format

test:
	$(RUN) pytest

smoke:
	$(RUN) pytest -v tests/integration/test_retail.py

sentry-up sentry-start sentry-bootstrap sentry-status:
	$(RUN) bash $(SCRIPTS)/$@.sh

sentry-down:
	$(RUN) bash $(SCRIPTS)/$@.sh $(if $(filter 1,$(PURGE)),--purge)

sentry-lint:
	@set -e; for script in $(SCRIPTS)/*.sh; do $(RUN) bash -n "$$script"; done
	@if command -v shellcheck >/dev/null; then $(RUN) shellcheck -x -P $(SCRIPTS) $(SCRIPTS)/*.sh; \
	else echo "ShellCheck unavailable. Bash syntax checks passed."; fi

.PHONY: tau2-data
tau2-data:
	$(RUN) bash infra/tau2-data.sh
