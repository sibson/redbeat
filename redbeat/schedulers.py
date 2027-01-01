# Licensed under the Apache License, Version 2.0 (the 'License'); you may not
# use this file except in compliance with the License. You may obtain a copy
# of the License at http://www.apache.org/licenses/LICENSE-2.0
# Copyright 2015 Marc Sibson


import json
import ssl
import warnings
from collections.abc import Callable, Iterable
from datetime import MINYEAR, datetime, timezone
from typing import Any, Literal

import redis.exceptions
from celery import Celery
from celery.app import app_or_default
from celery.beat import DEFAULT_MAX_INTERVAL, ScheduleEntry, Scheduler  # type: ignore[attr-defined]
from celery.exceptions import ImproperlyConfigured
from celery.schedules import maybe_schedule
from celery.signals import beat_init
from celery.utils.log import get_logger
from celery.utils.time import humanize_seconds
from kombu.utils.objects import cached_property
from kombu.utils.url import maybe_sanitize_url, url_to_parts
from redis import Redis
from redis.cluster import ClusterNode, RedisCluster
from redis.sentinel import MasterNotFoundError, Sentinel
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception_type,
    stop_after_delay,
    wait_exponential,
)

from .checks import (
    DEFAULT_KEY_EXPIRY_CHECK,
    KEY_EXPIRY_CHECK_MODES,
    KeyExpiryCheckMode,
    check_key_expiry,
)
from .decoder import RedBeatJSONDecoder, RedBeatJSONEncoder, to_timestamp

logger = get_logger('celery.beat')


REDBEAT_REDIS_KEY = "redbeat_redis"
REDBEAT_SENTINEL_KEY = "redbeat_sentinel"


class RetryingConnection:
    """A proxy for the Redis connection that delegates all the calls to
    underlying Redis connection while retrying on connection or time-out error.
    """

    RETRY_MAX_WAIT = 30

    def __init__(self, retry_period: float, wrapped_connection: Redis | RedisCluster) -> None:
        self.wrapped_connection = wrapped_connection
        self.retry_kwargs: dict[str, Any] = dict(
            retry=(
                retry_if_exception_type(redis.exceptions.ConnectionError)
                | retry_if_exception_type(redis.exceptions.TimeoutError)
                | retry_if_exception_type(MasterNotFoundError)
            ),
            reraise=True,
            wait=wait_exponential(multiplier=1, max=self.RETRY_MAX_WAIT),
            before_sleep=self._log_retry_attempt,
        )
        if retry_period >= 0:
            self.retry_kwargs.update(dict(stop=stop_after_delay(retry_period)))

    def __getattr__(self, item: str) -> Any:
        method = getattr(self.wrapped_connection, item)

        # we don't want to deal attributes or properties
        if not callable(method):
            return method

        @retry(**self.retry_kwargs)
        def retrier(*args: Any, **kwargs: Any) -> Any:
            return method(*args, **kwargs)

        return retrier

    @staticmethod
    def _log_retry_attempt(retry_state: RetryCallState) -> None:
        """Log when next reconnection attempt is about to be made."""
        assert retry_state.next_action is not None
        logger.warning(
            'beat: Retrying Redis connection in %s seconds...', retry_state.next_action.sleep
        )


def ensure_conf(app: Celery | None) -> 'RedBeatConfig':
    """
    Ensure for the given app the the redbeat_conf
    attribute is set to an instance of the RedBeatConfig
    class.
    """
    name = 'redbeat_conf'
    app = app_or_default(app)
    try:
        config = getattr(app, name)
    except AttributeError:
        config = RedBeatConfig(app)
        setattr(app, name, config)

    return config


# Options consumed by RedBeat itself, never forwarded to the redis client.
REDBEAT_INTERNAL_OPTIONS = (
    'retry_period',
    'cluster',
    'sentinels',
    'service_name',
    'master_name',
    'sentinel_kwargs',
    'startup_nodes',
)

SENTINEL_SCHEMES = ('redis-sentinel', 'sentinel', 'redis+sentinel')
DEFAULT_SENTINEL_PORT = 26379


def _split_redis_url(url: str) -> list[str]:
    if not url.startswith(SENTINEL_SCHEMES):
        return [url]

    scheme = url.partition('://')[0]
    parts = [part.strip() for part in url.split(';') if part.strip()]
    return [part if '://' in part else f'{scheme}://{part}' for part in parts]


def _sentinel_options_from_url(url: str) -> dict[str, Any]:
    hosts = [url_to_parts(part) for part in _split_redis_url(url)]
    first = hosts[0]
    options = {
        'sentinels': [
            (host.hostname, host.port or DEFAULT_SENTINEL_PORT) for host in hosts if host.hostname
        ],
        'username': first.username,
        'password': first.password,
        'db': int(first.path or 0),
    }
    return {key: value for key, value in options.items() if value}


def get_redis(app: Celery | None = None) -> Any:
    app = app_or_default(app)
    conf = ensure_conf(app)
    redis_options = dict(conf.redbeat_redis_options)
    retry_period = redis_options.pop('retry_period', None)
    if conf.redis_url.startswith(SENTINEL_SCHEMES) and 'sentinels' not in redis_options:
        redis_options = {**_sentinel_options_from_url(conf.redis_url), **redis_options}

    passthrough_options = {
        key: value for key, value in redis_options.items() if key not in REDBEAT_INTERNAL_OPTIONS
    }
    if conf.is_key_in_conf('redbeat_redis_options'):
        # options were addressed to redbeat: pass everything except redbeat's
        # own keys through to the client, which validates its own arguments
        connection_options = passthrough_options
        skipped_options = {}
    else:
        # options inherited from broker_transport_options belong to the broker
        # and are not forwarded to the client, as before 2.4.0; the sentinel
        # and cluster branches below still consume them
        connection_options = {}
        skipped_options = passthrough_options

    if not hasattr(app, REDBEAT_REDIS_KEY) or getattr(app, REDBEAT_REDIS_KEY) is None:
        if conf.redis_use_ssl is None and conf.redis_url.startswith(
            (*SENTINEL_SCHEMES, 'redis-cluster')
        ):
            raise ImproperlyConfigured(
                'Sentinel and redis-cluster:// URLs do not say whether to use TLS; set '
                'redbeat_redis_use_ssl = True to connect with TLS, or False to connect without it'
            )
        ssl_options = conf.redis_use_ssl if isinstance(conf.redis_use_ssl, dict) else {}
        tls = {} if conf.redis_use_ssl in (None, False) else {**ssl_options, 'ssl': True}
        if redis_options.get('cluster', False):
            extras = {"decode_responses": True, **passthrough_options}
            connection: Redis | RedisCluster = RedisCluster.from_url(conf.redis_url, **extras)
        elif conf.redis_url.startswith(SENTINEL_SCHEMES) and 'sentinels' in redis_options:
            connection_kwargs: dict[str, Any] = {
                key: redis_options[key]
                for key in ('socket_timeout', 'username', 'password', 'credential_provider')
                if key in redis_options
            }
            if 'socket_timeout' not in redis_options and redis.VERSION < (8,):
                logger.warning(
                    'beat: No socket_timeout is set for Sentinel, and redis-py before 8.0 has '
                    'no default, so RedBeat can hang if the Redis master freezes; set '
                    'socket_timeout in redbeat_redis_options'
                )
            sentinel_kwargs = {**tls, **(redis_options.get('sentinel_kwargs') or {})}
            if 'socket_timeout' in redis_options:
                sentinel_kwargs.setdefault('socket_timeout', redis_options['socket_timeout'])

            sentinel = Sentinel(
                redis_options['sentinels'],
                db=redis_options.get('db', 0),
                decode_responses=True,
                sentinel_kwargs=sentinel_kwargs,
                **{**connection_kwargs, **tls},
            )
            setattr(app, REDBEAT_SENTINEL_KEY, sentinel)
            service_name = redis_options.get('service_name') or redis_options.get(
                'master_name', 'master'
            )
            # the pool asks sentinel for the master on every reconnect, so
            # one client follows a failover
            connection = sentinel.master_for(service_name, db=redis_options.get('db', 0))
        elif conf.redis_url.startswith('rediss'):
            _log_skipped_broker_options(skipped_options)
            extras = {
                "decode_responses": True,
                'ssl_cert_reqs': ssl.CERT_REQUIRED,
                **ssl_options,
                **connection_options,
            }
            connection = Redis.from_url(conf.redis_url, **extras)
        elif conf.redis_url.startswith('redis-cluster'):
            startup_nodes = redis_options.get('startup_nodes')
            if not startup_nodes:
                url = url_to_parts(conf.redis_url)
                startup_nodes = [{"host": url.hostname or "localhost", "port": url.port or 30001}]
            startup_nodes = [ClusterNode(node["host"], int(node["port"])) for node in startup_nodes]

            extras = {
                **ssl_options,
                **passthrough_options,
                'ssl': bool(tls),
                "decode_responses": True,
            }
            connection = RedisCluster(startup_nodes=startup_nodes, **extras)
        else:
            _log_skipped_broker_options(skipped_options)
            connection_options.update({"decode_responses": True})
            connection = Redis.from_url(conf.redis_url, **connection_options)

        _set_redbeat_connect(app, REDBEAT_REDIS_KEY, connection, retry_period)

    return getattr(app, REDBEAT_REDIS_KEY)


def clear_schedule(app: Celery | None) -> int:
    conf = ensure_conf(app)
    client = get_redis(app)
    statics = {conf.key_prefix + name for name in client.smembers(conf.statics_key)}
    keys = [key for key in client.zrange(conf.schedule_key, 0, -1) if key not in statics]
    if keys:
        with client.pipeline() as pipe:
            # RedisCluster pipelines reject a DEL of more than one key.
            for key in keys:
                pipe.delete(key)
            pipe.zrem(conf.schedule_key, *keys)
            pipe.execute()
    return len(keys)


# Except on a cluster, a batch is one transaction: Redis never stores part of an
# entry, but it also serves no other client until the batch is done.
ENTRIES_PER_BATCH = 500


def save_entries(entries: 'Iterable[RedBeatSchedulerEntry]') -> None:
    """Save many entries of one app in few round trips."""
    _write_in_batches(entries, lambda entry, pipe: entry._queue_save(pipe))


def delete_entries(entries: 'Iterable[RedBeatSchedulerEntry]') -> None:
    """Delete many entries of one app in few round trips."""
    _write_in_batches(entries, lambda entry, pipe: entry._queue_delete(pipe))


def _write_in_batches(
    entries: 'Iterable[RedBeatSchedulerEntry]', queue: Callable[[Any, Any], None]
) -> None:
    entries = list(entries)
    if not entries:
        return
    client = get_redis(entries[0].app)
    pipes = []
    # queue everything first, so that an entry that is not valid JSON stops all writes
    for start in range(0, len(entries), ENTRIES_PER_BATCH):
        pipe = client.pipeline()
        for entry in entries[start : start + ENTRIES_PER_BATCH]:
            queue(entry, pipe)
        pipes.append(pipe)
    for pipe in pipes:
        pipe.execute()


def _log_skipped_broker_options(skipped_options: dict[str, Any]) -> None:
    if skipped_options:
        logger.debug(
            'beat: not forwarding broker_transport_options to redis: %s; '
            'set redbeat_redis_options to pass options to the redis client',
            ', '.join(sorted(skipped_options)),
        )


def _set_redbeat_connect(
    app: Celery,
    connect_name: str,
    connection: Redis | RedisCluster,
    retry_period: float | None,
) -> None:
    if retry_period is None:
        setattr(app, connect_name, connection)
    else:
        setattr(app, connect_name, RetryingConnection(retry_period, connection))


ADD_ENTRY_ERROR = """\

Couldn't add entry %r to redis schedule: %r. Contents: %r
"""

SKIP_ENTRY_ERROR = 'beat: Skipping %s until its hash is fixed or deleted: %r'


class RedBeatConfig:
    def __init__(self, app: Celery | None = None) -> None:
        self.app = app = app_or_default(app)
        self.key_prefix: str = self.either_or('redbeat_key_prefix', 'redbeat:')
        self.schedule_key: str = self.key_prefix + ':schedule'
        self.statics_key: str = self.key_prefix + ':statics'
        self.redis_url = self.either_or('redbeat_redis_url', app.conf['BROKER_URL'])
        if not self.is_key_in_conf('redbeat_redis_url'):
            self._warn_deprecated(
                'RedBeat will stop falling back to broker_url in the first release '
                'after 2027-01-27, set redbeat_redis_url explicitly'
            )
        self.redis_use_ssl: bool | dict[str, Any] | None = self.either_or(
            'redbeat_redis_use_ssl', app.conf['BROKER_USE_SSL'] or None
        )
        if not self.is_key_in_conf('redbeat_redis_use_ssl') and self.redis_use_ssl:
            self._warn_deprecated(
                'RedBeat will stop falling back to broker_use_ssl in the first release '
                'after 2027-01-27, set redbeat_redis_use_ssl explicitly'
            )
        self.redbeat_redis_options: dict[str, Any] = self.either_or(
            'redbeat_redis_options', app.conf['BROKER_TRANSPORT_OPTIONS']
        )
        if not self.is_key_in_conf('redbeat_redis_options') and self.redbeat_redis_options:
            self._warn_deprecated(
                'RedBeat will stop falling back to broker_transport_options in the first '
                'release after 2027-01-27, set redbeat_redis_options explicitly'
            )
        default = self.key_prefix + ':lock'
        uppercase_value = self.app.conf.get('REDBEAT_LOCK_KEY', default)
        self.lock_key: str | Literal[False] | None = self.app.conf.get(
            'redbeat_lock_key', uppercase_value
        )
        if self.lock_key is None:
            self._warn_deprecated(
                'Disabling the lock with redbeat_lock_key = None is deprecated, a later '
                'release will use the default lock instead; set redbeat_lock_key = False'
            )
        if self.lock_key and not self.lock_key.startswith(self.key_prefix):
            self.lock_key = self.key_prefix + self.lock_key
        self.lock_timeout: float | None = self.either_or('redbeat_lock_timeout', None)
        self.key_expiry_check = self._key_expiry_check_mode()

    def _warn_deprecated(self, message: str) -> None:
        # also log it: DeprecationWarning is silenced by default and beat
        # usually runs as a daemon, so the warning alone would go unseen
        warnings.warn(message, DeprecationWarning, stacklevel=3)
        logger.warning(message)

    def _key_expiry_check_mode(self) -> KeyExpiryCheckMode:
        configured = self.either_or('redbeat_key_expiry_check', DEFAULT_KEY_EXPIRY_CHECK)
        try:
            mode = configured.lower()
        except AttributeError:
            mode = None

        if mode not in KEY_EXPIRY_CHECK_MODES:
            message = (
                'Ignoring unknown redbeat_key_expiry_check %r, using %r; '
                'valid values are %s'
                % (
                    configured,
                    DEFAULT_KEY_EXPIRY_CHECK,
                    ', '.join(repr(m) for m in KEY_EXPIRY_CHECK_MODES),
                )
            )
            warnings.warn(message, UserWarning, stacklevel=2)
            logger.warning('beat: %s', message)
            mode = DEFAULT_KEY_EXPIRY_CHECK

        return mode

    @property
    def schedule(self) -> dict[str, Any]:
        return self.app.conf.beat_schedule

    @schedule.setter
    def schedule(self, value: dict[str, Any]) -> None:
        self.app.conf.beat_schedule = value

    def either_or(self, name: str, default: Any = None) -> Any:
        if name == name.upper():
            warnings.warn(
                'Celery v4 installed, but detected Celery v3 '
                'configuration %s (use %s instead).' % (name, name.lower()),
                UserWarning,
            )
        value = self.app.conf.first(name, name.upper())
        return default if value is None else value

    def is_key_in_conf(self, name: str) -> bool:
        return self.either_or(name) is not None


class RedBeatSchedulerEntry(ScheduleEntry):
    _meta = None

    def __init__(
        self,
        name=None,
        task=None,
        schedule=None,
        args=None,
        kwargs=None,
        enabled=True,
        options=None,
        app=None,
        **clsargs,
    ):
        super().__init__(
            name=str(name),
            task=task,
            schedule=schedule,
            args=args,
            kwargs=kwargs,
            options=options,
            app=app_or_default(app),
            **clsargs,
        )
        self.enabled = enabled
        ensure_conf(self.app)

    @property
    def schedule(self):
        return self.__dict__['schedule']

    @schedule.setter
    def schedule(self, value):
        self.__dict__['schedule'] = maybe_schedule(value, app=self.app)

    @staticmethod
    def load_definition(key, app=None, definition=None):
        if definition is None:
            definition = get_redis(app).hget(key, 'definition')

        if not definition:
            raise KeyError(key)

        definition = RedBeatSchedulerEntry.decode_definition(definition)

        return definition

    @staticmethod
    def decode_definition(definition):
        return json.loads(definition, cls=RedBeatJSONDecoder)

    @staticmethod
    def load_meta(key, app=None):
        return RedBeatSchedulerEntry.decode_meta(get_redis(app).hget(key, 'meta'))

    @staticmethod
    def decode_meta(meta, app=None):
        if not meta:
            return {'last_run_at': None}

        return json.loads(meta, cls=RedBeatJSONDecoder)

    @staticmethod
    def generate_key(app: Any, name: str) -> str:
        return ensure_conf(app).key_prefix + name

    @classmethod
    def from_key(cls, key, app=None):
        ensure_conf(app)
        with get_redis(app).pipeline() as pipe:
            pipe.hget(key, 'definition')
            pipe.hget(key, 'meta')
            definition, meta = pipe.execute()

        if not definition:
            raise KeyError(key)

        return cls.from_hash(definition, meta, app=app, key=key)

    @classmethod
    def from_hash(cls, definition, meta, app=None, key=None):
        try:
            definition = cls.decode_definition(definition)
            meta = cls.decode_meta(meta)
            definition.update(meta)

            entry = cls(app=app, **definition)
            # celery.ScheduleEntry sets last_run_at = utcnow(), which is confusing and wrong
            entry.last_run_at = meta['last_run_at']
            if not isinstance(entry.last_run_at, (datetime, type(None))):
                raise TypeError('last_run_at is not a datetime: %r' % entry.last_run_at)
        except Exception as exc:
            raise ValueError('%s has an invalid definition or meta: %r' % (key, exc)) from exc

        return entry

    @classmethod
    def from_name(cls, name, app=None):
        return cls.from_key(cls.generate_key(app, name), app=app)

    @property
    def due_at(self):
        # never run => due now
        if self.last_run_at is None:
            return self._default_now()

        delta = self.schedule.remaining_estimate(self.last_run_at)
        # if no delta, means no more events after the last_run_at.
        if delta is None:
            return None

        # overdue => due now
        if delta.total_seconds() < 0:
            return self._default_now()

        now = self._default_now()
        if now.tzinfo:
            now = now.astimezone(timezone.utc)

        return now + delta

    @property
    def key(self):
        return self.generate_key(app=self.app, name=self.name)

    @property
    def score(self):
        """return UTC based UNIX timestamp"""
        if self.due_at is None:
            # Scores < zero are ignored on each tick.
            return -1
        return to_timestamp(self.due_at)

    @property
    def rank(self):
        return get_redis(self.app).zrank(self.app.redbeat_conf.schedule_key, self.key)

    def _queue_save(self, pipe):
        definition = {
            'name': self.name,
            'task': self.task,
            'args': self.args,
            'kwargs': self.kwargs,
            'options': self.options,
            'schedule': self.schedule,
            'enabled': self.enabled,
        }
        meta = {
            'last_run_at': self.last_run_at,
        }
        pipe.hset(self.key, 'definition', json.dumps(definition, cls=RedBeatJSONEncoder))
        pipe.hsetnx(self.key, 'meta', json.dumps(meta, cls=RedBeatJSONEncoder))
        pipe.zadd(self.app.redbeat_conf.schedule_key, {self.key: self.score})

    def save(self):
        with get_redis(self.app).pipeline() as pipe:
            self._queue_save(pipe)
            pipe.execute()

        return self

    def _queue_delete(self, pipe):
        pipe.zrem(self.app.redbeat_conf.schedule_key, self.key)
        pipe.delete(self.key)

    def delete(self):
        with get_redis(self.app).pipeline() as pipe:
            self._queue_delete(pipe)
            pipe.execute()

    def _next_instance(self, last_run_at=None, only_update_last_run_at=False):
        entry = super()._next_instance(last_run_at=last_run_at)

        if only_update_last_run_at:
            # rollback the update to total_run_count
            entry.total_run_count = self.total_run_count

        entry._save_meta()
        return entry

    __next__ = next = _next_instance

    def reschedule(self, last_run_at=None):
        self.last_run_at = last_run_at or self._default_now()
        self._save_meta()

    def _save_meta(self):
        meta = {
            'last_run_at': self.last_run_at,
            'total_run_count': self.total_run_count,
        }
        with get_redis(self.app).pipeline() as pipe:
            pipe.hset(self.key, 'meta', json.dumps(meta, cls=RedBeatJSONEncoder))
            pipe.zadd(self.app.redbeat_conf.schedule_key, {self.key: self.score})
            pipe.execute()

    def is_due(self):
        if not self.enabled:
            return False, 5.0  # 5 second delay for re-enable.

        return self.schedule.is_due(
            self.last_run_at or datetime(MINYEAR, 1, 2, tzinfo=self.schedule.tz)
        )


class RedBeatScheduler(Scheduler):
    # how often should we sync in schedule information
    # from the backend redis database
    Entry = RedBeatSchedulerEntry

    lock = None
    exit_code = None

    #: The default lock timeout in seconds.
    lock_timeout = DEFAULT_MAX_INTERVAL * 5

    key_expiry_findings = ()

    def __init__(self, app, lock_key=None, lock_timeout=None, **kwargs):
        conf = ensure_conf(app)
        super(RedBeatScheduler, self).__init__(app, **kwargs)

        self.lock_key = lock_key or conf.lock_key
        self.lock_timeout = (
            lock_timeout or conf.lock_timeout or self.max_interval * 5 or self.lock_timeout
        )
        if self.lock_key and self.lock_timeout <= self.max_interval:
            raise ImproperlyConfigured(
                'redbeat_lock_timeout ({}s) must be greater than beat_max_loop_interval ({}s); '
                'beat would lose its lock whenever it sleeps for a full loop interval'.format(
                    self.lock_timeout, self.max_interval
                )
            )
        self.key_expiry_findings = check_key_expiry(get_redis(self.app), conf.key_expiry_check)

    def setup_schedule(self):
        conf = ensure_conf(self.app)
        # cleanup old static schedule entries
        client = get_redis(self.app)
        previous = {key for key in client.smembers(conf.statics_key)}
        removed = previous.difference(conf.schedule.keys())

        if removed:
            for name in removed:
                logger.debug("beat: Removing old static schedule entry '%s'.", name)
            delete_entries(self.Entry(name, app=self.app) for name in removed)
            # last, so that a failed removal is tried again at the next start
            client.srem(conf.statics_key, *removed)

        # setup static schedule entries
        self.install_default_entries(conf.schedule)
        if conf.schedule:
            self.update_from_dict(conf.schedule)

            # keep track of static schedule entries,
            # so we notice when any are removed at next startup
            client.sadd(conf.statics_key, *conf.schedule.keys())

    def update_from_dict(self, dict_):
        client = get_redis(self.app)
        with client.pipeline() as pipe:
            for name in dict_:
                pipe.hmget(self.Entry.generate_key(self.app, name), 'definition', 'meta')
            stored = pipe.execute()

        with client.pipeline() as pipe:
            for (name, entry), (definition, meta) in zip(dict_.items(), stored):
                redis_key = self.Entry.generate_key(self.app, name)
                redis_entry = None
                if definition:
                    try:
                        redis_entry = self.Entry.from_hash(
                            definition, meta, app=self.app, key=redis_key
                        )
                    except ValueError as exc:
                        logger.error(
                            'beat: Storing %s from beat_schedule again: %r', redis_key, exc
                        )
                try:
                    entry = self._maybe_entry(name, entry)
                except Exception as exc:
                    if redis_entry:
                        raise
                    logger.error(ADD_ENTRY_ERROR, name, exc, entry)
                    continue
                if redis_entry:
                    # update definition while preserving last_run_at
                    entry.last_run_at = redis_entry.last_run_at
                try:
                    entry.due_at
                except Exception as exc:
                    logger.error('beat: Ignoring last_run_at stored in %s: %r', redis_key, exc)
                    entry.last_run_at = entry._default_now()
                entry._queue_save(pipe)
                logger.debug("beat: Storing entry: %s", entry)
            pipe.execute()

    def reserve(self, entry):
        new_entry = next(entry)
        return new_entry

    @property
    def schedule(self):
        logger.debug('beat: Selecting tasks')

        conf = ensure_conf(self.app)
        max_due_at = to_timestamp(self.app.now())
        client = get_redis(self.app)

        with client.pipeline() as pipe:
            pipe.zrangebyscore(conf.schedule_key, 0, max_due_at)

            # peek into the next tick to accuratly calculate sleep between ticks
            pipe.zrangebyscore(
                conf.schedule_key,
                '({}'.format(max_due_at),
                max_due_at + self.max_interval,
                start=0,
                num=1,
            )
            due_tasks, maybe_due = pipe.execute()

        logger.debug('beat: Loading %d tasks', len(due_tasks) + len(maybe_due))
        d = {}
        for key in due_tasks + maybe_due:
            try:
                entry = self.Entry.from_key(key, app=self.app)
            except KeyError:
                logger.error(
                    'beat: Failed to load %s, removing; its hash is gone, which usually '
                    'means Redis evicted or expired it',
                    key,
                )
                client.zrem(conf.schedule_key, key)
                continue
            except ValueError as exc:
                logger.error(SKIP_ENTRY_ERROR, key, exc)
                continue

            d[entry.name] = entry

        return d

    def maybe_due(self, entry, **kwargs):
        try:
            is_due, next_time_to_run = entry.is_due()
        except Exception as exc:
            logger.error(SKIP_ENTRY_ERROR, entry.key, exc)
            return None

        if is_due:
            logger.info('Scheduler: Sending due task %s (%s)', entry.name, entry.task)
            try:
                result = self.apply_async(entry, **kwargs)
            except Exception as exc:
                logger.exception('Scheduler: Message Error: %s', exc)
            else:
                if result and hasattr(result, 'id'):
                    logger.debug('Scheduler: %s sent. id->%s', entry.task, result.id)
                else:
                    logger.debug('Scheduler: %s sent.', entry.task)
        return next_time_to_run

    def tick(self, min=min, **kwargs):
        if self.lock_key:
            logger.debug('beat: Extending lock...')
            try:
                self.lock.extend(int(self.lock_timeout), replace_ttl=True)
            except redis.exceptions.LockNotOwnedError:
                logger.error(
                    'beat: Lost lock %s to another beat; exiting. Restart this beat to run '
                    'it as a standby',
                    self.lock_key,
                )
                self.exit_code = 1
                raise SystemExit(self.exit_code)

        remaining_times = []
        try:
            for entry in self.schedule.values():
                next_time_to_run = self.maybe_due(entry, **self._maybe_due_kwargs)
                if next_time_to_run:
                    remaining_times.append(next_time_to_run)
        except RuntimeError:
            logger.debug('beat: RuntimeError', exc_info=True)

        return min(remaining_times + [self.max_interval])

    def close(self):
        if self.lock:
            logger.info('beat: Releasing lock')
            if self.lock.owned():
                self.lock.release()
            self.lock = None
        super().close()
        if self.exit_code is not None:
            raise SystemExit(self.exit_code)

    @property
    def info(self):
        redis_urls = _split_redis_url(ensure_conf(self.app).redis_url)
        info = ['       . redis -> {}'.format(';'.join(map(maybe_sanitize_url, redis_urls)))]
        if self.lock_key:
            info.append(
                '       . lock -> `{}` {} ({}s), {}s margin over the {}s loop interval'.format(
                    self.lock_key,
                    humanize_seconds(self.lock_timeout),
                    self.lock_timeout,
                    self.lock_timeout - self.max_interval,
                    self.max_interval,
                )
            )
        for finding in self.key_expiry_findings:
            info.append('       . WARNING -> {}'.format(finding))
        return '\n'.join(info)

    @cached_property
    def _maybe_due_kwargs(self):
        """handle rename of publisher to producer"""
        return {'producer': self.producer}


@beat_init.connect
def acquire_distributed_beat_lock(sender=None, **kwargs):
    """
    Attempt to acquire lock on startup

    Celery logs and swallows any Exception raised here, then starts ticking
    """
    scheduler = sender.scheduler
    if not isinstance(scheduler, RedBeatScheduler):
        logger.warning(
            'beat: redbeat is imported but beat runs %s; start beat with '
            '-S redbeat.RedBeatScheduler to use RedBeat',
            type(scheduler).__name__,
        )
        return
    if not scheduler.lock_key:
        return

    logger.debug('beat: Acquiring lock...')
    try:
        redis_client = get_redis(scheduler.app)
        lock = redis_client.lock(
            scheduler.lock_key,
            timeout=scheduler.lock_timeout,
            sleep=scheduler.max_interval,
        )
        lock.acquire()
    except Exception as exc:
        logger.error(
            'beat: Could not acquire lock %s: %s: %s; exiting. Restart this beat to try again',
            scheduler.lock_key,
            type(exc).__name__,
            exc,
        )
        scheduler.exit_code = 1
        sender.stop()
        return
    logger.info('beat: Acquired lock')
    scheduler.lock = lock
