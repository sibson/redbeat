from copy import deepcopy
from unittest import TestCase

from celery.contrib.testing.app import TestApp
from celery.schedules import schedule
from fakeredis import FakeRedis, FakeServer

from redbeat.schedulers import RedBeatSchedulerEntry


class AppCase(TestCase):
    config_dict = {}

    def setUp(self):
        self.app = TestApp()
        self.app.conf.update(deepcopy(self.config_dict))
        self.setup()

    def setup(self):
        pass


class RedBeatCase(AppCase):
    def setup(self):
        self.redis_server = FakeServer()
        self.app.conf.redbeat_key_prefix = 'rb-tests:'
        self.app.redbeat_redis = FakeRedis(decode_responses=True, server=self.redis_server)

    def create_entry(self, name=None, task=None, s=None, run_every=60, **kwargs):
        if name is None:
            name = 'test'

        if task is None:
            task = 'tasks.test'

        if s is None:
            s = schedule(run_every=run_every)

        e = RedBeatSchedulerEntry(name, task, s, app=self.app, **kwargs)

        return e
