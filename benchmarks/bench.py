"""Time beat against a slow Redis and a slow broker. See "Benchmarks" in DEVELOP.md."""

import argparse
import logging
import socket
import statistics
import subprocess
import sys
import threading
import time
import warnings
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from celery import Celery
from celery.schedules import schedule
from redis import Redis

import redbeat
from redbeat import RedBeatScheduler, RedBeatSchedulerEntry
from redbeat.schedulers import acquire_distributed_beat_lock, ensure_conf
from redbeat.schedules import rrule

REDIS_PORT = 6401
BROKER_PORT = 6402
PROXY_OFFSET = 100

redis_client = Redis(port=REDIS_PORT, decode_responses=True)
broker_client = Redis(port=BROKER_PORT)


def make_app(offset=PROXY_OFFSET, **conf):
    app = Celery(
        'bench', broker=f'redis://127.0.0.1:{BROKER_PORT + offset}/0', set_as_current=False
    )
    app.conf.update(
        redbeat_redis_url=f'redis://127.0.0.1:{REDIS_PORT + offset}/0',
        task_ignore_result=True,
        **conf,
    )
    return app


direct_app = make_app(offset=0)


class BenchScheduler(RedBeatScheduler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, lazy=True, **kwargs)
        self.lateness = []

    def reserve(self, entry):
        self.lateness.append(seconds_late(entry))
        return super().reserve(entry)


def seconds_late(entry):
    due = entry.last_run_at + entry.schedule.run_every
    return (direct_app.now() - due).total_seconds()


def reset():
    redis_client.flushall()
    broker_client.flushall()


def save_entries(count, every=60, due_in=lambda i: -60, make_schedule=schedule):
    now = direct_app.now()
    for i in range(count):
        entry = RedBeatSchedulerEntry(
            f'bench-{i}', 'tasks.bench', make_schedule(every), app=direct_app
        )
        entry.save()
        entry.reschedule(now + timedelta(seconds=due_in(i) - every))


def warm_scheduler(**kwargs):
    """Return a scheduler whose Redis and broker connections are already open."""
    reset()
    save_entries(1)
    scheduler = BenchScheduler(make_app(redbeat_lock_key=False), **kwargs)
    scheduler.tick()
    scheduler.lateness.clear()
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
    every, seconds = options.every, options.seconds
    scheduler = warm_scheduler()
    # the first due time leaves room for saving the entries
    lead = 1 + options.entries / 500
    phases = [lead + every * i / options.entries for i in range(options.entries)]
    save_entries(options.entries, every, phases.__getitem__)
    started = direct_app.now()
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(max(scheduler.tick(), 0), left))

    ran = len(scheduler.lateness)
    keys = redis_client.zrange(ensure_conf(direct_app).schedule_key, 0, -1)
    waiting = [seconds_late(RedBeatSchedulerEntry.from_key(key, app=direct_app)) for key in keys]
    late = scheduler.lateness + [value for value in waiting if value > 0]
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
    scheduler = BenchScheduler(make_app(beat_schedule=static))
    install, restart = timed(scheduler.setup_schedule), timed(scheduler.setup_schedule)
    remove = timed(BenchScheduler(make_app()).setup_schedule)
    return (
        f'{options.static} static entries: install {install:.2f} s, restart {restart:.2f} s, '
        f'remove {remove:.2f} s'
    )


def bench_rrule(options):
    """One tick of minutely rrules whose dtstart is 30 days ago."""
    scheduler = warm_scheduler()
    scheduler.reserve = super(BenchScheduler, scheduler).reserve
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


def wait_for(port):
    for _ in range(50):
        try:
            return socket.create_connection(('127.0.0.1', port)).close()
        except ConnectionRefusedError:
            time.sleep(0.1)
    raise ConnectionRefusedError(f'nothing is listening on port {port}')


def parse_options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('names', nargs='*', metavar='name', help=', '.join(BENCHMARKS))
    parser.add_argument('--rtt-ms', type=float, default=5, help='delay added per round trip')
    parser.add_argument('--entries', type=int, default=1000)
    parser.add_argument('--static', type=int, default=500, help='entries for startup')
    parser.add_argument('--every', type=int, default=20, help='interval of the steady entries')
    parser.add_argument('--seconds', type=int, default=30, help='length of the steady run')
    options = parser.parse_args()
    if unknown := set(options.names) - set(BENCHMARKS):
        parser.error(f'unknown benchmark: {", ".join(sorted(unknown))}')
    return options


def main():
    options = parse_options()
    logging.disable(logging.CRITICAL)
    warnings.simplefilter('ignore')
    ports = [REDIS_PORT + PROXY_OFFSET, BROKER_PORT + PROXY_OFFSET]
    proxy = Path(__file__).with_name('delay_proxy.py')
    command = [sys.executable, str(proxy), '--rtt-ms', str(options.rtt_ms), *map(str, ports)]
    with subprocess.Popen(command) as process:
        try:
            for port in (REDIS_PORT, BROKER_PORT, *ports):
                wait_for(port)
            print(f'{Path(redbeat.__file__).parent}, {options.rtt_ms:g} ms per round trip')
            for name in options.names or BENCHMARKS:
                print(f'{name}: {BENCHMARKS[name](options)}', flush=True)
        finally:
            process.terminate()


if __name__ == '__main__':
    main()
