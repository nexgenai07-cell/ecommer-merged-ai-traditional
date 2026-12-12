# PATH: apps/orders/admin_guest_views.py
#
# NEW (Dec 2026 - guest checkout, backend point 8): tools for the admin to
# help a guest whose email went wrong.
#
#   POST  /api/v1/admin/orders/<order_number>/resend-link/
#         sends the secure order link (and the Set Password link while the
#         account has no password) to the email on the order again.
#   PATCH /api/v1/admin/orders/<order_number>/guest-email/   body: {"email"}
#         corrects a mistyped email of an account that was auto-created for
#         a guest: the account and Customer email change, every old secure
#         link is revoked (they went to the wrong inbox), and fresh links go
#         to the corrected address.
#
# Support first identifies the customer (the phone number on the order and
# the payment screenshot - see the order-flow PDF), then uses these.

import logging

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ai.audit import log_manual_admin_action as log_admin_action
from apps.users.customer_sync import sync_customer_profiles
from apps.users.models import User
from apps.users.permissions import IsAdmin

from .guest_access import build_order_link, issue_order_access_token
from .guest_checkout import (
    _run_in_background,
    is_guest_account,
    send_order_link_email,
    send_set_password_email,
    set_password_link,
)
from .models import Order, OrderAccessToken

logger = logging.getLogger(__name__)


def _guest_order(order_number):
    return (
        Order.objects.select_related("customer__user", "store")
        .filter(order_number=order_number)
        .first()
    )


def _send_links(order, user):
    link = build_order_link(issue_order_access_token(order))
    _run_in_background(send_order_link_email, order, link)
    if is_guest_account(user):
        _run_in_background(send_set_password_email, user, set_password_link(user), None)


class AdminResendGuestLinkView(APIView):
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def post(self, request, order_number):
        order = _guest_order(order_number)
        user = order.customer.user if order and order.customer_id else None
        if user is None:
            return Response({"error": "Order not found."}, status=status.HTTP_404_NOT_FOUND)
        if not user.is_active or user.is_delete:
            return Response(
                {"error": "This customer's account is closed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        _send_links(order, user)
        log_admin_action(
            store=order.store, user=request.user, action="resend_order_link",
            entity="order", entity_id=order.id, old_data=None,
            new_data={"email": user.email}, request=request,
        )
        return Response({"message": f"Link sent to {user.email}.", "email": user.email})


class AdminFixGuestEmailView(APIView):
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def patch(self, request, order_number):
        order = _guest_order(order_number)
        user = order.customer.user if order and order.customer_id else None
        if user is None:
            return Response({"error": "Order not found."}, status=status.HTTP_404_NOT_FOUND)

        if not is_guest_account(user):
            return Response(
                {
                    "error": (
                        "This account already has a password or a verified email, "
                        "so its email can only be changed by the customer from "
                        "their own account."
                    ),
                    "code": "not_a_guest_account",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        new_email = (request.data.get("email") or "").strip().lower()
        try:
            validate_email(new_email)
        except DjangoValidationError:
            return Response(
                {"email": ["Enter a valid email address."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if new_email == user.email.lower():
            return Response(
                {"email": ["This is already the email on the account."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
            return Response(
                {
                    "error": "Another account already uses this email.",
                    "code": "email_in_use",
                },
                status=status.HTTP_409_CONFLICT,
            )

        old_email = user.email
        user.email = new_email
        changed = ["email"]
        # The delivery number becomes the account's number when the account
        # has none, so the customer can be reached and recognised later.
        if not user.phone and order.contact_phone:
            user.phone = order.contact_phone
            changed.append("phone")
        user.save(update_fields=changed)
        sync_customer_profiles(user, ["email"] + (["phone"] if "phone" in changed else []))

        # Links sent to the wrong inbox must stop working.
        OrderAccessToken.objects.filter(
            order__customer__user=user, revoked=False
        ).update(revoked=True)

        _send_links(order, user)

        log_admin_action(
            store=order.store, user=request.user, action="fix_guest_email",
            entity="order", entity_id=order.id,
            old_data={"email": old_email}, new_data={"email": new_email},
            request=request,
        )
        return Response(
            {"message": f"Email corrected. New links sent to {new_email}.", "email": new_email}
        )
