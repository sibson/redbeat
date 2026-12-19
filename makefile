.PHONY: release release-tag release-check bump-version build docs unittests test setup lint clean veryclean clean-venv version changes-preview

ifeq ($(shell command -v uv 2>/dev/null),)
$(error uv is required. See https://astral.sh/uv/install.sh)
endif

test: unittests

setup:
	uv sync

lint:
	uv run flake8 redbeat tests

build:
	uv build

unittests:
	uv run python -m unittest discover tests

docs:
	uv run $(MAKE) -C docs/ html

# VERSION/NEXT_VERSION are computed once, at parse time, from pyproject.toml
# via `uv version` -- the version lives there now, not in git tags. Use
# `make bump-version BUMP=minor|major` first for a minor/major release,
# since deciding to bump those is a human call, not something to infer.
UV_VERSION = uv version --no-sync --no-config
VERSION := $(shell $(UV_VERSION) --bump stable --dry-run --short 2>/dev/null)
NEXT_VERSION := $(shell $(UV_VERSION) --bump patch --bump dev=0 --dry-run --short 2>/dev/null)

ASSEMBLE_CHANGES = awk ' \
	FILENAME != "CHANGES.txt" { \
		if (NF == 0) next; \
		sub(/^[ \t]+/, ""); \
		if (FILENAME != cur) { cur = FILENAME; sub(/^- /, ""); buf = buf "  - " $$0 "\n" } \
		else buf = buf "    " $$0 "\n"; \
		next \
	} \
	{ print } \
	FNR == 2 { printf "%s", buf } \
	' $$(ls changes.d/*.txt 2>/dev/null | sort) CHANGES.txt

changes-preview:
	@$(ASSEMBLE_CHANGES) | awk 'NR > 2 && /^[0-9]+\.[0-9]+\.[0-9]+ \(/ { exit } { print }'

release: release-check
	@echo "preparing release $(VERSION)"
	git switch -c release/v$(VERSION)
	$(UV_VERSION) --bump stable
	$(ASSEMBLE_CHANGES) > CHANGES.txt.new
	mv CHANGES.txt.new CHANGES.txt
	git rm -q --ignore-unmatch 'changes.d/*.txt'
	sed -i '' -e "1s/.*/$(VERSION) ($(shell date '+%Y-%m-%d'))/" CHANGES.txt
	git add pyproject.toml uv.lock CHANGES.txt
	git commit -m"prepare for release of $(VERSION)"
	$(UV_VERSION) --bump patch --bump dev=0
	printf "%s\n%s\n%s\n" "$(NEXT_VERSION) (unreleased)" "---------------------" "$$(cat CHANGES.txt)" > CHANGES.txt
	git add pyproject.toml uv.lock CHANGES.txt
	git commit -m"bump CHANGES.txt to $(NEXT_VERSION) for post-release development"
	git push -u origin release/v$(VERSION)
	gh pr create --base main --head release/v$(VERSION) --title "release $(VERSION)" \
		--body "Release $(VERSION). Merge with a merge commit or rebase, not a squash: \`make release-tag\` tags the 'prepare for release' commit."
	@echo "once the PR merges: git switch main && make release-tag"

release-tag:
	test "`git rev-parse --abbrev-ref HEAD`" = "main"
	git pull
	@sha=$$(git log -1 --format=%H --grep='^prepare for release of '); \
	test -n "$$sha" || { echo "no 'prepare for release' commit on main"; exit 1; }; \
	ver=$$(git log -1 --format=%s $$sha | sed 's/^prepare for release of //'); \
	if git rev-parse -q --verify "refs/tags/v$$ver" >/dev/null; then \
		echo "v$$ver is already tagged; was the release PR squash-merged?"; exit 1; \
	fi; \
	echo "tagging $$sha as v$$ver"; \
	git tag -a "v$$ver" -m"release version $$ver" "$$sha" && git push origin "v$$ver"

release-check:
	# ensure on main branch
	test "`git rev-parse --abbrev-ref HEAD`" = "main"
	# ensure latest code
	git pull
	# ensure no local changes
	test -z "`git status --porcelain`"
	$(MAKE) test

# Force the next release to be a minor/major bump instead of the patch bump
# `release` does on its own. Merge the PR this opens, then `make release`.
bump-version:
	@test -n "$(BUMP)" || (echo "usage: make bump-version BUMP=minor|major" && exit 1)
	$(UV_VERSION) --bump $(BUMP) --bump dev=0
	@next=$$($(UV_VERSION) --short); \
	git switch -c bump/$$next && \
	git add pyproject.toml uv.lock && \
	git commit -m"target next $(BUMP) release, $$next" && \
	git push -u origin bump/$$next && \
	gh pr create --base main --head bump/$$next --title "target next $(BUMP) release, $$next" \
		--body "Version bump to $$next ahead of \`make release\`."

version:
	@$(UV_VERSION) --short

clean:
	rm -f dist/*
	rm -rf docs/_build docs/_static docs/_templates

veryclean: clean clean-venv

clean-venv:
	rm -rf .venv
