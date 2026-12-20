# PATH: apps/users/guest_account_views.py
#
# NOTE: the older SetPasswordView in password_change_views.py (a logged-in
# Google user adding a password) is a different feature - hence the
# different class name and URL here.
#
# NEW (Dec 2026 - guest checkout): "Set Password" for the account that was
# created automatically when a guest placed an order.
#
#   POST /api/v1/users/guest-set-password/
#   body: {uid, token, password, confirm_password}
#
# The link in the email is  <FRONTEND_URL>/create-password/<uid>/<token>/ . The
# frontend page shows the form and sends it here; opening the link itself
# changes nothing, so email scanners that pre-open links cannot use it up.
#
# Setting the password proves the email belongs to the customer, so the
# account becomes VERIFIED.
#
# UPDATED (v5.34 - auto-login): after the password is saved the SAME response
# logs the customer in (tokens + session row + cart/wishlist merge), exactly
# like API 2 Login. Tokens are issued only after a valid token AND a valid
# password; every error response carries no tokens. When the account has
# 2FA enabled no tokens are issued ("auto_login": false) and the frontend
# sends the customer to the Login page. Optional: header X-Cart-Session
# (cart + wishlist merge) and body field remember_me (refresh lifetime, same
# values as LoginView).
# The token is Django's password-reset token: it stops working as soon as
# the password changes (single use) and expires with PASSWORD_RESET_TIMEOUT.

import logging
from datetime import timedelta

from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from rest_framework_simplejwt.tokens import RefreshToken

from .models import TwoFactorAuth, User
from .serializers import UserProfileSerializer

logger = logging.getLogger(__name__)


def _as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


class GuestSetPasswordView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        uid = request.data.get("uid") or ""
        token = request.data.get("token") or ""
        password = request.data.get("password") or ""
        confirm = request.data.get("confirm_password")

        try:
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(uid)))
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            user = None

        if (
            user is None
            or not user.is_active
            or user.is_delete
            or not default_token_generator.check_token(user, token)
        ):
            return Response(
                {
                    "error": "This link is invalid or has expired. Ask for a new one.",
                    "code": "set_password_link_invalid",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        errors = {}
        if confirm is not None and password != confirm:
            errors["confirm_password"] = ["Passwords do not match."]
        try:
            validate_password(password, user)
        except DjangoValidationError as exc:
            errors["password"] = list(exc.messages)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        remember_me = _as_bool(request.data.get("remember_me", False))

        # 1. set the password + verify the email. This also makes the emailed
        #    token useless (Django's token depends on the password hash), so
        #    it cannot be used a second time.
        user.set_password(password)
        user.email_verified = True
        user.save(update_fields=["password", "email_verified"])

        # 2. 2FA accounts are not logged in automatically.
        if TwoFactorAuth.objects.filter(user=user, is_enabled=True).exists():
            return Response(
                {
                    "message": "Your password is set. You can now log in.",
                    "email": user.email,
                    "auto_login": False,
                },
                status=status.HTTP_200_OK,
            )

        # 3. same steps as LoginView: refresh token, session row, cart merge
        from .views import create_session_record  # late import (no cycle)
        from apps.cart.views import merge_guest_cart_into_user_cart

        refresh = RefreshToken.for_user(user)
        refresh.set_exp(lifetime=timedelta(days=30 if remember_me else 7))
        access = refresh.access_token

        create_session_record(request, user, refresh, access_token=access)

        try:
            merge_guest_cart_into_user_cart(request, user)
        except Exception:
            # the password is already saved and the customer is logged in:
            # a cart problem must not turn this into an error
            logger.exception("guest-set-password: cart merge failed (user %s)", user.pk)

        return Response(
            {
                "message": "Your password is set. You are now logged in.",
                "email": user.email,
                "auto_login": True,
                "user": UserProfileSerializer(user).data,
                "tokens": {"access": str(access), "refresh": str(refresh)},
                "remember_me": remember_me,
            },
            status=status.HTTP_200_OK,
        )