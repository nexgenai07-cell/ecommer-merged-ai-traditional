# PATH: apps/payments/payment_accounts.py
#
# NEW (Dec 2026 - multiple QR payment accounts).
#
# Instead of ONE QR image per store, the admin now adds several payment
# accounts (Easypaisa, JazzCash, Bank). Each account has its own QR image
# (optional), the account holder's full name, the mobile / account number
# and, for banks, the bank name and IBAN - so the customer can scan the QR
# and then CHECK the name / number the payment app shows before confirming
# the transfer.
#
# Endpoints (wired in apps/payments/urls.py):
#   GET    /api/v1/payments/accounts/                customer: active accounts
#   GET    /api/v1/admin/payments/accounts/          admin: all accounts
#   POST   /api/v1/admin/payments/accounts/          admin: add (multipart)
#   GET    /api/v1/admin/payments/accounts/<id>/     admin: one account
#   PUT    /api/v1/admin/payments/accounts/<id>/     admin: edit (multipart)
#   PATCH  /api/v1/admin/payments/accounts/<id>/     admin: partial edit
#   DELETE /api/v1/admin/payments/accounts/<id>/     admin: remove
#
# The old single-QR endpoints (payments/qr/image/) are untouched.

import logging
import re

from rest_framework import permissions, serializers, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from apps.ai.audit import log_manual_admin_action as log_admin_action
from apps.notifications.live_events import PUBLIC_GROUP, push
from apps.users.permissions import IsAdmin

from apps.orders.guest_access import OrderLinkAuthentication, OrderLinkScope

from .models import PaymentAccount
from .qr_image_views import _get_store, _qr_payload

logger = logging.getLogger(__name__)

MAX_QR_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_ACCOUNTS_PER_STORE = 10

WALLET_METHODS = ("easypaisa", "jazzcash")


# ----------------------------------------------------------------------
# Normalisers (pure functions)
# ----------------------------------------------------------------------
def normalize_pk_mobile(value):
    """'+92 300-1234567' / '92300 1234567' / '0300 1234567' -> '03001234567'.
    Raises ValueError if it is not a Pakistani mobile number."""
    digits = re.sub(r"[\s\-()]", "", value or "")
    if digits.startswith("+92"):
        digits = "0" + digits[3:]
    elif digits.startswith("0092"):
        digits = "0" + digits[4:]
    elif digits.startswith("92") and len(digits) == 12:
        digits = "0" + digits[2:]
    if not re.fullmatch(r"03\d{9}", digits):
        raise ValueError("Enter a valid mobile number like 03001234567.")
    return digits


def normalize_iban(value):
    """Removes spaces, upper-cases, checks the Pakistani IBAN shape
    (PK + 2 check digits + 4 bank letters + 16 digits = 24 chars)."""
    iban = re.sub(r"\s", "", value or "").upper()
    if not iban:
        return ""
    if not re.fullmatch(r"PK\d{2}[A-Z]{4}\d{16}", iban):
        raise ValueError(
            "Enter a valid Pakistani IBAN (24 characters, e.g. PK36SCBL0000001123456702)."
        )
    return iban


def normalize_bank_account_number(value):
    number = re.sub(r"[\s\-]", "", value or "")
    if not re.fullmatch(r"[0-9A-Za-z]{5,30}", number):
        raise ValueError("Enter a valid bank account number.")
    return number


# ----------------------------------------------------------------------
# URL helper (same http->https / absolute URL handling as qr_image_views)
# ----------------------------------------------------------------------
def _image_url(request, account):
    if not account.qr_image:
        return None
    try:
        url = account.qr_image.url
    except Exception:
        return None
    if url and url.startswith("/") and request is not None:
        url = request.build_absolute_uri(url)
    if (
        url
        and url.startswith("http://")
        and "localhost" not in url
        and "127.0.0.1" not in url
    ):
        url = "https://" + url[len("http://"):]
    return url


# ----------------------------------------------------------------------
# Serializers
# ----------------------------------------------------------------------
class PublicPaymentAccountSerializer(serializers.ModelSerializer):
    """What the CUSTOMER sees on the payment page."""

    method_display = serializers.CharField(source="get_method_display", read_only=True)
    qr_image_url = serializers.SerializerMethodField()

    class Meta:
        model = PaymentAccount
        fields = [
            "id",
            "method",
            "method_display",
            "title",
            "account_holder_name",
            "account_number",
            "bank_name",
            "iban",
            "qr_image_url",
        ]

    def get_qr_image_url(self, obj):
        return _image_url(self.context.get("request"), obj)


class AdminPaymentAccountSerializer(serializers.ModelSerializer):
    method_display = serializers.CharField(source="get_method_display", read_only=True)
    qr_image_url = serializers.SerializerMethodField()
    # Upload field. Send an empty value / remove_qr_image=true to delete it.
    qr_image = serializers.ImageField(required=False, allow_null=True, write_only=True)
    remove_qr_image = serializers.BooleanField(required=False, write_only=True, default=False)

    class Meta:
        model = PaymentAccount
        fields = [
            "id",
            "method",
            "method_display",
            "title",
            "account_holder_name",
            "account_number",
            "bank_name",
            "iban",
            "qr_image",
            "remove_qr_image",
            "qr_image_url",
            "is_active",
            "sort_order",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def get_qr_image_url(self, obj):
        return _image_url(self.context.get("request"), obj)

    def validate_qr_image(self, image):
        if image and image.size > MAX_QR_IMAGE_BYTES:
            raise serializers.ValidationError("Image must be smaller than 5MB.")
        return image

    def validate_account_holder_name(self, value):
        value = " ".join((value or "").split())
        if len(value) < 3:
            raise serializers.ValidationError("Enter the account holder's full name.")
        return value

    def validate(self, attrs):
        # On PATCH, fall back to the stored values for fields not sent.
        def current(field, default=""):
            if field in attrs:
                return attrs[field]
            return getattr(self.instance, field, default) if self.instance else default

        method = current("method")
        number = current("account_number")
        bank_name = " ".join((current("bank_name") or "").split())
        iban = current("iban")
        errors = {}

        if method in WALLET_METHODS:
            try:
                attrs["account_number"] = normalize_pk_mobile(number)
            except ValueError as exc:
                errors["account_number"] = str(exc)
            # Wallets have no bank name / IBAN - keep the data clean.
            attrs["bank_name"] = ""
            attrs["iban"] = ""
        else:  # bank
            if not bank_name:
                errors["bank_name"] = "Bank name is required for a bank account."
            attrs["bank_name"] = bank_name
            try:
                attrs["account_number"] = normalize_bank_account_number(number)
            except ValueError as exc:
                errors["account_number"] = str(exc)
            try:
                attrs["iban"] = normalize_iban(iban)
            except ValueError as exc:
                errors["iban"] = str(exc)

        # FIX (Bug 3): QR image is mandatory for every account, and the IBAN is
        # mandatory for bank accounts.
        if method == "bank" and not attrs.get("iban"):
            errors["iban"] = "IBAN number is required for a bank account."

        if self.instance is None:
            has_qr = bool(attrs.get("qr_image"))
        elif "qr_image" in attrs:
            has_qr = bool(attrs["qr_image"])
        elif attrs.get("remove_qr_image"):
            has_qr = False
        else:
            has_qr = bool(self.instance.qr_image)
        if not has_qr:
            errors["qr_image"] = "QR code image is required."

        if errors:
            raise serializers.ValidationError(errors)

        if not attrs.get("title") and not (self.instance and self.instance.title):
            attrs["title"] = (
                bank_name if method == "bank" else dict(PaymentAccount.METHOD_CHOICES)[method]
            )
        return attrs


# ----------------------------------------------------------------------
# Shared helpers
# ----------------------------------------------------------------------
def active_accounts_payload(request, store):
    """Active accounts of a store, ready for JSON. Also used by checkout so
    the payment page gets them in the same response."""
    qs = PaymentAccount.objects.filter(store=store, is_active=True)
    return PublicPaymentAccountSerializer(
        qs, many=True, context={"request": request}
    ).data


def _broadcast(store):
    # Same event the single-QR upload uses: open payment pages re-fetch.
    push(
        PUBLIC_GROUP,
        "payment_qr_update",
        {"store_id": store.id, "updated_at": None},
    )


def _audit(request, store, action, account, old=None, new=None):
    try:
        log_admin_action(
            store=store,
            user=request.user,
            action=action,
            entity="payment_account",
            entity_id=account.id,
            old_data=old,
            new_data=new,
            request=request,
        )
    except Exception:
        logger.exception("payment account audit log failed (%s)", action)


def _snapshot(account):
    return {
        "method": account.method,
        "title": account.title,
        "account_holder_name": account.account_holder_name,
        "account_number": account.account_number,
        "bank_name": account.bank_name,
        "iban": account.iban,
        "is_active": account.is_active,
    }


# ----------------------------------------------------------------------
# Customer view
# ----------------------------------------------------------------------
class StorePaymentAccountsView(APIView):
    """
    GET /api/v1/payments/accounts/

    {
      "store_id": 1,
      "accounts": [ {id, method, title, account_holder_name, account_number,
                     bank_name, iban, qr_image_url}, ... ],
      "fallback_qr_image_url": "..."   # only when no account is set up yet
    }
    """
    # NEW (Dec 2026 - guest checkout): a guest can also reach this with the
    # secure order link (X-Order-Token) - for THIS order only.
    authentication_classes = [JWTAuthentication, OrderLinkAuthentication]
    permission_classes = [permissions.IsAuthenticated, OrderLinkScope]
    order_link_allowed = True
    order_link_public = True

    def get(self, request):
        store = _get_store()
        if store is None:
            return Response(
                {"error": "Store not found."}, status=status.HTTP_404_NOT_FOUND
            )
        accounts = active_accounts_payload(request, store)
        data = {"store_id": store.id, "accounts": accounts}
        if not accounts:
            # Nothing configured yet -> old single-QR behaviour.
            data["fallback_qr_image_url"] = _qr_payload(request, store)["qr_image_url"]
        return Response(data)


# ----------------------------------------------------------------------
# Admin views
# ----------------------------------------------------------------------
class AdminPaymentAccountListCreateView(APIView):
    permission_classes = [permissions.IsAuthenticated, IsAdmin]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get(self, request):
        store = _get_store()
        if store is None:
            return Response({"error": "Store not found."}, status=status.HTTP_404_NOT_FOUND)
        qs = PaymentAccount.objects.filter(store=store)
        return Response(
            AdminPaymentAccountSerializer(qs, many=True, context={"request": request}).data
        )

    def post(self, request):
        store = _get_store()
        if store is None:
            return Response({"error": "Store not found."}, status=status.HTTP_404_NOT_FOUND)
        if PaymentAccount.objects.filter(store=store).count() >= MAX_ACCOUNTS_PER_STORE:
            return Response(
                {"error": f"You can add at most {MAX_ACCOUNTS_PER_STORE} payment accounts."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = AdminPaymentAccountSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.validated_data.pop("remove_qr_image", None)
        account = serializer.save(store=store)
        _audit(request, store, "create_payment_account", account, new=_snapshot(account))
        _broadcast(store)
        return Response(
            AdminPaymentAccountSerializer(account, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class AdminPaymentAccountDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated, IsAdmin]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def _get(self, pk):
        store = _get_store()
        if store is None:
            return None, None
        return store, PaymentAccount.objects.filter(store=store, pk=pk).first()

    def get(self, request, pk):
        store, account = self._get(pk)
        if account is None:
            return Response({"error": "Payment account not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(AdminPaymentAccountSerializer(account, context={"request": request}).data)

    def _update(self, request, pk, partial):
        store, account = self._get(pk)
        if account is None:
            return Response({"error": "Payment account not found."}, status=status.HTTP_404_NOT_FOUND)

        old = _snapshot(account)
        old_image = account.qr_image if account.qr_image else None

        serializer = AdminPaymentAccountSerializer(
            account, data=request.data, partial=partial, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        remove_image = serializer.validated_data.pop("remove_qr_image", False)
        new_image = serializer.validated_data.get("qr_image")
        if remove_image and not new_image:
            serializer.validated_data["qr_image"] = None
        account = serializer.save()

        # Delete the replaced / removed file so old QRs don't pile up.
        replaced = old_image and (new_image or remove_image)
        if replaced:
            try:
                old_image.delete(save=False)
            except Exception:
                pass

        _audit(request, store, "update_payment_account", account, old=old, new=_snapshot(account))
        _broadcast(store)
        return Response(AdminPaymentAccountSerializer(account, context={"request": request}).data)

    def put(self, request, pk):
        return self._update(request, pk, partial=False)

    def patch(self, request, pk):
        return self._update(request, pk, partial=True)

    def delete(self, request, pk):
        store, account = self._get(pk)
        if account is None:
            return Response({"error": "Payment account not found."}, status=status.HTTP_404_NOT_FOUND)
        old = _snapshot(account)
        account_id = account.id
        if account.qr_image:
            try:
                account.qr_image.delete(save=False)
            except Exception:
                pass
        account.delete()
        # entity_id is the pk we just removed
        try:
            log_admin_action(
                store=store, user=request.user, action="delete_payment_account",
                entity="payment_account", entity_id=account_id,
                old_data=old, new_data=None, request=request,
            )
        except Exception:
            logger.exception("payment account audit log failed (delete)")
        _broadcast(store)
        return Response(status=status.HTTP_204_NO_CONTENT)
