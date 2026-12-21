# PATH: apps/orders/net_revenue.py
#
# NEW (Dec 2026 - partial return fix).
#
# ONE place that decides which orders count as "sold" and how much money /
# cost / units of them still count after returns.
#
# THE RULE
#   - No approved return          -> order counts fully (unchanged).
#   - FULL return (every unit)    -> whole order is excluded (unchanged).
#                                    Its order.status / payment.status is
#                                    refund_pending -> refunded.
#   - PARTIAL return (some units) -> the order STAYS in revenue, but the
#                                    returned units are taken out:
#                                      * item revenue / cost / units:
#                                        (quantity - returned quantity)
#                                      * customer "total spent":
#                                        total_amount - return.refund_amount
#                                        (shipping stays, it is not refunded)
#                                    This is the same before and after the
#                                    admin sends the refund, i.e. for both
#                                    payment.status = refund_pending and
#                                    refunded.
#
# A return is "partial" when the units returned by its APPROVED return are
# more than 0 but fewer than the units ordered (same meaning as
# ReturnSerializer.is_partial). An old return with no ReturnItem rows means
# "the whole order", so it has 0 returned units here and is treated as a
# full return - exactly as before.
#
# Used by: analytics/dashboard_views.py (dashboard, sales / revenue /
# profit reports, best sellers, exports), orders/customer_stats_views.py,
# orders/customer_serializers.py, orders/customer_views.py and
# orders/management/commands/send_sales_report.py.

from decimal import Decimal

from django.apps import apps
from django.db.models import (
    Case,
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce

# Order.status values that mean "the refund flow has started for this order".
REFUND_ORDER_STATUSES = ["refund_pending", "refunded"]
# Payment.status values that mean the same thing on the payment.
REFUND_PAYMENT_STATUSES = ["refund_pending", "refunded"]

MONEY = DecimalField(max_digits=14, decimal_places=2)
ZERO = Value(Decimal("0.00"), output_field=MONEY)


def _model(label, name):
    return apps.get_model(label, name)


# ------------------------------------------------------------------
# Per-ORDER helpers
# ------------------------------------------------------------------
def annotate_return_info(qs):
    """Adds _returned_units / _ordered_units / _return_refund to an Order
    queryset (scalar subqueries, so no join fan-out)."""
    ReturnItem = _model("returns", "ReturnItem")
    Return = _model("returns", "Return")
    OrderItem = _model("orders", "OrderItem")

    returned_units = Subquery(
        ReturnItem.objects.filter(
            return_request__order=OuterRef("pk"),
            return_request__status="approved",
        )
        .order_by()
        .values("return_request__order")
        .annotate(t=Sum("quantity"))
        .values("t"),
        output_field=IntegerField(),
    )
    ordered_units = Subquery(
        OrderItem.objects.filter(order=OuterRef("pk"))
        .order_by()
        .values("order")
        .annotate(t=Sum("quantity"))
        .values("t"),
        output_field=IntegerField(),
    )
    return_refund = Subquery(
        Return.objects.filter(
            order=OuterRef("pk"),
            status="approved",
            refund_amount__isnull=False,
        )
        .order_by("-id")
        .values("refund_amount")[:1],
        output_field=MONEY,
    )
    return qs.annotate(
        _returned_units=Coalesce(returned_units, Value(0), output_field=IntegerField()),
        _ordered_units=Coalesce(ordered_units, Value(0), output_field=IntegerField()),
        _return_refund=Coalesce(return_refund, ZERO, output_field=MONEY),
    )


def partial_return_q():
    """Q for an order (annotated by annotate_return_info) whose approved
    return covers only SOME of its units."""
    return Q(_returned_units__gt=0, _returned_units__lt=F("_ordered_units"))


def sold_q():
    """Q for 'this order counts as sold / spent' (needs annotate_return_info).

    = (paid status OR refund status with a partial return)
      AND (payment not in a refund status OR partial return)
    """
    partial = partial_return_q()
    from .models import Order  # local import: models.py is loaded first

    return (
        Q(status__in=Order.REVENUE_STATUSES)
        | (Q(status__in=REFUND_ORDER_STATUSES) & partial)
    ) & (~Q(payment__status__in=REFUND_PAYMENT_STATUSES) | partial)


def sold_orders(qs=None):
    """The orders whose money still counts (see the rule at the top).
    Replaces: .filter(status__in=REVENUE_STATUSES).exclude(payment__status__in=[...])"""
    if qs is None:
        qs = _model("orders", "Order").objects.all()
    return annotate_return_info(qs).filter(sold_q())


def annotate_net_amount(qs):
    """qs must come from sold_orders(). Adds _net_amount =
    total_amount - refund of a partial return (0 when not partial)."""
    return qs.annotate(
        _net_amount=ExpressionWrapper(
            F("total_amount")
            - Case(
                When(partial_return_q(), then=F("_return_refund")),
                default=ZERO,
                output_field=MONEY,
            ),
            output_field=MONEY,
        )
    )


def net_spent(orders_qs):
    """Sum of the money that still counts as spent / revenue for these
    orders (customer 'total spent', sales summary...)."""
    return annotate_net_amount(sold_orders(orders_qs)).aggregate(
        t=Coalesce(Sum("_net_amount"), ZERO, output_field=MONEY)
    )["t"]


def sold_count(orders_qs):
    return sold_orders(orders_qs).count()


# ------------------------------------------------------------------
# Per-CUSTOMER annotations (OuterRef("pk") = Customer.pk)
# ------------------------------------------------------------------
def customer_total_orders_expr():
    Order = _model("orders", "Order")
    sq = (
        sold_orders(Order.objects.filter(customer=OuterRef("pk")))
        .order_by()
        .values("customer")
        .annotate(c=Count("id"))
        .values("c")
    )
    return Coalesce(Subquery(sq, output_field=IntegerField()), Value(0), output_field=IntegerField())


def customer_total_spent_expr():
    Order = _model("orders", "Order")
    sq = (
        annotate_net_amount(
            sold_orders(Order.objects.filter(customer=OuterRef("pk")))
        )
        .order_by()
        .values("customer")
        .annotate(t=Sum("_net_amount"))
        .values("t")
    )
    return Coalesce(Subquery(sq, output_field=MONEY), ZERO, output_field=MONEY)


# ------------------------------------------------------------------
# Per-ORDER-ITEM expression (OuterRef("pk") = OrderItem.pk)
# ------------------------------------------------------------------
def item_returned_qty_expr():
    """Units of THIS order item that sit in an approved return."""
    ReturnItem = _model("returns", "ReturnItem")
    sq = (
        ReturnItem.objects.filter(
            order_item=OuterRef("pk"), return_request__status="approved"
        )
        .order_by()
        .values("order_item")
        .annotate(t=Sum("quantity"))
        .values("t")
    )
    return Coalesce(Subquery(sq, output_field=IntegerField()), Value(0), output_field=IntegerField())


def item_net_qty_expr():
    """quantity - returned quantity (what still counts as sold)."""
    return ExpressionWrapper(
        F("quantity") - item_returned_qty_expr(), output_field=IntegerField()
    )
