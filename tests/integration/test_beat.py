import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase, skipUnless

from redis import Redis

REDIS_URL = os.environ.get('REDBEAT_TEST_REDIS_URL')
SENT = 'Sending due task'
TIMEOUT = 20


@skipUnless(REDIS_URL, 'set REDBEAT_TEST_REDIS_URL to run against a real Redis')
class test_beat_processes(TestCase):
    def setUp(self):
        self.client = Redis.from_url(REDIS_URL)
        self.client.flushall()

    def start_beat(self):
        log = tempfile.NamedTemporaryFile()
        self.addCleanup(log.close)
        command = (
            '-A tests.integration.beat_app beat -S redbeat.RedBeatScheduler -l DEBUG --pidfile='
        )
        beat = subprocess.Popen(
            [sys.executable, '-m', 'celery', *command.split()],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(beat.wait)
        self.addCleanup(beat.kill)
        return beat, Path(log.name)

    def wait_for_log(self, log, text, count=1):
        deadline = time.monotonic() + TIMEOUT
        while log.read_text().count(text) < count:
            if time.monotonic() > deadline:
                self.fail(f'{text!r} not logged {count} times in:\n{log.read_text()}')
            time.sleep(0.05)

    def stop(self, beat):
        beat.send_signal(signal.SIGTERM)
        return beat.wait(TIMEOUT)

    def test_standby_takes_over_when_the_active_beat_stops(self):
        active, active_log = self.start_beat()
        self.wait_for_log(active_log, SENT)
        standby, standby_log = self.start_beat()
        self.wait_for_log(standby_log, 'Acquiring lock')
        sent = active_log.read_text().count(SENT)
        self.wait_for_log(active_log, SENT, count=sent + 2)
        self.assertNotIn(SENT, standby_log.read_text())

        self.assertEqual(self.stop(active), 0)

        self.wait_for_log(standby_log, SENT)
        self.assertEqual(self.stop(standby), 0)
        self.assertFalse(self.client.exists('redbeat::lock'))

    def test_beat_exits_1_when_another_beat_has_its_lock(self):
        beat, log = self.start_beat()
        self.wait_for_log(log, SENT)

        self.client.set('redbeat::lock', 'another-beat')

        self.assertEqual(beat.wait(TIMEOUT), 1)
        self.assertIn('Lost lock', log.read_text())
        self.assertEqual(self.client.get('redbeat::lock'), b'another-beat')
