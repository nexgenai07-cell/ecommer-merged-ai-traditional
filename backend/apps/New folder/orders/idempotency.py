# PATH: apps/orders/idempotency.py
"""Idempotency for both checkout APIs: one key, at most one order.

The key row is created (and committed) before any checkout validation. The
unique constraint on (scope, key) lets only one of two simultaneous requests
through. The order id is written on the row inside the order transaction."""

import hashlib
import json
import logging
import random
import threading
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from .models import IdempotencyKey

logger = logging.getLogger(__name__)

KEEP_FOR = timedelta(hours=24)
# a request still unfinished after this long is treated as dead
STALE_AFTER = timedelta(minutes=2)


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _scope(request):
    if request.user and request.user.is_authenticated:
        return f"user:{request.user.pk}"
    session = request.headers.get("X-Cart-Session")
    if session:
        return f"cart:{_digest(session)}"
    # guest without a cart session (possible with Buy Now): fall back to email
    email = str(request.data.get("email") or "").strip().lower()
    return f"email:{_digest(email)}"


def _body_hash(request):
    data = request.data
    data = dict(data.lists()) if hasattr(data, "lists") else dict(data)
    data.pop("idempotency_key", None)
    return _digest(json.dumps(data, sort_keys=True, default=str))


def _error(code, message, status):
    return Response({"code": code, "error": message}, status=status)


def _in_progress():
    return _error("checkout_in_progress", "Your order is still being placed.", 423)


def _purge_expired():
    try:
        IdempotencyKey.objects.filter(created_at__lt=timezone.now() - KEEP_FOR).delete()
    except Exception:
        logger.exception("idempotency: purge failed")
    finally:
        connection.close()


def _claim(scope, key, body_hash):
    """Returns (record, None) to run the checkout, or (None, response)."""
    for _ in range(3):
        try:
            with transaction.atomic():
                return IdempotencyKey.objects.create(
                    scope=scope, key=key, body_hash=body_hash
                ), None
        except IntegrityError:
            record = IdempotencyKey.objects.filter(scope=scope, key=key).first()
        if record is None:
            continue
        age = timezone.now() - record.created_at
        if age > KEEP_FOR:
            record.delete()
            continue
        if record.body_hash != body_hash:
            return None, _error("idempotency_key_reused", "Please place the order again.", 422)
        if record.response_status:
            return None, Response(record.response_body, status=record.response_status)
        if record.order_id:
            # order committed but no response saved: still running, or it
            # crashed after the commit
            if age < STALE_AFTER:
                return None, _in_progress()
            return None, _rebuild(record)
        if age < STALE_AFTER:
            return None, _in_progress()
        IdempotencyKey.objects.filter(pk=record.pk, order__isnull=True).delete()
    return None, _in_progress()


def _rebuild(record):
    """Response for an order whose original response was never saved."""
    from .guest_checkout import build_order_link, issue_order_access_token
    from .serializers import OrderDetailSerializer

    order = record.order
    data = dict(OrderDetailSerializer(order).data)
    payment = getattr(order, "payment", None)
    if payment is not None and payment.payment_method == "qr":
        data["qr_image_url"] = getattr(settings, "QR_PAYMENT_IMAGE_URL", "")
        data["payment_reference"] = order.order_number
        deadline = payment.qr_upload_deadline
        data["qr_upload_deadline"] = deadline.isoformat() if deadline else None
    if not record.scope.startswith("user:"):
        token = issue_order_access_token(order)
        data["order_access_token"] = token
        data["order_access_url"] = build_order_link(token)
    return Response(data, status=201)


def _release(record):
    """Forget the key, unless an order was really committed for it."""
    IdempotencyKey.objects.filter(pk=record.pk, order__isnull=True).delete()


def attach_order(request, order):
    """Call INSIDE the order transaction, right after the order is created."""
    record = getattr(request, "_idempotency_record", None)
    if record is None:
        return
    if not IdempotencyKey.objects.filter(pk=record.pk).update(order=order):
        # a retry took this key over: roll this order back
        raise RuntimeError("idempotency key was taken over")


def idempotent(post):
    @wraps(post)
    def wrapper(view, request, *args, **kwargs):
        # guest checkout calls CheckoutView.post itself: already handled
        if getattr(request, "_guest_checkout", False):
            return post(view, request, *args, **kwargs)

        key = request.data.get("idempotency_key") if hasattr(request.data, "get") else None
        if key in (None, ""):
            return post(view, request, *args, **kwargs)
        if not isinstance(key, str) or len(key) > 64:
            return Response(
                {"idempotency_key": ["Must be a string of up to 64 characters."]}, status=400
            )

        record, early = _claim(_scope(request), key, _body_hash(request))
        if early is not None:
            return early
        request._idempotency_record = record

        try:
            response = post(view, request, *args, **kwargs)
        except Exception:
            _release(record)
            raise

        if 200 <= response.status_code < 300:
            try:
                body = json.loads(JSONRenderer().render(response.data))
                IdempotencyKey.objects.filter(pk=record.pk).update(
                    response_status=response.status_code, response_body=body
                )
            except Exception:
                logger.exception("idempotency: could not save the response")
        else:
            _release(record)

        if random.random() < 0.05:
            threading.Thread(target=_purge_expired, daemon=True).start()
        return response

    return wrapper