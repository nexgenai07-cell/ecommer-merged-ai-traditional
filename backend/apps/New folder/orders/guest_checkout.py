# PATH: apps/orders/guest_checkout.py
#
# NEW (Dec 2026 - guest checkout, see "Zyron: Naya Order Flow").
#
# Endpoints (mounted in apps/orders/urls.py under /api/v1/orders/guest/):
#   POST guest/checkout/             place an order without logging in
#   POST guest/resend-set-password/  new set-password link (expired / banner)
#   POST guest/order-link/           get a fresh secure order link by email
#   POST guest/access/               exchange a secure-link token for order info
#
# How a guest order works
#   1. The guest fills one form (email, name, phone, address, shipping) and
#      confirms "Is this email correct?".
#   2. Order, stock, coupon and total checks are done by the SAME code that
#      logged-in customers use (CheckoutView) - nothing is duplicated, so
#      prices, stock, coupons and limits can never drift apart.
#   3. Only after those checks does an UNVERIFIED account exist for the
#      email (no password, email_verified=False). No OTP for guests.
#   4. The guest gets one email with the order details, a secure link
#      (upload proof / track / cancel that one order) and a Set Password
#      link. Setting the password verifies the account (see
#      apps/users/guest_account_views.py).
#
# Rules (backend change request v5.34 - guest checkout never blocked)
#   * The order is placed for EVERY email. The account state only decides what
#     may be saved on the account and which links are emailed:
#       - no account               -> account created, order link + set-password link
#       - no password, not Google  -> order placed, EMPTY fields filled only,
#                                     order link + set-password link
#       - password or Google       -> order placed, account untouched,
#                                     order link only (no set-password link)
#   * Deactivated account -> 403 account_deactivated, store-blocked / disabled
#     account -> 403 account_unavailable (as before).
#   * The old 409 password_not_set and 409 login_required are GONE.
#   * Guest "Place Order" is rate limited: 20 per IP and 5 per email per hour
#     (plus the existing per-phone limit).
#
# This file adds NO restriction about unpaid orders - a customer may place a
# new order while an earlier one still waits for its payment proof.

import logging

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import IntegrityError
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core import background
from apps.cart.models import Cart, CartItem
from apps.notifications import email_templates as tpl
from apps.users.models import User

from .guest_access import (
    ORDER_LINK_VALID_DAYS,
    build_order_link,
    client_ip,
    hash_token,
    issue_order_access_token,
    rate_limited,
)
from .models import Address, Order, OrderAccessToken
from .serializers import CheckoutSerializer

from .idempotency import idempotent

logger = logging.getLogger(__name__)

HOUR = 3600
GUEST_ORDERS_PER_EMAIL_PER_HOUR = 5
GUEST_ORDERS_PER_IP_PER_HOUR = 20
GUEST_ORDERS_PER_PHONE_PER_HOUR = 6


# ----------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------
def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _plain_data(request):
    data = request.data
    return data.dict() if hasattr(data, "dict") else dict(data)


def set_password_link(user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return f"{settings.FRONTEND_URL.rstrip('/')}/create-password/{uid}/{token}/"


def is_guest_account(user):
    """An account the system created for a guest: no password yet and the
    email was never proven."""
    return (not user.has_usable_password()) and (not user.email_verified)


def account_has_credentials(user):
    """True when the account has a password OR a Google sign-in (a Google
    account has no usable password but its email is verified). Such an
    account is never changed by a guest order and never gets a
    set-password link."""
    return user.has_usable_password() or bool(user.email_verified)


def _too_many():
    return Response(
        {
            "error": "Too many attempts. Please wait a while and try again.",
            "code": "rate_limited",
        },
        status=status.HTTP_429_TOO_MANY_REQUESTS,
    )


def _run_in_background(fn, *args):
    background.run(fn, *args, retry=True)


# ----------------------------------------------------------------------
# emails
# ----------------------------------------------------------------------
def _send_html_email(to_email, subject, title, body_html, plain_text, preheader, footer_note=None):
    try:
        html_message = tpl.render_email(title, body_html, preheader=preheader, footer_note=footer_note)
    except Exception:
        logger.exception("guest email template failed (%s)", subject)
        html_message = tpl._fallback(title, plain_text)
    msg = EmailMultiAlternatives(
        subject=subject,
        body=plain_text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to_email],
    )
    msg.attach_alternative(html_message, "text/html")
    msg.send(fail_silently=False)


def send_guest_order_email(order, order_link, password_link):
    """Order details + secure order link (+ Set Password link when the
    account still has no password)."""
    user = order.customer.user
    items = list(order.items.all())

    rows = [("Order number", f"<strong>{tpl.esc(order.order_number)}</strong>")]
    for item in items:
        label = item.product_name + (f" ({item.variant_label})" if item.variant_label else "")
        rows.append((f"{label} x {item.quantity}", tpl.money(item.total_price)))
    rows.append(("Shipping", tpl.money(order.shipping_cost)))
    if order.discount_amount:
        rows.append(("Discount", "- " + tpl.money(order.discount_amount)))
    rows.append(("Total", f"<strong>{tpl.money(order.total_amount)}</strong>"))

    body = (
        tpl.icon_circle("&#10003;")
        + tpl.heading(
            "Thank you for your order!",
            tpl.esc(f"Hi {user.name}, we received order {order.order_number}."),
        )
        + tpl.kv_table(rows)
        + tpl.callout(
            "Send the payment by QR and upload the screenshot on your order page. "
            "Your order is held for 10 minutes while we wait for the proof.",
            "warning",
        )
        + tpl.button("Open my order", order_link)
        + tpl.paragraph(
            f"This link opens only this order and works for {ORDER_LINK_VALID_DAYS} days. "
            "Do not share it with anyone.",
            align="center", color=tpl.MUTED, size=13,
        )
    )
    plain = (
        f"Thank you for your order {order.order_number}.\n"
        f"Total: Rs. {order.total_amount}\n\n"
        f"Open your order (upload payment proof, track, cancel):\n{order_link}\n"
    )
    if password_link:
        body += (
            tpl.divider()
            + tpl.section_title("Create your password")
            + tpl.paragraph(
                "Set a password to log in later, see all your orders and make returns."
            )
            + tpl.button("Set my password", password_link)
        )
        plain += f"\nSet your password (to log in later):\n{password_link}\n"

    _send_html_email(
        user.email,
        f"Your order {order.order_number}",
        "Your order",
        body,
        plain,
        preheader=f"Order {order.order_number} - upload your payment proof",
        footer_note="If you did not place this order, you can ignore this email.",
    )


def send_set_password_email(user, password_link, order_links=None):
    body = (
        tpl.icon_circle("&#128274;")
        + tpl.heading("Set your password", "Create a password to log in and manage your orders.")
        + tpl.button("Set my password", password_link)
    )
    plain = f"Set your password:\n{password_link}\n"
    if order_links:
        body += tpl.section_title("Your orders")
        for number, link in order_links:
            body += tpl.paragraph(
                f'<a href="{tpl.esc(link)}" style="color:{tpl.BRAND};">Order {tpl.esc(number)}</a>',
                align="center",
            )
            plain += f"\nOrder {number}: {link}"
    _send_html_email(
        user.email,
        "Set your password",
        "Set your password",
        body,
        plain,
        preheader="Create your password",
        footer_note="If you did not ask for this, you can ignore this email.",
    )


def send_order_link_email(order, order_link):
    user = order.customer.user
    body = (
        tpl.icon_circle("&#128279;")
        + tpl.heading("Your order link", tpl.esc(f"Order {order.order_number}"))
        + tpl.button("Open my order", order_link)
        + tpl.paragraph(
            f"This link opens only this order and works for {ORDER_LINK_VALID_DAYS} days.",
            align="center", color=tpl.MUTED, size=13,
        )
    )
    _send_html_email(
        user.email,
        f"Your link for order {order.order_number}",
        "Your order link",
        body,
        f"Open your order {order.order_number}:\n{order_link}\n",
        preheader=f"Open order {order.order_number}",
        footer_note="If you did not ask for this, you can ignore this email.",
    )


# ----------------------------------------------------------------------
# guest checkout
# ----------------------------------------------------------------------
class GuestCheckoutView(APIView):
    """
    POST /api/v1/orders/guest/checkout/    (no login)

    Same body as POST /api/v1/orders/checkout/ (address fields, shipping_method,
    payment_method, coupon_code, expected_total, buy_now_* ...) PLUS:
        email            required
        name             required
        email_confirmed  required, true - the "Is this email correct?" tick
        phone            required (03XXXXXXXXX or +923XXXXXXXXX)
        shipping_address, city (+ province) required - no saved addresses

    Success (201): the normal order response plus
        order_access_token   put in the X-Order-Token header on later calls
        order_access_url     the secure link the customer was emailed
        guest_account        {email, password_set, verified} - the REAL state of
                             the account (password_set is true for a password
                             or Google account)
    Field errors come back as {"field": ["message"]} so the frontend can show
    them under the right input; business errors as {"error", "code"}.
    """

    permission_classes = [permissions.AllowAny]
    # No JWT here: a stale/expired token in the browser must not turn a guest
    # checkout into a 401.
    authentication_classes = []

    @idempotent
    def post(self, request):
        ip = client_ip(request)
        if rate_limited("guest_checkout_ip", ip, GUEST_ORDERS_PER_IP_PER_HOUR, HOUR):
            return _too_many()

        raw = _plain_data(request)
        errors = {}

        email = (raw.get("email") or "").strip().lower()
        try:
            validate_email(email)
        except DjangoValidationError:
            errors["email"] = ["Enter a valid email address."]

        name = " ".join((raw.get("name") or "").split())
        if len(name) < 2:
            errors["name"] = ["Enter your full name."]
        elif len(name) > 100:
            errors["name"] = ["Name is too long."]

        # address_id is removed on purpose: a guest has no address book, and
        # the email may belong to an existing account - without this a guest
        # could send that account's saved address id and get the saved
        # address back in the order response.
        checkout_data = {
            k: v
            for k, v in raw.items()
            if k not in ("email", "name", "email_confirmed", "address_id")
        }
        serializer = CheckoutSerializer(data=checkout_data)
        if not serializer.is_valid():
            for field, messages in serializer.errors.items():
                errors.setdefault(field, messages)
        validated = serializer.validated_data if not serializer.errors else {}

        phone = (validated.get("phone") or "").strip() if validated else ""
        if not phone and "phone" not in errors:
            errors["phone"] = ["Phone number is required."]
        if validated:
            if not (validated.get("shipping_address") or "").strip():
                errors.setdefault("shipping_address", ["Enter your delivery address."])
            if not (validated.get("city") or "").strip():
                errors.setdefault("city", ["Enter your city."])

        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        if not _truthy(raw.get("email_confirmed")):
            return Response(
                {
                    "error": "Please confirm that your email address is correct.",
                    "code": "email_confirmation_required",
                    "email_confirmation_required": True,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if rate_limited(
            "guest_checkout_email", email, GUEST_ORDERS_PER_EMAIL_PER_HOUR, HOUR
        ) or rate_limited(
            "guest_checkout_phone", phone[-10:], GUEST_ORDERS_PER_PHONE_PER_HOUR, HOUR
        ):
            return _too_many()

        # ---- who is this email? -------------------------------------
        user = User.objects.filter(email__iexact=email).first()
        created_now = False
        if user is not None:
            blocked = self._blocked_response(user)
            if blocked is not None:
                return blocked
        else:
            try:
                user = User.objects.create_user(
                    email=email, password=None, name=name, phone=phone
                )
                created_now = True
            except IntegrityError:
                # someone created it a moment ago - treat like an existing one
                user = User.objects.filter(email__iexact=email).first()
                blocked = self._blocked_response(user) if user else None
                if user is None or blocked is not None:
                    return blocked or _too_many()

        if not created_now and not account_has_credentials(user):
            # Earlier guest account (no password, not Google): FILL EMPTY
            # FIELDS ONLY. A field that already has a value is never
            # overwritten. An account with a password or Google sign-in is
            # never touched at all.
            changed = []
            if not (user.name or "").strip():
                user.name = name
                changed.append("name")
            if not (user.phone or "").strip():
                user.phone = phone
                changed.append("phone")
            if changed:
                try:
                    user.save(update_fields=changed)
                except IntegrityError:
                    # phone already used by another account: leave it empty
                    logger.warning("guest checkout: could not fill %s", changed)

        # ---- hand over to the normal checkout --------------------------
        is_buy_now = bool(validated.get("buy_now_product_id"))
        guest_cart = None
        if not is_buy_now:
            guest_cart = self._guest_cart(request)
            if guest_cart is None or not guest_cart.items.exists():
                return Response(
                    {"error": "Your cart is empty."}, status=status.HTTP_400_BAD_REQUEST
                )
            self._copy_cart_to_account(guest_cart, user)

        # CheckoutView reads these: the account, the typed (cleaned) phone,
        # and the flag that skips the email OTP for guests.
        new_data = dict(checkout_data)
        new_data["phone"] = phone
        request._full_data = new_data
        request.user = user
        request._guest_checkout = True

        from .views import CheckoutView  # late import: views imports a lot

        view = CheckoutView()
        view.request = request
        view.args = ()
        view.kwargs = {}
        view.format_kwarg = None
        response = view.post(request)

        if response.status_code != status.HTTP_201_CREATED:
            # Nothing was ordered. The guest cart is untouched, so the
            # customer can read the message and simply try again.
            return response

        return self._finish(request, response, user, guest_cart, phone, validated)

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _blocked_response(user):
        if user.is_delete:
            return Response(
                {
                    "error": "This account is closed. Please reactivate it first.",
                    "code": "account_deactivated",
                    "reactivate_available": True,
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        if not user.is_active:
            return Response(
                {
                    "error": "This account is not available. Please contact support.",
                    "code": "account_unavailable",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        if user.role != "customer":
            # staff / admin emails cannot be used for guest orders
            return Response(
                {
                    "error": "This account is not available. Please contact support.",
                    "code": "account_unavailable",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        # No 409 any more: every other account state is allowed to order.
        return None

    @staticmethod
    def _guest_cart(request):
        key = request.headers.get("X-Cart-Session") or request.headers.get("X-Session-Key")
        if not key:
            return None
        return Cart.objects.filter(session_key=key, user__isnull=True).first()

    @staticmethod
    def _copy_cart_to_account(guest_cart, user):
        """COPY (not move) the guest's cart into the account cart that
        CheckoutView reads. The guest cart is only deleted after a successful
        order, so a failed attempt never costs the customer their cart."""
        account_cart, _ = Cart.objects.get_or_create(user=user, store=guest_cart.store)
        account_cart.items.all().delete()
        for item in guest_cart.items.all():
            CartItem.objects.create(
                cart=account_cart,
                product=item.product,
                variant=item.variant,
                quantity=item.quantity,
            )
        account_cart.coupon = guest_cart.coupon
        account_cart.save()

    @staticmethod
    def _finish(request, response, user, guest_cart, phone, validated):
        order = Order.objects.select_related("customer__user", "store").get(
            order_number=response.data["order_number"]
        )
        has_credentials = account_has_credentials(user)

        # after the response: not needed until the customer sets a password
        def save_address():
            # The delivery address goes into the address book as the default,
            # ONLY for an account with no password / Google sign-in and ONLY
            # when it has no default address yet (fill empty, never overwrite).
            # An account with a password or Google sign-in is never changed.
            try:
                if has_credentials:
                    return
                if Address.objects.filter(customer=order.customer, is_default=True).exists():
                    return
                Address.objects.get_or_create(
                    customer=order.customer,
                    shipping_address=order.shipping_address,
                    city=order.city,
                    defaults={
                        "label": "Home",
                        "postal_code": order.postal_code or None,
                        "phone": phone,
                        "is_default": True,
                    },
                )
            except Exception:
                logger.exception("guest checkout: could not save address (order %s)", order.order_number)

        background.run(save_address)

        if guest_cart is not None:
            try:
                guest_cart.delete()
            except Exception:
                logger.exception("guest checkout: could not delete guest cart")

        raw_token = issue_order_access_token(order)
        order_link = build_order_link(raw_token)
        password_link = set_password_link(user) if is_guest_account(user) else None
        _run_in_background(send_guest_order_email, order, order_link, password_link)

        response.data["order_access_token"] = raw_token
        response.data["order_access_url"] = order_link
        response.data["guest_account"] = {
            "email": user.email,
            "password_set": has_credentials,
            "verified": bool(user.email_verified),
        }
        return response


# ----------------------------------------------------------------------
# "send the link again" (expired link / order-page banner)
# ----------------------------------------------------------------------
class GuestResendSetPasswordView(APIView):
    """POST /api/v1/orders/guest/resend-set-password/   body: {email}

    Sends the Set Password link (and the secure link of the guest's recent
    orders) again. Used when an emailed set-password link has expired, and
    from the "Set a password" banner on the order page. An account that
    already has a password or Google sign-in gets NO email. Always answers
    the same way, so it cannot be used to find out which emails have
    accounts."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        if rate_limited("guest_resend_ip", client_ip(request), 10, HOUR) or rate_limited(
            "guest_resend_email", email, 3, HOUR
        ):
            return _too_many()

        user = User.objects.filter(email__iexact=email).first() if email else None
        if user and user.is_active and not user.is_delete and is_guest_account(user):
            orders = list(
                Order.objects.filter(customer__user=user).exclude(status="cancelled").order_by("-created_at")[:3]
            )
            links = [(o.order_number, build_order_link(issue_order_access_token(o))) for o in orders]
            _run_in_background(send_set_password_email, user, set_password_link(user), links)

        return Response(
            {"message": "If this email has an order waiting for a password, we have sent the link again."}
        )


# ----------------------------------------------------------------------
# new secure link (expired / lost)
# ----------------------------------------------------------------------
class GuestOrderLinkRequestView(APIView):
    """POST /api/v1/orders/guest/order-link/   body: {email, order_number}

    Emails a fresh secure link for that order to the email on the order.
    Always answers the same way."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        email = (request.data.get("email") or "").strip().lower()
        order_number = (request.data.get("order_number") or "").strip()
        if rate_limited("guest_link_ip", client_ip(request), 10, HOUR) or rate_limited(
            "guest_link_email", email, 5, HOUR
        ):
            return _too_many()

        if email and order_number:
            order = (
                Order.objects.select_related("customer__user")
                .filter(order_number=order_number, customer__user__email__iexact=email)
                .first()
            )
            user = order.customer.user if order else None
            if order and user and user.is_active and not user.is_delete:
                link = build_order_link(issue_order_access_token(order))
                _run_in_background(send_order_link_email, order, link)

        return Response(
            {"message": "If that order exists for this email, we have sent a new link."}
        )


# ----------------------------------------------------------------------
# what is behind this link?
# ----------------------------------------------------------------------
class GuestOrderAccessView(APIView):
    """POST /api/v1/orders/guest/access/   body: {token}

    The order page starts here: it turns the token from the email link into
    the order_number to open, and tells the page whether to show the
    "Set your password" banner. The order itself is then loaded with
    GET /api/v1/orders/<order_number>/ and the X-Order-Token header."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        if rate_limited("guest_access_ip", client_ip(request), 60, HOUR):
            return _too_many()

        raw = (request.data.get("token") or "").strip()
        token = (
            OrderAccessToken.objects.select_related("order__customer__user")
            .filter(token_hash=hash_token(raw))
            .first()
            if raw
            else None
        )
        if token is None or token.revoked:
            return Response(
                {"error": "This order link is not valid.", "code": "order_link_invalid"},
                status=status.HTTP_404_NOT_FOUND,
            )
        if token.expires_at <= timezone.now():
            return Response(
                {
                    "error": "This order link has expired. Request a new link by email.",
                    "code": "order_link_expired",
                    "order_number": token.order.order_number,
                },
                status=status.HTTP_410_GONE,
            )
        user = token.order.customer.user
        return Response(
            {
                "order_number": token.order.order_number,
                "expires_at": token.expires_at,
                "password_set": bool(user and user.has_usable_password()),
                "account_verified": bool(user and user.email_verified),
            }
        )