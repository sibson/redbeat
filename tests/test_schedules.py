import copy
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from celery.utils.time import timezone

from redbeat.schedules import rrule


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


class test_rrule_copy(TestCase):
    def test_copy_has_the_same_occurrences(self):
        original = rrule('DAILY', dtstart=datetime(2025, 1, 1), count=3)

        copied = copy.copy(original)

        self.assertIsNot(copied, original)
        self.assertEqual(list(copied.rrule), list(original.rrule))


class test_rrule_near(TestCase):
    def assert_same_next_run(self, when, freq, **kwargs):
        r = rrule(freq, **kwargs)
        near = r._rrule_near(when)
        self.assertIsNot(near, r.rrule)
        self.assertEqual(near.after(when), r.rrule.after(when))

    def test_keeps_the_phase_of_the_interval(self):
        dtstart = datetime(2026, 1, 1, 0, 0, 7, tzinfo=timezone.utc)
        when = datetime(2026, 1, 20, 12, 34, 56, tzinfo=timezone.utc)
        self.assert_same_next_run(when, 'SECONDLY', dtstart=dtstart, interval=7001)
        self.assert_same_next_run(when, 'MINUTELY', dtstart=dtstart, interval=7)
        self.assert_same_next_run(when, 'HOURLY', dtstart=dtstart, interval=5)
        self.assert_same_next_run(when, 'DAILY', dtstart=dtstart, interval=3)
        dtstart -= timedelta(weeks=20)
        self.assert_same_next_run(when, 'WEEKLY', dtstart=dtstart, interval=2)

    def test_keeps_filters_and_until(self):
        dtstart = datetime(2026, 1, 1, tzinfo=timezone.utc)
        when = datetime(2026, 1, 20, 12, 34, 56, tzinfo=timezone.utc)
        self.assert_same_next_run(when, 'MINUTELY', dtstart=dtstart, byhour=[3], byweekday=[4])
        self.assert_same_next_run(when, 'MINUTELY', dtstart=dtstart, until=when)

    def test_same_next_run_after_the_clocks_go_forward(self):
        toronto = ZoneInfo('America/Toronto')
        dtstart = datetime(2026, 3, 1, tzinfo=toronto)
        # 02:30 does not exist that day and is read as 03:30
        when = datetime(2026, 3, 8, 3, 5, tzinfo=toronto).astimezone(timezone.utc)
        self.assert_same_next_run(when, 'MINUTELY', dtstart=dtstart)

    def test_same_next_run_after_a_three_hour_clock_change(self):
        dtstart = datetime(2022, 9, 20, tzinfo=ZoneInfo('Antarctica/Casey'))
        when = datetime(2022, 10, 1, 16, 31, tzinfo=timezone.utc)
        self.assert_same_next_run(when, 'MINUTELY', dtstart=dtstart)

    def test_keeps_bysetpos_when_dtstart_is_midweek(self):
        dtstart = datetime(2025, 12, 13, 9, tzinfo=timezone.utc)
        when = datetime(2026, 3, 28, 23, tzinfo=timezone.utc)
        self.assert_same_next_run(
            when, 'WEEKLY', dtstart=dtstart, byweekday=[0, 1, 4, 6], bysetpos=1
        )

    def test_a_rule_with_a_count_is_not_moved(self):
        r = rrule('MINUTELY', dtstart=datetime(2026, 1, 1, tzinfo=timezone.utc), count=5)
        self.assertIs(r._rrule_near(datetime(2026, 2, 1, tzinfo=timezone.utc)), r.rrule)
