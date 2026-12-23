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

from decimal import Decimal, InvalidOperation

from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from apps.users.permissions import IsAdmin
from core.date_range import get_date_range
from core.bulk import (
    MISSING,
    parse_bulk_identifiers,
    call_single_view,
    extract_error_message,
    run_bulk,
    bulk_response,
)

from .proofs import current_proof
from .qr_filters import apply_qr_filters, approvable, base_qr_queryset, summarize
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

MAX_APPROVE_FILTERED = 200


class AdminQRPaymentApproveFilteredView(APIView):
    """
    POST /api/v1/admin/payments/qr/approve-filtered/?<same filters as the list>

    Body: {"expected_count": 12, "expected_total": "45890.00"}
          (summary.approvable_count / approvable_amount the admin checked
          against the account statement)

    Needs account, start_date and end_date filters. Approves every payment
    of the filtered list that is under review and not a possible duplicate.
    409 (nothing approved) if the list changed since the admin looked at it.
    """

    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def post(self, request):
        params = request.query_params
        start_date, end_date = get_date_range(params)
        account = (params.get("account") or "").strip()
        if not (account.isdigit() and start_date and end_date):
            raise ValidationError(
                {"error": "Select one account, a start date and an end date first."}
            )
        try:
            expected_count = int(str(request.data.get("expected_count")))
            expected_total = Decimal(str(request.data.get("expected_total")))
        except (ValueError, InvalidOperation):
            raise ValidationError(
                {"error": "expected_count and expected_total are required."}
            )

        filtered = apply_qr_filters(base_qr_queryset(), params, start_date, end_date)
        payments = list(approvable(filtered))
        total = sum((p.order.total_amount for p in payments), Decimal("0"))

        if len(payments) != expected_count or total != expected_total:
            return Response(
                {
                    "error": "The list has changed. Check the new total and try again.",
                    "summary": summarize(filtered),
                },
                status=409,
            )
        if not payments:
            raise ValidationError({"error": "No payments to approve."})
        if len(payments) > MAX_APPROVE_FILTERED:
            raise ValidationError(
                {"error": f"At most {MAX_APPROVE_FILTERED} at once. Use a shorter time range."}
            )

        # The proof seen now; a replacement in between makes that one fail.
        proofs = {}
        for payment in payments:
            proof = current_proof(payment)
            proofs[payment.order.order_number] = proof.id if proof else None
        single_view = AdminQRPaymentApproveView()

        def process(order_number):
            outcome, data = call_single_view(
                single_view.put,
                request,
                {"proof_id": proofs[order_number]},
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

        done, missing_ids, failed = run_bulk(list(proofs), process)
        return bulk_response(
            done, missing_ids, failed,
            ids_key="approved_ids", noun="QR payment(s)", verb="approved",
        )
