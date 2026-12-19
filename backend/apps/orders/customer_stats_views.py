# PATH: apps/orders/customer_stats_views.py

from decimal import Decimal

from django.db.models import Count, Q
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from core.date_range import filter_by_date_range
from apps.cart.models import CartItem, WishlistItem
from apps.notifications.models import Notification
from apps.returns.models import Complaint, Return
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
        ).exclude(payment__status__in=["refund_pending", "refunded"])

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
            # NEW (Bug 8): a returned order is no longer "delivered" - it is
            # refund_pending until the refund is sent, then refunded. These two
            # numbers let My Orders show tabs for them (GET /orders/?status=
            # refund_pending or refunded already filters correctly).
            refund_pending=Count("id", filter=Q(status="refund_pending")),
            refunded=Count("id", filter=Q(status="refunded")),
        )
        return Response(counts)


class MyDashboardSummaryView(APIView):
    """
    GET /api/v1/orders/dashboard-summary/

    NEW (Dec 2026 - customer dashboard insights): ONE call that gives the
    customer dashboard every number it needs - orders, payments, returns
    and complaints - instead of the page stitching them together from
    several list endpoints.

    All counts are for the logged-in user across ALL of their customer
    profiles (one per store), same as MyOrderStatsView. total_spent uses
    the same rule as MyOrderStatsView (Order.REVENUE_STATUSES, refunded
    payments excluded) so both endpoints always agree.

    Response:
      orders:     total, by_status{...}, awaiting_proof, proof_rejected,
                  under_review
      payments:   total_spent, refunded_amount
      returns:    total, pending, approved, rejected
      complaints: total, open, in_progress, resolved, closed
      wishlist:   items
      cart:       items
      notifications: unread
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        orders = Order.objects.filter(customer__user=request.user)

        order_counts = orders.aggregate(
            total=Count("id"),
            order_placed=Count("id", filter=Q(status="order_placed")),
            pending_payment=Count("id", filter=Q(status="pending_payment")),
            on_hold=Count("id", filter=Q(status="on_hold")),
            confirmed=Count("id", filter=Q(status="confirmed")),
            shipped=Count("id", filter=Q(status="shipped")),
            out_for_delivery=Count("id", filter=Q(status="out_for_delivery")),
            delivered=Count("id", filter=Q(status="delivered")),
            cancelled=Count("id", filter=Q(status="cancelled")),
            # NEW (Bug 8): returned orders move out of "delivered".
            refund_pending=Count("id", filter=Q(status="refund_pending")),
            refunded=Count("id", filter=Q(status="refunded")),
            # Orders where the customer still has to upload a QR proof.
            awaiting_proof=Count("id", filter=Q(status="order_placed")),
            # Rejected proof that can still be re-uploaded (not yet
            # auto-cancelled after the 3rd rejection).
            proof_rejected=Count(
                "id",
                filter=Q(payment__status="rejected") & ~Q(status="cancelled"),
            ),
            under_review=Count("id", filter=Q(payment__status="under_review")),
        )
        total = order_counts.pop("total")
        awaiting_proof = order_counts.pop("awaiting_proof")
        proof_rejected = order_counts.pop("proof_rejected")
        under_review = order_counts.pop("under_review")

        paid_orders = orders.filter(
            status__in=Order.REVENUE_STATUSES
        ).exclude(payment__status__in=["refund_pending", "refunded"])
        total_spent = sum(
            (o.total_amount for o in paid_orders), Decimal("0.00")
        )
        # NEW (Bug 6): a partial return refunds only the returned items, so use
        # the return's own refund_amount when the order has one.
        def _refund_value(o):
            ret = o.returns.filter(status="approved", refund_amount__isnull=False).first()
            return ret.refund_amount if ret is not None else o.total_amount

        refunded_amount = sum(
            (_refund_value(o) for o in orders.filter(payment__status="refunded")),
            Decimal("0.00"),
        )
        refund_pending_amount = sum(
            (_refund_value(o) for o in orders.filter(payment__status="refund_pending")),
            Decimal("0.00"),
        )

        returns = Return.objects.filter(customer__user=request.user).aggregate(
            total=Count("id"),
            pending=Count("id", filter=Q(status="pending")),
            approved=Count("id", filter=Q(status="approved")),
            rejected=Count("id", filter=Q(status="rejected")),
        )

        complaints = Complaint.objects.filter(
            customer__user=request.user
        ).aggregate(
            total=Count("id"),
            open=Count("id", filter=Q(status="open")),
            in_progress=Count("id", filter=Q(status="in_progress")),
            resolved=Count("id", filter=Q(status="resolved")),
            closed=Count("id", filter=Q(status="closed")),
        )

        # Wishlist / cart items across all stores of this user.
        wishlist_items = WishlistItem.objects.filter(
            wishlist__user=request.user
        ).count()
        cart_items = CartItem.objects.filter(cart__user=request.user).count()

        # Unread notifications - same rule as NotificationViewSet for a
        # customer: their own rows + store-wide broadcasts (user is NULL)
        # created after they signed up.
        user = request.user
        unread_notifications = Notification.objects.filter(
            Q(user=user)
            | Q(user__isnull=True, created_at__gte=user.created_at),
            is_read=False,
        ).count()

        return Response(
            {
                "orders": {
                    "total": total,
                    "by_status": order_counts,
                    "awaiting_proof": awaiting_proof,
                    "proof_rejected": proof_rejected,
                    "under_review": under_review,
                },
                "payments": {
                    "total_spent": total_spent,
                    "refunded_amount": refunded_amount,
                    "refund_pending_amount": refund_pending_amount,
                },
                "returns": returns,
                "complaints": complaints,
                "wishlist": {"items": wishlist_items},
                "cart": {"items": cart_items},
                "notifications": {"unread": unread_notifications},
            }
        )
