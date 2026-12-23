# PATH: apps/payments/bulk_views.py   (NEW FILE, same folder as views.py)
#
# WHY THIS FILE EXISTS (Sep 2026 — Bulk Actions):
# The QR Payments admin page had no bulk endpoint, so the frontend was
# calling approve / reject once per selected row. These are the real
# bulk versions:
#
#   POST /api/v1/admin/payments/qr/bulk-approve/
#   POST /api/v1/admin/payments/qr/bulk-reject/
#
# Response shape follows Bulk Delete Categories (API 27.2) — see the
# contract at the top of core/bulk.py: 200 OK with approved_ids /
# rejected_ids, missing_ids and message, plus "failed" / "results" for
# orders that exist but that the normal rules refused.
#
# Every order is processed by calling the EXISTING single-item view
# (AdminQRPaymentApproveView / AdminQRPaymentRejectView), so all of its
# rules run unchanged for each one: QR-only, payment must be
# "under_review", approve -> payment paid + order confirmed + stock
# confirmed, reject -> the 3-strike rule (3rd rejection cancels the order
# and releases stock), customer notification and audit log per order.

from rest_framework import permissions
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from apps.users.permissions import IsAdmin
from core.bulk import (
    MISSING,
    parse_bulk_identifiers,
    call_single_view,
    extract_error_message,
    run_bulk,
    bulk_response,
)

from .serializers import QRRejectSerializer
from .views import AdminQRPaymentApproveView, AdminQRPaymentRejectView


def _parse_proof_ids(data):
    """Optional {"proof_ids": {"<order_number>": <proof_id>}}."""
    proof_ids = data.get("proof_ids") or {}
    if not isinstance(proof_ids, dict):
        raise ValidationError(
            {"proof_ids": "Must be an object of order_number: proof_id."}
        )
    return proof_ids


class AdminQRPaymentBulkApproveView(APIView):
    """
    POST /api/v1/admin/payments/qr/bulk-approve/

    Body: {"order_numbers": ["ORD-2026-00001", "ORD-2026-00002"]}

    Response (200 OK):
        {
          "approved_ids": ["ORD-2026-00001"],
          "missing_ids":  [],
          "failed":       [{"id": "ORD-2026-00002", "error": "Payment status is paid, not under_review."}],
          "message":      "1 QR payment(s) approved successfully. 1 could not be approved.",
          "results":      [{"id": "...", "order_number": "...", "payment_status": "paid", "order_status": "confirmed"}]
        }
    """

    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def post(self, request):
        order_numbers = parse_bulk_identifiers(
            request.data, "order_numbers", kind="str", label="order numbers"
        )

        proof_ids = _parse_proof_ids(request.data)
        single_view = AdminQRPaymentApproveView()

        def process(order_number):
            outcome, data = call_single_view(
                single_view.put,
                request,
                {"proof_id": proof_ids.get(order_number)},
                order_number=order_number,
            )
            if outcome == MISSING:
                return MISSING, None
            if outcome is not True:
                return False, extract_error_message(data)

            return True, {
                "order_number": order_number,
                "payment_status": data.get("payment_status"),
                "order_status": data.get("order_status"),
            }

        done, missing_ids, failed = run_bulk(order_numbers, process)
        return bulk_response(
            done, missing_ids, failed,
            ids_key="approved_ids", noun="QR payment(s)", verb="approved",
        )


class AdminQRPaymentBulkRejectView(APIView):
    """
    POST /api/v1/admin/payments/qr/bulk-reject/

    Body: {"order_numbers": ["ORD-2026-00001", ...], "reason": "string"}

    Response (200 OK): {rejected_ids, missing_ids, failed, message, results}
    (same shape as bulk-approve; each result also carries rejection_count
    and permanently_cancelled, exactly like the single reject endpoint).

    The same reason (mandatory, exactly like the single reject endpoint)
    is applied to every order and shown to each customer.
    """

    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def post(self, request):
        order_numbers = parse_bulk_identifiers(
            request.data, "order_numbers", kind="str", label="order numbers"
        )

        # reason is mandatory — validated once up front so nothing is
        # rejected when it is missing.
        payload = QRRejectSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        reason = payload.validated_data["reason"]

        proof_ids = _parse_proof_ids(request.data)
        single_view = AdminQRPaymentRejectView()

        def process(order_number):
            outcome, data = call_single_view(
                single_view.put,
                request,
                {"reason": reason, "proof_id": proof_ids.get(order_number)},
                order_number=order_number,
            )
            if outcome == MISSING:
                return MISSING, None
            if outcome is not True:
                return False, extract_error_message(data)

            return True, {
                "order_number": order_number,
                "payment_status": data.get("payment_status"),
                "order_status": data.get("order_status"),
                "rejection_count": data.get("rejection_count"),
                "permanently_cancelled": data.get("permanently_cancelled"),
            }

        done, missing_ids, failed = run_bulk(order_numbers, process)
        return bulk_response(
            done, missing_ids, failed,
            ids_key="rejected_ids", noun="QR payment(s)", verb="rejected",
        )