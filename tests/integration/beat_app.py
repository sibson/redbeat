import os

from celery import Celery

REDIS_URL = os.environ['REDBEAT_TEST_REDIS_URL']

app = Celery(broker=REDIS_URL)
app.conf.update(
    redbeat_redis_url=REDIS_URL,
    redbeat_lock_timeout=5,
    beat_max_loop_interval=1,
    beat_schedule={'every-second': {'task': 'tasks.every_second', 'schedule': 1}},
)
