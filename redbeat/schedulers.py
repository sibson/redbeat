# Licensed under the Apache License, Version 2.0 (the 'License'); you may not
# use this file except in compliance with the License. You may obtain a copy
# of the License at http://www.apache.org/licenses/LICENSE-2.0
# Copyright 2015 Marc Sibson


import json
import ssl
import warnings
from datetime import MINYEAR, datetime, timezone
from typing import Any

import redis.exceptions
from celery.app import app_or_default
from celery.beat import DEFAULT_MAX_INTERVAL, ScheduleEntry, Scheduler
from celery.exceptions import ImproperlyConfigured
from celery.schedules import maybe_schedule
from celery.signals import beat_init
from celery.utils.log import get_logger
from celery.utils.time import humanize_seconds
from kombu.exceptions import OperationalError
from kombu.utils.url import maybe_sanitize_url, url_to_parts
from redis import Redis
from redis.sentinel import MasterNotFoundError, Sentinel
from tenacity import retry, retry_if_exception_type, stop_after_delay, wait_exponential

from .checks import DEFAULT_KEY_EXPIRY_CHECK, KEY_EXPIRY_CHECK_MODES, check_key_expiry
from .decoder import RedBeatJSONDecoder, RedBeatJSONEncoder, to_timestamp

logger = get_logger('celery.beat')


REDBEAT_REDIS_KEY = "redbeat_redis"
REDBEAT_SENTINEL_KEY = "redbeat_sentinel"


class RetryingConnection:
    """A proxy for the Redis connection that delegates all the calls to
    underlying Redis connection while retrying on connection or time-out error.
    """

    RETRY_MAX_WAIT = 30

    def __init__(self, retry_period, wrapped_connection):
        self.wrapped_connection = wrapped_connection
        self.retry_kwargs = dict(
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

    def __getattr__(self, item):
        method = getattr(self.wrapped_connection, item)

        # we don't want to deal attributes or properties
        if not callable(method):
            return method

        @retry(**self.retry_kwargs)
        def retrier(*args, **kwargs):
            return method(*args, **kwargs)

        return retrier

    @staticmethod
    def _log_retry_attempt(retry_state):
        """Log when next reconnection attempt is about to be made."""
        logger.warning(
            'beat: Retrying Redis connection in %s seconds...', retry_state.next_action.sleep
        )


def ensure_conf(app):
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

CELERY_SENTINEL_SCHEMES = ('sentinel://', 'redis+sentinel://')
DEFAULT_SENTINEL_PORT = 26379


def _sentinel_options_from_url(url):
    parts = [url_to_parts(part.strip()) for part in url.split(';') if part.strip()]
    sentinels = [
        (part.hostname, part.port or DEFAULT_SENTINEL_PORT) for part in parts if part.hostname
    ]
    if not sentinels:
        return {}

    first = parts[0]
    options = {'sentinels': sentinels}
    if first.username:
        options['username'] = first.username
    if first.password:
        options['password'] = first.password
    if first.path:
        options['db'] = int(first.path)
    return options


def _sanitize_redis_url(url):
    if not url.startswith(CELERY_SENTINEL_SCHEMES):
        return maybe_sanitize_url(url)

    scheme = url.partition('://')[0]
    parts = [part.strip() for part in url.split(';') if part.strip()]
    return ';'.join(
        maybe_sanitize_url(part if '://' in part else f'{scheme}://{part}') for part in parts
    )


def get_redis(app=None):
    app = app_or_default(app)
    conf = ensure_conf(app)
    redis_options = dict(conf.redbeat_redis_options)
    retry_period = redis_options.pop('retry_period', None)
    if conf.redis_url.startswith(CELERY_SENTINEL_SCHEMES) and 'sentinels' not in redis_options:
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
        if redis_options.get('cluster', False):
            from redis.cluster import RedisCluster

            extras = {"decode_responses": True, **passthrough_options}
            connection = RedisCluster.from_url(conf.redis_url, **extras)
        elif (
            conf.redis_url.startswith(('redis-sentinel',) + CELERY_SENTINEL_SCHEMES)
            and 'sentinels' in redis_options
        ):
            connection_kwargs = {}
            if isinstance(conf.redis_use_ssl, dict):
                connection_kwargs['ssl'] = True
                connection_kwargs.update(conf.redis_use_ssl)

            username = redis_options.get('username')
            if username is not None:
                connection_kwargs['username'] = username

            sentinel = Sentinel(
                redis_options['sentinels'],
                socket_timeout=redis_options.get('socket_timeout'),
                password=redis_options.get('password'),
                db=redis_options.get('db', 0),
                decode_responses=True,
                sentinel_kwargs=redis_options.get('sentinel_kwargs'),
                credential_provider=redis_options.get('credential_provider'),
                **connection_kwargs,
            )
            setattr(app, REDBEAT_SENTINEL_KEY, sentinel)
            connection = None
        elif conf.redis_url.startswith('rediss'):
            _log_skipped_broker_options(skipped_options)
            ssl_options = {'ssl_cert_reqs': ssl.CERT_REQUIRED}
            if isinstance(conf.redis_use_ssl, dict):
                ssl_options.update(conf.redis_use_ssl)
            extras = {"decode_responses": True, **ssl_options, **connection_options}
            connection = Redis.from_url(conf.redis_url, **extras)
        elif conf.redis_url.startswith('redis-cluster'):
            from redis.cluster import ClusterNode, RedisCluster

            startup_nodes = redis_options.get('startup_nodes') or [
                {"host": "localhost", "port": 30001}
            ]
            startup_nodes = [ClusterNode(node["host"], int(node["port"])) for node in startup_nodes]

            passthrough_options.update({"decode_responses": True})
            connection = RedisCluster(startup_nodes=startup_nodes, **passthrough_options)
        else:
            _log_skipped_broker_options(skipped_options)
            connection_options.update({"decode_responses": True})
            connection = Redis.from_url(conf.redis_url, **connection_options)

        if connection:
            _set_redbeat_connect(app, REDBEAT_REDIS_KEY, connection, retry_period)

    if hasattr(app, REDBEAT_SENTINEL_KEY) and isinstance(
        getattr(app, REDBEAT_SENTINEL_KEY), Sentinel
    ):
        sentinel = getattr(app, REDBEAT_SENTINEL_KEY)
        service_name = redis_options.get('service_name') or redis_options.get(
            'master_name', 'master'
        )
        connection = sentinel.master_for(service_name, db=redis_options.get('db', 0))
        _set_redbeat_connect(app, REDBEAT_REDIS_KEY, connection, retry_period)

    return getattr(app, REDBEAT_REDIS_KEY)


def clear_schedule(app):
    conf = ensure_conf(app)
    client = get_redis(app)
    statics = {conf.key_prefix + name for name in client.smembers(conf.statics_key)}
    keys = [key for key in client.zrange(conf.schedule_key, 0, -1) if key not in statics]
    if keys:
        with client.pipeline() as pipe:
            for key in keys:
                pipe.delete(key)
            pipe.zrem(conf.schedule_key, *keys)
            pipe.execute()
    return len(keys)


def _log_skipped_broker_options(skipped_options):
    if skipped_options:
        logger.debug(
            'beat: not forwarding broker_transport_options to redis: %s; '
            'set redbeat_redis_options to pass options to the redis client',
            ', '.join(sorted(skipped_options)),
        )


def _set_redbeat_connect(app, connect_name, connection, retry_period):
    if retry_period is None:
        setattr(app, connect_name, connection)
    else:
        setattr(app, connect_name, RetryingConnection(retry_period, connection))


ADD_ENTRY_ERROR = """\

Couldn't add entry %r to redis schedule: %r. Contents: %r
"""


class RedBeatConfig:
    def __init__(self, app=None):
        self.app = app_or_default(app)
        self.key_prefix = self.either_or('redbeat_key_prefix', 'redbeat:')
        self.schedule_key = self.key_prefix + ':schedule'
        self.statics_key = self.key_prefix + ':statics'
        self.redis_url = self.either_or('redbeat_redis_url', app.conf['BROKER_URL'])
        if not self.is_key_in_conf('redbeat_redis_url'):
            # also log it: DeprecationWarning is silenced by default and beat
            # usually runs as a daemon, so the warning alone would go unseen
            message = (
                'RedBeat will stop falling back to broker_url in the first release '
                'after 2027-01-27, set redbeat_redis_url explicitly'
            )
            warnings.warn(message, DeprecationWarning, stacklevel=2)
            logger.warning(message)
        self.redis_use_ssl = self.either_or('redbeat_redis_use_ssl', app.conf['BROKER_USE_SSL'])
        self.redbeat_redis_options = self.either_or(
            'redbeat_redis_options', app.conf['BROKER_TRANSPORT_OPTIONS']
        )
        if not self.is_key_in_conf('redbeat_redis_options') and self.redbeat_redis_options:
            message = (
                'RedBeat will stop falling back to broker_transport_options in the first '
                'release after 2027-01-27, set redbeat_redis_options explicitly'
            )
            warnings.warn(message, DeprecationWarning, stacklevel=2)
            logger.warning(message)
        self.lock_key = self.either_or('redbeat_lock_key', self.key_prefix + ':lock')
        if self.lock_key and not self.lock_key.startswith(self.key_prefix):
            self.lock_key = self.key_prefix + self.lock_key
        self.lock_timeout = self.either_or('redbeat_lock_timeout', None)
        self.key_expiry_check = self._key_expiry_check_mode()

    def _key_expiry_check_mode(self):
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
    def schedule(self):
        return self.app.conf.beat_schedule

    @schedule.setter
    def schedule(self, value):
        self.app.conf.beat_schedule = value

    def either_or(self, name, default=None):
        if name == name.upper():
            warnings.warn(
                'Celery v4 installed, but detected Celery v3 '
                'configuration %s (use %s instead).' % (name, name.lower()),
                UserWarning,
            )
        if self.is_key_in_conf(name):
            return self.app.conf.first(name, name.upper())
        else:
            return self.app.conf.first(name, name.upper()) or default

    def is_key_in_conf(self, name):
        names = {name.upper()}
        namespace = getattr(self.app, 'namespace', None)
        if namespace:
            # config_from_object(namespace=...) keeps the prefixed names in app.conf.keys()
            names.add(f'{namespace}_{name}'.upper())
        return any(key.upper() in names for key in self.app.conf.keys())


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
        **clsargs,
    ):
        super().__init__(
            name=str(name),
            task=task,
            schedule=schedule,
            args=args,
            kwargs=kwargs,
            options=options,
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

        definition = cls.decode_definition(definition)
        meta = cls.decode_meta(meta)
        definition.update(meta)

        entry = cls(app=app, **definition)
        # celery.ScheduleEntry sets last_run_at = utcnow(), which is confusing and wrong
        entry.last_run_at = meta['last_run_at']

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

    def save(self):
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
        with get_redis(self.app).pipeline() as pipe:
            pipe.hset(self.key, 'definition', json.dumps(definition, cls=RedBeatJSONEncoder))
            pipe.hsetnx(self.key, 'meta', json.dumps(meta, cls=RedBeatJSONEncoder))
            pipe.zadd(self.app.redbeat_conf.schedule_key, {self.key: self.score})
            pipe.execute()

        return self

    def delete(self):
        with get_redis(self.app).pipeline() as pipe:
            pipe.zrem(self.app.redbeat_conf.schedule_key, self.key)
            pipe.delete(self.key)
            pipe.execute()

    def _next_instance(self, last_run_at=None, only_update_last_run_at=False):
        entry = super()._next_instance(last_run_at=last_run_at)

        if only_update_last_run_at:
            # rollback the update to total_run_count
            entry.total_run_count = self.total_run_count

        meta = {
            'last_run_at': entry.last_run_at,
            'total_run_count': entry.total_run_count,
        }

        with get_redis(self.app).pipeline() as pipe:
            pipe.hset(self.key, 'meta', json.dumps(meta, cls=RedBeatJSONEncoder))
            pipe.zadd(self.app.redbeat_conf.schedule_key, {entry.key: entry.score})
            pipe.execute()

        return entry

    __next__ = next = _next_instance

    def reschedule(self, last_run_at=None):
        self.last_run_at = last_run_at or self._default_now()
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
        ensure_conf(app)  # set app.redbeat_conf
        super(RedBeatScheduler, self).__init__(app, **kwargs)

        self.lock_key = lock_key or app.redbeat_conf.lock_key
        self.lock_timeout = (
            lock_timeout
            or app.redbeat_conf.lock_timeout
            or self.max_interval * 5
            or self.lock_timeout
        )
        if self.lock_key and self.lock_timeout <= self.max_interval:
            raise ImproperlyConfigured(
                'redbeat_lock_timeout ({}s) must be greater than beat_max_loop_interval ({}s); '
                'beat would lose its lock whenever it sleeps for a full loop interval'.format(
                    self.lock_timeout, self.max_interval
                )
            )
        self.key_expiry_findings = check_key_expiry(
            get_redis(self.app), app.redbeat_conf.key_expiry_check
        )

    def setup_schedule(self):
        # cleanup old static schedule entries
        client = get_redis(self.app)
        previous = {key for key in client.smembers(self.app.redbeat_conf.statics_key)}
        removed = previous.difference(self.app.redbeat_conf.schedule.keys())

        for name in removed:
            logger.debug("beat: Removing old static schedule entry '%s'.", name)
            with client.pipeline() as pipe:
                RedBeatSchedulerEntry(name, app=self.app).delete()
                pipe.srem(self.app.redbeat_conf.statics_key, name)
                pipe.execute()

        # setup static schedule entries
        self.install_default_entries(self.app.redbeat_conf.schedule)
        if self.app.redbeat_conf.schedule:
            self.update_from_dict(self.app.redbeat_conf.schedule)

            # keep track of static schedule entries,
            # so we notice when any are removed at next startup
            client.sadd(self.app.redbeat_conf.statics_key, *self.app.redbeat_conf.schedule.keys())

    def update_from_dict(self, dict_):
        for name, entry in dict_.items():
            redis_key = self.Entry.generate_key(self.app, name)

            try:
                redis_entry = self.Entry.from_key(redis_key, app=self.app)
                entry = self._maybe_entry(name, entry)
                entry.last_run_at = (
                    redis_entry.last_run_at
                )  # update definition while preserving last_run_at
            except KeyError:
                try:
                    entry = self._maybe_entry(name, entry)
                except Exception as exc:
                    logger.error(ADD_ENTRY_ERROR, name, exc, entry)
                    continue
            entry.save()  # store into redis
            logger.debug("beat: Stored entry: %s", entry)

    def reserve(self, entry):
        new_entry = next(entry)
        return new_entry

    @property
    def schedule(self):
        logger.debug('beat: Selecting tasks')

        max_due_at = to_timestamp(self.app.now())
        client = get_redis(self.app)

        with client.pipeline() as pipe:
            pipe.zrangebyscore(self.app.redbeat_conf.schedule_key, 0, max_due_at)

            # peek into the next tick to accuratly calculate sleep between ticks
            pipe.zrangebyscore(
                self.app.redbeat_conf.schedule_key,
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
                client.zrem(self.app.redbeat_conf.schedule_key, key)
                continue

            d[entry.name] = entry

        return d

    def maybe_due(self, entry, **kwargs):
        is_due, next_time_to_run = entry.is_due()

        if is_due:
            logger.info('Scheduler: Sending due task %s (%s)', entry.name, entry.task)
            try:
                result = self.apply_async(entry, **kwargs)
            except Exception as exc:
                logger.exception('Scheduler: Message Error: %s', exc)
                # celery caches producer/connection for the life of the process,
                # so a dead connection never heals unless we drop it
                if self._is_connection_error(exc):
                    self._discard_connection()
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
                try:
                    due_kwargs = self._maybe_due_kwargs
                except Exception as exc:
                    # resolving .producer reconnects, which can raise if the
                    # broker is still down; must not stall lock renewal
                    logger.exception('Scheduler: Reconnect Error: %s', exc)
                    if self._is_connection_error(exc):
                        self._discard_connection()
                        continue
                    raise

                next_time_to_run = self.maybe_due(entry, **due_kwargs)
                if next_time_to_run:
                    remaining_times.append(next_time_to_run)
        except RuntimeError:
            logger.debug('beat: RuntimeError', exc_info=True)

        return min(remaining_times + [self.max_interval])

    def _is_connection_error(self, exc):
        """Is exc (or the error it wraps) a broker connection failure?

        apply_async wraps every exception in SchedulingError, so unwrap it --
        a bad task payload must not tear down a healthy connection.
        """
        candidates = (exc, exc.__cause__, exc.__context__)
        errors = (OperationalError,)
        connection = self.__dict__.get('connection')
        if connection is not None:
            errors += tuple(connection.connection_errors) + tuple(connection.channel_errors)
        return any(isinstance(candidate, errors) for candidate in candidates if candidate)

    def _discard_connection(self):
        """Drop the cached producer/connection so the next tick reconnects.

        kombu.Connection has no __del__, so release before popping or the
        socket leaks.
        """
        connection = self.__dict__.pop('connection', None)
        if connection is not None:
            try:
                connection.release()
            except Exception:
                logger.debug('beat: error releasing stale connection', exc_info=True)
        self.__dict__.pop('producer', None)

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
        info = ['       . redis -> {}'.format(_sanitize_redis_url(self.app.redbeat_conf.redis_url))]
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

    @property
    def _maybe_due_kwargs(self):
        """handle rename of publisher to producer"""
        return {'producer': self.producer}


@beat_init.connect
def acquire_distributed_beat_lock(sender=None, **kwargs):
    """
    Attempt to acquire lock on startup

    Celery will squash any exceptions raised here. If one is raised
    scheduler.lock will be None while scheduler.lock_key is set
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
    redis_client = get_redis(scheduler.app)

    lock = redis_client.lock(
        scheduler.lock_key,
        timeout=scheduler.lock_timeout,
        sleep=scheduler.max_interval,
    )
    lock.acquire()
    logger.info('beat: Acquired lock')
    scheduler.lock = lock
