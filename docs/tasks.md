# Creating Tasks

You can use Celery's usual way to define static tasks or you can insert tasks
directly into Redis. The config option is called [`beat_schedule`][beat_schedule], e.g.:

```python
app.conf.beat_schedule = {
    'add-every-30-seconds': {
        'task': 'tasks.add',
        'schedule': 30.0,
        'args': (16, 16),
    },
}
```

The easiest way to insert tasks from Python is to use `RedBeatSchedulerEntry()`,
where `app` is your Celery application:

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

Alternatively, you can insert directly into Redis by creating a new hash with
a key of `<redbeat_key_prefix>task-name` (`redbeat:task-name` by default).
It should contain a single field `definition` which is a JSON blob with the
task details. Its `name` must be the key without the prefix.

Assuming your `redbeat_key_prefix` config values is set to `'redbeat:'`
(default) you will also need to insert the new task into the schedule with:

```text
zadd redbeat::schedule 0 redbeat:task-name
```

The member is the entry's full key, prefix included. A member with no hash
behind it is dropped when beat next loads it
([Redis requirements](config.md#redis-requirements)).

The score is the next time the task should run formatted as a UNIX timestamp.
Beat uses it only to decide when to look at the entry; see
[Architecture](architecture.md#due-time-and-score).

A task inserted this way has no `last_run_at`, so Beat runs it as soon as it
looks at the entry, then follows the schedule. To wait for the first occurrence
instead, create the entry from Python.

[beat_schedule]: http://docs.celeryproject.org/en/4.0/userguide/periodic-tasks.html#beat-entries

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

`from_name()` raises `KeyError` if no such task is stored, and `ValueError` if
its stored definition or metadata is invalid.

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
A new interval or crontab entry likewise first runs at its next occurrence,
not immediately.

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

## Saving or deleting many entries

Each `save()` and `delete()` waits for Redis once. To add, change or remove many
entries over a slow network, pass them to `save_entries()` or `delete_entries()`
instead, which write up to 500 entries at a time:

```python
from celery.schedules import schedule
from redbeat import RedBeatSchedulerEntry, delete_entries, save_entries

save_entries(
    RedBeatSchedulerEntry(f'sync-{id}', 'tasks.sync', schedule(60), args=[id], app=app)
    for id in customer_ids
)

# the name is enough to delete an entry, no need to load it
delete_entries(RedBeatSchedulerEntry(f'sync-{id}', app=app) for id in closed_ids)
```

All entries must belong to the same app. If one cannot be turned into JSON, for
example because of its schedule type or arguments, the call raises and writes
nothing. On any later error, such as a lost connection, earlier groups of 500 stay
written; call again with the same entries to finish.

## Metadata

Applications may also want to manipulate the task metadata to have more control over when a task runs.
The `meta` field of the entry's hash contains a JSON blob as follows:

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

For instance by default `last_run_at` corresponds to when Beat dispatched the task, but depending on queue latency it might not run immediately, but the application could update the metadata with
the actual run time, allowing intervals to be relative to last execution rather than last dispatch.

Writing `meta` directly does not move the entry's score, so Beat acts on the
new `last_run_at` only once the old score comes due;
`reschedule(last_run_at=...)` writes both.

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
entry = RedBeatSchedulerEntry(
    'task-name', 'proj.tasks.some_task', interval, options={'queue': 'my_queue'}, app=app
)
entry.save()
```

A JSON definition takes the same `"options"` key.

[task-registration]: https://docs.celeryq.dev/en/stable/userguide/tasks.html
[task_routes]: https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-routes
[beat-entry-fields]: https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html#available-fields

## Interval

An interval task is defined with JSON like:

```json
{
    "name": "interval example",
    "task": "tasks.every_5_seconds",
    "schedule": {
        "__type__": "interval",
        "every": 5,
        "relative": false
    },
    "args": ["param1", "param2"],
    "kwargs": {"max_targets": 100},
    "enabled": true
}
```

`every` is in seconds, and `relative` is required. `args`, `kwargs` and
`enabled` are optional.

## Crontab

A crontab task is defined with JSON like:

```json
{
    "name": "crontab example",
    "task": "tasks.daily",
    "schedule": {
        "__type__": "crontab",
        "minute": "5",
        "hour": "*",
        "day_of_week": "monday",
        "day_of_month": "*/7",
        "month_of_year": "1-12"
    },
    "args": ["param1", "param2"],
    "kwargs": {"max_targets": 100},
    "enabled": true
}
```

Each schedule field is optional and defaults to `*`. `args`, `kwargs` and
`enabled` are optional.
