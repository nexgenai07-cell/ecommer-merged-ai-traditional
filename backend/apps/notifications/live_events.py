# PATH: apps/notifications/live_events.py
#
# Live-update ka SINGLE helper. Kisi bhi app se real-time event bhejna ho
# to sirf push(...) call karo. Ye kabhi exception raise nahi karta: agar
# Redis/Upstash down ya slow ho to bhi asli save/checkout kabhi fail
# nahi hoga (live update ek side-effect hai, same philosophy jo
# create_notification() ki hai).
#
# GROUPS (naam existing chat groups "chat_*" / "admin_chat_*" se conflict nahi karte):
#   live_public              -> har connected client (products ka price/stock)
#   live_user_<user_id>      -> sirf us user ke liye (uske orders, payments, notifications)
#   live_admin_store_<id>    -> sirf us store ke admins ke liye (naye orders, order/payment changes)

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

logger = logging.getLogger(__name__)

PUBLIC_GROUP = "live_public"


def user_group(user_id):
    return f"live_user_{user_id}"


def admin_store_group(store_id):
    return f"live_admin_store_{store_id}"


# FIX (Dec 2026 - checkout "request took too long"): _send() used to talk
# to Redis/Upstash on the SAME thread as the HTTP request. One checkout
# fires 8-10 live events (customer, order, payment, notifications...) and
# each one runs at transaction commit. When Redis is slow or unreachable
# every call can block for seconds, the request outlives Daphne's timeout
# and the browser gets no response at all (order saved, checkout/ shows as
# failed). The try/except below only ever caught exceptions, never slowness.
#
# Now: events are sent from ONE background worker (keeps their order), each
# send has a hard timeout, and after a failure/timeout the sender pauses
# for a short cool-down so a dead Redis cannot pile up work. The request
# never waits on Redis again.
LIVE_PUSH_TIMEOUT = 2.0      # seconds a single send may take
LIVE_PUSH_COOLDOWN = 30.0    # skip pushes this long after a failure

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-push")
_state_lock = threading.Lock()
_paused_until = 0.0


async def _group_send(layer, group, event, data):
    await asyncio.wait_for(
        layer.group_send(
            group,
            {"type": "live_event", "event": event, "data": data},
        ),
        timeout=LIVE_PUSH_TIMEOUT,
    )


def _send_now(group, event, data):
    global _paused_until
    if time.monotonic() < _paused_until:
        return  # Redis recently failed - drop this live update quietly
    try:
        layer = get_channel_layer()
        if layer is None:
            return
        async_to_sync(_group_send)(layer, group, event, data)
    except Exception:
        with _state_lock:
            _paused_until = time.monotonic() + LIVE_PUSH_COOLDOWN
        logger.exception(
            "live push failed (group=%s, event=%s); pausing live pushes for %ss",
            group, event, LIVE_PUSH_COOLDOWN,
        )


def _send(group, event, data):
    try:
        layer = get_channel_layer()
        if layer is None:
            return
        # The in-memory layer (local dev without Redis) is instant and only
        # works inside the server's own event loop, so keep it inline.
        if layer.__class__.__name__ == "InMemoryChannelLayer":
            async_to_sync(layer.group_send)(
                group,
                {"type": "live_event", "event": event, "data": data},
            )
            return
        _executor.submit(_send_now, group, event, data)
    except Exception:
        logger.exception("live push failed (group=%s, event=%s)", group, event)


def push(group, event, data):
    """DB transaction commit hone ke BAAD hi message bhejta hai (agar
    transaction rollback ho jaye to customer ko jhooti update nahi jati).
    Transaction ke bahar ho to foran bhej deta hai."""
    transaction.on_commit(lambda: _send(group, event, data))