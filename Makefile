.PHONY: build docs unittests test setup lint clean veryclean clean-venv version integration integration-test integration-up integration-down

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

BUMP ?= stable
UV_VERSION = uv version --no-sync --no-config
VERSION := $(shell $(UV_VERSION) --bump $(BUMP) --dry-run --short 2>/dev/null)

RELEASE_NOTES = awk ' \
	NF == 0 { next } \
	{ sub(/^[ \t]+/, "") } \
	FILENAME != cur { cur = FILENAME; sub(/^- /, ""); print "  - " $$0; next } \
	{ print "    " $$0 } \
	' changes.d/*.txt

.PHONY: release-preview
release-preview:
	@$(RELEASE_NOTES)

.PHONY: release-check
release-check:
	test -n "$(VERSION)"
	test "$$(git rev-parse --abbrev-ref HEAD)" = "main"
	test -z "$$(git status --porcelain)"
	git fetch --tags origin
	test "$$(git rev-parse HEAD)" = "$$(git rev-parse origin/main)"
	test -n "$$($(RELEASE_NOTES))"

.PHONY: release
release: release-check
	git switch -c release/v$(VERSION)
	$(UV_VERSION) --bump $(BUMP)
	{ echo '$(VERSION) ($(shell date +%Y-%m-%d))'; echo '---------------------'; $(RELEASE_NOTES); cat CHANGES.txt; } > CHANGES.txt.new
	mv CHANGES.txt.new CHANGES.txt
	git rm -q 'changes.d/*.txt'
	git add pyproject.toml uv.lock CHANGES.txt
	git commit -m "Release $(VERSION)"
	git push -u origin release/v$(VERSION)
	gh pr create --base main --head release/v$(VERSION) --title "Release $(VERSION)" \
		--body "After this merges, run \`make release-tag\` to publish $(VERSION)."
	gh pr merge --auto --squash release/v$(VERSION)

.PHONY: release-tag
release-tag:
	test -z "$$(git status --porcelain)"
	git fetch --tags origin
	@sha=$$(git log -1 --format=%H -G'^version = ' origin/main -- pyproject.toml) && \
	version=$$(git show $$sha:pyproject.toml | awk -F'"' '/^version = / { print $$2; exit }') && \
	test -n "$$version" && \
	case "$$version" in *.dev*) \
		echo "main is at $$version; has the release PR merged?"; exit 1;; \
	esac && \
	if git rev-parse -q --verify "refs/tags/v$$version" >/dev/null; then \
		echo "v$$version is already tagged; run make release-dev if main still carries it"; exit 1; \
	fi && \
	echo "tagging $$sha as v$$version" && \
	git tag -a "v$$version" -m "Release $$version" $$sha && \
	git push origin "v$$version"
	$(MAKE) release-dev

.PHONY: release-dev
release-dev:
	test -z "$$(git status --porcelain)"
	git fetch origin
	git switch --detach origin/main
	! grep '^version = .*dev' pyproject.toml
	$(UV_VERSION) --bump patch --bump dev=0
	@version=$$($(UV_VERSION) --short) && \
	git switch -c "release/v$$version" && \
	git commit -m "Start $$version" pyproject.toml uv.lock && \
	git push -u origin "release/v$$version" && \
	gh pr create --base main --head "release/v$$version" --title "Start $$version" \
		--body "Returns main to a development version after a release." && \
	gh pr merge --auto --squash "release/v$$version"

version:
	@$(UV_VERSION) --short

clean:
	rm -f dist/*
	rm -rf site

veryclean: clean clean-venv

clean-venv:
	rm -rf .venv
