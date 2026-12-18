# PATH: apps/orders/refunds.py
#
# NEW (Dec 2026 - refund flow, "Zyron: Naya Order Flow" backend point 7).
#
# A paid order that is cancelled (by the customer or the admin) or returned
# gets a refund record in TWO steps:
#
#   1. start_refund()     payment.status = "refund_pending"
#                         The money still has to be sent back. The customer is
#                         told it goes to the same Easypaisa/JazzCash account
#                         within 3 to 5 working days.
#   2. complete_refund()  payment.status = "refunded"
#                         The admin sent the money and typed the Transaction
#                         ID. Only now does the refund email go out.
#
# An order that was never paid gets NO refund record (nothing to give back).
# Both states count as "money going back" for revenue totals, so analytics
# leave the order out as soon as the refund starts.

import logging
import threading

from django.utils import timezone

from apps.notifications.utils import (
    create_notification,
    notify_store_admins,
    send_refund_confirmation_email,
)

from .models import OrderStatusHistory

logger = logging.getLogger(__name__)


def refund_amount_for(order):
    """NEW (Bug 6): how much is actually going back to the customer.
    A (possibly partial) approved return stores its own refund_amount;
    everything else (cancellations, old returns) refunds the full payment."""
    from apps.returns.models import Return

    ret = (
        Return.objects.filter(
            order=order, status="approved", refund_amount__isnull=False
        )
        .order_by("-id")
        .first()
    )
    if ret is not None:
        return ret.refund_amount
    payment = getattr(order, "payment", None)
    return payment.amount if payment is not None else order.total_amount


def start_refund(order, reason="", mark_order=False):
    """Marks the payment 'refund_pending' if (and only if) it was paid.
    Returns True when a refund was started. DB changes only - call
    notify_refund_started() after the transaction.

    mark_order=True (used for approved RETURNS, Bug 8) also moves the order
    itself to "refund_pending". Cancelled orders stay "cancelled"."""
    payment = getattr(order, "payment", None)
    if payment is None or payment.status != "paid":
        return False

    payment.status = "refund_pending"
    payment.refunded_at = None
    payment.save(update_fields=["status", "refunded_at"])

    if mark_order:
        order.status = "refund_pending"
        order.save(update_fields=["status", "updated_at"])

    note = f"Rs. {refund_amount_for(order)} refund pending"
    if reason:
        note += f" ({reason})"
    OrderStatusHistory.record(order, "refund_pending", note=note)
    return True


def notify_refund_started(order, user, what="your order"):
    """In-app notification for the customer and for the store admins."""
    amount = refund_amount_for(order)
    try:
        if user is not None:
            create_notification(
                user=user,
                store=order.store,
                title="Refund pending",
                message=(
                    f"Rs. {amount} for {what} {order.order_number} will be sent "
                    "back to the same Easypaisa/JazzCash account you paid from, "
                    "within 3 to 5 working days."
                ),
                notification_type="order",
                reference_type="order",
                reference_id=order.order_number,
            )
    except Exception:
        logger.exception("refund notification failed (order %s)", order.order_number)

    try:
        notify_store_admins(
            order.store,
            title="Refund to send",
            message=(
                f"Order {order.order_number}: send Rs. {amount} back to the customer, "
                "then enter the Transaction ID."
            ),
            notification_type="order",
            reference_type="order",
            reference_id=order.order_number,
        )
    except Exception:
        logger.exception("refund admin notification failed (order %s)", order.order_number)


def complete_refund(order, transaction_id, method="manual"):
    """The admin sent the money: payment -> 'refunded', Transaction ID saved,
    timeline entry, notification and the refund email."""
    payment = order.payment
    payment.status = "refunded"
    payment.refunded_at = timezone.now()
    payment.refund_method = method or "manual"
    payment.refund_transaction_reference = transaction_id
    payment.save(
        update_fields=[
            "status",
            "refunded_at",
            "refund_method",
            "refund_transaction_reference",
        ]
    )

    amount = refund_amount_for(order)

    # NEW (Bug 8): a returned order goes refund_pending -> refunded.
    if order.status == "refund_pending":
        order.status = "refunded"
        order.save(update_fields=["status", "updated_at"])

    OrderStatusHistory.record(
        order,
        "refunded",
        note=f"Rs. {amount} refunded (Transaction ID {transaction_id})",
    )

    user = order.customer.user if order.customer_id else None
    try:
        if user is not None:
            create_notification(
                user=user,
                store=order.store,
                title="Refund processed",
                message=(
                    f"Rs. {amount} has been refunded for order "
                    f"{order.order_number}. Transaction ID: {transaction_id}."
                ),
                notification_type="order",
                reference_type="order",
                reference_id=order.order_number,
            )
    except Exception:
        logger.exception("refund-done notification failed (order %s)", order.order_number)

    # Never let a slow mail server hold up the admin's request.
    threading.Thread(
        target=send_refund_confirmation_email, args=(order,), daemon=True
    ).start()
