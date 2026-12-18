import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from .models import Notification
from .email_templates import order_confirmation_html, refund_html
from apps.stores.models import Store

logger = logging.getLogger(__name__)


def create_notification(
    user,
    title,
    message,
    notification_type,
    store=None,
    sent_via="in_app",
    reference_type=None,
    reference_id=None,
    section=None,
):
    # NEW (Dec 2026): `section` is optional. Leave it out and the model
    # works it out from reference_type. Only pass section="qr_payments"
    # for the admin-facing QR payment proof notification.
    if store is None:
        store = Store.objects.first()

    if store is None:
        logger.warning(
            "create_notification: no Store available, skipping notification "
            "(title=%r, user=%s, reference_type=%s, reference_id=%s).",
            title, getattr(user, "id", None), reference_type, reference_id,
        )
        return None

    try:
        return Notification.objects.create(
            user=user,
            store=store,
            title=title,
            message=message,
            type=notification_type,
            sent_via=sent_via,
            reference_type=reference_type,
            reference_id=str(reference_id) if reference_id is not None else None,
            section=section or "",
        )
    except Exception:
        logger.exception(
            "create_notification: failed to create notification "
            "(title=%r, user=%s, reference_type=%s, reference_id=%s).",
            title, getattr(user, "id", None), reference_type, reference_id,
        )
        return None


# Ye function existing create_notification() ke NEECHE add karo, usko touch mat karna

def notify_store_admins(store, **kwargs):
    """
    UPDATED (v4.0): sends the same notification to every admin currently
    assigned to a store (Store.admins — a ManyToManyField, see the
    multi-admin migration). Replaces the old single store.owner
    recipient, since a store can now have zero, one, or many admins.

    If a store has no admins assigned yet, this silently does nothing —
    same philosophy as create_notification() itself: a notification is a
    side effect and must never break the real action that triggered it.
    """
    if store is None:
        return

    for admin_user in store.admins.all():
        create_notification(user=admin_user, store=store, **kwargs)
        

def send_order_confirmation_email(order):
    customer = order.customer
    to_email = customer.email if customer else None

    if not to_email:
        logger.info(
            "send_order_confirmation_email: no email on file for order %s, skipping.",
            order.order_number,
        )
        return False

    subject = f"Order Confirmed — #{order.order_number}"

    lines = [
        f"Hi {customer.name},",
        "",
        f"Thanks for your order! We've received order #{order.order_number}.",
        "",
        "Order summary:",
    ]

    for item in order.items.all():
        lines.append(f"  - {item.quantity} x {item.product_name} — Rs. {item.total_price}")

    lines += [
        "",
        f"Total: Rs. {order.total_amount}",
        f"Shipping to: {order.shipping_address}, {order.city}",
        "",
        "We'll notify you again once your order is confirmed and shipped.",
    ]

    message = "\n".join(lines)
    # UPDATED: was the plain text wrapped in <pre> (monospace, unstyled).
    # Now a proper branded HTML email - see email_templates.py. The
    # plain-text `message` above is still sent as the text alternative.
    html_message = order_confirmation_html(order, customer, message)

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[to_email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception(
            "send_order_confirmation_email: failed to send email for order %s",
            order.order_number,
        )
        return False


def send_refund_confirmation_email(order):
    customer = order.customer
    to_email = customer.email if customer else None

    if not to_email:
        return False

    subject = f"Refund Processed — Order #{order.order_number}"
    from apps.orders.refunds import refund_amount_for  # lazy: avoids a circular import
    refund_amount = refund_amount_for(order)
    payment = getattr(order, "payment", None)
    reference = getattr(payment, "refund_transaction_reference", None)
    is_qr = getattr(payment, "payment_method", "") == "qr"
    if is_qr:
        # UPDATED (Dec 2026 - refund flow): QR refunds are sent by hand to
        # the same Easypaisa/JazzCash account, and carry a Transaction ID.
        message = (
            f"Hi {customer.name},\n\n"
            f"Your refund of Rs. {refund_amount} for order #{order.order_number} "
            "has been sent to the same Easypaisa/JazzCash account you paid from.\n"
            + (f"Transaction ID: {reference}\n" if reference else "")
            + "\nIt can take 3 to 5 working days to show in your account."
        )
    else:
        message = (
            f"Hi {customer.name},\n\n"
            f"Your {'return for order' if order.status == 'refunded' else 'order'} "
            f"#{order.order_number} was "
            f"{'approved' if order.status == 'refunded' else 'cancelled'} and your payment of "
            f"Rs. {refund_amount} has been refunded.\n\n"
            "If you paid by card, please allow a few business days for the refund "
            "to reflect in your account."
        )
    html_message = refund_html(order, customer, message)

    try:
        email_msg = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[to_email],
        )
        email_msg.attach_alternative(html_message, "text/html")
        email_msg.send(fail_silently=False)
        return True
    except Exception:
        logger.exception(
            "send_refund_confirmation_email: failed to send email for order %s",
            order.order_number,
        )
        return False