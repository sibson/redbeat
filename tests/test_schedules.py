import copy
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from dateutil import rrule as dateutil_rrule

from redbeat.schedules import rrule

NOW = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def minutely(**kwargs):
    return rrule('MINUTELY', nowfun=lambda: NOW, **kwargs)


class test_rrule_freq(TestCase):
    def test_names_match_dateutil(self):
        names = ('YEARLY', 'MONTHLY', 'WEEKLY', 'DAILY', 'HOURLY', 'MINUTELY', 'SECONDLY')
        for name in names:
            with self.subTest(name):
                self.assertEqual(rrule(name.lower()).freq, getattr(dateutil_rrule, name))


class test_rrule_remaining_estimate(TestCase):
    def test_counts_from_now_to_the_occurrence_after_last_run_at(self):
        r = minutely(dtstart=NOW + MINUTE)

        self.assertEqual(r.remaining_estimate(NOW), MINUTE)
        self.assertEqual(r.remaining_estimate(NOW + MINUTE), 2 * MINUTE)

    def test_none_after_the_last_occurrence(self):
        r = minutely(dtstart=NOW + MINUTE, count=2)

        self.assertEqual(r.remaining_estimate(NOW + MINUTE), 2 * MINUTE)
        self.assertIsNone(r.remaining_estimate(NOW + 2 * MINUTE))


class test_rrule_is_due(TestCase):
    def test_late_run_waits_for_the_next_occurrence(self):
        r = minutely(dtstart=NOW - timedelta(seconds=10))

        self.assertEqual(r.is_due(datetime(1970, 1, 1)), (True, 50))

    def test_naive_times_are_accepted(self):
        naive = NOW.replace(tzinfo=None)
        r = rrule('MINUTELY', dtstart=naive, nowfun=lambda: naive)

        self.assertEqual(r.is_due(naive), (False, 60))

    def test_not_due_before_dtstart(self):
        self.assertEqual(minutely(dtstart=NOW + MINUTE).is_due(NOW), (False, 60))

    def test_last_occurrence_has_no_next_run(self):
        r = minutely(dtstart=NOW, count=1)

        self.assertEqual(r.is_due(datetime(1970, 1, 1)), (True, None))
        self.assertEqual(r.is_due(NOW), (False, None))

    def test_runs_until_the_count_is_used_up(self):
        r = minutely(dtstart=NOW, count=2)

        self.assertEqual(r.is_due(datetime(1970, 1, 1)), (True, 60))
        self.assertEqual(r.is_due(NOW), (False, 60))
        self.assertEqual(r.is_due(NOW + MINUTE), (False, None))


class test_rrule_copy(TestCase):
    def test_copy_has_the_same_occurrences(self):
        original = rrule('DAILY', dtstart=datetime(2025, 1, 1), count=3)

        copied = copy.copy(original)

        self.assertIsNot(copied, original)
        self.assertEqual(list(copied.rrule), list(original.rrule))
