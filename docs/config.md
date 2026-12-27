# Configuration

You can add any of the following parameters to your Celery configuration:

## `redbeat_redis_url`

URL to redis server used to store the schedule, defaults to value of
[`broker_url`][broker_url]. Both Redis and Valkey servers are supported.

!!! warning "Deprecated since 2.4.2"
    The fallback to [`broker_url`][broker_url] is deprecated and will be removed in
    the first RedBeat release after 2027-01-27; set `redbeat_redis_url` explicitly.

## `redbeat_redis_options`

Options for the redis connection used to store the schedule. RedBeat
consumes its own keys from this dict (`retry_period`, `cluster`,
`sentinels`, `service_name`, `master_name`, `sentinel_kwargs`, `startup_nodes`)
and passes everything else through to the redis client, so any option
accepted by redis-py (`password`, `socket_timeout`,
`credential_provider`, ...) can be given here. Unknown options are
rejected by redis-py itself. Sentinel connections are the exception: they use
only the options listed under [Sentinel support](#sentinel-support) and
silently ignore the rest.

If not set, RedBeat falls back to [`broker_transport_options`][broker_transport_options].
Inherited broker options are not forwarded to the redis client on `redis://` and
`rediss://` URLs (the behavior before 2.4.0); RedBeat only reads its own
keys from them, and the sentinel and cluster backends keep reading the
options documented below. Set `redbeat_redis_options` explicitly to pass
connection options through to the client.

`retry_period` retries a single Redis command for that many seconds after a
connection error or timeout, or forever if set to `-1`. It does not cover
pipelines or the lock, which beat uses on every tick. Those get only redis-py's
own retries. If `retry_period` is not set, RedBeat adds no retries.

!!! warning "Deprecated since 2.4.2"
    The fallback to [`broker_transport_options`][broker_transport_options] is deprecated and
    will be removed in the first RedBeat release after 2027-01-27; set
    `redbeat_redis_options` explicitly.

## `redbeat_redis_use_ssl`

`True`, or a dict of additional SSL options, for `rediss://` and Sentinel
connections. Defaults to the value of [`broker_use_ssl`][broker_use_ssl].

With Sentinel, this turns TLS on for the Redis master only; the Sentinel servers
have [their own option](#sentinel-support).

## `redbeat_key_prefix`

A prefix for all keys created by RedBeat, defaults to `'redbeat:'`.
Keys are the prefix joined directly to a name, so the defaults give
`redbeat:<task-name>` and `redbeat::schedule`.

## `redbeat_lock_key`

Key of the lock that lets only one beat send tasks at a time, defaults to
`<redbeat_key_prefix>:lock`. A value that does not start with the prefix has it
prepended. Set it to `None` to disable the lock.

## `redbeat_key_expiry_check`

What RedBeat does at startup when Redis is configured to
[evict its keys](#redis-requirements), or when it cannot read that configuration
because the provider disables or renames `CONFIG`:

| Value | Evicting policy | Policy unreadable |
| --- | --- | --- |
| `'ignore'` | not checked | not checked |
| `'warn'` | log at `WARNING` | log at `WARNING` |
| `'error'` (default) | log at `ERROR` | log at `WARNING` |
| `'raise'` | log at `ERROR`, refuse to start | refuse to start |

!!! note "New in 2.5.0"

## `redbeat_lock_timeout`

Seconds until the lock expires unless beat extends it. Defaults to five times
[`beat_max_loop_interval`][beat_max_loop_interval], so `1500` seconds with
Celery's default interval of `300`.

Beat extends the lock at the start of every tick, then sleeps for up to
`beat_max_loop_interval` before the next one. The difference between the two
settings is the margin for the tick itself and for any stall: a beat that
overruns it loses the lock and exits. Keep the margin well above your slowest
tick. The startup banner shows it, and beat refuses to start with
`ImproperlyConfigured` when it is zero or negative.

A larger timeout tolerates longer stalls. A smaller one fails over sooner.

## High Availability

Start beat on as many machines as you like with the same Redis and key prefix.
One holds the lock and sends tasks. The others wait, and retry the lock every
`beat_max_loop_interval` seconds.

- A beat that shuts down cleanly releases the lock, and a standby takes over at
  its next retry.
- When a beat dies or loses its connection, a standby takes over within
  `redbeat_lock_timeout` plus `beat_max_loop_interval` seconds.
- A beat that finds it has lost the lock logs an error naming the lock key and
  exits with status 1. Run beat under systemd, supervisord or similar, so it
  restarts as a standby.

## Sentinel support

The redis connection can use a Redis/Sentinel cluster. The
configuration syntax is inspired from
[celery-redis-sentinel](https://github.com/dealertrack/celery-redis-sentinel):

```python
# celeryconfig.py
REDBEAT_REDIS_URL = 'redis-sentinel://redis-sentinel:26379/0'
REDBEAT_REDIS_OPTIONS = {
    'sentinels': [('192.168.1.1', 26379),
                  ('192.168.1.2', 26379),
                  ('192.168.1.3', 26379)],
    'password': '123',
    'db': 0,
    'service_name': 'master',
    'socket_timeout': 0.1,
    'sentinel_kwargs': {'password': 'sentinel_password'},
    'retry_period': 60,
}
```

Some notes about the configuration:

- note the use of `redis-sentinel` schema within the URL.
- the `sentinels` setting is used to create a `Sentinel()` and, when it is
  given, everything in the URL but the scheme is ignored.
- `db` is optional and defaults to `0`.
- `sentinel_kwargs` is optional and is passed to `redis.Sentinel()`.
  For example, if sentinel has set a password, `sentinel_kwargs` can be
  set to `{'password': 'sentinel_password'}`
- connections to the Sentinel servers use TLS only if `sentinel_kwargs` has
  `'ssl': True`. Otherwise the password in `sentinel_kwargs` is sent in clear
  text, even when `redbeat_redis_use_ssl` is set.
- `username`, `password`, `socket_timeout` and `credential_provider` are passed
  to the connection. Other redis-py options are ignored.

RedBeat also accepts celery's native sentinel URL, so the broker settings
can be reused as they are:

```python
# celeryconfig.py
REDBEAT_REDIS_URL = 'sentinel://:123@192.168.1.1:26379/0;sentinel://:123@192.168.1.2:26379/0'
REDBEAT_REDIS_OPTIONS = {
    'master_name': 'master',
    'sentinel_kwargs': {'password': 'sentinel_password'},
}
```

Without a `sentinels` setting, whichever of the `sentinel://`,
`redis+sentinel://` and `redis-sentinel://` schemes the URL uses, the
sentinel hosts come from the `;`-separated URLs, and the password,
username and `db` from the first one; a port defaults to `26379`. Settings
in `REDBEAT_REDIS_OPTIONS` take precedence over the URL. `master_name` is
accepted as a synonym for `service_name`.

## Redis Cluster support

The redis connection can use a Redis cluster:

```python
# celeryconfig.py
REDBEAT_REDIS_URL = 'redis-cluster://redis-cluster:30001/0'
REDBEAT_REDIS_OPTIONS = {
    'startup_nodes': [{"host": "192.168.1.1", "port": "30001"},
                      {"host": "192.168.1.2", "port": "30002"},
                      {"host": "192.168.1.3", "port": "30003"},
                      {"host": "192.168.1.4", "port": "30004"}],
    'password': '123',
}
```

Some notes about the configuration:

- note the use of `redis-cluster` schema within the URL.
- hostname and port are ignored within the actual URL. Redis Cluster
  uses the `startup_nodes` option, and the remaining options are sent
  as keyword arguments to `RedisCluster()`.
- to keep the URL as given, for example a `rediss://` configuration
  endpoint, set `'cluster': True` in `REDBEAT_REDIS_OPTIONS` instead.
  RedBeat then connects with `RedisCluster.from_url()`.
- a cluster needs one of these two forms. Managed services that run in
  cluster mode, such as Amazon MemoryDB or ElastiCache with cluster mode
  enabled, count as a cluster even behind a single endpoint. With a plain
  `redis://` or `rediss://` URL, saving an entry fails with
  `Keys in request don't hash to the same slot` (`CROSSSLOT`) or a
  `MovedError`.

## Redis requirements

RedBeat's keys are the schedule, not a cache of it, so Redis must never evict or
expire them. Entries defined in `beat_schedule` come back at the next beat
restart. Entries created through the API are gone for good. Beat notices a lost
entry only when it next loads it, and logs

```text
beat: Failed to load redbeat:some-task, removing; its hash is gone, which
usually means Redis evicted or expired it
```

With `maxmemory` set, an `allkeys-*` `maxmemory-policy` lets Redis evict any key.
Use `noeviction`, and give RedBeat its own Redis instance if the shared one has
to evict: the policy covers the whole instance, so a separate database does not
help. The `volatile-*` policies are safe, because the lock is the only RedBeat key
with an expiry.

Beat checks the policy when it starts, see
[`redbeat_key_expiry_check`](#redbeat_key_expiry_check). A program that only
creates entries through the API never runs the check.

The check does not look for expiries set on RedBeat's own keys. To find any:

```bash
redis-cli --scan --pattern 'redbeat:*' | while read key; do
    ttl=$(redis-cli ttl "$key")
    test "$ttl" -ge 0 && echo "$key expires in ${ttl}s"
done
```

The lock is the only key that should be listed.

[broker_url]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-broker_url
[broker_use_ssl]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-broker_use_ssl
[broker_transport_options]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-broker_transport_options
[beat_max_loop_interval]: http://docs.celeryproject.org/en/4.0/userguide/configuration.html#std:setting-beat_max_loop_interval
