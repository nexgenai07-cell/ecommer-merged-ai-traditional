# PATH: apps/users/chatbot_views.py
#
# NEW (Oct 2026): server-to-server endpoints used ONLY by the chatbot backend,
# so a customer can use the chatbot (WhatsApp) without the chatbot ever
# storing their password.
#
#   POST /api/v1/auth/chatbot/link/request/   {phone, email}  -> emails a 6-digit code to the ACCOUNT's email
#   POST /api/v1/auth/chatbot/link/confirm/   {phone, otp}    -> links that WhatsApp number to the account
#   POST /api/v1/auth/chatbot/token-exchange/ {phone}         -> short-lived (10 min) CUSTOMER access token
#   POST /api/v1/auth/chatbot/link/remove/    {phone}         -> unlink
#
# Every call must carry the header  X-Chatbot-Key: <settings.CHATBOT_SERVICE_KEY>.
# If CHATBOT_SERVICE_KEY is empty / too short these endpoints refuse everything
# (fail closed).
#
# Safety rules (all enforced here, not in the chatbot):
#   * Tokens are issued ONLY for active, verified, non-deleted role="customer"
#     accounts that have a confirmed link - never for admin / moderator.
#   * Linking needs a code that was emailed to the account's own address, so
#     knowing somebody's email or phone number is not enough.
#   * One WhatsApp number <-> one account. Re-linking replaces the old number.
#   * Wrong-code limit, per-email and per-number request limits, audit logs.
#   * request/ never reveals whether an email has an account.

import hmac
import logging
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from rest_framework import status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import AccessToken

from .email_service import send_chatbot_link_code
from .models import ChatbotLink, ChatbotLinkRequest

logger = logging.getLogger("chatbot_auth")
User = get_user_model()

OTP_VALID_MINUTES = 10
MAX_OTP_ATTEMPTS = 5
TOKEN_MINUTES = 10
MAX_REQUESTS_PER_HOUR = 3          # per account email AND per WhatsApp number
GENERIC_REQUEST_REPLY = (
    "If that email belongs to a customer account, a 6-digit code has been sent to it."
)


# ---------------------------------------------------------------- helpers
def norm_phone(raw):
    """Last 10 digits (03001234567 == +923001234567 == 923001234567). '' if too short."""
    digits = re.sub(r"\D", "", str(raw or ""))
    return digits[-10:] if len(digits) >= 10 else ""


def _code_hash(phone, code):
    return salted_hmac("chatbot-link", f"{phone}:{code}").hexdigest()


def _eligible_customer(user):
    return bool(
        user
        and user.role == "customer"
        and user.is_active
        and not user.is_delete
        and user.email_verified
    )


def _hit(key, limit, window_seconds):
    """Counts one hit; True while still under `limit`."""
    cache.add(key, 0, window_seconds)
    try:
        return cache.incr(key) <= limit
    except ValueError:                       # key expired between add and incr
        cache.set(key, 1, window_seconds)
        return True


class HasChatbotKey(BasePermission):
    message = "forbidden"

    def has_permission(self, request, view):
        expected = getattr(settings, "CHATBOT_SERVICE_KEY", "") or ""
        if len(expected) < 24:               # not configured / too weak -> refuse everything
            return False
        given = request.headers.get("X-Chatbot-Key", "")
        return hmac.compare_digest(given.encode(), expected.encode())


class _ChatbotBase(APIView):
    authentication_classes = []              # no JWT/session: the service key is the credential
    permission_classes = [HasChatbotKey]
    throttle_classes = [ScopedRateThrottle]  # global safety net (all calls come from the chatbot server's IP)


# ---------------------------------------------------------------- views
class ChatbotLinkRequestView(_ChatbotBase):
    throttle_scope = "chatbot_link"

    def post(self, request):
        phone = norm_phone(request.data.get("phone"))
        email = str(request.data.get("email") or "").strip().lower()
        if not phone or not email or "@" not in email:
            return Response({"error": "invalid_input"}, status=status.HTTP_400_BAD_REQUEST)

        if not _hit(f"chatbot:linkreq:phone:{phone}", MAX_REQUESTS_PER_HOUR, 3600):
            return Response({"error": "too_many_requests"}, status=status.HTTP_429_TOO_MANY_REQUESTS)

        user = User.objects.filter(email__iexact=email).first()
        if not _eligible_customer(user):
            logger.info("chatbot link request: no eligible account (phone ...%s)", phone[-4:])
            return Response({"message": GENERIC_REQUEST_REPLY})      # same reply: no account enumeration

        if not _hit(f"chatbot:linkreq:user:{user.pk}", MAX_REQUESTS_PER_HOUR, 3600):
            return Response({"message": GENERIC_REQUEST_REPLY})      # silently drop: stops inbox spam

        code = f"{secrets.randbelow(1_000_000):06d}"
        ChatbotLinkRequest.objects.update_or_create(
            phone=phone,
            defaults={
                "user": user,
                "code_hash": _code_hash(phone, code),
                "expires_at": timezone.now() + timedelta(minutes=OTP_VALID_MINUTES),
                "attempts": 0,
            },
        )
        if not send_chatbot_link_code(user, code):
            ChatbotLinkRequest.objects.filter(phone=phone).delete()
            return Response({"error": "email_failed"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        logger.info("chatbot link code sent user_id=%s phone ...%s", user.pk, phone[-4:])
        return Response({"message": GENERIC_REQUEST_REPLY})


class ChatbotLinkConfirmView(_ChatbotBase):
    throttle_scope = "chatbot_link"

    def post(self, request):
        phone = norm_phone(request.data.get("phone"))
        otp = re.sub(r"\D", "", str(request.data.get("otp") or ""))
        if not phone or not otp:
            return Response({"error": "invalid_input"}, status=status.HTTP_400_BAD_REQUEST)

        pending = ChatbotLinkRequest.objects.select_related("user").filter(phone=phone).first()
        if pending is None:
            return Response({"error": "no_pending"}, status=status.HTTP_400_BAD_REQUEST)
        if not pending.is_valid():
            pending.delete()
            return Response({"error": "expired"}, status=status.HTTP_400_BAD_REQUEST)

        if not hmac.compare_digest(pending.code_hash, _code_hash(phone, otp)):
            pending.attempts += 1
            if pending.attempts >= MAX_OTP_ATTEMPTS:
                pending.delete()
                return Response({"error": "too_many_attempts"}, status=status.HTTP_400_BAD_REQUEST)
            pending.save(update_fields=["attempts"])
            return Response(
                {"error": "wrong_code", "attempts_left": MAX_OTP_ATTEMPTS - pending.attempts},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = pending.user
        if not _eligible_customer(user):
            pending.delete()
            return Response({"error": "not_eligible"}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # The person proved they own this email: this number replaces any older link
            # of the account, and the number leaves any other account it was linked to.
            ChatbotLink.objects.filter(user=user).delete()
            ChatbotLink.objects.filter(phone=phone).delete()
            ChatbotLink.objects.create(user=user, phone=phone)
            pending.delete()
        logger.info("chatbot linked user_id=%s phone ...%s", user.pk, phone[-4:])
        return Response({"linked": True, "name": user.name})


class ChatbotTokenExchangeView(_ChatbotBase):
    throttle_scope = "chatbot_exchange"

    def post(self, request):
        phone = norm_phone(request.data.get("phone"))
        if not phone:
            return Response({"error": "invalid_input"}, status=status.HTTP_400_BAD_REQUEST)

        link = ChatbotLink.objects.select_related("user").filter(phone=phone).first()
        if link is None:
            return Response({"error": "not_linked"}, status=status.HTTP_404_NOT_FOUND)
        if not _eligible_customer(link.user):
            link.delete()                      # account deleted / role changed since linking
            return Response({"error": "not_linked"}, status=status.HTTP_404_NOT_FOUND)

        token = AccessToken.for_user(link.user)
        token.set_exp(lifetime=timedelta(minutes=TOKEN_MINUTES))
        token["via"] = "chatbot"
        ChatbotLink.objects.filter(pk=link.pk).update(last_used_at=timezone.now())
        logger.info("chatbot token issued user_id=%s", link.user_id)
        return Response({"access": str(token), "expires_in": TOKEN_MINUTES * 60})


class ChatbotLinkRemoveView(_ChatbotBase):
    throttle_scope = "chatbot_link"

    def post(self, request):
        phone = norm_phone(request.data.get("phone"))
        if not phone:
            return Response({"error": "invalid_input"}, status=status.HTTP_400_BAD_REQUEST)
        deleted, _ = ChatbotLink.objects.filter(phone=phone).delete()
        ChatbotLinkRequest.objects.filter(phone=phone).delete()
        if deleted:
            logger.info("chatbot unlinked phone ...%s", phone[-4:])
        return Response({"unlinked": deleted > 0})
