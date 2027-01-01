import json
import ssl
import threading
import time
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from unittest import mock
from unittest.mock import MagicMock, Mock, patch

import pytz
from celery.beat import DEFAULT_MAX_INTERVAL, Service
from celery.exceptions import ImproperlyConfigured
from celery.schedules import crontab, schedstate, schedule
from celery.utils.time import maybe_timedelta
from redis import CredentialProvider
from redis.cluster import ClusterNode
from redis.connection import Connection, SSLConnection
from redis.exceptions import ConnectionError
from redis.sentinel import SentinelManagedConnection, SentinelManagedSSLConnection

from redbeat import RedBeatScheduler
from redbeat.schedulers import (
    RedBeatConfig,
    RedBeatSchedulerEntry,
    RetryingConnection,
    acquire_distributed_beat_lock,
    clear_schedule,
    ensure_conf,
    get_redis,
)
from tests.basecase import AppCase, RedBeatCase


class mocked_schedule(schedule):
    def __init__(self, remaining):
        self._remaining = maybe_timedelta(remaining)
        self.run_every = timedelta(seconds=1)
        self.nowfun = datetime.utcnow

    def remaining_estimate(self, last_run_at):
        return self._remaining


class mocked_expired_schedule(schedule):
    def __init__(self):
        self.nowfun = datetime.utcnow
        self.run_every = Mock()
        self.run_every.total_seconds.return_value = 1

    def remaining_estimate(self, last_run_at):
        return None

    def is_due(self, last_run_at):
        return schedstate(False, None)


due_now = mocked_schedule(0)
due_next = mocked_schedule(1)


class RedBeatSchedulerTestBase(RedBeatCase):
    def setUp(self):
        super().setUp()
        self.s = RedBeatScheduler(app=self.app)
        self.due_later = mocked_schedule(self.s.max_interval * 10)
        self.send_task = patch.object(self.s, 'send_task')
        self.send_task.start()

    def tearDown(self):
        self.send_task.stop()


class test_RedBeatScheduler_schedule(RedBeatSchedulerTestBase):
    def test_empty_schedule(self):
        self.assertEqual(self.s.schedule, {})

    def test_schedule_includes_current_and_next(self):
        # scores are whole seconds: a 1s delay can come due if the clock ticks over mid-test
        due_soon = mocked_schedule(self.s.max_interval / 2)
        due = self.create_entry(name='due', s=due_now).save()
        up_next = self.create_entry(name='up_next', s=due_soon).save()
        up_next2 = self.create_entry(name='up_next2', s=due_soon).save()
        later = self.create_entry(name='later', s=self.due_later).save()

        schedule = self.s.schedule

        self.assertEqual(len(schedule), 2)

        self.assertIn(due.name, schedule)
        self.assertEqual(due.key, schedule[due.name].key)

        self.assertIn(up_next.name, schedule)
        self.assertEqual(up_next.key, schedule[up_next.name].key)

        self.assertNotIn(up_next2.name, schedule)
        self.assertNotIn(later.name, schedule)

    def test_stored_entries_are_listable_via_the_schedule_key(self):
        # the recipe documented in docs/tasks.md: .schedule is a due-window
        # query, walking the sorted set is how you enumerate every entry
        due = self.create_entry(name='due', s=due_now).save()
        later = self.create_entry(name='later', s=self.due_later).save()

        self.assertNotIn(later.name, self.s.schedule)

        conf = ensure_conf(self.app)
        keys = get_redis(self.app).zrange(conf.schedule_key, 0, -1)
        entries = [RedBeatSchedulerEntry.from_key(key, app=self.app) for key in keys]

        self.assertEqual(sorted(e.name for e in entries), [due.name, later.name])

    def test_clear_schedule_removes_dynamic_entries(self):
        for name in ('a', 'b', 'c'):
            self.create_entry(name=name, s=self.due_later).save()
        conf = ensure_conf(self.app)
        client = get_redis(self.app)

        removed = clear_schedule(self.app)

        self.assertEqual(removed, 3)
        self.assertEqual(client.zrange(conf.schedule_key, 0, -1), [])
        for name in ('a', 'b', 'c'):
            self.assertFalse(client.exists(RedBeatSchedulerEntry.generate_key(self.app, name)))

    def test_clear_schedule_keeps_static_entries_and_their_history(self):
        conf = ensure_conf(self.app)
        client = get_redis(self.app)
        conf.schedule = {'static': {'task': 'test', 'schedule': mocked_schedule(42)}}
        self.s.setup_schedule()
        static_key = RedBeatSchedulerEntry.generate_key(self.app, 'static')
        ran = RedBeatSchedulerEntry.from_key(static_key, app=self.app).next()
        self.create_entry(name='dynamic', s=self.due_later).save()

        removed = clear_schedule(self.app)

        self.assertEqual(removed, 1)
        self.assertEqual(client.zrange(conf.schedule_key, 0, -1), [static_key])
        self.assertEqual(client.smembers(conf.statics_key), {'static'})
        kept = RedBeatSchedulerEntry.from_key(static_key, app=self.app)
        self.assertEqual(kept.last_run_at, ran.last_run_at)
        self.assertEqual(kept.total_run_count, 1)

    def test_clear_schedule_leaves_the_lock(self):
        conf = ensure_conf(self.app)
        client = get_redis(self.app)
        client.set(conf.lock_key, 'token')
        self.create_entry(name='dynamic', s=self.due_later).save()

        clear_schedule(self.app)

        self.assertEqual(client.get(conf.lock_key), 'token')

    def test_clear_schedule_on_an_empty_schedule(self):
        self.assertEqual(clear_schedule(self.app), 0)

    def test_missing_hash_for_zset_member_logs_error_and_is_removed(self):
        # simulate Redis evicting the hash while the zset member survives
        due = self.create_entry(name='due', s=due_now).save()
        conf = ensure_conf(self.app)
        get_redis(self.app).delete(due.key)

        with self.assertLogs('celery.beat', level='ERROR') as cm:
            schedule = self.s.schedule

        self.assertNotIn(due.name, schedule)
        self.assertTrue(any('Failed to load' in message for message in cm.output))

        remaining = get_redis(self.app).zrange(conf.schedule_key, 0, -1)
        self.assertNotIn(due.key, remaining)

    def test_entry_is_loadable_by_generated_key(self):
        entry = self.create_entry(name='findme', s=due_now).save()

        key = RedBeatSchedulerEntry.generate_key(self.app, 'findme')
        self.assertEqual(RedBeatSchedulerEntry.from_key(key, app=self.app).key, entry.key)

        with self.assertRaises(KeyError):
            RedBeatSchedulerEntry.from_key(
                RedBeatSchedulerEntry.generate_key(self.app, 'nosuchtask'), app=self.app
            )


class test_invalid_hash(RedBeatSchedulerTestBase):
    interval = {'__type__': 'interval', 'every': 5, 'relative': False}

    def setUp(self):
        super().setUp()
        self.s.lock_key = None
        self.client = get_redis(self.app)
        self.schedule_key = ensure_conf(self.app).schedule_key

    def store(self, meta='{"last_run_at": null}', **fields):
        definition = {'name': 'bad', 'task': 'tasks.bad', 'schedule': self.interval, **fields}
        return self.store_raw(json.dumps(definition), meta)

    def store_raw(self, definition, meta='{"last_run_at": null}'):
        self.client.flushdb()
        key = RedBeatSchedulerEntry.generate_key(self.app, 'bad')
        self.client.hset(key, mapping={'definition': definition, 'meta': meta})
        self.client.zadd(self.schedule_key, {key: 0})
        return key

    def assert_skipped_and_kept(self, key):
        stored = self.client.hgetall(key)
        overdue = self.app.now() - timedelta(hours=1)
        good = self.create_entry(name='good', run_every=60, last_run_at=overdue).save()

        with patch.object(self.s, 'send_task') as send_task:
            with self.assertLogs('celery.beat', level='ERROR') as cm:
                self.s.tick()

        self.assertEqual([r.args[0] for r in cm.records], [key])
        self.assertEqual([call.args[0] for call in send_task.call_args_list], [good.task])
        self.assertEqual(self.client.hgetall(key), stored)
        self.assertEqual(self.client.zscore(self.schedule_key, key), 0)

    def test_invalid_json_is_skipped_and_kept(self):
        for definition in ['{not json', '[]', '[' * 200000]:
            with self.subTest(definition[:9]):
                self.assert_skipped_and_kept(self.store_raw(definition))

    def test_invalid_definition_is_skipped_and_kept(self):
        for fields in [
            {'colour': 'red'},
            {'args': [{'__type__': 'datetime', 'year': 10**30, 'month': 1, 'day': 1}]},
            {'schedule': {'__type__': 'interval', 'every': 5}},
            {'schedule': {'__type__': 'crontab', 'minute': 'x'}},
            {'schedule': {'__type__': 'rrule', 'freq': 'OFTEN'}},
            {'schedule': {**self.interval, 'every': '5'}},
            {'schedule': None},
        ]:
            with self.subTest(fields):
                self.assert_skipped_and_kept(self.store(**fields))

    def test_invalid_meta_is_skipped_and_kept(self):
        for meta in ['{not json', '{"last_run_at": "2026-01-01T00:00:00Z"}']:
            with self.subTest(meta):
                self.assert_skipped_and_kept(self.store(meta=meta))

    def test_unknown_time_zone_is_skipped_and_kept(self):
        when = {'__type__': 'datetime', 'year': 2026, 'month': 1, 'day': 1, 'timezone': 'No/Zone'}

        self.assert_skipped_and_kept(self.store(meta=json.dumps({'last_run_at': when})))

    def test_redis_error_while_loading_is_raised(self):
        key = self.store()

        with patch('redis.client.Pipeline.execute', side_effect=[([key], []), ConnectionError]):
            with self.assertRaises(ConnectionError):
                self.s.tick()

    def update_static_entry(self, when=60):
        with self.assertLogs('celery.beat', level='ERROR'):
            self.s.update_from_dict({'bad': {'task': 'tasks.fixed', 'schedule': when}})

    def test_invalid_definition_is_replaced_from_beat_schedule(self):
        key = self.store_raw('{not json')

        self.update_static_entry()

        self.assertEqual(RedBeatSchedulerEntry.from_key(key, app=self.app).task, 'tasks.fixed')

    def test_redis_error_while_storing_a_static_entry_is_raised(self):
        self.store_raw('{not json')

        with patch.object(self.s.Entry, 'save', side_effect=[ConnectionError, None]):
            with self.assertRaises(ConnectionError):
                self.update_static_entry()

    def test_invalid_meta_of_a_static_entry_is_kept(self):
        last_day = {'__type__': 'datetime', 'year': 9999, 'month': 12, 'day': 31, 'hour': 23}
        for last_run_at, when in [
            ('2026-01-01T00:00:00Z', 60),
            (last_day, 86400),
            (last_day, crontab(0, 0, day_of_month='1')),
        ]:
            with self.subTest(last_run_at=last_run_at, when=when):
                meta = json.dumps({'last_run_at': last_run_at})
                key = self.store(meta=meta)

                self.update_static_entry(when)

                self.assertEqual(self.client.hget(key, 'meta'), meta)
                self.assertIn('tasks.fixed', self.client.hget(key, 'definition'))


class test_RedBeatScheduler_tick(RedBeatSchedulerTestBase):
    def setUp(self):
        super().setUp()
        self.s.lock_key = None

    def test_empty(self):
        with patch.object(self.s, 'send_task') as send_task:
            sleep = self.s.tick()
            self.assertFalse(send_task.called)

        self.assertEqual(sleep, self.s.max_interval)

    def assert_sent(self, send_task, entry):
        args, kwargs = send_task.call_args
        self.assertEqual(args, (entry.task, entry.args, entry.kwargs))
        self.assertIs(kwargs['producer'], self.s.producer)

    def save_overdue(self, count):
        hour_ago = self.app.now() - timedelta(hours=1)
        return [
            self.create_entry(name=f'due-{i}', last_run_at=hour_ago).save() for i in range(count)
        ]

    def test_send_threads_send_at_the_same_time(self):
        self.app.redbeat_conf.send_threads = 3
        entries = self.save_overdue(6)
        others = threading.Barrier(3, timeout=5)

        with patch.object(self.s, 'send_task', side_effect=lambda *a, **k: others.wait()) as send:
            sleep = self.s.tick()

        self.assertEqual(send.call_count, 6)
        # one producer is one connection, which threads cannot share
        self.assertEqual({call.kwargs['producer'] for call in send.call_args_list}, {None})
        for entry in entries:
            loaded = RedBeatSchedulerEntry.from_key(entry.key, app=self.app)
            self.assertEqual(loaded.total_run_count, 1)
        self.assertLessEqual(sleep, self.s.max_interval)

    def test_one_failed_send_in_a_thread_does_not_stop_the_others(self):
        self.app.redbeat_conf.send_threads = 2
        self.save_overdue(3)

        with patch.object(self.s, 'send_task', side_effect=[OSError, None, None]) as send_task:
            with self.assertLogs('celery.beat', level='ERROR'):
                self.s.tick()

        self.assertEqual(send_task.call_count, 3)

    def test_due_next_never_run(self):
        self.create_entry(name='next', s=due_next).save()

        with patch.object(self.s, 'send_task') as send_task:
            sleep = self.s.tick()
            self.assertFalse(send_task.called)

        self.assertLess(sleep, 1.0)

    def test_due_next_just_ran(self):
        e = self.create_entry(name='next', s=due_next)
        e.save().reschedule()

        with patch.object(self.s, 'send_task') as send_task:
            sleep = self.s.tick()
            self.assertFalse(send_task.called)
        self.assertLess(0.8, sleep)
        self.assertLess(sleep, 1.0)

    @unittest.skip('test is breaking and unsure what the correct behaviour should be')
    def test_due_next_never_run_tz_positive(self):
        self.app.timezone = pytz.timezone('Europe/Moscow')

        e = self.create_entry(name='next', s=due_next).save()

        with patch.object(self.s, 'send_task') as send_task:
            sleep = self.s.tick()
            self.assert_sent(send_task, e)
            # would be more correct to
            # self.assertFalse(send_task.called)

        self.assertEqual(sleep, 1.0)
        self.app.timezone = pytz.utc

    @unittest.skip('test is breaking and unsure what the correct behaviour should be')
    def test_due_next_never_run_tz_negative(self):
        self.app.timezone = pytz.timezone('America/Chicago')

        e = self.create_entry(name='next', s=due_next).save()

        with patch.object(self.s, 'send_task') as send_task:
            sleep = self.s.tick()
            self.assert_sent(send_task, e)
            # would be more correct to
            # self.assertFalse(send_task.called)

        self.assertEqual(sleep, 1.0)
        self.app.timezone = pytz.utc

    def test_due_later_task_never_run(self):
        self.create_entry(s=self.due_later).save()

        with patch.object(self.s, 'send_task') as send_task:
            sleep = self.s.tick()
            self.assertFalse(send_task.called)

        self.assertEqual(sleep, self.s.max_interval)

    def test_due_now(self):
        e = self.create_entry(
            name='now',
            args=[],
            s=due_now,
            last_run_at=datetime.utcnow() - timedelta(seconds=1),
        ).save()

        with patch.object(self.s, 'send_task') as send_task:
            sleep = self.s.tick()
            self.assert_sent(send_task, e)

        self.assertEqual(sleep, 1.0)

    def test_old_static_entries_are_removed(self):
        redis = self.app.redbeat_redis
        schedule = {'test': {'task': 'test', 'schedule': mocked_schedule(42)}}
        self.app.redbeat_conf.schedule = schedule
        self.s.setup_schedule()

        self.assertIn('test', self.s.schedule)
        self.assertIn('test', redis.smembers(self.app.redbeat_conf.statics_key))

        self.app.redbeat_conf.schedule = {}
        self.s.setup_schedule()

        self.assertNotIn('test', self.s.schedule)
        self.assertNotIn('test', redis.smembers(self.app.redbeat_conf.statics_key))

    def test_lock_timeout(self):
        self.assertEqual(self.s.lock_timeout, self.s.max_interval * 5)

    def test_lock_acquisition_failed_during_startup(self):
        self.s.lock_key = 'lock-key'
        self.s.lock = None
        with self.assertRaises(AttributeError):
            self.s.tick()


class TestRedBeatSchedulerUpdateFromDict(RedBeatSchedulerTestBase):
    @patch.object(RedBeatSchedulerEntry, "from_key")
    @patch.object(RedBeatSchedulerEntry, "save")
    def test_update_from_dict_fetch_redis_entry(
        self, mock_entry_save: MagicMock, mock_from_key: MagicMock
    ) -> None:
        mock_entry_from_redis_key = mock_from_key.return_value
        mock_entry_from_redis_key.last_run_at = datetime.now()

        self.s.update_from_dict(
            dict_={'task_name': {'task': 'tasks.task_name', 'schedule': timedelta(seconds=30)}}
        )

        mock_from_key.assert_called_once_with("rb-tests:task_name", app=self.app)

        mock_entry_save.assert_called_once()

    @patch.object(RedBeatSchedulerEntry, "from_key")
    @patch.object(RedBeatSchedulerEntry, "save")
    def test_update_from_dict(self, mock_entry_save: MagicMock, mock_from_key: MagicMock) -> None:
        mock_from_key.side_effect = [KeyError()]

        self.s.update_from_dict(
            dict_={'task_name': {'task': 'tasks.task_name', 'schedule': timedelta(seconds=30)}}
        )

        mock_entry_save.assert_called_once()


class NotSentinelRedBeatCase(AppCase):
    config_dict = {
        'BROKER_URL': 'redis://',
    }

    def setup(self):
        self.app.conf.update(self.config_dict)

    def test_sentinel_scheduler(self):
        redis_client = get_redis(app=self.app)
        assert 'Sentinel' not in str(redis_client.connection_pool)


class RetryPeriodRedBeatCase(AppCase):
    config_dict = {
        'BROKER_URL': 'redis://',
        'REDBEAT_REDIS_OPTIONS': {
            'retry_period': 60,
        },
    }

    def setup(self):
        self.app.conf.update(self.config_dict)

    def test_retry_period_not_forwarded_to_redis(self):
        with mock.patch('redis.Redis.from_url') as from_url:
            redis_client = get_redis(app=self.app)

        assert isinstance(redis_client, RetryingConnection)
        self.assertTrue(from_url.called)
        self.assertNotIn('retry_period', from_url.call_args.kwargs)


class InheritedBrokerOptionsRedBeatCase(AppCase):
    config_dict = {
        'BROKER_URL': 'redis://',
        'BROKER_TRANSPORT_OPTIONS': {'visibility_timeout': 3600, 'socket_timeout': 5},
    }

    def setup(self):
        self.app.conf.update(self.config_dict)

    def test_inherited_options_not_forwarded_to_redis(self):
        with mock.patch('redis.Redis.from_url') as from_url:
            with self.assertLogs('celery.beat', level='DEBUG') as logs:
                get_redis(app=self.app)

        kwargs = from_url.call_args.kwargs
        self.assertNotIn('visibility_timeout', kwargs)
        self.assertNotIn('socket_timeout', kwargs)
        self.assertTrue(kwargs['decode_responses'])
        self.assertTrue(any('visibility_timeout' in record.getMessage() for record in logs.records))


class ExplicitOptionsRedBeatCase(AppCase):
    config_dict = {
        'BROKER_URL': 'redis://',
        'REDBEAT_REDIS_OPTIONS': {'max_connections': 10, 'service_name': 'master'},
    }

    def setup(self):
        self.app.conf.update(self.config_dict)

    def test_explicit_options_pass_through_except_internal(self):
        with mock.patch('redis.Redis.from_url') as from_url:
            get_redis(app=self.app)

        kwargs = from_url.call_args.kwargs
        self.assertEqual(kwargs['max_connections'], 10)
        self.assertNotIn('service_name', kwargs)


class NamespacedOptionsRedBeatCase(AppCase):
    def setup(self):
        class Settings:
            CELERY_BROKER_URL = 'redis://broker/0'
            CELERY_REDBEAT_REDIS_URL = 'redis://redbeat/1'
            CELERY_REDBEAT_REDIS_OPTIONS = {'max_connections': 10}

        self.app.config_from_object(Settings, namespace='CELERY')

    def test_namespaced_options_pass_through(self):
        with mock.patch('redis.Redis.from_url') as from_url:
            get_redis(app=self.app)

        self.assertEqual(from_url.call_args.args[0], 'redis://redbeat/1')
        self.assertEqual(from_url.call_args.kwargs.get('max_connections'), 10)


class InheritedClusterOptionsRedBeatCase(AppCase):
    config_dict = {
        'BROKER_URL': 'redis-cluster://redis-cluster:30001/0',
        'REDBEAT_REDIS_USE_SSL': False,
        'BROKER_TRANSPORT_OPTIONS': {
            'startup_nodes': [{"host": "192.168.1.1", "port": "30001"}],
            'max_connections': 10,
        },
    }

    def setup(self):
        self.app.conf.update(self.config_dict)

    def test_startup_nodes_preserved_options_forwarded(self):
        # cluster URLs are not a kombu transport, so inherited options keep
        # their historical passthrough behavior
        with mock.patch('redbeat.schedulers.RedisCluster') as redis_cluster:
            get_redis(app=self.app)

        kwargs = redis_cluster.call_args.kwargs
        self.assertEqual(kwargs['max_connections'], 10)
        self.assertTrue(kwargs['decode_responses'])
        self.assertEqual(kwargs['startup_nodes'], [ClusterNode("192.168.1.1", 30001)])

    def test_no_skip_log_when_options_are_forwarded(self):
        # the "not forwarding" debug log belongs to the redis:// and rediss://
        # branches only; here the options do reach the client
        with mock.patch('redbeat.schedulers.RedisCluster'):
            with mock.patch('redbeat.schedulers.logger') as logger_mock:
                get_redis(app=self.app)

        for call in logger_mock.debug.call_args_list:
            self.assertNotIn('not forwarding', call.args[0])


class ClusterRedBeatCase(AppCase):
    config_dict = {
        'BROKER_URL': 'redis://',
        'REDBEAT_REDIS_OPTIONS': {
            'cluster': True,
        },
    }

    def setup(self):
        self.app.conf.update(self.config_dict)

    def test_cluster_client_decodes_responses(self):
        with mock.patch('redis.RedisCluster.from_url') as from_url:
            get_redis(app=self.app)
        self.assertTrue(from_url.call_args.kwargs.get('decode_responses'))


class ClusterUrlRedBeatCase(AppCase):
    config_dict = {
        'REDBEAT_REDIS_URL': 'redis-cluster://redis-cluster:30001/0',
        'REDBEAT_REDIS_USE_SSL': False,
        'REDBEAT_REDIS_OPTIONS': {
            'startup_nodes': [
                {"host": "192.168.1.1", "port": "30001"},
                {"host": "192.168.1.2", "port": 30002},
            ]
        },
    }

    def setup(self):
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_cluster_scheduler_from_url(self):
        with mock.patch('redbeat.schedulers.RedisCluster') as redis_cluster:
            get_redis(app=self.app)
            redis_cluster.assert_called_once()
            kwargs = redis_cluster.call_args.kwargs
            self.assertTrue(kwargs['decode_responses'])
            self.assertEqual(
                [(node.host, node.port) for node in kwargs['startup_nodes']],
                [("192.168.1.1", 30001), ("192.168.1.2", 30002)],
            )


class ClusterUrlWithoutStartupNodesCase(AppCase):
    def setup(self):
        pass

    def test_connects_to_the_node_in_the_url(self):
        for url, node in [
            ('redis-cluster://192.168.1.1:7000/0', ('192.168.1.1', 7000)),
            ('redis-cluster://192.168.1.1', ('192.168.1.1', 30001)),
        ]:
            with self.subTest(url=url):
                self.setUp()
                self.app.conf.update(redbeat_redis_url=url, redbeat_redis_use_ssl=False)
                with mock.patch('redbeat.schedulers.RedisCluster') as redis_cluster:
                    get_redis(app=self.app)
                nodes = redis_cluster.call_args.kwargs['startup_nodes']
                self.assertEqual([(n.host, n.port) for n in nodes], [node])

    def test_startup_nodes_replace_a_url_listing_several_hosts(self):
        self.app.conf.update(
            redbeat_redis_url='redis-cluster://a:7000,b:7001/0',
            redbeat_redis_use_ssl=False,
            redbeat_redis_options={'startup_nodes': [{'host': '192.168.1.1', 'port': 7000}]},
        )
        with mock.patch('redbeat.schedulers.RedisCluster') as redis_cluster:
            get_redis(app=self.app)
        nodes = redis_cluster.call_args.kwargs['startup_nodes']
        self.assertEqual([(n.host, n.port) for n in nodes], [('192.168.1.1', 7000)])


class SentinelRedBeatCase(AppCase):
    config_dict = {
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'redbeat_key_prefix': 'rb-tests:',
        'BROKER_URL': 'redis-sentinel://redis-sentinel:26379/0',
        'REDBEAT_REDIS_USE_SSL': False,
        'CELERY_RESULT_BACKEND': 'redis-sentinel://redis-sentinel:26379/1',
    }
    BROKER_TRANSPORT_OPTIONS = {
        'sentinels': [('192.168.1.1', 26379), ('192.168.1.2', 26379), ('192.168.1.3', 26379)],
        'service_name': 'master',
        'socket_timeout': 0.1,
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_sentinel_scheduler(self):
        self.app.conf.update({'BROKER_TRANSPORT_OPTIONS': self.BROKER_TRANSPORT_OPTIONS})
        redis_client = get_redis(app=self.app)
        assert 'Sentinel' in str(redis_client.connection_pool)

    def test_sentinel_scheduler_options(self):
        for options in [
            "BROKER_TRANSPORT_OPTIONS",
            "redbeat_redis_options",
            "REDBEAT_REDIS_OPTIONS",
        ]:
            config = deepcopy(self.config_dict)
            config[options] = self.BROKER_TRANSPORT_OPTIONS
            self.app.conf.clear()
            self.app.conf.update(config)
            redis_client = get_redis(app=self.app)
            assert 'Sentinel' in str(redis_client.connection_pool)
            del self.app.redbeat_conf, self.app.redbeat_redis

    def test_unset_connection_options_are_left_to_redis(self):
        options = {'sentinels': [('192.168.1.1', 26379)]}
        with patch('redbeat.schedulers.Sentinel') as sentinel:
            self.app.conf.update(redbeat_redis_options=options)
            get_redis(app=self.app)
            self.assertNotIn('socket_timeout', sentinel.call_args.kwargs)

            del self.app.redbeat_conf, self.app.redbeat_redis
            self.app.conf.update(redbeat_redis_options={**options, 'socket_timeout': None})
            get_redis(app=self.app)
            self.assertIsNone(sentinel.call_args.kwargs['socket_timeout'])

    def test_warns_when_sentinel_has_no_timeout(self):
        options = {'sentinels': [('192.168.1.1', 26379)]}
        for version, extra, warns in [
            ((7, 4, 0), {}, True),
            ((7, 4, 0), {'socket_timeout': 5}, False),
            ((7, 4, 0), {'socket_timeout': None}, False),
            ((8, 0, 0), {}, False),
        ]:
            with self.subTest(version=version, extra=extra):
                self.setUp()
                self.app.conf.update(redbeat_redis_options={**options, **extra})
                with (
                    patch('redis.VERSION', version),
                    patch('redbeat.schedulers.logger.warning') as warning,
                ):
                    get_redis(app=self.app)
                    get_redis(app=self.app)
                messages = [call.args[0] for call in warning.call_args_list]
                self.assertEqual(sum('No socket_timeout' in m for m in messages), int(warns))

    def test_sentinel_client_is_reused(self):
        self.app.conf.update({'BROKER_TRANSPORT_OPTIONS': self.BROKER_TRANSPORT_OPTIONS})
        self.assertIs(get_redis(app=self.app), get_redis(app=self.app))

    def test_sentinel_scheduler_with_retry_period(self):
        options = deepcopy(self.BROKER_TRANSPORT_OPTIONS)
        options['retry_period'] = 60
        self.app.conf.update({'BROKER_TRANSPORT_OPTIONS': options})
        redis_client = get_redis(app=self.app)
        assert 'Sentinel' in str(redis_client.connection_pool)

    def test_sentinel_scheduler_with_username(self):
        options = deepcopy(self.BROKER_TRANSPORT_OPTIONS)
        options['username'] = 'acl-user'
        self.app.conf.update({'BROKER_TRANSPORT_OPTIONS': options})
        redis_client = get_redis(app=self.app)
        client_connection_kwargs = redis_client.connection_pool.connection_kwargs
        assert client_connection_kwargs.get('username') == 'acl-user'


class test_TLSSetting(AppCase):
    def setup(self):
        pass

    def client(self, url, options=None, **config):
        self.setUp()
        self.app.conf.update(redbeat_redis_url=url, redbeat_redis_options=options or {}, **config)
        return get_redis(app=self.app)

    def sentinel_pools(self, options=None, **config):
        options = {'sentinels': [('h1', 26379)], 'socket_timeout': 3, **(options or {})}
        master = self.client('redis-sentinel://', options, **config)
        return master.connection_pool, self.app.redbeat_sentinel.sentinels[0].connection_pool

    def cluster_kwargs(self, options=None, **config):
        with mock.patch('redbeat.schedulers.RedisCluster') as redis_cluster:
            self.client('redis-cluster://h1:7000', options, **config)
        return redis_cluster.call_args.kwargs

    def test_redis_and_rediss_urls_decide_tls_themselves(self):
        for config in ({}, {'redbeat_redis_use_ssl': True}, {'redbeat_redis_use_ssl': False}):
            for url, expected in (('redis://h1', Connection), ('rediss://h1', SSLConnection)):
                with self.subTest(url=url, config=config):
                    pool = self.client(url, **config).connection_pool
                    self.assertIs(pool.connection_class, expected)

    def test_sentinel_and_cluster_urls_need_an_explicit_setting(self):
        urls = ('redis-sentinel://h1', 'sentinel://h1', 'redis+sentinel://h1', 'redis-cluster://h1')
        for url in urls:
            for config in ({}, {'redbeat_redis_use_ssl': None}, {'broker_use_ssl': False}):
                with self.subTest(url=url, config=config):
                    with self.assertRaisesRegex(ImproperlyConfigured, 'True.*False'):
                        self.client(url, **config)

    def test_beat_refuses_to_start_when_sentinel_has_no_setting(self):
        self.app.conf.update(redbeat_redis_url='redis-sentinel://h1')
        with self.assertRaises(ImproperlyConfigured):
            RedBeatScheduler(app=self.app)

    def test_sentinel_uses_tls_for_the_master_and_the_sentinels(self):
        for config in ({'redbeat_redis_use_ssl': True}, {'broker_use_ssl': True}):
            with self.subTest(config):
                master, sentinel = self.sentinel_pools(**config)
                self.assertIs(master.connection_class, SentinelManagedSSLConnection)
                self.assertIs(sentinel.connection_class, SSLConnection)
                self.assertEqual(sentinel.connection_kwargs['socket_timeout'], 3)

    def test_sentinel_gets_the_ssl_options_on_both_connections(self):
        options = {'sentinel_kwargs': {'password': 'pw'}}
        for pool in self.sentinel_pools(options, redbeat_redis_use_ssl={'ssl_ca_certs': 'ca.pem'}):
            self.assertTrue(issubclass(pool.connection_class, SSLConnection))
            self.assertEqual(pool.connection_kwargs['ssl_ca_certs'], 'ca.pem')

    def test_an_ssl_key_in_a_dict_cannot_turn_tls_off(self):
        for use_ssl in ({'ssl': False}, True):
            with self.subTest(use_ssl=use_ssl):
                kwargs = self.cluster_kwargs({'ssl': False}, redbeat_redis_use_ssl=use_ssl)
                self.assertIs(kwargs['ssl'], True)

        for pool in self.sentinel_pools(redbeat_redis_use_ssl={'ssl': False}):
            self.assertTrue(issubclass(pool.connection_class, SSLConnection))

    def test_sentinel_without_tls(self):
        master, sentinel = self.sentinel_pools(redbeat_redis_use_ssl=False, broker_use_ssl=True)
        self.assertIs(master.connection_class, SentinelManagedConnection)
        self.assertIs(sentinel.connection_class, Connection)

    def test_sentinel_kwargs_win_for_the_sentinels(self):
        master, sentinel = self.sentinel_pools(
            {'sentinel_kwargs': {'ssl': False, 'socket_timeout': 1}}, redbeat_redis_use_ssl=True
        )
        self.assertIs(master.connection_class, SentinelManagedSSLConnection)
        self.assertEqual(master.connection_kwargs['socket_timeout'], 3)
        self.assertIs(sentinel.connection_class, Connection)
        self.assertEqual(sentinel.connection_kwargs['socket_timeout'], 1)

    def test_sentinels_use_the_main_socket_timeout(self):
        options = {'sentinel_kwargs': {'password': 'pw'}}
        _, sentinel = self.sentinel_pools(options, redbeat_redis_use_ssl=False)
        self.assertEqual(sentinel.connection_kwargs['socket_timeout'], 3)

    def test_sentinels_keep_the_redis_py_default_socket_timeout(self):
        with mock.patch('redbeat.schedulers.Sentinel') as sentinel:
            self.client('redis-sentinel://h1', redbeat_redis_use_ssl=False)
        self.assertNotIn('socket_timeout', sentinel.call_args.kwargs['sentinel_kwargs'])

    def test_cluster_url(self):
        self.assertIs(self.cluster_kwargs(redbeat_redis_use_ssl=True)['ssl'], True)
        self.assertIs(self.cluster_kwargs({'ssl': True}, redbeat_redis_use_ssl=False)['ssl'], False)

        kwargs = self.cluster_kwargs(redbeat_redis_use_ssl={'ssl_ca_certs': 'ca.pem'})
        self.assertIs(kwargs['ssl'], True)
        self.assertEqual(kwargs['ssl_ca_certs'], 'ca.pem')


class SentinelSchemeAliasRedBeatCase(AppCase):
    config_dict = {
        'REDBEAT_REDIS_USE_SSL': False,
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'redbeat_key_prefix': 'rb-tests:',
    }
    BROKER_TRANSPORT_OPTIONS = {
        'sentinels': [('192.168.1.1', 26379), ('192.168.1.2', 26379), ('192.168.1.3', 26379)],
        'service_name': 'master',
        'socket_timeout': 0.1,
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_redis_plus_sentinel_scheme_alias(self):
        self.app.conf.update(
            {
                'BROKER_URL': 'redis+sentinel://redis-sentinel:26379/0',
                'BROKER_TRANSPORT_OPTIONS': self.BROKER_TRANSPORT_OPTIONS,
            }
        )
        redis_client = get_redis(app=self.app)
        assert 'Sentinel' in str(redis_client.connection_pool)

    def sentinel_hosts(self):
        return [
            (
                node.connection_pool.connection_kwargs['host'],
                node.connection_pool.connection_kwargs['port'],
            )
            for node in self.app.redbeat_sentinel.sentinels
        ]

    def test_celery_native_sentinel_config_reads_hosts_from_url(self):
        self.app.conf.update(
            {
                'BROKER_URL': 'sentinel://:s3cret@h1:26380/2;sentinel://:s3cret@h2',
                'BROKER_TRANSPORT_OPTIONS': {'master_name': 'mymaster'},
            }
        )
        redis_client = get_redis(app=self.app)
        assert self.sentinel_hosts() == [('h1', 26380), ('h2', 26379)]
        assert redis_client.connection_pool.service_name == 'mymaster'
        connection_kwargs = redis_client.connection_pool.connection_kwargs
        assert connection_kwargs['password'] == 's3cret'
        assert connection_kwargs['db'] == 2

    def test_sentinel_hosts_from_url_for_every_scheme(self):
        for scheme in ('sentinel', 'redis+sentinel', 'redis-sentinel'):
            with self.subTest(scheme=scheme):
                self.app.conf.update({'redbeat_redis_url': f'{scheme}://:s3cret@h1/2;h2'})
                self.app.redbeat_conf = RedBeatConfig(self.app)
                self.app.redbeat_redis = None
                redis_client = get_redis(app=self.app)
                self.assertEqual(self.sentinel_hosts(), [('h1', 26379), ('h2', 26379)])
                connection_kwargs = redis_client.connection_pool.connection_kwargs
                self.assertEqual(connection_kwargs['password'], 's3cret')
                self.assertEqual(connection_kwargs['db'], 2)

    def test_info_masks_the_password_of_every_sentinel(self):
        for url, shown in [
            (
                'sentinel://:s3cret@h1:26380/2;sentinel://user:s3cret@h2:26379',
                'sentinel://:**@h1:26380/2;sentinel://user:**@h2:26379/',
            ),
            (
                'redis+sentinel://:s3cret@h1:26380/2; :s3cret@h2:26379/2',
                'redis+sentinel://:**@h1:26380/2;redis+sentinel://:**@h2:26379/2',
            ),
            (
                'redis-sentinel://:s3cret@h1/0;redis-sentinel://:s3cret@h2/0',
                'redis-sentinel://:**@h1/0;redis-sentinel://:**@h2/0',
            ),
        ]:
            with self.subTest(url=url):
                self.app.redbeat_conf = Mock(redis_url=url)
                scheduler = Mock(app=self.app, lock_key=None, key_expiry_findings=[])
                info = RedBeatScheduler.info.fget(scheduler)
                self.assertEqual(info.strip(), '. redis -> ' + shown)

    def test_explicit_sentinels_option_overrides_url_hosts(self):
        self.app.conf.update(
            {
                'BROKER_URL': 'sentinel://h1:26379;sentinel://h2:26379',
                'BROKER_TRANSPORT_OPTIONS': self.BROKER_TRANSPORT_OPTIONS,
            }
        )
        get_redis(app=self.app)
        assert self.sentinel_hosts() == self.BROKER_TRANSPORT_OPTIONS['sentinels']

    def test_redbeat_redis_options_override_url_credentials(self):
        self.app.conf.update(
            {
                'redbeat_redis_url': 'sentinel://:from-url@h1:26379/2',
                'redbeat_redis_options': {
                    'master_name': 'mymaster',
                    'password': 'from-options',
                    'db': 5,
                },
            }
        )
        redis_client = get_redis(app=self.app)
        connection_kwargs = redis_client.connection_pool.connection_kwargs
        assert connection_kwargs['password'] == 'from-options'
        assert connection_kwargs['db'] == 5


class SeparateOptionsForSchedulerCase(AppCase):
    config_dict = {
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'REDBEAT_REDIS_URL': 'redis-sentinel://redis-sentinel:26379/0',
        'REDBEAT_REDIS_USE_SSL': False,
        'REDBEAT_REDIS_OPTIONS': {
            'sentinels': [('192.168.1.1', 26379), ('192.168.1.2', 26379), ('192.168.1.3', 26379)],
            'password': '123',
            'service_name': 'master',
            'socket_timeout': 0.1,
        },
        'CELERY_RESULT_BACKEND': 'redis-sentinel://redis-sentinel:26379/1',
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_sentinel_scheduler(self):
        redis_client = get_redis(app=self.app)
        assert 'Sentinel' in str(redis_client.connection_pool)


class SSLConnectionToRedis(AppCase):
    config_dict = {
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'REDBEAT_REDIS_URL': 'rediss://redishost:26379/0',
        'REDBEAT_REDIS_OPTIONS': {
            'password': '123',
            'service_name': 'master',
            'socket_timeout': 0.1,
        },
        'CELERY_RESULT_BACKEND': 'redis-sentinel://redis-sentinel:26379/1',
        'REDBEAT_REDIS_USE_SSL': {
            'ssl_cert_reqs': ssl.CERT_REQUIRED,
            'ssl_keyfile': '/path/to/file.key',
            'ssl_certfile': '/path/to/cert.pem',
            'ssl_ca_certs': '/path/to/ca.pem',
        },
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_ssl_connection_scheduler(self):
        redis_client = get_redis(app=self.app)
        assert 'SSLConnection' in str(redis_client.connection_pool)
        assert redis_client.connection_pool.connection_kwargs['ssl_cert_reqs'] == ssl.CERT_REQUIRED
        assert redis_client.connection_pool.connection_kwargs['ssl_keyfile'] == '/path/to/file.key'
        assert redis_client.connection_pool.connection_kwargs['ssl_certfile'] == '/path/to/cert.pem'
        assert redis_client.connection_pool.connection_kwargs['ssl_ca_certs'] == '/path/to/ca.pem'


class SSLConnectionToRedisDefaultBrokerSSL(AppCase):
    config_dict = {
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'REDBEAT_REDIS_URL': 'rediss://redishost:26379/0',
        'REDBEAT_REDIS_OPTIONS': {
            'password': '123',
            'service_name': 'master',
            'socket_timeout': 0.1,
        },
        'CELERY_RESULT_BACKEND': 'redis-sentinel://redis-sentinel:26379/1',
        'BROKER_USE_SSL': {
            'ssl_cert_reqs': ssl.CERT_REQUIRED,
            'ssl_keyfile': '/path/to/file.key',
            'ssl_certfile': '/path/to/cert.pem',
            'ssl_ca_certs': '/path/to/ca.pem',
        },
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_ssl_connection_scheduler(self):
        redis_client = get_redis(app=self.app)
        assert 'SSLConnection' in str(redis_client.connection_pool)
        assert redis_client.connection_pool.connection_kwargs['ssl_cert_reqs'] == ssl.CERT_REQUIRED
        assert redis_client.connection_pool.connection_kwargs['ssl_keyfile'] == '/path/to/file.key'
        assert redis_client.connection_pool.connection_kwargs['ssl_certfile'] == '/path/to/cert.pem'
        assert redis_client.connection_pool.connection_kwargs['ssl_ca_certs'] == '/path/to/ca.pem'


class SSLConnectionToRedisNoCerts(AppCase):
    config_dict = {
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'REDBEAT_REDIS_URL': 'rediss://redishost:26379/0',
        'REDBEAT_REDIS_OPTIONS': {
            'password': '123',
            'service_name': 'master',
            'socket_timeout': 0.1,
        },
        'CELERY_RESULT_BACKEND': 'redis-sentinel://redis-sentinel:26379/1',
        'REDBEAT_REDIS_USE_SSL': True,
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_ssl_connection_scheduler(self):
        redis_client = get_redis(app=self.app)
        assert 'SSLConnection' in str(redis_client.connection_pool)
        assert redis_client.connection_pool.connection_kwargs['ssl_cert_reqs'] == ssl.CERT_REQUIRED
        assert 'ssl_keyfile' not in redis_client.connection_pool.connection_kwargs
        assert 'ssl_certfile' not in redis_client.connection_pool.connection_kwargs
        assert 'ssl_ca_certs' not in redis_client.connection_pool.connection_kwargs


class RedisWithCredentialProvider(AppCase):
    class UserCredProvider(CredentialProvider):
        def __init__(self, username, password):
            self.username = username
            self.password = password

        def get_credential(self):
            return self.username, self.password

    config_dict = {
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'REDBEAT_REDIS_URL': 'rediss://redishost:26379/0',
        'REDBEAT_REDIS_OPTIONS': {
            'credential_provider': UserCredProvider("test_user", "test_pass")
        },
        'REDBEAT_REDIS_USE_SSL': True,
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_redis_with_credential_provider_scheduler(self):
        redis_client = get_redis(app=self.app)

        # existing ssl checks
        assert 'SSLConnection' in str(redis_client.connection_pool)
        assert redis_client.connection_pool.connection_kwargs['ssl_cert_reqs'] == ssl.CERT_REQUIRED

        # check for credential provider
        assert 'username' not in redis_client.connection_pool.connection_kwargs
        assert 'password' not in redis_client.connection_pool.connection_kwargs
        assert 'credential_provider' in redis_client.connection_pool.connection_kwargs
        cred_provider = redis_client.connection_pool.connection_kwargs['credential_provider']
        assert isinstance(cred_provider, CredentialProvider)


class SentinelWithCredentialProvider(AppCase):
    class UserCredProvider(CredentialProvider):
        def __init__(self, username, password):
            self.username = username
            self.password = password

        def get_credential(self):
            return self.username, self.password

    config_dict = {
        'REDBEAT_KEY_PREFIX': 'rb-tests:',
        'REDBEAT_REDIS_URL': 'redis-sentinel://redis-sentinel:26379/0',
        'REDBEAT_REDIS_USE_SSL': False,
        'REDBEAT_REDIS_OPTIONS': {
            'sentinels': [('192.168.1.1', 26379)],
            'service_name': 'master',
            'socket_timeout': 0.1,
            'credential_provider': UserCredProvider("test_user", "test_pass"),
        },
    }

    def setup(self):  # celery3
        self.app.conf.add_defaults(deepcopy(self.config_dict))

    def test_sentinel_with_credential_provider(self):
        redis_client = get_redis(app=self.app)
        assert 'Sentinel' in str(redis_client.connection_pool)
        assert 'credential_provider' in redis_client.connection_pool.connection_kwargs
        cred_provider = redis_client.connection_pool.connection_kwargs['credential_provider']
        assert isinstance(cred_provider, CredentialProvider)


class RedBeatLockTimeoutDefaultValues(RedBeatCase):
    def test_no_values(self):
        scheduler = RedBeatScheduler(app=self.app)
        assert DEFAULT_MAX_INTERVAL * 5 == scheduler.lock_timeout
        assert DEFAULT_MAX_INTERVAL == scheduler.max_interval


class RedBeatLockTimeoutCustomMaxInterval(RedBeatCase):
    config_dict = {
        'beat_max_loop_interval': 5,
    }

    def test_no_lock_timeout(self):
        scheduler = RedBeatScheduler(app=self.app)
        assert self.config_dict['beat_max_loop_interval'] * 5 == scheduler.lock_timeout
        assert self.config_dict['beat_max_loop_interval'] == scheduler.max_interval


class RedBeatLockTimeoutCustomAll(RedBeatCase):
    config_dict = {
        'beat_max_loop_interval': 7,
        'redbeat_lock_timeout': 13,
    }

    def test_custom_lock_timeout(self):
        scheduler = RedBeatScheduler(app=self.app)
        assert self.config_dict['beat_max_loop_interval'] == scheduler.max_interval
        assert self.config_dict['redbeat_lock_timeout'] == scheduler.lock_timeout


class test_RedBeatLockTimeoutAgainstLoop(RedBeatCase):
    config_dict = {'beat_max_loop_interval': 30}

    def test_refuses_a_timeout_that_does_not_exceed_the_loop(self):
        for timeout in (20, 30):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(ImproperlyConfigured, rf'\({timeout}s\).*\(30s\)'):
                    RedBeatScheduler(app=self.app, lock_timeout=timeout)

    def test_starts_when_the_lock_is_disabled(self):
        self.app.conf.redbeat_lock_key = False
        scheduler = RedBeatScheduler(app=self.app, lock_timeout=20)
        self.assertIs(scheduler.lock_key, False)

    def test_info_reports_margin(self):
        scheduler = RedBeatScheduler(app=self.app, lock_timeout=45)
        self.assertIn('15s margin over the 30s loop interval', scheduler.info)


class RedBeatStartupAcquiresLock(RedBeatSchedulerTestBase):
    def setUp(self):
        super().setUp()
        self.sender = Mock(scheduler=self.s)

    def test_acquires_lock(self):
        acquire_distributed_beat_lock(self.sender)
        self.assertTrue(self.s.lock.owned())

    def test_connection_error_logs_the_cause_and_stops_beat(self):
        self.redis_server.connected = False
        with self.assertLogs('celery.beat', level='ERROR') as logs:
            acquire_distributed_beat_lock(self.sender)

        self.sender.stop.assert_called_once_with()
        self.assertEqual(self.s.exit_code, 1)
        self.assertEqual(1, len(logs.output))
        self.assertIn('ConnectionError', logs.output[0])
        self.assertIsNone(self.s.lock)

    def test_tick_resets_lock_ttl_instead_of_adding_to_it(self):
        acquire_distributed_beat_lock(self.sender)
        redis = get_redis(app=self.app)
        timeout_ms = int(self.s.lock_timeout) * 1000
        redis.pexpire(self.s.lock_key, timeout_ms - 1000)

        self.s.tick()

        self.assertLessEqual(redis.pttl(self.s.lock_key), timeout_ms)
        self.assertGreater(redis.pttl(self.s.lock_key), timeout_ms - 1000)

    def test_tick_on_an_expired_lock_exits(self):
        acquire_distributed_beat_lock(self.sender)
        get_redis(app=self.app).delete(self.s.lock_key)

        with self.assertLogs('celery.beat', level='ERROR'):
            with self.assertRaises(SystemExit) as exit:
                self.s.tick()

        self.assertEqual(exit.exception.code, 1)

    def create_overdue(self, *names):
        for name in names:
            self.create_entry(name).save().reschedule(self.app.now() - timedelta(hours=1))

    def let_lock_run_low(self, *args, **kwargs):
        get_redis(app=self.app).pexpire(self.s.lock_key, 1000)
        self.s._lock_extended_at -= self.s.lock_timeout / 2
        return mock.DEFAULT

    def assert_lock_was_renewed(self):
        self.assertGreater(get_redis(app=self.app).pttl(self.s.lock_key), 1000)

    def test_slow_sends_renew_the_lock(self):
        acquire_distributed_beat_lock(self.sender)
        self.create_overdue('a', 'b')

        with patch.object(self.s, 'send_task', side_effect=self.let_lock_run_low):
            self.s.tick()

        self.assert_lock_was_renewed()

    def test_slow_loads_renew_the_lock(self):
        acquire_distributed_beat_lock(self.sender)
        self.create_overdue('a', 'b')
        # the second load fails, which must not skip the renewal
        get_redis(app=self.app).delete('rb-tests:b')
        entry_cls = self.s.Entry
        self.s._extend_lock()

        with patch.object(
            entry_cls, 'from_key', wraps=entry_cls.from_key, side_effect=self.let_lock_run_low
        ):
            with patch.object(self.s.lock, 'extend', wraps=self.s.lock.extend) as extend:
                self.s.schedule

        extend.assert_called_once()

    def test_a_failed_renewal_stops_sending(self):
        acquire_distributed_beat_lock(self.sender)
        self.create_overdue('a', 'b', 'c')

        def stall(*args, **kwargs):
            self.let_lock_run_low()
            self.s.lock.extend = Mock(side_effect=ConnectionError)

        with patch.object(self.s, 'send_task', side_effect=stall) as send_task:
            self.assertRaises(ConnectionError, self.s.tick)

        send_task.assert_called_once()

    def test_a_send_that_outlasts_the_lock_in_a_thread_renews_it(self):
        self.app.redbeat_conf.send_threads = 2
        acquire_distributed_beat_lock(self.sender)
        self.create_overdue('a')
        renewed = threading.Event()

        def stall(*args, **kwargs):
            self.let_lock_run_low()
            with patch.object(self.s.lock, 'extend', side_effect=lambda *a, **k: renewed.set()):
                self.assertTrue(renewed.wait(5))

        with patch.object(self.s, 'send_task', side_effect=stall):
            self.s.tick()

        self.assertTrue(renewed.is_set())

    def test_lock_lost_during_a_threaded_tick_stops_sending(self):
        self.app.redbeat_conf.send_threads = 2
        acquire_distributed_beat_lock(self.sender)
        redis = get_redis(app=self.app)
        self.create_overdue(*(f'task-{i}' for i in range(50)))

        def stall(*args, **kwargs):
            redis.set(self.s.lock_key, 'another-beat')
            self.s._lock_extended_at -= self.s.lock_timeout
            time.sleep(0.01)

        with patch.object(self.s, 'send_task', side_effect=stall) as send_task:
            self.assertRaises(SystemExit, self.s.tick)

        self.assertLess(send_task.call_count, 10)

    def test_lock_lost_during_a_tick_stops_sending(self):
        acquire_distributed_beat_lock(self.sender)
        redis = get_redis(app=self.app)
        self.create_overdue('a', 'b', 'c')

        def stall(*args, **kwargs):
            redis.set(self.s.lock_key, 'another-beat')
            self.s._lock_extended_at -= self.s.lock_timeout

        with patch.object(self.s, 'send_task', side_effect=stall) as send_task:
            with self.assertLogs('celery.beat', level='ERROR'):
                with self.assertRaises(SystemExit):
                    self.s.tick()

        send_task.assert_called_once()

    def test_schedule_is_readable_without_holding_the_lock(self):
        self.create_overdue('a')

        self.assertIn('a', self.s.schedule)

    def test_close_releases_lock(self):
        acquire_distributed_beat_lock(self.sender)

        self.s.close()

        self.assertIsNone(self.s.lock)
        self.assertIsNone(get_redis(app=self.app).get(self.s.lock_key))

    def test_close_after_losing_the_lock_exits_non_zero(self):
        acquire_distributed_beat_lock(self.sender)
        redis = get_redis(app=self.app)
        redis.set(self.s.lock_key, 'another-beat')
        with self.assertRaises(SystemExit):
            self.s.tick()

        with self.assertRaises(SystemExit) as exit:
            self.s.close()

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(redis.get(self.s.lock_key), 'another-beat')

    def test_beat_service_exits_non_zero_without_a_traceback_when_the_lock_is_lost(self):
        service = Service(app=self.app)
        service.__dict__['scheduler'] = self.s
        redis = get_redis(app=self.app)

        def steal_lock(seconds):
            redis.set(self.s.lock_key, 'another-beat')

        with patch('celery.beat.time.sleep', side_effect=steal_lock):
            with self.assertLogs('celery.beat', level='ERROR') as logs:
                with self.assertRaises(SystemExit) as exit:
                    service.start()

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(1, len(logs.output))
        self.assertTrue(logs.output[0].startswith('ERROR:'))
        self.assertIn(self.s.lock_key, logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)

    def test_beat_service_exits_non_zero_when_the_lock_was_not_acquired_at_startup(self):
        service = Service(app=self.app)
        service.__dict__['scheduler'] = self.s

        with patch('redis.lock.Lock.acquire', side_effect=ConnectionError('closed')):
            with patch.object(self.s, 'tick') as tick:
                with self.assertLogs('celery', level='ERROR') as logs:
                    with self.assertRaises(SystemExit) as exit:
                        service.start()

        tick.assert_not_called()
        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(1, len(logs.output))
        self.assertIn(self.s.lock_key, logs.output[0])
        self.assertIn('ConnectionError: closed', logs.output[0])
        self.assertIsNone(logs.records[0].exc_info)


class OtherScheduler:
    pass


class RedBeatStartupWithAnotherScheduler(RedBeatCase):
    def test_warns_and_returns_instead_of_raising(self):
        sender = Mock(scheduler=OtherScheduler())

        with self.assertLogs('celery.beat', level='WARNING') as logs:
            acquire_distributed_beat_lock(sender)

        self.assertEqual(1, len(logs.output))
        self.assertIn('OtherScheduler', logs.output[0])
        self.assertIn('-S redbeat.RedBeatScheduler', logs.output[0])


class test_key_expiry_check_at_startup(RedBeatCase):
    def test_findings_appear_in_the_beat_banner(self):
        config = {'maxmemory': '100000', 'maxmemory-policy': 'allkeys-lru'}
        with patch.object(self.app.redbeat_redis, 'config_get', return_value=config):
            scheduler = RedBeatScheduler(app=self.app)

        self.assertIn('allkeys-lru', scheduler.info)

    def test_banner_is_clean_when_nothing_is_wrong(self):
        config = {'maxmemory': '0', 'maxmemory-policy': 'noeviction'}
        with patch.object(self.app.redbeat_redis, 'config_get', return_value=config):
            scheduler = RedBeatScheduler(app=self.app)

        self.assertEqual(scheduler.key_expiry_findings, [])
        self.assertNotIn('WARNING', scheduler.info)
