# PATH: apps/orders/refund_views.py
#
# NEW (Dec 2026 - refund flow). Admin side of apps/orders/refunds.py.
#
#   GET  /api/v1/admin/orders/refunds/pending/          refunds still to send
#   POST /api/v1/admin/orders/<order_number>/refund/    mark one as sent
#        body: {"refund_transaction_reference": "TID123456",
#               "refund_method": "manual"}              (method optional)
#
# Before sending, the admin should confirm the number and account title the
# customer paid from - the pending list shows the payment screenshot and the
# customer's contact details for exactly that.

from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.ai.audit import log_manual_admin_action as log_admin_action
from apps.users.permissions import IsAdmin

from .models import Order
from .refunds import complete_refund, refund_amount_for
from .serializers import OrderDetailSerializer


class AdminPendingRefundsView(APIView):
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def get(self, request):
        orders = (
            Order.objects.filter(payment__status="refund_pending")
            .select_related("payment", "customer", "customer__user")
            .order_by("updated_at")[:200]
        )
        results = []
        for o in orders:
            user = o.customer.user if o.customer_id else None
            results.append(
                {
                    "order_number": o.order_number,
                    "order_status": o.status,
                    "amount": refund_amount_for(o),
                    "payment_method": o.payment.payment_method,
                    # the proof the customer uploaded: shows the number and
                    # account title the money came from
                    "payment_screenshot_url": o.payment.qr_screenshot_url,
                    "customer_name": o.customer.name if o.customer_id else "",
                    "customer_email": user.email if user else "",
                    "customer_phone": o.contact_phone or (user.phone if user else ""),
                    "refund_pending_since": o.updated_at,
                }
            )
        return Response({"count": len(results), "results": results})


class AdminCompleteRefundView(APIView):
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def post(self, request, order_number):
        order = (
            Order.objects.select_related("payment", "customer__user", "store")
            .filter(order_number=order_number)
            .first()
        )
        if order is None or not hasattr(order, "payment"):
            return Response({"error": "Order not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.payment.status == "refunded":
            return Response(
                {"error": "This refund is already marked as sent.", "code": "already_refunded"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if order.payment.status != "refund_pending":
            return Response(
                {
                    "error": "This order has no pending refund.",
                    "code": "no_pending_refund",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        reference = (request.data.get("refund_transaction_reference") or "").strip()
        if len(reference) < 4:
            return Response(
                {"refund_transaction_reference": ["Enter the Transaction ID of the refund you sent."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(reference) > 255:
            return Response(
                {"refund_transaction_reference": ["Transaction ID is too long."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        method = request.data.get("refund_method") or "manual"
        if method not in ("manual", "automatic"):
            return Response(
                {"refund_method": ["Must be manual or automatic."]},
                status=status.HTTP_400_BAD_REQUEST,
            )

        complete_refund(order, reference, method)

        log_admin_action(
            store=order.store,
            user=request.user,
            action="complete_refund",
            entity="order",
            entity_id=order.id,
            old_data={"payment_status": "refund_pending"},
            new_data={
                "payment_status": "refunded",
                "refund_transaction_reference": reference,
            },
            request=request,
        )
        order.refresh_from_db()
        return Response(OrderDetailSerializer(order).data)
