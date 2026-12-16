# PATH: core/checkout_timing.py
"""Measures where checkout time goes. Logs total time, DB time, query count
and the slowest queries for the two checkout APIs. Changes no behaviour."""

import logging
import time

from django.db import connection

logger = logging.getLogger("checkout_timing")

PATHS = ("/api/v1/orders/checkout/", "/api/v1/orders/guest/checkout/")


class CheckoutTimingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method != "POST" or request.path not in PATHS:
            return self.get_response(request)

        queries = []

        def record(execute, sql, params, many, context):
            start = time.perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                queries.append((time.perf_counter() - start, sql))

        start = time.perf_counter()
        with connection.execute_wrapper(record):
            response = self.get_response(request)
        total = time.perf_counter() - start
        db = sum(duration for duration, _ in queries)

        # warning level, so it shows even without a LOGGING config
        logger.warning(
            "CHECKOUT %s status=%s total=%.2fs db=%.2fs queries=%d other=%.2fs",
            request.path, response.status_code, total, db, len(queries), total - db,
        )
        for duration, sql in sorted(queries, key=lambda q: q[0], reverse=True)[:5]:
            logger.warning("  slow query %.3fs: %s", duration, sql[:200])

        response["Server-Timing"] = f"total;dur={total * 1000:.0f}, db;dur={db * 1000:.0f}"
        return response