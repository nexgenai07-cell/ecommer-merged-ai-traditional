"""Times the database and Redis connections.  Usage: python check_latency.py"""
import os
import time

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.production")
django.setup()

from django.core.cache import cache
from django.db import connection


def timed(label, fn):
    start = time.perf_counter()
    try:
        fn()
        result = "ok"
    except Exception as error:
        result = type(error).__name__
    print(f"{label:<22}{time.perf_counter() - start:6.2f}s  {result}")


def query():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")


timed("DB connect", connection.ensure_connection)
timed("DB query", query)
timed("Cache first call", lambda: cache.set("latency_test", 1, 30))
timed("Cache second call", lambda: cache.get("latency_test"))
print("CONN_MAX_AGE:", connection.settings_dict.get("CONN_MAX_AGE"))
print("Cache backend:", type(cache).__name__)