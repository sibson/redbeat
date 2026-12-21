import os
import uuid
from datetime import timedelta
from unittest import TestCase, expectedFailure, skipUnless
from unittest.mock import Mock, patch

from celery.contrib.testing.app import TestApp
from celery.schedules import schedule

from redbeat.checks import check_key_expiry
from redbeat.schedulers import (
    RedBeatScheduler,
    RedBeatSchedulerEntry,
    acquire_distributed_beat_lock,
    ensure_conf,
    get_redis,
)

REDIS_URL = os.environ.get('REDBEAT_TEST_REDIS_URL')
CLUSTER_NODE = os.environ.get('REDBEAT_TEST_CLUSTER_NODE')
SENTINEL = os.environ.get('REDBEAT_TEST_SENTINEL')


def host_port(address):
    host, port = address.rsplit(':', 1)
    return host, int(port)


class RealRedisBehaviour:
    config = {}

    def make_app(self, **extra):
        prefix = 'rb-it-{}:'.format(uuid.uuid4().hex[:8])
        config = {'redbeat_key_prefix': prefix, **self.config, **extra}
        return TestApp(config=config)

    def setUp(self):
        self.app = self.make_app()
        self.client = get_redis(self.app)
        self.client.flushall()
        self.schedulers = []

    def tearDown(self):
        for scheduler in self.schedulers:
            if scheduler.lock is not None and scheduler.lock.owned():
                scheduler.lock.release()

    def scheduler(self, app=None):
        scheduler = RedBeatScheduler(app=app or self.app)
        self.schedulers.append(scheduler)
        return scheduler

    def locked_scheduler(self, app=None):
        scheduler = self.scheduler(app)
        acquire_distributed_beat_lock(Mock(scheduler=scheduler))
        return scheduler

    def entry(self, name='tick', run_every=60, app=None, **kwargs):
        return RedBeatSchedulerEntry(
            name,
            'tasks.tick',
            schedule(run_every=run_every),
            args=[1],
            app=app or self.app,
            **kwargs,
        )

    def test_client_reaches_the_server(self):
        self.assertTrue(self.client.ping())

    def test_entry_survives_a_round_trip(self):
        saved = self.entry().save()

        loaded = RedBeatSchedulerEntry.from_key(saved.key, app=self.app)

        self.assertEqual(loaded.name, 'tick')
        self.assertEqual(loaded.task, 'tasks.tick')
        self.assertEqual(loaded.args, [1])
        self.assertEqual(loaded.schedule.run_every, saved.schedule.run_every)

    def test_deleted_entry_leaves_no_keys(self):
        saved = self.entry().save()

        saved.delete()

        self.assertFalse(self.client.exists(saved.key))
        self.assertIsNone(self.client.zscore(ensure_conf(self.app).schedule_key, saved.key))

    def test_tick_sends_a_due_task_and_reschedules_it(self):
        saved = self.entry(last_run_at=self.app.now() - timedelta(minutes=5)).save()
        scheduler = self.locked_scheduler()

        with patch.object(scheduler, 'send_task') as send_task:
            scheduler.tick()

        send_task.assert_called_once()
        self.assertEqual(send_task.call_args.args[0], 'tasks.tick')
        reloaded = RedBeatSchedulerEntry.from_key(saved.key, app=self.app)
        self.assertIsNotNone(reloaded.last_run_at)
        self.assertGreater(
            self.client.zscore(ensure_conf(self.app).schedule_key, saved.key), saved.score
        )

    def test_static_entries_are_installed_and_later_removed(self):
        prefix = ensure_conf(self.app).key_prefix
        static = {'static': {'task': 'tasks.static', 'schedule': 60}}
        with_static = self.make_app(redbeat_key_prefix=prefix, beat_schedule=static)
        self.scheduler(with_static)
        key = RedBeatSchedulerEntry.generate_key(with_static, 'static')
        self.assertTrue(self.client.exists(key))

        self.scheduler(self.make_app(redbeat_key_prefix=prefix))

        self.assertFalse(self.client.exists(key))
        self.assertEqual(self.client.smembers(ensure_conf(self.app).statics_key), set())

    def test_a_second_beat_cannot_take_the_lock(self):
        first = self.locked_scheduler()

        rival = get_redis(self.make_app(redbeat_key_prefix=ensure_conf(self.app).key_prefix))
        taken = rival.lock(first.lock_key, timeout=first.lock_timeout).acquire(blocking=False)

        self.assertFalse(taken)

    def test_tick_extends_the_lock(self):
        scheduler = self.locked_scheduler()
        self.client.pexpire(scheduler.lock_key, 5000)

        scheduler.tick()

        self.assertGreater(self.client.pttl(scheduler.lock_key), 5000)

    def test_losing_the_lock_exits_non_zero_and_leaves_it_alone(self):
        scheduler = self.locked_scheduler()
        self.client.set(scheduler.lock_key, 'another-beat')

        with self.assertLogs('celery.beat', level='ERROR'):
            with self.assertRaises(SystemExit):
                scheduler.tick()
        with self.assertRaises(SystemExit) as exit:
            scheduler.close()

        self.assertEqual(exit.exception.code, 1)
        self.assertEqual(self.client.get(scheduler.lock_key), 'another-beat')

    def test_close_releases_the_lock(self):
        scheduler = self.locked_scheduler()

        scheduler.close()

        self.assertFalse(self.client.exists(scheduler.lock_key))

    def test_key_expiry_check_reads_the_server_config(self):
        self.assertEqual(check_key_expiry(self.client, 'raise'), [])


@skipUnless(REDIS_URL, 'set REDBEAT_TEST_REDIS_URL to run against a real Redis')
class test_standalone(RealRedisBehaviour, TestCase):
    config = {'redbeat_redis_url': REDIS_URL}


@skipUnless(REDIS_URL, 'set REDBEAT_TEST_REDIS_URL to run against a real Redis')
class test_standalone_with_retry_period(RealRedisBehaviour, TestCase):
    config = {'redbeat_redis_url': REDIS_URL, 'redbeat_redis_options': {'retry_period': 5}}


@skipUnless(SENTINEL, 'set REDBEAT_TEST_SENTINEL to run against a real Redis Sentinel')
class test_sentinel(RealRedisBehaviour, TestCase):
    @property
    def config(self):
        return {
            'redbeat_redis_url': 'redis-sentinel://',
            'redbeat_redis_options': {
                'sentinels': [host_port(SENTINEL)],
                'service_name': 'redbeat-it',
            },
        }


@skipUnless(CLUSTER_NODE, 'set REDBEAT_TEST_CLUSTER_NODE to run against a real Redis Cluster')
class test_cluster_url(RealRedisBehaviour, TestCase):
    @property
    def config(self):
        host, port = host_port(CLUSTER_NODE)
        return {
            'redbeat_redis_url': 'redis-cluster://',
            'redbeat_redis_options': {'startup_nodes': [{'host': host, 'port': port}]},
        }


@skipUnless(CLUSTER_NODE, 'set REDBEAT_TEST_CLUSTER_NODE to run against a real Redis Cluster')
class test_cluster_option(RealRedisBehaviour, TestCase):
    @property
    def config(self):
        return {
            'redbeat_redis_url': 'redis://{}/0'.format(CLUSTER_NODE),
            'redbeat_redis_options': {'cluster': True},
        }

    @expectedFailure
    def test_static_entries_are_installed_and_later_removed(self):
        super().test_static_entries_are_installed_and_later_removed()

    @expectedFailure
    def test_losing_the_lock_exits_non_zero_and_leaves_it_alone(self):
        super().test_losing_the_lock_exits_non_zero_and_leaves_it_alone()
