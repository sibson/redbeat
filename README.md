[![Python Versions](https://img.shields.io/pypi/pyversions/celery-redbeat.svg)](https://pypi.python.org/pypi/celery-redbeat)
[![PyPI Package](https://img.shields.io/pypi/v/celery-redbeat.svg)](https://pypi.python.org/pypi/celery-redbeat)
[![Actions Status](https://github.com/sibson/redbeat/workflows/RedBeat%20CI/badge.svg)](https://github.com/sibson/redbeat/actions)
[![ReadTheDocs](https://readthedocs.org/projects/redbeat/badge/?version=latest&style=flat)](https://redbeat.readthedocs.io/en/latest/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

<!-- --8<-- [start:body] -->
# RedBeat

[RedBeat](https://github.com/sibson/redbeat) is a
[Celery Beat Scheduler](http://celery.readthedocs.org/en/latest/userguide/periodic-tasks.html)
that stores the scheduled tasks and runtime metadata in [Redis](http://redis.io/).

## Why RedBeat?

1. Dynamic live task creation and modification, without lengthy downtime
2. Externally manage tasks from any language with Redis bindings
3. Shared data store; Beat isn't tied to a single drive or machine
4. Fast startup even with a large task count
5. Prevent accidentally running multiple Beat servers

For more background on the genesis of RedBeat see this [blog post](https://blog.heroku.com/redbeat-celery-beat-scheduler)

## Getting Started

Install with pip:

```console
pip install celery-redbeat
```

Configure RedBeat settings in your Celery configuration file:

```python
redbeat_redis_url = "redis://localhost:6379/1"
```

Then specify the scheduler when running Celery Beat:

```console
celery -A <celery_app_file_path>.<celery_app_instance_name> beat -S redbeat.RedBeatScheduler
```

If using the embedded beat in a worker process (like in development), specify the scheduler like so:

```console
celery -A <celery_app_file_path>.<celery_app_instance_name> worker --beat --scheduler redbeat.RedBeatScheduler
```

RedBeat uses a distributed lock to prevent multiple instances running at once,
which would send tasks more than once. Disable it only if something else already
guarantees a single running beat:

```python
redbeat_lock_key = False
```

More details available on [Read the Docs](https://redbeat.readthedocs.io/en/latest/)

## Server compatibility

RedBeat works with both [Redis](https://redis.io/) and
[Valkey](https://valkey.io/) servers -- point `redbeat_redis_url` at
either. We intend to maintain support for both for as long as neither
introduces a major behaviour change RedBeat depends on, or an
incompatibility upstream.

RedBeat uses the [redis-py](https://github.com/redis/redis-py) client to
talk to either server; it is the only supported client library.

## Development

See [CONTRIBUTING.md](https://github.com/sibson/redbeat/blob/main/CONTRIBUTING.md).

To run a sample Beat instance from a checkout:

```console
uv run celery --config exampleconf beat
```
<!-- --8<-- [end:body] -->
