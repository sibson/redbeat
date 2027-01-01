import copy
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from celery.utils.time import timezone

from redbeat.schedulers import RedBeatSchedulerEntry
from redbeat.schedules import rrule
from tests.basecase import RedBeatCase

CREATED_AT = datetime(2017, 12, 9, 21, 19, 58, tzinfo=dt_timezone.utc)


@patch.object(rrule, 'now', datetime.utcnow)
@patch.object(rrule, 'utc_enabled', True)
@patch.object(rrule, 'tz', timezone.utc)
class test_rrule_remaining_estimate(TestCase):
    def test_freq(self):
        r = rrule('MINUTELY', dtstart=datetime.utcnow() + timedelta(minutes=1))
        eta_from_now = r.remaining_estimate(datetime.utcnow())
        eta_after_one_minute = r.remaining_estimate(datetime.utcnow() + timedelta(minutes=1))
        self.assertTrue(eta_from_now.total_seconds() > 0)
        self.assertTrue(eta_after_one_minute.total_seconds() > 0)

    def test_freq__with_single_count(self):
        r = rrule('MINUTELY', dtstart=datetime.utcnow() + timedelta(minutes=1), count=1)
        eta_from_now = r.remaining_estimate(datetime.utcnow())
        eta_after_one_minute = r.remaining_estimate(datetime.utcnow() + timedelta(minutes=1))
        self.assertTrue(eta_from_now.total_seconds() > 0)
        self.assertEqual(eta_after_one_minute, None)

    def test_freq__with_multiple_count(self):
        r = rrule('MINUTELY', dtstart=datetime.utcnow() + timedelta(minutes=1), count=2)
        eta_from_now = r.remaining_estimate(datetime.utcnow())
        eta_after_one_minute = r.remaining_estimate(datetime.utcnow() + timedelta(minutes=1))
        eta_after_two_minutes = r.remaining_estimate(datetime.utcnow() + timedelta(minutes=2))
        self.assertTrue(eta_from_now.total_seconds() > 0)
        self.assertTrue(eta_after_one_minute.total_seconds() > 0)
        self.assertEqual(eta_after_two_minutes, None)


@patch.object(rrule, 'now', datetime.utcnow)
@patch.object(rrule, 'utc_enabled', True)
@patch.object(rrule, 'tz', timezone.utc)
class test_rrule_is_due(TestCase):
    def test_freq__starting_now(self):
        r = rrule('MINUTELY', dtstart=datetime.utcnow())
        # Assuming job was never run, i.e. last_run_at == epoch
        is_due, next = r.is_due(datetime(1970, 1, 1))
        self.assertTrue(is_due)
        self.assertTrue(next > 0)

    def test_freq__starts_after_one_minute(self):
        r = rrule('MINUTELY', dtstart=datetime.utcnow() + timedelta(minutes=1))
        is_due, next = r.is_due(datetime.utcnow())
        self.assertFalse(is_due)
        self.assertTrue(next > 0)

    def test_freq__with_single_count(self):
        r = rrule('MINUTELY', dtstart=datetime.utcnow(), count=1)
        # If job was never run, it should be due and have
        # no ETA for the following occurrence.
        is_due, next = r.is_due(datetime(1970, 1, 1))
        self.assertTrue(is_due)
        self.assertEqual(next, None)
        # It should not be due if it was already run once.
        is_due, next = r.is_due(datetime.utcnow())
        self.assertFalse(is_due)
        self.assertEqual(next, None)

    def test_freq__with_multiple_count(self):
        r = rrule('MINUTELY', dtstart=datetime.utcnow(), count=2)
        is_due, next = r.is_due(datetime(1970, 1, 1))
        self.assertTrue(is_due)
        self.assertTrue(next > 0)
        # There should still be one more occurrence remaining
        # if it was run once after dtstart.
        is_due, next = r.is_due(datetime.utcnow())
        self.assertFalse(is_due)
        self.assertTrue(next > 0)
        # There should be no more occurrences after one minute.
        is_due, next = r.is_due(datetime.utcnow() + timedelta(minutes=1))
        self.assertFalse(is_due)
        self.assertEqual(next, None)


class test_rrule_entry_first_occurrence(RedBeatCase):
    def test_due_at_dtstart_without_explicit_dtstart(self):
        schedule = rrule('MINUTELY', interval=3, count=4, nowfun=lambda: CREATED_AT)
        self.assertEqual(schedule.dtstart, CREATED_AT)

        entry = self.create_entry(s=schedule)

        self.assertIsNone(entry.last_run_at)
        self.assertEqual(entry.due_at, CREATED_AT)
        self.assertEqual(entry.is_due(), (True, 180))

    def test_due_now_when_entry_is_created_after_dtstart(self):
        now = [CREATED_AT]
        schedule = rrule('MINUTELY', interval=3, count=4, nowfun=lambda: now[0])
        now[0] = CREATED_AT + timedelta(seconds=5)

        entry = self.create_entry(s=schedule)

        self.assertEqual(entry.due_at, now[0])
        self.assertTrue(entry.is_due()[0])

    def test_due_at_future_dtstart(self):
        dtstart = CREATED_AT + timedelta(hours=1)
        schedule = rrule('HOURLY', dtstart=dtstart, nowfun=lambda: CREATED_AT)

        entry = self.create_entry(s=schedule)

        self.assertEqual(entry.due_at, dtstart)
        self.assertFalse(entry.is_due()[0])

    def test_next_occurrence_follows_first_run(self):
        now = [CREATED_AT]
        schedule = rrule('MINUTELY', interval=3, count=4, nowfun=lambda: now[0])
        entry = self.create_entry(s=schedule).save()

        now[0] = CREATED_AT + timedelta(seconds=1)
        entry = entry.next()

        self.assertEqual(entry.last_run_at, now[0])
        self.assertEqual(entry.due_at, CREATED_AT + timedelta(minutes=3))

    def test_not_run_survives_save_and_load(self):
        schedule = rrule('MINUTELY', interval=3, count=4, nowfun=lambda: CREATED_AT)
        self.create_entry(s=schedule).save()

        key = RedBeatSchedulerEntry.generate_key(self.app, 'test')
        loaded = RedBeatSchedulerEntry.from_key(key, app=self.app)

        self.assertIsNone(loaded.last_run_at)
        self.assertTrue(loaded.is_due()[0])

    def test_explicit_last_run_at_is_kept(self):
        schedule = rrule('MINUTELY', interval=3, count=4, nowfun=lambda: CREATED_AT)

        entry = self.create_entry(s=schedule, last_run_at=CREATED_AT)

        self.assertEqual(entry.last_run_at, CREATED_AT)
        self.assertEqual(entry.due_at, CREATED_AT + timedelta(minutes=3))

    def test_no_due_at_once_the_rrule_is_exhausted(self):
        schedule = rrule('MINUTELY', count=1, nowfun=lambda: CREATED_AT)

        entry = self.create_entry(s=schedule, last_run_at=CREATED_AT + timedelta(seconds=1))

        self.assertIsNone(entry.due_at)

    def test_never_run_rrule_without_occurrences_is_not_scheduled(self):
        dtstart = CREATED_AT - timedelta(hours=2)
        schedule = rrule(
            'HOURLY', dtstart=dtstart, until=dtstart, byminute=30, nowfun=lambda: CREATED_AT
        )

        entry = self.create_entry(s=schedule)
        entry.last_run_at = None

        self.assertIsNone(entry.due_at)
        self.assertEqual(entry.score, -1)
        self.assertFalse(entry.is_due()[0])

    def test_past_dtstart_waits_for_the_next_occurrence(self):
        dtstart = CREATED_AT - timedelta(days=30, hours=6)
        schedule = rrule('DAILY', dtstart=dtstart, nowfun=lambda: CREATED_AT)

        entry = self.create_entry(s=schedule)

        self.assertEqual(entry.due_at, CREATED_AT + timedelta(hours=18))
        self.assertFalse(entry.is_due()[0])

    def test_past_until_never_runs(self):
        schedule = rrule(
            'HOURLY',
            dtstart=CREATED_AT - timedelta(hours=5),
            until=CREATED_AT - timedelta(hours=1),
            nowfun=lambda: CREATED_AT,
        )

        entry = self.create_entry(s=schedule)

        self.assertEqual(entry.score, -1)
        self.assertFalse(entry.is_due()[0])

    def test_never_run_disabled_entry_is_due_at_dtstart(self):
        dtstart = CREATED_AT + timedelta(hours=1)
        schedule = rrule('HOURLY', dtstart=dtstart, nowfun=lambda: CREATED_AT)

        entry = self.create_entry(s=schedule, enabled=False)
        entry.last_run_at = None

        self.assertEqual(entry.due_at, dtstart)

    def test_never_run_due_at_when_the_clocks_go_back(self):
        now = datetime(2027, 10, 30, 10, 0, tzinfo=ZoneInfo('Europe/Paris'))
        dtstart = datetime(2027, 10, 31, 9, 0, tzinfo=dt_timezone.utc)
        schedule = rrule('DAILY', dtstart=dtstart, nowfun=lambda: now)

        entry = self.create_entry(s=schedule)
        entry.last_run_at = None

        self.assertEqual(entry.due_at, dtstart)

    def test_entry_keeps_celery_default_for_other_schedules(self):
        entry = self.create_entry()

        self.assertIsNotNone(entry.last_run_at)


class test_rrule_copy(TestCase):
    def test_copy_has_the_same_occurrences(self):
        original = rrule('DAILY', dtstart=datetime(2025, 1, 1), count=3)

        copied = copy.copy(original)

        self.assertIsNot(copied, original)
        self.assertEqual(list(copied.rrule), list(original.rrule))
