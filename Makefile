# Run `uv sync --all-packages` once before these targets. uv fetches
# the pinned casm-software packages from GitHub.

PACKAGES := $(notdir $(wildcard packages/*))
BASE := main
PKG :=
VERSION :=
TAG :=
BRANCH := main
RUN := uv run --no-sync

.PHONY: check lint test check-install changelog-check release publish publish-tag

# lint, then every package's tests. CI runs the same targets, one job each.
check:
	@failed=; \
	$(MAKE) -s lint || failed=lint; \
	for p in $(PACKAGES); do \
		echo "== $$p"; \
		$(MAKE) -s test PKG=$$p || failed="$$failed $$p"; \
	done; \
	if [ -n "$$failed" ]; then echo "check failed: $$failed"; exit 1; fi

# ruff and the tools tests.
lint:
	@failed=; \
	$(RUN) ruff check . || failed=ruff; \
	echo "== tools"; \
	$(RUN) python -m pytest -q tools/tests || failed="$$failed tools"; \
	if [ -n "$$failed" ]; then echo "lint failed: $$failed"; exit 1; fi

# make test PKG=casm_t2 runs one package's tests from its own directory.
# python -m puts that directory on sys.path, as some tests import from tests/.
# Exit code 5 means the package has no tests.
test:
	cd packages/$(PKG) && $(RUN) python -m pytest -q || [ $$? -eq 5 ]

# make check-install PKG=casm_t2 installs one package alone and imports all of it.
check-install:
	python3 tools/check_install.py $(PKG)

changelog-check:
	$(RUN) python tools/changelog_check.py $(BASE)

# make release PKG=casm_t2 VERSION=0.2.0
release:
	$(RUN) python tools/release.py $(PKG) $(VERSION)

# Push main to github after the site checks; asks before pushing.
# make publish BRANCH=<name> pushes a pull-request branch, and
# make publish BRANCH="<name> <name>" pushes several in one push.
publish:
	python3 tools/publish.py $(addprefix --branch ,$(BRANCH))

# make publish-tag TAG=casm_t2/v0.2.0, once its commit is on published main
publish-tag:
	python3 tools/publish.py --tag $(TAG)
