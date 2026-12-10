# PATH: apps/orders/customer_stats_views.py

from decimal import Decimal

from django.db.models import Count, Q
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from core.date_range import filter_by_date_range
from .models import Customer, Order


class MyOrderStatsView(APIView):
    """
    GET /api/v1/orders/stats/

    Customer-facing "Total Spent" / "Total Orders" for their own account
    dashboard.

    NEW (Sep 2026 — customer dashboard "Total Spent" bug): no backend
    endpoint existed for this before — the frontend's own dashboard was
    presumably summing every order returned by GET /api/v1/orders/
    (which has no status filtering at all), so pending_payment/on_hold/
    cancelled orders were all being counted as "spent". This gives the
    frontend one authoritative number instead, using the exact same
    Order.REVENUE_STATUSES rule (confirmed / shipped / out_for_delivery
    / delivered) as the admin customer list and admin revenue dashboard,
    so all three always agree.

    A user can have more than one Customer profile (one per store, see
    Customer.unique_together) — this sums across all of that user's own
    profiles, not just one store.

    UPDATED (Sep 2026 — dashboard "Total Orders" count bug): total_orders
    used to be counted from the same paid-only queryset as total_spent, so
    a customer with 3 orders (cancelled + pending payment + delivered)
    saw "Total Orders: 1" on their dashboard. total_orders now counts
    EVERY order the customer has placed, whatever its status (pending,
    on hold, confirmed, shipped, delivered, cancelled, ...). total_spent
    is unchanged — it still only adds up paid, non-cancelled orders
    (Order.REVENUE_STATUSES), because money that was never paid or was
    refunded must not count as "spent".
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        customer_ids = Customer.objects.filter(
            user=request.user
        ).values_list("id", flat=True)

        all_orders = Order.objects.filter(customer_id__in=customer_ids)

        # UPDATED (Bug fix, Sep 2026): a returned order's refunded payment
        # must not count as spent either — see CustomerAdminSerializer
        # (apps/orders/customer_serializers.py) for the full rationale.
        paid_orders = all_orders.filter(
            status__in=Order.REVENUE_STATUSES
        ).exclude(payment__status="refunded")

        total_spent = sum(
            (order.total_amount for order in paid_orders),
            Decimal("0.00"),
        )

        return Response(
            {
                "total_orders": all_orders.count(),
                "total_spent": total_spent,
            }
        )


class MyOrderStatusCountsView(APIView):
    """
    GET /api/v1/orders/status-counts/?start_date=&end_date=

    NEW (Dec 2026 - "new things" #8): numbers for the My Orders tabs
    (All / Pending / Confirmed / Shipped / Delivered / Cancelled /
    Rejected), so the page can show e.g. "Rejected (2)" without fetching
    every order.

    Uses the SAME rules as GET /orders/?status=...:
      pending   -> status "pending_payment"
      rejected  -> payment.status == "rejected" (QR proof rejected; the
                   order itself may be pending_payment or cancelled)
      others    -> exact Order.status
    and the same optional start_date / end_date range, so a tab's count
    always equals the number of orders that tab then lists.

    Note: a rejected order that can still be re-uploaded is also
    "pending", so the tab counts do not add up to "all" - that is expected.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        qs = Order.objects.filter(customer__user=request.user)
        qs = filter_by_date_range(qs, request.query_params)

        counts = qs.aggregate(
            all=Count("id"),
            pending=Count("id", filter=Q(status="pending_payment")),
            confirmed=Count("id", filter=Q(status="confirmed")),
            shipped=Count("id", filter=Q(status="shipped")),
            delivered=Count("id", filter=Q(status="delivered")),
            cancelled=Count("id", filter=Q(status="cancelled")),
            rejected=Count("id", filter=Q(payment__status="rejected")),
        )
        return Response(counts)