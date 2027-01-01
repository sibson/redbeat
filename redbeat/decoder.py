import calendar
import json
import zoneinfo
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Protocol, cast

from celery.schedules import crontab, schedule
from celery.utils.time import LocalTimezone
from dateutil.rrule import weekday

from .schedules import rrule


class CrontabFields(Protocol):
    _orig_minute: object
    _orig_hour: object
    _orig_day_of_week: object
    _orig_day_of_month: object
    _orig_month_of_year: object
    nowfun: object


class IntervalFields(Protocol):
    run_every: timedelta


def to_timestamp(dt: datetime) -> int:
    """convert local tz aware datetime to seconds since the epoch"""
    return calendar.timegm(dt.utctimetuple())


def get_utcoffset_minutes(dt: datetime) -> float:
    """calculates timezone utc offset, returns minutes relative to utc"""
    utcoffset = dt.utcoffset()
    return utcoffset.total_seconds() / 60 if utcoffset else 0


def from_timestamp(seconds: float, tz_minutes: float = 0) -> datetime:
    """convert seconds since the epoch to an UTC aware datetime"""
    tz = timezone(timedelta(minutes=tz_minutes)) if tz_minutes else timezone.utc
    return datetime.fromtimestamp(seconds, tz=tz)


def same_offsets_for_a_year(start: datetime, tz: tzinfo) -> bool:
    days = (start.astimezone(timezone.utc) + timedelta(days=n) for n in range(366))
    return all(
        day.astimezone(start.tzinfo).utcoffset() == day.astimezone(tz).utcoffset() for day in days
    )


class RedBeatJSONDecoder(json.JSONDecoder):
    def __init__(self, *args: Any, **kargs: Any) -> None:
        super().__init__(object_hook=self.dict_to_object, *args, **kargs)

    def dict_to_object(self, d: dict[str, Any]) -> object:
        if '__type__' not in d:
            return d

        objtype = d.pop('__type__')

        if objtype == 'datetime':
            zone = d.pop('timezone', 'UTC')
            try:
                tzinfo: timezone | zoneinfo.ZoneInfo = timezone(timedelta(minutes=(zone / 60)))
            except TypeError:
                tzinfo = zoneinfo.ZoneInfo(zone)
            return datetime(tzinfo=tzinfo, **d)

        if objtype == 'interval':
            return schedule(run_every=d['every'], relative=d['relative'])

        if objtype == 'crontab':
            return crontab(**d)

        if objtype == 'weekday':
            return weekday(**d)

        if objtype == 'rrule':
            # Decode timestamp values into datetime objects
            for key, tz_key in [('dtstart', 'dtstart_tz'), ('until', 'until_tz')]:
                timestamp = d.get(key)
                tz_minutes = d.pop(tz_key, 0)
                if timestamp is not None:
                    d[key] = from_timestamp(timestamp, tz_minutes)
            return rrule(**d)

        d['__type__'] = objtype

        return d


class RedBeatJSONEncoder(json.JSONEncoder):
    def default(self, obj: object) -> dict[str, Any]:
        if isinstance(obj, datetime):
            if obj.tzinfo is None:
                timezone: str | float = 'UTC'
            elif hasattr(obj.tzinfo, 'key'):
                timezone = obj.tzinfo.key
            else:
                offset = obj.utcoffset()
                if offset is None:
                    raise ValueError('timezone %r has no UTC offset' % obj.tzinfo)
                timezone = offset.total_seconds()

            return {
                '__type__': 'datetime',
                'year': obj.year,
                'month': obj.month,
                'day': obj.day,
                'hour': obj.hour,
                'minute': obj.minute,
                'second': obj.second,
                'microsecond': obj.microsecond,
                'timezone': timezone,
            }

        if isinstance(obj, crontab):
            fields = cast(CrontabFields, obj)
            app_tz = obj.app.timezone
            # Celery before 5.6 uses LocalTimezone for host local time, and its
            # offsets are wrong west of UTC, so nothing can be compared with it
            if fields.nowfun and not isinstance(app_tz, LocalTimezone):
                now = obj.maybe_make_aware(obj.now())
                if not same_offsets_for_a_year(now, app_tz):
                    raise ValueError(
                        'RedBeat does not store the nowfun of a crontab, so %r would run in '
                        'the app timezone %s, not in %s' % (obj, app_tz, now.tzinfo)
                    )
            return {
                '__type__': 'crontab',
                'minute': fields._orig_minute,
                'hour': fields._orig_hour,
                'day_of_week': fields._orig_day_of_week,
                'day_of_month': fields._orig_day_of_month,
                'month_of_year': fields._orig_month_of_year,
            }

        if isinstance(obj, rrule):
            res: dict[str, Any] = {
                '__type__': 'rrule',
                'freq': obj.freq,
                'interval': obj.interval,
                'wkst': obj.wkst,
                'count': obj.count,
                'bysetpos': obj.bysetpos,
                'bymonth': obj.bymonth,
                'bymonthday': obj.bymonthday,
                'byyearday': obj.byyearday,
                'byeaster': obj.byeaster,
                'byweekno': obj.byweekno,
                'byweekday': obj.byweekday,
                'byhour': obj.byhour,
                'byminute': obj.byminute,
                'bysecond': obj.bysecond,
            }

            # Convert datetime objects to timestamps
            if obj.dtstart:
                res['dtstart'] = to_timestamp(obj.dtstart)
                res['dtstart_tz'] = get_utcoffset_minutes(obj.dtstart)

            if obj.until:
                res['until'] = to_timestamp(obj.until)
                res['until_tz'] = get_utcoffset_minutes(obj.until)

            return res

        if isinstance(obj, weekday):
            res = {'__type__': 'weekday', 'wkday': obj.weekday}
            if obj.n is not None:
                res['n'] = obj.n
            return res

        if isinstance(obj, schedule):
            return {
                '__type__': 'interval',
                'every': cast(IntervalFields, obj).run_every.total_seconds(),
                'relative': bool(obj.relative),
            }

        return super().default(obj)
