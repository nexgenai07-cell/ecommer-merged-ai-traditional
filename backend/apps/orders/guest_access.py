# PATH: apps/orders/guest_access.py
#
# NEW (Dec 2026 - guest checkout): the "secure order link".
#
# A guest has no password, so after ordering they get an email link:
#       <FRONTEND_URL>/order/<token>
# The frontend sends that token in the  X-Order-Token  header. With it the
# customer can open THAT ONE ORDER, upload the payment proof, ask for more
# time and cancel it - and nothing else: no login, no other orders, no
# saved addresses, no account pages.
#
# How that is enforced
#   * OrderLinkAuthentication is only added to the few views that a guest
#     needs (order detail / track / cancel, proof upload, time extension,
#     payment accounts). Every other endpoint keeps plain JWT, so the token
#     simply does not work there.
#   * OrderLinkScope is a permission on those views: when the caller came
#     in with a link it must be for the SAME order_number as the request.
#
# Tokens: 32 random bytes (urlsafe), stored only as a SHA-256 hash,
# valid 30 days, can be revoked.

import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from rest_framework import authentication, exceptions, permissions

from .models import OrderAccessToken

logger = logging.getLogger(__name__)

ORDER_LINK_HEADER = "HTTP_X_ORDER_TOKEN"
ORDER_LINK_VALID_DAYS = 30


class OrderLinkAccess:
    """Stored in request.auth when the caller authenticated by order link."""

    def __init__(self, order_number, token_id):
        self.order_number = order_number
        self.token_id = token_id


def hash_token(raw):
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()


def issue_order_access_token(order, days=ORDER_LINK_VALID_DAYS, revoke_old=False):
    """Creates a new link token for the order and returns the RAW token
    (shown only once - it is not stored). revoke_old=True kills every
    earlier link for this order (used when the email address was wrong)."""
    raw = secrets.token_urlsafe(32)
    with transaction.atomic():
        if revoke_old:
            OrderAccessToken.objects.filter(order=order, revoked=False).update(revoked=True)
        OrderAccessToken.objects.create(
            order=order,
            token_hash=hash_token(raw),
            expires_at=timezone.now() + timedelta(days=days),
        )
    return raw


def build_order_link(raw_token):
    return f"{settings.FRONTEND_URL.rstrip('/')}/order/{raw_token}"


class OrderLinkAuthentication(authentication.BaseAuthentication):
    """Authenticates a request that carries a valid X-Order-Token header as
    the account that owns the order. See the module docstring for why this
    is safe."""

    def authenticate(self, request):
        raw = request.META.get(ORDER_LINK_HEADER)
        if not raw:
            return None

        token = (
            OrderAccessToken.objects.select_related("order__customer__user")
            .filter(token_hash=hash_token(raw.strip()))
            .first()
        )
        if token is None or token.revoked:
            raise exceptions.AuthenticationFailed(
                {"error": "This order link is not valid.", "code": "order_link_invalid"}
            )
        if token.expires_at <= timezone.now():
            raise exceptions.AuthenticationFailed(
                {
                    "error": "This order link has expired. Request a new link by email.",
                    "code": "order_link_expired",
                }
            )

        user = token.order.customer.user if token.order.customer_id else None
        if user is None or not user.is_active or getattr(user, "is_delete", False):
            raise exceptions.AuthenticationFailed(
                {"error": "This order link is not valid.", "code": "order_link_invalid"}
            )

        # Cheap "last used" stamp, at most once a minute per token.
        now = timezone.now()
        if not token.last_used_at or (now - token.last_used_at).total_seconds() > 60:
            OrderAccessToken.objects.filter(pk=token.pk).update(last_used_at=now)

        return (user, OrderLinkAccess(token.order.order_number, token.pk))

    def authenticate_header(self, request):
        return "OrderToken"


class OrderLinkScope(permissions.BasePermission):
    """Add AFTER IsAuthenticated on a view that accepts order links.

    * JWT / admin callers: always allowed (this class does nothing for them).
    * Order-link callers: the view must set  order_link_allowed = True  and
      the order_number in the URL or request body must be the link's own
      order. A view with no order number (e.g. the store's payment
      accounts) sets  order_link_public = True.
    """

    message = "This link only opens its own order."

    def has_permission(self, request, view):
        access = getattr(request, "auth", None)
        if not isinstance(access, OrderLinkAccess):
            return True
        if not getattr(view, "order_link_allowed", False):
            return False
        if getattr(view, "order_link_public", False):
            return True
        wanted = (
            (getattr(view, "kwargs", {}) or {}).get("order_number")
            or request.data.get("order_number")
            or request.query_params.get("order_number")
        )
        return bool(wanted) and str(wanted) == access.order_number


# ----------------------------------------------------------------------
# Small shared helpers for the guest endpoints
# ----------------------------------------------------------------------
def client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "") or "unknown"


def rate_limited(scope, identifier, limit, window_seconds):
    """Counts one hit for (scope, identifier) and returns True when it is
    over `limit` within the window. Uses the Django cache (Redis in
    production). If the cache fails it lets the request through - a
    cache problem must never stop real customers from ordering."""
    key = f"rl:{scope}:{identifier}"
    try:
        cache.add(key, 0, window_seconds)
        return cache.incr(key) > limit
    except Exception:
        logger.exception("rate limit cache failed (%s)", scope)
        return False
