.PHONY: release release-check bump-version build docs unittests test setup lint clean veryclean clean-venv version release-preview integration integration-test integration-up integration-down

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

REDIS_IMAGE ?= redis:7

integration-up:
	docker run -d --rm --name redbeat-it-redis -p 6399:6399 -p 26399:26399 $(REDIS_IMAGE) sh -c '\
		redis-server --port 6399 --save "" --daemonize yes; \
		printf "port 26399\nsentinel monitor redbeat-it 127.0.0.1 6399 1\n" > /tmp/sentinel.conf; \
		exec redis-sentinel /tmp/sentinel.conf'
	docker run -d --rm --name redbeat-it-cluster -p 30001-30003:30001-30003 $(REDIS_IMAGE) sh -c '\
		for p in 30001 30002 30003; do \
			redis-server --port $$p --cluster-enabled yes --cluster-config-file nodes-$$p.conf \
				--save "" --daemonize yes; \
		done; \
		sleep 1; \
		redis-cli --cluster create 127.0.0.1:30001 127.0.0.1:30002 127.0.0.1:30003 --cluster-yes; \
		tail -f /dev/null'
	for i in $$(seq 30); do \
		docker exec redbeat-it-cluster redis-cli -p 30001 cluster info | grep -q cluster_state:ok \
			&& docker exec redbeat-it-redis redis-cli -p 26399 sentinel get-master-addr-by-name redbeat-it \
				| grep -q 6399 \
			&& exit 0; \
		sleep 1; \
	done; \
	echo "redis cluster or sentinel did not come up"; exit 1

integration-down:
	docker rm -f redbeat-it-redis redbeat-it-cluster

integration: integration-up
	$(MAKE) integration-test; status=$$?; $(MAKE) integration-down; exit $$status

integration-test:
	REDBEAT_TEST_REDIS_URL=redis://localhost:6399/0 REDBEAT_TEST_CLUSTER_NODE=localhost:30001 \
		REDBEAT_TEST_SENTINEL=localhost:26399 \
		uv run python -m unittest discover -s tests/integration -t .

docs:
	uv run --locked --extra docs mkdocs build --strict

# VERSION/NEXT_VERSION are computed once, at parse time, from pyproject.toml
# via `uv version` -- the version lives there now, not in git tags. Use
# `make bump-version BUMP=minor|major` first for a minor/major release,
# since deciding to bump those is a human call, not something to infer.
VERSION := $(shell uv version --bump stable --dry-run --short --no-sync 2>/dev/null)
NEXT_VERSION := $(shell uv version --bump patch --bump dev=0 --dry-run --short --no-sync 2>/dev/null)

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

release-preview:
	@$(ASSEMBLE_CHANGES) | awk 'NR > 2 && /^[0-9]+\.[0-9]+\.[0-9]+ \(/ { exit } { print }'

release: release-check
	@echo "releasing $(VERSION)"
	uv version --bump stable --no-sync
	$(ASSEMBLE_CHANGES) > CHANGES.txt.new
	mv CHANGES.txt.new CHANGES.txt
	git rm -q --ignore-unmatch 'changes.d/*.txt'
	sed -i '' -e "1s/.*/$(VERSION) ($(shell date '+%Y-%m-%d'))/" CHANGES.txt
	git add pyproject.toml uv.lock CHANGES.txt
	git commit -m"prepare for release of $(VERSION)"
	git tag -a v$(VERSION) -m"release version $(VERSION)"
	git push --tags
	uv version --bump patch --bump dev=0 --no-sync
	printf "%s\n%s\n%s\n" "$(NEXT_VERSION) (unreleased)" "---------------------" "$$(cat CHANGES.txt)" > CHANGES.txt
	git add pyproject.toml uv.lock CHANGES.txt
	git commit -m"bump CHANGES.txt to $(NEXT_VERSION) for post-release development"
	git push

release-check:
	# ensure on main branch
	test "`git rev-parse --abbrev-ref HEAD`" = "main"
	# ensure latest code
	git pull
	# ensure no local changes
	test -z "`git status --porcelain`"
	$(MAKE) test

# Force the next release to be a minor/major bump instead of the patch bump
# `release` does on its own. Run this, commit and push, then `make release`.
bump-version:
	@test -n "$(BUMP)" || (echo "usage: make bump-version BUMP=minor|major" && exit 1)
	uv version --bump $(BUMP) --bump dev=0 --no-sync
	git add pyproject.toml uv.lock
	git commit -m"target next $(BUMP) release, $$(uv version --short --no-sync)"
	git push

version:
	@uv version --short --no-sync

clean:
	rm -f dist/*
	rm -rf site

veryclean: clean clean-venv

clean-venv:
	rm -rf .venv
