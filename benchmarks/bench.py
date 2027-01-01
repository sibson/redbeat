"""Time beat against a slow Redis and a slow broker. See "Benchmarks" in DEVELOP.md."""

import argparse
import statistics
import threading
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import kombu.transport.redis
from celery import Celery
from celery.schedules import schedule
from redis import Connection, Redis

import redbeat
from redbeat import RedBeatScheduler, RedBeatSchedulerEntry
from redbeat.schedulers import acquire_distributed_beat_lock, ensure_conf
from redbeat.schedules import rrule

REDIS_PORT = 6401
BROKER_PORT = 6402


class SlowConnection(Connection):
    """Sleep once per send; redis-py sends a command or a whole pipeline in one call."""

    rtt = 0.005

    def send_packed_command(self, *args, **kwargs):
        time.sleep(self.rtt)
        super().send_packed_command(*args, **kwargs)


kombu.transport.redis.Channel.connection_class = SlowConnection


def make_app(connection_class=SlowConnection, **conf):
    broker = f'redis://127.0.0.1:{BROKER_PORT}/0'
    app = Celery('bench', broker=broker, set_as_current=False)
    app.conf.update(
        redbeat_redis_url=f'redis://127.0.0.1:{REDIS_PORT}/0',
        redbeat_redis_options={'connection_class': connection_class},
        **conf,
    )
    return app


direct_app = make_app(Connection)
# unlike from_url, these retry for a few seconds, which covers servers still starting
redis_client = Redis(port=REDIS_PORT, decode_responses=True)
broker_client = Redis(port=BROKER_PORT)


def seconds_late(entry):
    due = entry.last_run_at + entry.schedule.run_every
    return (direct_app.now() - due).total_seconds()


def reset():
    redis_client.flushall()
    broker_client.flushall()


def save_entries(count, every=60, due_in=lambda i: -60, make_schedule=schedule):
    now = direct_app.now()
    for i in range(count):
        RedBeatSchedulerEntry(
            f'bench-{i}',
            'tasks.bench',
            make_schedule(every),
            last_run_at=now + timedelta(seconds=due_in(i) - every),
            app=direct_app,
        ).save()


def warm_scheduler(scheduler_cls=RedBeatScheduler, **kwargs):
    """Return a scheduler whose Redis and broker connections are already open."""
    reset()
    save_entries(1)
    scheduler = scheduler_cls(make_app(redbeat_lock_key=False), lazy=True, **kwargs)
    scheduler.tick()
    reset()
    return scheduler


def timed(action):
    started = time.perf_counter()
    action()
    return time.perf_counter() - started


def bench_due(options):
    """One tick with every entry due."""
    scheduler = warm_scheduler()
    save_entries(options.entries)
    seconds = timed(scheduler.tick)
    sent = broker_client.llen('celery')
    return f'{options.entries} due entries: {seconds:.2f} s, {sent} sent'


def bench_steady(options):
    """Entries falling due evenly over time, run the way celery's Service.start does."""
    late = []

    class RecordingScheduler(RedBeatScheduler):
        def reserve(self, entry):
            late.append(seconds_late(entry))
            return super().reserve(entry)

    every, seconds = options.every, options.seconds
    scheduler = warm_scheduler(RecordingScheduler)
    late.clear()
    # the first due time leaves room for saving the entries
    lead = 1 + options.entries / 500
    phases = [lead + every * i / options.entries for i in range(options.entries)]
    save_entries(options.entries, every, phases.__getitem__)
    started = direct_app.now()
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(max(scheduler.tick(), 0), left))

    ran = len(late)
    keys = redis_client.zrange(ensure_conf(direct_app).schedule_key, 0, -1)
    waiting = [seconds_late(RedBeatSchedulerEntry.from_key(key, app=direct_app)) for key in keys]
    late += [value for value in waiting if value > 0]
    elapsed = (direct_app.now() - started).total_seconds()
    expected = sum(len(range(int(phase), int(elapsed), every)) for phase in phases)
    return (
        f'{options.entries} entries every {every} s for {seconds} s: {ran} of about {expected} '
        f'runs, late by {statistics.median(late):.2f} s median, {max(late):.2f} s worst'
    )


def bench_startup(options):
    """Installing, reinstalling and removing a static beat_schedule."""
    reset()
    static = {f'static-{i}': {'task': 'tasks.bench', 'schedule': 60} for i in range(options.static)}
    scheduler = RedBeatScheduler(make_app(beat_schedule=static), lazy=True)
    install, restart = timed(scheduler.setup_schedule), timed(scheduler.setup_schedule)
    remove = timed(RedBeatScheduler(make_app(), lazy=True).setup_schedule)
    return (
        f'{options.static} static entries: install {install:.2f} s, restart {restart:.2f} s, '
        f'remove {remove:.2f} s'
    )


def bench_rrule(options):
    """One tick of minutely rrules whose dtstart is 30 days ago."""
    scheduler = warm_scheduler()
    dtstart = direct_app.now() - timedelta(days=30)
    save_entries(10, make_schedule=lambda _: rrule('MINUTELY', dtstart=dtstart))
    return f'10 minutely rrules, 30 days old: {timed(scheduler.tick):.2f} s'


def bench_lock(options):
    """A tick that outlasts the lock timeout while a standby waits."""
    beats = [warm_scheduler(max_interval=1, lock_timeout=2) for _ in range(2)]
    save_entries(options.entries)
    for beat in beats:
        beat.lock_key = 'redbeat::lock'
    active, standby = beats

    def take_over():
        acquire_distributed_beat_lock(SimpleNamespace(scheduler=standby))
        standby.tick()
        standby.close()

    acquire_distributed_beat_lock(SimpleNamespace(scheduler=active))
    thread = threading.Thread(target=take_over)
    thread.start()
    active.tick()
    active.close()
    thread.join()
    sent = broker_client.llen('celery')
    return f'{options.entries} due entries, 2 s lock timeout, one standby: {sent} sent'


BENCHMARKS = {
    'due': bench_due,
    'steady': bench_steady,
    'startup': bench_startup,
    'rrule': bench_rrule,
    'lock': bench_lock,
}


def parse_options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('names', nargs='*', choices=BENCHMARKS, metavar='name', help='%(choices)s')
    parser.add_argument('--rtt-ms', type=float, default=5, help='delay added per round trip')
    parser.add_argument('--entries', type=int, default=1000)
    parser.add_argument('--static', type=int, default=500, help='entries for startup')
    parser.add_argument('--every', type=int, default=20, help='interval of the steady entries')
    parser.add_argument('--seconds', type=int, default=30, help='length of the steady run')
    return parser.parse_args()


def main():
    options = parse_options()
    SlowConnection.rtt = options.rtt_ms / 1000
    print(f'{Path(redbeat.__file__).parent}, {options.rtt_ms:g} ms per round trip')
    for name in options.names or BENCHMARKS:
        print(f'{name}: {BENCHMARKS[name](options)}', flush=True)


if __name__ == '__main__':
    main()
