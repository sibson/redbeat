from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, TypeAlias

from celery.schedules import BaseSchedule as schedule
from celery.schedules import schedstate
from dateutil.rrule import DAILY, HOURLY, MINUTELY, MONTHLY, SECONDLY, WEEKLY, YEARLY
from dateutil.rrule import rrule as dateutil_rrule
from dateutil.rrule import weekday

Frequency: TypeAlias = Literal[0, 1, 2, 3, 4, 5, 6]
IntOrInts: TypeAlias = int | Sequence[int]


class rrule(schedule):
    RRULE_REPR = (
        '<rrule: freq: {0.freq}, dtstart: {0.dtstart}, interval: {0.interval}, '
        'wkst: {0.wkst}, count: {0.count}, until: {0.until}, bysetpos: {0.bysetpos}, '
        'bymonth: {0.bymonth}, bymonthday: {0.bymonthday}, byyearday: {0.byyearday}, '
        'byeaster: {0.byeaster}, byweekno: {0.byweekno}, byweekday: {0.byweekday}, '
        'byhour: {0.byhour}, byminute: {0.byminute}, bysecond: {0.bysecond}>'
    )

    FREQ_MAP: dict[str, Frequency] = {
        'YEARLY': YEARLY,
        'MONTHLY': MONTHLY,
        'WEEKLY': WEEKLY,
        'DAILY': DAILY,
        'HOURLY': HOURLY,
        'MINUTELY': MINUTELY,
        'SECONDLY': SECONDLY,
    }

    def __init__(
        self,
        freq: str | Frequency,
        dtstart: datetime | None = None,
        interval: int = 1,
        wkst: weekday | int | None = None,
        count: int | None = None,
        until: datetime | None = None,
        bysetpos: IntOrInts | None = None,
        bymonth: IntOrInts | None = None,
        bymonthday: IntOrInts | None = None,
        byyearday: IntOrInts | None = None,
        byeaster: IntOrInts | None = None,
        byweekno: IntOrInts | None = None,
        byweekday: IntOrInts | weekday | Sequence[weekday] | None = None,
        byhour: IntOrInts | None = None,
        byminute: IntOrInts | None = None,
        bysecond: IntOrInts | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)

        if type(freq) is str:
            freq_str = freq.upper()
            assert freq_str in rrule.FREQ_MAP
            freq = rrule.FREQ_MAP[freq_str]

        dtstart = self.maybe_make_aware(dtstart) if dtstart else self.maybe_make_aware(self.now())
        until = self.maybe_make_aware(until) if until else None

        self.freq: Frequency = freq  # type: ignore[assignment]
        self.dtstart = dtstart
        self.interval = interval
        self.wkst = wkst
        self.count = count
        self.until = until
        self.bysetpos = bysetpos
        self.bymonth = bymonth
        self.bymonthday = bymonthday
        self.byyearday = byyearday
        self.byeaster = byeaster
        self.byweekno = byweekno
        self.byweekday = byweekday
        self.byhour = byhour
        self.byminute = byminute
        self.bysecond = bysecond
        self.rrule = dateutil_rrule(
            self.freq,
            dtstart,
            interval,
            wkst,
            count,
            until,
            bysetpos,
            bymonth,
            bymonthday,
            byyearday,
            byeaster,
            byweekno,
            byweekday,
            byhour,
            byminute,
            bysecond,
        )

    def remaining_estimate(  # type: ignore[override]
        self, last_run_at: datetime
    ) -> timedelta | None:
        last_run_at = self.maybe_make_aware(last_run_at)
        next_run = self.rrule.after(last_run_at)
        if next_run:
            next_run = self.maybe_make_aware(next_run)
            now = self.maybe_make_aware(self.now())
            delta = next_run.astimezone(timezone.utc) - now.astimezone(timezone.utc)
            return delta
        return None

    def is_due(self, last_run_at: datetime) -> schedstate:
        rem_delta = self.remaining_estimate(last_run_at)
        if rem_delta is not None:
            rem: float | None = max(rem_delta.total_seconds(), 0)
            due = rem == 0
            if due:
                rem_delta = self.remaining_estimate(self.now())
                if rem_delta is not None:
                    rem = max(rem_delta.total_seconds(), 0)
                else:
                    rem = None
            return schedstate(due, rem)  # type: ignore[arg-type]
        return schedstate(False, None)  # type: ignore[arg-type]

    def __repr__(self) -> str:
        return self.RRULE_REPR.format(self)

    def __reduce__(self) -> tuple[type, tuple[Any, ...], dict[str, Any]]:
        return (
            self.__class__,
            (
                self.freq,
                self.dtstart,
                self.interval,
                self.wkst,
                self.count,
                self.until,
                self.bysetpos,
                self.bymonth,
                self.bymonthday,
                self.byyearday,
                self.byeaster,
                self.byweekno,
                self.byweekday,
                self.byhour,
                self.byminute,
                self.bysecond,
            ),
            {'nowfun': self.nowfun},  # type: ignore[attr-defined]
        )
