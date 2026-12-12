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
# The token is Django's password-reset token: it stops working as soon as
# the password changes (single use) and expires with PASSWORD_RESET_TIMEOUT.

import logging

from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import User

logger = logging.getLogger(__name__)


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

        user.set_password(password)
        user.email_verified = True
        user.save(update_fields=["password", "email_verified"])

        return Response(
            {
                "message": "Your password is set. You can now log in.",
                "email": user.email,
            },
            status=status.HTTP_200_OK,
        )
