import copy
import pickle
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from celery.utils.time import timezone
from dateutil.rrule import FR, MO, MONTHLY, SU

from redbeat.schedules import rrule


def fixed_now():
    return datetime(2025, 1, 1, tzinfo=dt_timezone.utc)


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


class test_rrule_remaining_estimate_across_clock_change(TestCase):
    NEW_YORK = ZoneInfo('America/New_York')

    def remaining(self, now, dtstart):
        now = now.replace(tzinfo=self.NEW_YORK)
        r = rrule('DAILY', dtstart=dtstart.replace(tzinfo=self.NEW_YORK), nowfun=lambda: now)
        return r.remaining_estimate(now)

    def test_night_is_an_hour_longer_when_clocks_go_back(self):
        remaining = self.remaining(datetime(2025, 11, 1, 22), dtstart=datetime(2025, 10, 1, 9))
        self.assertEqual(remaining, timedelta(hours=12))

    def test_night_is_an_hour_shorter_when_clocks_go_forward(self):
        remaining = self.remaining(datetime(2025, 3, 8, 22), dtstart=datetime(2025, 2, 1, 9))
        self.assertEqual(remaining, timedelta(hours=10))


class test_rrule_copy(TestCase):
    ARGS = {
        'freq': MONTHLY,
        'dtstart': datetime(2025, 1, 1, 9, 30, tzinfo=ZoneInfo('America/New_York')),
        'interval': 2,
        'wkst': SU,
        'count': None,
        'until': datetime(2030, 1, 1, tzinfo=dt_timezone.utc),
        'bysetpos': 1,
        'bymonth': (1, 3, 5),
        'bymonthday': (1, 2, 3, 4, 5, 6, 7),
        'byyearday': tuple(range(1, 200)),
        'byeaster': tuple(range(-150, 150)),
        'byweekno': tuple(range(1, 30)),
        'byweekday': (MO(1), FR),
        'byhour': (9, 17),
        'byminute': 30,
        'bysecond': 15,
    }

    COPIERS = {
        'copy': copy.copy,
        'deepcopy': copy.deepcopy,
        'pickle': lambda schedule: pickle.loads(pickle.dumps(schedule)),
    }

    def assert_same_rule(self, copied, original):
        self.assertIsInstance(copied, rrule)
        for field in self.ARGS:
            self.assertEqual(getattr(copied, field), getattr(original, field), field)
        self.assertIs(copied.nowfun, original.nowfun)

    def test_every_field_survives(self):
        original = rrule(**self.ARGS, nowfun=fixed_now)

        for name, copier in self.COPIERS.items():
            with self.subTest(name):
                self.assert_same_rule(copier(original), original)

    def test_count_and_default_dtstart_survive(self):
        original = rrule('DAILY', count=3)

        for name, copier in self.COPIERS.items():
            with self.subTest(name):
                copied = copier(original)
                self.assert_same_rule(copied, original)
                self.assertEqual(list(copied.rrule), list(original.rrule))
