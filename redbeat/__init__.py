from importlib.metadata import PackageNotFoundError, version

from .checks import RedBeatKeyExpiryError  # noqa
from .schedulers import (  # noqa
    RedBeatScheduler,
    RedBeatSchedulerEntry,
    clear_schedule,
    delete_entries,
    save_entries,
)

try:
    __version__ = version('celery-redbeat')
except PackageNotFoundError:
    # not installed, e.g. running tests straight from a checkout
    __version__ = '0.0.0'
