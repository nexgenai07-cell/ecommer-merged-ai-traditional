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
#     simply does not work there. Those views all use the ONE shared list
#     ORDER_LINK_AUTHENTICATION (right below the auth class), so no view
#     can end up wired differently by mistake.
#   * OrderLinkScope is a permission on those views: when the caller came
#     in with a link it must be for the SAME order_number as the request.
#
# FIX (Dec 2026 - cross-account bug): LINK MODE and ACCOUNT MODE MUST NEVER MIX.
#   Before, a browser that was logged in as account B but sent only the
#   guest's X-Order-Token was treated as the guest's account, so B saw the
#   guest's order (even after a refresh). Now OrderLinkAuthentication runs
#   FIRST and looks at the login too:
#
#     token only (nobody logged in)        -> guest access, as before
#     token + valid login of the OWNER     -> normal logged-in request (JWT)
#     token + valid login of an ADMIN      -> normal logged-in request (JWT)
#     token + valid login of SOMEONE ELSE  -> 403 order_link_account_mismatch
#     token + expired / broken login       -> ignored, guest access
#     no token                             -> normal JWT, as before
#
#   A logged-in user whose token is bad / expired / revoked is simply handed
#   to JWT, whose own ownership filters (customer__user=request.user) decide.
#
# Tokens: 32 random bytes (urlsafe), stored only as a SHA-256 hash,
# valid ORDER_LINK_VALID_DAYS days, can be revoked.
#
# UPDATED (Dec 2026 - Phase 2, exposure hardening)
#   * Expiry 30 -> 14 days. A bearer link should not live longer than the
#     order does: the slowest shipping option is 5-7 BUSINESS days, so 14
#     calendar days covers delivery with a buffer. A guest whose link has
#     expired asks for a new one by email (GuestOrderLinkRequestView), so
#     nothing is lost. The e-mails read this constant, so their wording
#     follows it automatically. Links issued earlier keep their old expiry.
#   * Data minimisation: an order opened WITH a link (not a login) gets no
#     staff-only fields and a masked phone / e-mail (see is_order_link_request
#     and mask_phone / mask_email, used by OrderDetailSerializer). A logged-in
#     owner or an admin always sees the full order.

import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from rest_framework import authentication, exceptions, permissions
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import OrderAccessToken

logger = logging.getLogger(__name__)

ORDER_LINK_HEADER = "HTTP_X_ORDER_TOKEN"
ORDER_LINK_VALID_DAYS = 14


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


def is_order_link_request(request):
    """True when this request was authenticated by an order link (not a login)."""
    return isinstance(getattr(request, "auth", None), OrderLinkAccess)


def mask_phone(value, keep=4):
    """03001234567 -> *******4567 (last `keep` digits stay visible)."""
    s = str(value or "")
    if not s:
        return s
    if len(s) <= keep:
        return "*" * len(s)
    return "*" * (len(s) - keep) + s[-keep:]


def mask_email(value):
    """guest@example.com -> g***@example.com"""
    s = str(value or "")
    if not s:
        return s
    if "@" not in s:
        return "***"
    local, domain = s.rsplit("@", 1)
    return (local[:1] + "***" if local else "***") + "@" + domain


def _error(message, code):
    return {"error": message, "code": code}


def _logged_in_user(request):
    """The user behind a VALID Authorization (JWT) header, else None.

    An expired / broken / missing login is NOT an error here: it just means
    "nobody is logged in", so a guest with an old login is never blocked."""
    if not request.META.get("HTTP_AUTHORIZATION"):
        return None
    try:
        result = JWTAuthentication().authenticate(request)
    except exceptions.AuthenticationFailed:
        return None
    return result[0] if result else None


class OrderLinkAuthentication(authentication.BaseAuthentication):
    """Authenticates a request that carries a valid X-Order-Token header as
    the account that owns the order - but ONLY when no other account is
    logged in. See the module docstring for the full rules.

    Must be listed BEFORE JWTAuthentication (use ORDER_LINK_AUTHENTICATION)."""

    def authenticate(self, request):
        raw = request.META.get(ORDER_LINK_HEADER)
        if not raw:
            return None

        logged_in = _logged_in_user(request)

        token = (
            OrderAccessToken.objects.select_related("order__customer__user")
            .filter(token_hash=hash_token(raw.strip()))
            .first()
        )

        # 1. Is the token itself usable? (remember the reason if not)
        failure = None
        owner = None
        if token is None or token.revoked:
            failure = _error("This order link is not valid.", "order_link_invalid")
        elif token.expires_at <= timezone.now():
            failure = _error(
                "This order link has expired. Request a new link by email.",
                "order_link_expired",
            )
        else:
            owner = token.order.customer.user if token.order.customer_id else None
            if owner is None or not owner.is_active or getattr(owner, "is_delete", False):
                failure = _error("This order link is not valid.", "order_link_invalid")

        # 2. Somebody is logged in: link mode must not mix with account mode.
        if logged_in is not None:
            if failure is None and not logged_in.is_staff and logged_in.pk != owner.pk:
                raise exceptions.PermissionDenied(
                    _error(
                        "This order belongs to a different account. Log out "
                        "to open it as a guest, or switch to the account that "
                        "placed it.",
                        "order_link_account_mismatch",
                    )
                )
            # Owner / admin (or a link that is no good anyway): treat it as
            # a plain logged-in request. JWT runs next and the views'
            # ownership filters decide what this user may see.
            return None

        # 3. Nobody logged in: the guest path, exactly as before.
        if failure is not None:
            raise exceptions.AuthenticationFailed(failure)

        # Cheap "last used" stamp, at most once a minute per token.
        now = timezone.now()
        if not token.last_used_at or (now - token.last_used_at).total_seconds() > 60:
            OrderAccessToken.objects.filter(pk=token.pk).update(last_used_at=now)

        return (owner, OrderLinkAccess(token.order.order_number, token.pk))

    def authenticate_header(self, request):
        return "OrderToken"


# THE one authentication list for every view that accepts an order link.
# Order matters: the link class runs first so it can see who is logged in.
ORDER_LINK_AUTHENTICATION = [OrderLinkAuthentication, JWTAuthentication]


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