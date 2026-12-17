# PATH: core/background.py
"""Runs slow side effects off the request thread, with retries.

In-process: a job still waiting is lost if the server restarts."""

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Timer

from django.db import close_old_connections

logger = logging.getLogger(__name__)

_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="background")
RETRY_DELAYS = (5, 30, 120)  # seconds


def run(fn, *args, retry=False, **kwargs):
    """With retry=True a job that raises, or returns False, is tried again."""
    _pool.submit(_execute, fn, args, kwargs, retry, 0)


def _execute(fn, args, kwargs, retry, attempt):
    name = getattr(fn, "__name__", repr(fn))
    close_old_connections()
    try:
        failed = fn(*args, **kwargs) is False
    except Exception:
        logger.exception("background job %s failed", name)
        failed = True
    finally:
        close_old_connections()

    if not (failed and retry):
        return
    if attempt >= len(RETRY_DELAYS):
        logger.error("background job %s gave up after %s attempts", name, attempt + 1)
        return
    timer = Timer(RETRY_DELAYS[attempt], _pool.submit, (_execute, fn, args, kwargs, retry, attempt + 1))
    timer.daemon = True
    timer.start()