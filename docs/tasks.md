# Creating Tasks

There are three ways to create a task: Celery's `beat_schedule` setting, the
Python API, and writing to Redis from any language.

## In `beat_schedule`

Beat installs the entries of Celery's [`beat_schedule`][beat_schedule] setting
when it starts:

```python
app.conf.beat_schedule = {
    'add-every-30-seconds': {
        'task': 'tasks.add',
        'schedule': 30.0,
        'args': (16, 16)
    },
}
```

[beat_schedule]: http://docs.celeryproject.org/en/4.0/userguide/periodic-tasks.html#beat-entries

## From Python

Save a `RedBeatSchedulerEntry`, where `app` is your Celery application:

```python
from celery.schedules import schedule
from redbeat import RedBeatSchedulerEntry

interval = schedule(run_every=60)  # seconds
entry = RedBeatSchedulerEntry('task-name', 'tasks.some_task', interval, args=['arg1', 2], app=app)
entry.save()
```

RedBeat stores interval, crontab and `redbeat.schedules.rrule` schedules.
Any other schedule (`solar`, for one) raises `TypeError` in `save()`, and a
schedule's `nowfun` is not stored.

A new interval or crontab entry first runs at its next occurrence, not
immediately.

## From any language

Write the entry's hash, then add its key to the schedule:

```console
redis-cli hset redbeat:task-name definition '{"name": "task-name", "task": "tasks.some_task", "schedule": {"__type__": "interval", "every": 60, "relative": false}}'
redis-cli zadd redbeat::schedule 0 redbeat:task-name
```

Both keys start with [`redbeat_key_prefix`](config.md#redbeat_key_prefix), here
the default `redbeat:`. The hash key, the sorted-set member and the prefix plus
`name` must all be the same string.

The score tells Beat when to look at the entry, as a UNIX timestamp. An entry
created this way has never run, so Beat sends it as soon as it looks, then
follows the schedule. To wait for the first occurrence instead, create the entry
from Python.

`definition` is JSON:

```json
{
    "name": "task-name",
    "task": "tasks.some_task",
    "schedule": {"__type__": "crontab", "minute": "5", "day_of_week": "monday"},
    "args": ["param1", "param2"],
    "kwargs": {"max_targets": 100},
    "options": {"queue": "my_queue"},
    "enabled": true
}
```

`args`, `kwargs`, `options` and `enabled` are optional. `schedule` is one of:

| `__type__` | Fields |
| --- | --- |
| `interval` | `every`, in seconds, and `relative`. Both are required. |
| `crontab` | `minute`, `hour`, `day_of_week`, `day_of_month` and `month_of_year`, as strings. Each defaults to `*`. |
| `rrule` | `freq` (`"DAILY"`, `"MONTHLY"`, ...) and any other [`dateutil.rrule`][rrule] argument. `dtstart` and `until` are UNIX timestamps. Always set `dtstart`: without it the rule starts over from the current time whenever Beat loads the entry. |

[rrule]: https://dateutil.readthedocs.io/en/stable/rrule.html

## Listing Tasks

RedBeat keeps every saved entry in a sorted set at `<redbeat_key_prefix>:schedule`,
scored by the next time each task is due. To enumerate the whole schedule, read the
keys out of that set and load each one with `RedBeatSchedulerEntry.from_key()`:

```python
from redbeat import RedBeatSchedulerEntry
from redbeat.schedulers import ensure_conf, get_redis

conf = ensure_conf(app)
keys = get_redis(app).zrange(conf.schedule_key, 0, -1)
entries = [RedBeatSchedulerEntry.from_key(key, app=app) for key in keys]
```

A single entry can be loaded by name:

```python
entry = RedBeatSchedulerEntry.from_name('task-name', app=app)
```

`from_name()` raises `KeyError` if no such task is stored.

!!! note
    `RedBeatScheduler.schedule` is **not** an accessor for the stored schedule. It
    is the per-tick query Beat uses to find work: it returns only the tasks due now,
    plus at most one task due within the next `max_interval` so Beat can size its
    sleep. Called outside a running Beat it will usually return `{}`, even when the
    schedule holds many tasks. Use the sorted set walk above to list everything.

## Updating tasks

Load an existing entry to change its frequency. Assign the new schedule and call
`save()`. Here, `app` is Beat's configured Celery application and `task-name`
is an existing entry:

```python
from datetime import timedelta
from redbeat import RedBeatSchedulerEntry

entry = RedBeatSchedulerEntry.from_name('task-name', app=app)
entry.schedule = timedelta(seconds=30)
entry.save()
```

`schedule` accepts anything the entry's constructor does: a number of seconds, a
`timedelta`, or a schedule object such as `crontab`:

```python
from celery.schedules import crontab

entry.schedule = crontab(minute='*/2')
entry.save()
```

`save()` writes the definition and updates the entry's position in the schedule.
It preserves existing runtime metadata, including `last_run_at` and
`total_run_count`. Beat can use the updated definition without restarting.
Call `save()` after changing `schedule`, `args`, `kwargs`, `options` or
`enabled`.

Load the entry rather than constructing a new one: a new
`RedBeatSchedulerEntry` has `last_run_at` set to now, so saving it over an
existing entry keeps the stored metadata but scores the entry from now. For
an interval schedule that moves the next run to one full interval from now.

## Resetting the last run time

`reschedule()` sets `last_run_at` to the current time and updates the entry's
position in the schedule. It leaves the saved task definition unchanged, so it
does not persist a new frequency or arguments:

```python
entry.reschedule()
```

Pass `last_run_at` explicitly to use a particular timestamp:

```python
entry.reschedule(last_run_at=app.now())
```

`total_run_count` is kept.

## Metadata

The `meta` field of an entry's hash holds its run history:

```json
{
    "last_run_at": {
        "__type__": "datetime",
        "year": 2015,
        "month": 12,
        "day": 29,
        "hour": 16,
        "minute": 45,
        "second": 0,
        "microsecond": 231,
        "timezone": "UTC"
    },
    "total_run_count": 23
}
```

`last_run_at` is when Beat sent the task. A task can set it to when it ran, so
that an interval counts from the last execution instead. Use
`reschedule(last_run_at=...)` for that: writing `meta` directly does not move the
entry's score, so Beat acts on it only once the old score comes due.

## Clearing Tasks

`clear_schedule()` removes every entry saved at runtime and returns how many
it removed:

```python
from redbeat import clear_schedule

clear_schedule(app)
```

It is safe to call while Beat runs. It leaves alone:

- Entries defined in `beat_schedule`. Beat reinstalls them at every start, so
  deleting them would not last, and keeping them keeps their run history. To
  drop one for good, remove it from `beat_schedule`; Beat deletes it at its
  next start. To reset them too, delete the entries with `delete()` and
  restart Beat.
- Beat's lock.
- Tasks Beat has already sent. They are in the broker queue and will still run;
  revoking them is Celery's job (`app.control.revoke`).

To delete a single entry, load it and call `delete()`, which removes both its
hash and its place in the schedule.

## Queues and routing

Beat only sees options set on the task decorator, such as
`@shared_task(queue='my_queue')`, when the beat process has imported the
module that defines the task. If it has not, beat sends the task by name and it
goes to the default queue, `celery`. So if a task decorated with a queue keeps
arriving on `celery`, beat has not imported its module.

There are three ways to send it to the right queue.

Import the task modules in beat by listing them in `include` on the app beat
runs (see [task registration][task-registration]):

```python
app = Celery('proj', include=['proj.tasks'])
```

Then start beat with that app:

```console
celery -A proj beat -S redbeat.RedBeatScheduler
```

Route the task by name with [`task_routes`][task_routes], which works whether or not beat has
imported it:

```python
app.conf.task_routes = {'proj.tasks.some_task': {'queue': 'my_queue'}}
```

Set the queue on the entry itself with `options` (see [beat entry fields][beat-entry-fields]):

```python
entry = RedBeatSchedulerEntry('task-name', 'proj.tasks.some_task', interval,
                              options={'queue': 'my_queue'}, app=app)
entry.save()
```

A JSON definition takes the same `"options"` key.

[task-registration]: https://docs.celeryq.dev/en/stable/userguide/tasks.html
[task_routes]: https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-routes
[beat-entry-fields]: https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html#available-fields
