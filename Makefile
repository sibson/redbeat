.PHONY: build docs unittests test setup lint clean veryclean clean-venv version integration integration-test integration-up integration-down release-preview release release-minor release-major release-tag bench bench-up bench-run bench-down

ifeq ($(shell command -v uv 2>/dev/null),)
$(error uv is required. See https://astral.sh/uv/install.sh)
endif

test: unittests

setup:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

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
		docker exec redbeat-it-cluster sh -c 'for p in 30001 30002 30003; do \
				redis-cli -p $$p cluster info | grep -q cluster_state:ok || exit 1; done' \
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

bench-up:
	docker run -d --rm --name redbeat-bench-redis -p 127.0.0.1:6401:6379 $(REDIS_IMAGE)
	docker run -d --rm --name redbeat-bench-broker -p 127.0.0.1:6402:6379 $(REDIS_IMAGE)

bench-down:
	docker rm -f redbeat-bench-redis redbeat-bench-broker

bench-run:
	PYTHONPATH=$(CHECKOUT) uv run python benchmarks/bench.py $(ARGS)

bench: bench-up
	$(MAKE) bench-run; status=$$?; $(MAKE) bench-down; exit $$status

docs:
	uv run --locked --extra docs mkdocs build --strict

release-preview:
	@scripts/release-notes.sh

release:
	scripts/release.sh stable
release-minor:
	scripts/release.sh minor
release-major:
	scripts/release.sh major

release-tag:
	scripts/release-tag.sh

version:
	@uv version --no-sync --short

clean:
	rm -f dist/*
	rm -rf site

veryclean: clean clean-venv

clean-venv:
	rm -rf .venv
