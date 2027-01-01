import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, call, patch
from zoneinfo import ZoneInfo

from celery import current_app
from celery.contrib.testing.app import TestApp
from celery.schedules import crontab, schedule
from celery.utils.time import maybe_make_aware

from redbeat import RedBeatSchedulerEntry, delete_entries, save_entries
from redbeat.decoder import RedBeatJSONDecoder, from_timestamp, to_timestamp
from tests.basecase import RedBeatCase

CELERY_CONFIG_DEFAULT_KWARGS = {}


class test_RedBeatEntry(RedBeatCase):
    def test_basic_save(self):
        e = self.create_entry()
        e.save()

        expected = {
            'name': 'test',
            'task': 'tasks.test',
            'schedule': e.schedule,
            'args': None,
            'kwargs': CELERY_CONFIG_DEFAULT_KWARGS,
            'options': {},
            'enabled': True,
        }
        expected_key = self.app.redbeat_conf.key_prefix + 'test'

        redis = self.app.redbeat_redis
        value = redis.hget(expected_key, 'definition')
        self.assertEqual(expected, json.loads(value, cls=RedBeatJSONDecoder))
        self.assertEqual(redis.zrank(self.app.redbeat_conf.schedule_key, e.key), 0)
        self.assertEqual(redis.zscore(self.app.redbeat_conf.schedule_key, e.key), e.score)

    def test_from_key_nonexistent_key(self):
        with self.assertRaises(KeyError):
            RedBeatSchedulerEntry.from_key('doesntexist', self.app)

    def test_from_key_missing_meta(self):
        initial = self.create_entry().save()

        loaded = RedBeatSchedulerEntry.from_key(initial.key, self.app)
        self.assertEqual(initial.task, loaded.task)
        self.assertIsNotNone(loaded.last_run_at)

    def test_reschedule_keeps_total_run_count(self):
        ran = self.create_entry().save().next()
        ran.reschedule()

        loaded = RedBeatSchedulerEntry.from_key(ran.key, app=self.app)
        self.assertEqual(loaded.total_run_count, 1)

    def test_from_name(self):
        initial = self.create_entry(name='by-name').save()

        loaded = RedBeatSchedulerEntry.from_name('by-name', app=self.app)
        self.assertEqual(initial.key, loaded.key)
        self.assertEqual(initial.task, loaded.task)

    def make_app_current(self):
        self.addCleanup(current_app._get_current_object().set_current)
        self.app.set_current()

    def test_entry_without_an_app_uses_the_current_app(self):
        self.make_app_current()
        redis = self.app.redbeat_redis

        saved = RedBeatSchedulerEntry('no-app', 'tasks.test', schedule(run_every=60)).save()
        schedule_key = self.app.redbeat_conf.schedule_key
        self.assertEqual(redis.zscore(schedule_key, saved.key), saved.score)

        loaded = RedBeatSchedulerEntry.from_name('no-app')
        self.assertEqual(loaded.rank, 0)
        self.assertEqual(loaded.next().total_run_count, 1)
        loaded.reschedule()
        self.assertEqual(redis.zscore(schedule_key, loaded.key), loaded.score)

        loaded.delete()
        self.assertIsNone(redis.zscore(schedule_key, loaded.key))

    def test_entry_without_an_app_or_schedule_can_be_deleted(self):
        self.make_app_current()
        saved = self.create_entry(name='no-app').save()

        RedBeatSchedulerEntry('no-app').delete()

        self.assertFalse(self.app.redbeat_redis.exists(saved.key))

    def test_entry_without_an_app_keeps_the_app_it_was_created_under(self):
        self.make_app_current()
        entry = RedBeatSchedulerEntry('no-app', 'tasks.test', schedule(run_every=60))

        TestApp().set_current()

        self.assertIs(entry.app, self.app)
        self.assertIs(entry.schedule.app, self.app)

    def test_from_name_nonexistent(self):
        with self.assertRaises(KeyError):
            RedBeatSchedulerEntry.from_name('doesntexist', app=self.app)

    def test_assigned_timedelta_is_saved(self):
        e = self.create_entry().save()
        e.schedule = timedelta(seconds=30)
        e.save()

        loaded = RedBeatSchedulerEntry.from_name(e.name, app=self.app)
        self.assertIsInstance(loaded.schedule, schedule)
        self.assertEqual(loaded.schedule.run_every, timedelta(seconds=30))

    def test_assigned_seconds_become_an_interval(self):
        e = self.create_entry()
        e.schedule = 30

        self.assertIsInstance(e.schedule, schedule)
        self.assertEqual(e.schedule.run_every, timedelta(seconds=30))

    def test_assigned_crontab_is_saved(self):
        e = self.create_entry().save()
        e.schedule = crontab(minute='*/2')
        e.save()

        loaded = RedBeatSchedulerEntry.from_name(e.name, app=self.app)
        self.assertEqual(loaded.schedule, crontab(minute='*/2'))

    def test_next(self):
        initial = self.create_entry().save()
        now = self.app.now()
        # 3.x is naive but 4.x is aware
        now = maybe_make_aware(now)

        n = initial.next(last_run_at=now)

        self.assertIsNotNone(now.tzinfo)
        self.assertEqual(n.last_run_at, now)
        self.assertEqual(initial.total_run_count + 1, n.total_run_count)

        # updated meta was stored into redis
        loaded = RedBeatSchedulerEntry.from_key(initial.key, app=self.app)
        self.assertEqual(loaded.last_run_at, now)
        self.assertEqual(loaded.total_run_count, initial.total_run_count + 1)

        # new entry updated the schedule
        redis = self.app.redbeat_redis
        self.assertEqual(redis.zscore(self.app.redbeat_conf.schedule_key, n.key), n.score)

    def test_next_only_update_last_run_at(self):
        initial = self.create_entry()

        n = initial.next(only_update_last_run_at=True)
        self.assertGreater(n.last_run_at, initial.last_run_at)
        self.assertEqual(n.total_run_count, initial.total_run_count)

    def test_delete(self):
        initial = self.create_entry()
        initial.save()

        e = RedBeatSchedulerEntry.from_key(initial.key, app=self.app)
        e.delete()

        exists = self.app.redbeat_redis.exists(initial.key)
        self.assertFalse(exists)

        score = self.app.redbeat_redis.zrank(self.app.redbeat_conf.schedule_key, initial.key)
        self.assertIsNone(score)

    def test_due_at_never_run(self):
        entry = self.create_entry(last_run_at=datetime.min)

        before = entry._default_now()
        due_at = entry.due_at
        after = entry._default_now()

        self.assertLess(before, due_at)
        self.assertLess(due_at, after)

    def test_due_at(self):
        now = datetime(2021, 9, 1, 0, 0, 20, tzinfo=timezone.utc)
        last_run_at = datetime(2021, 9, 1, 0, 0, 0, tzinfo=timezone.utc)
        s = schedule(run_every=60, nowfun=lambda: now)
        entry = self.create_entry(s=s, last_run_at=last_run_at)

        self.assertEqual(entry.due_at, now + timedelta(seconds=40))

    def test_due_at_overdue(self):
        last_run_at = self.app.now() - timedelta(hours=10)
        entry = self.create_entry(last_run_at=last_run_at)

        before = entry._default_now()
        due_at = entry.due_at

        self.assertLess(last_run_at, due_at)
        self.assertGreater(due_at, before)

    def test_score(self):
        run_every = 61 * 60
        entry = self.create_entry(run_every=run_every)
        entry = entry._next_instance()

        score = entry.score
        expected = entry.last_run_at + timedelta(seconds=run_every)
        expected = expected.replace(microsecond=0)  # discard microseconds, lost in timestamp
        # 3.x returns naive, but 4.x returns aware
        expected = maybe_make_aware(expected)

        self.assertEqual(score, to_timestamp(expected))
        self.assertEqual(expected, from_timestamp(score))

    def test_generate_key(self) -> None:
        entry = self.create_entry()

        key = entry.generate_key(app=self.app, name="mock_task_name")

        self.assertEqual(key, "redbeat:mock_task_name")

    def test_generate_key_without_prior_entry(self) -> None:
        key = RedBeatSchedulerEntry.generate_key(app=self.app, name="mock_task_name")

        self.assertEqual(key, self.app.redbeat_conf.key_prefix + "mock_task_name")

    @patch.object(RedBeatSchedulerEntry, "generate_key")
    def test_key(self, mock_generate_key: MagicMock) -> None:
        entry = self.create_entry()

        key = entry.key

        mock_generate_key.assert_called_once_with(app=self.app, name="test")

        self.assertEqual(key, mock_generate_key.return_value)


class test_RedBeatEntryDST(RedBeatCase):
    config_dict = {'timezone': 'Europe/Paris'}

    def assert_due_at(self, last_run_at, expected):
        s = crontab(hour=10, minute=0, nowfun=lambda: last_run_at, app=self.app)
        entry = self.create_entry(s=s, last_run_at=last_run_at)

        self.assertEqual(entry.due_at, expected)

    def test_due_at_when_the_clocks_go_back(self):
        paris = ZoneInfo('Europe/Paris')
        last_run_at = datetime(2027, 10, 30, 10, 0, 1, tzinfo=paris)

        self.assert_due_at(last_run_at, datetime(2027, 10, 31, 9, 0, tzinfo=timezone.utc))

    def test_due_at_when_the_clocks_go_forward(self):
        paris = ZoneInfo('Europe/Paris')
        last_run_at = datetime(2027, 3, 27, 10, 0, 1, tzinfo=paris)

        self.assert_due_at(last_run_at, datetime(2027, 3, 28, 8, 0, tzinfo=timezone.utc))


class test_many_entries(RedBeatCase):
    def entries(self, count):
        return [self.create_entry(name=f'many-{i}') for i in range(count)]

    def stored(self):
        redis = self.app.redbeat_redis
        hashes = {key: redis.hgetall(key) for key in redis.keys('*many-*')}
        return hashes, redis.zrange(self.app.redbeat_conf.schedule_key, 0, -1, withscores=True)

    def test_save_entries_stores_what_save_stores(self):
        entries = self.entries(3)
        for entry in entries:
            entry.save()
        expected = self.stored()
        self.assertEqual(len(expected[0]), 3)
        self.app.redbeat_redis.flushall()

        save_entries(iter(entries))

        self.assertEqual(self.stored(), expected)

    def test_save_entries_keeps_the_last_run(self):
        ran = self.create_entry(name='many-0').save().next()

        save_entries(self.entries(1))

        loaded = RedBeatSchedulerEntry.from_key(ran.key, app=self.app)
        self.assertEqual(loaded.last_run_at, ran.last_run_at)
        self.assertEqual(loaded.total_run_count, 1)

    def test_delete_entries_needs_only_names(self):
        save_entries(self.entries(3))

        delete_entries(RedBeatSchedulerEntry(f'many-{i}', app=self.app) for i in range(2))

        hashes, schedule = self.stored()
        kept = self.create_entry(name='many-2').key
        self.assertEqual(list(hashes), [kept])
        self.assertEqual([key for key, _ in schedule], [kept])

    def test_every_batch_is_written(self):
        redis = self.app.redbeat_redis
        entries = self.entries(5)
        with patch('redbeat.schedulers.ENTRIES_PER_BATCH', 2):
            with patch.object(redis, 'pipeline', wraps=redis.pipeline) as pipeline:
                save_entries(entries)
            # no transaction=False: a refused command must not leave part of an entry
            self.assertEqual(pipeline.call_args_list, [call()] * 3)
            self.assertEqual(len(self.stored()[0]), 5)

            delete_entries(entries)
            self.assertEqual(self.stored(), ({}, []))

    def test_nothing_is_saved_when_an_entry_cannot_be(self):
        entries = self.entries(3)
        entries[2].args = [object()]

        with patch('redbeat.schedulers.ENTRIES_PER_BATCH', 2), self.assertRaises(TypeError):
            save_entries(entries)

        self.assertEqual(self.stored(), ({}, []))

    def test_no_entries_is_allowed(self):
        save_entries([])
        delete_entries([])
