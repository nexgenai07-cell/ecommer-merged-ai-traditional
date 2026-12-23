# PATH: apps/payments/views.py

import stripe
from decimal import Decimal, ROUND_HALF_UP
from datetime import timedelta
import hashlib
import os
import threading

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from rest_framework import status, permissions
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication
from apps.orders.guest_access import ORDER_LINK_AUTHENTICATION, OrderLinkScope
from rest_framework.response import Response
from rest_framework.decorators import (
    authentication_classes,
    permission_classes,
)

from apps.orders.models import Order, Payment, OrderStatusHistory
from apps.orders.status_email import send_order_status_email
from apps.cart.models import Cart
from apps.orders.views import (
    deduct_stock_for_order,
    confirm_stock_for_order,
    release_reserved_stock_for_order,
)
from apps.users.permissions import IsAdmin
from apps.stores.models import Store
from apps.notifications.utils import create_notification
from apps.notifications.live_events import push, admin_store_group
from apps.ai.audit import log_manual_admin_action as log_admin_action
from core.pagination import StandardResultsPagination
from .customer_info import customer_name_phone
from .models import PaymentProof, PaymentAccount
from .proofs import (
    MAX_PROOF_REPLACEMENTS,
    current_proof,
    replacements_left,
    serialize_proofs,
)

stripe.api_key = settings.STRIPE_SECRET_KEY

# NEW (Supervisor Scenario 7, Sep 2026): a QR proof can be rejected this
# many times in total.
# UPDATED (Sep 2026 — QR rejection flow change): rejections 1 and 2 keep
# the order in "pending_payment" (customer can re-upload). The 3rd
# rejection permanently cancels the order and re-upload is refused.
MAX_QR_REJECTION_ATTEMPTS = 3

# NEW (Sep 2026 — QR rejection notice missing the re-upload deadline):
# same 1-hour window as QR_REJECTED_TIMEOUT in
# apps/orders/management/commands/cancel_stale_payments.py — that command
# is what actually auto-cancels the order once this window passes.
# Kept as a separate local constant (rather than importing the
# management command module here) purely for display text below; if the
# real timeout ever changes, update both.
QR_REUPLOAD_WINDOW_HOURS = 1


# FIX (Sep 2026 — Dashboard revenue not updating after payment approval):
# DashboardView (apps/analytics/dashboard_views.py) caches its response
# under this exact key for 5 minutes (cache.set('analytics_dashboard',
# data, timeout=300)) so the homepage doesn't hit the DB on every load.
# That's fine for normal browsing, but it meant a newly-confirmed (or
# newly-cancelled) order's revenue didn't show up on the dashboard until
# the cache happened to expire — up to 5 minutes later — even though the
# order/payment change itself was saved correctly and instantly. Every
# place below that flips an order into/out of Order.REVENUE_STATUSES
# (confirmed via QR approval, Stripe, or a free/zero-amount order; or
# cancelled via the 3rd QR rejection) now clears this cache key
# immediately after saving, so the very next dashboard load recalculates
# fresh numbers instead of serving the stale cached ones.
DASHBOARD_CACHE_KEY = "analytics_dashboard"


class CreatePaymentIntentView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        order_number = request.data.get("order_number")

        if not order_number:
            return Response(
                {"error": "order_number is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            order = Order.objects.get(
                order_number=order_number,
                customer__user=request.user,
            )
        except Order.DoesNotExist:
            return Response(
                {"error": "Order not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        payment = getattr(order, "payment", None)
        if payment is None:
            return Response(
                {"error": "This order has no payment record."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # FIX: don't let an already-paid order create a second Stripe
        # PaymentIntent (that's how you end up double-charging a customer).
        # NOTE (B31): this same check is also exactly what makes "Pay Now"
        # work for a pending_payment order — as long as payment.status
        # isn't "paid" yet, this endpoint can be called again for the same
        # order_number to resume payment. No separate endpoint is needed
        # for B31 on the backend; the frontend just needs to call this with
        # the pending order's order_number.
        if payment.status == "paid":
            return Response(
                {"error": "This order has already been paid."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # FIX (B16 — "Stripe form shows all values as zero"): when a coupon
        # discounts an order down to Rs 0 (or total_amount is somehow unset),
        # the old code still called Stripe with amount=0, which is exactly
        # what produced a payment form full of zeros. A free order should
        # never reach Stripe at all — it gets marked paid directly.
        total_amount = order.total_amount or Decimal("0")
        if total_amount <= 0:
            with transaction.atomic():
                payment.status = "paid"
                payment.paid_at = timezone.now()
                payment.save()

                order.status = "confirmed"
                order.save()

                # NEW (Sep 2026 — order status history)
                OrderStatusHistory.record(order, "confirmed", note="Order total is Rs. 0 — confirmed automatically")

                # FIX (B59): this is one of the two real "payment confirmed"
                # moments — stock must be deducted now, not back at checkout.
                confirm_stock_for_order(order)

            # FIX (Dashboard revenue caching — see DASHBOARD_CACHE_KEY note
            # above): this order just entered Order.REVENUE_STATUSES.
            cache.delete(DASHBOARD_CACHE_KEY)

            return Response(
                {
                    "free_order": True,
                    "message": "Order total is Rs. 0 after discount — no payment needed.",
                    "order_number": order.order_number,
                }
            )

        # ============================================================
        # NEW: If payment method is "qr", don't create Stripe intent
        # ============================================================
        if payment.payment_method == "qr":
            return Response(
                {
                    "error": "QR payments do not require Stripe. Please upload proof via /api/v1/payments/qr/proof/",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # FIX: quantize before converting to paisa so a value like 1299.995
        # rounds instead of getting silently truncated by int().
        amount_in_paisa = int(
            (total_amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )

        intent = stripe.PaymentIntent.create(
            amount=amount_in_paisa,
            currency="pkr",
            metadata={
                "order_id": order.id,
                "order_number": order.order_number,
            },
        )

        payment.stripe_payment_intent_id = intent.id
        payment.save()

        # FIX (B20 — "coupon doesn't carry to payment step"): return the
        # subtotal/discount alongside the final amount so the payment page
        # can display them without the frontend having to re-fetch and
        # recompute the cart (which is where the coupon was already
        # cleared by the time checkout finishes).
        #
        # NEW (Shipping cost fix — Sep 2026): total_amount now includes
        # shipping_cost (subtotal - discount_amount + shipping_cost), so
        # subtotal has to be reconstructed by removing shipping_cost too,
        # not just adding discount_amount back — otherwise subtotal would
        # be overstated by exactly the shipping amount. `amount` (paisa
        # sent to Stripe) is derived straight from total_amount above, so
        # it already includes shipping — this is the actual charge fix.
        subtotal = total_amount + order.discount_amount - order.shipping_cost

        return Response(
            {
                "client_secret": intent.client_secret,
                "publishable_key": settings.STRIPE_PUBLISHABLE_KEY,
                "amount": amount_in_paisa,
                "currency": "pkr",
                "subtotal": str(subtotal),
                "discount_amount": str(order.discount_amount),
                "shipping_cost": str(order.shipping_cost),
                "total_amount": str(total_amount),
                "order_number": order.order_number,
            }
        )


@authentication_classes([])
@permission_classes([])
class StripeWebhookView(APIView):

    def post(self, request):
        payload = request.body
        sig_header = request.META.get("HTTP_STRIPE_SIGNATURE")

        try:
            event = stripe.Webhook.construct_event(
                payload,
                sig_header,
                settings.STRIPE_WEBHOOK_SECRET,
            )
        except ValueError:
            return Response(status=400)
        except stripe.error.SignatureVerificationError:
            return Response(status=400)

        if event["type"] == "payment_intent.succeeded":
            intent = event["data"]["object"]

            order_number = intent["metadata"]["order_number"]            
            try:
                order = Order.objects.get(order_number=order_number)

                with transaction.atomic():
                    payment = order.payment
                    payment.status = "paid"
                    payment.paid_at = timezone.now()
                    payment.save()

                    order.status = "confirmed"
                    order.save()

                    # NEW (Sep 2026 — order status history)
                    OrderStatusHistory.record(order, "confirmed", note="Payment confirmed via Stripe")

                    # FIX (B59): the second, and main, "payment confirmed"
                    # moment — real Stripe payments go through here. Stock
                    # is deducted only now, not at checkout time.
                    confirm_stock_for_order(order)

                    # FIX (Dashboard revenue caching — see
                    # DASHBOARD_CACHE_KEY note above): this order just
                    # entered Order.REVENUE_STATUSES.
                    cache.delete(DASHBOARD_CACHE_KEY)

                    # Notification
                    # Notification: Stripe payment confirmed
                    create_notification(
                        user=order.customer.user,
                        store=order.store,
                        title="Payment confirmed",
                        message=(
                            f"Payment for order {order.order_number} has been confirmed. "
                            "Your order is now being processed."
                        ),
                        notification_type="order",
                        reference_type="order",
                        reference_id=order.order_number,
                    )

                    # NEW (Sep 2026 — order status update emails): a
                    # Stripe webhook has no HTTP client waiting on this
                    # response, so a plain synchronous send is fine here
                    # (no request to stall).
                    send_order_status_email(
                        order,
                        "Payment confirmed",
                        (
                            f"Payment for order {order.order_number} has been confirmed. "
                            "Your order is now being processed."
                        ),
                    )

            except Order.DoesNotExist:
                pass

        elif event["type"] == "payment_intent.payment_failed":
            intent = event["data"]["object"]

            order_number = intent["metadata"].get("order_number")

            try:
                order = Order.objects.get(order_number=order_number)

                payment = order.payment
                # FIX (Cross-check, Sep 2026 — PDF Part 3): spec locks
                # payment.status to exactly five values — pending |
                # under_review | paid | rejected | refunded, "no other
                # values, for ALL orders regardless of method" — "failed"
                # was being written here, which isn't one of them and
                # isn't even a valid choice on the model. A failed Stripe
                # attempt just means the customer needs to retry; the
                # order never left pending_payment, so payment.status
                # resets to "pending" (its own default/starting value)
                # rather than recording an out-of-spec state.
                payment.status = "pending"
                payment.save()

            except Order.DoesNotExist:
                pass

        return Response(status=200)


# ============================================================
# QR CODE PAYMENT FLOW (Part 3)
# ============================================================

class QRProofUploadView(APIView):
    """
    POST /api/v1/payments/qr/proof/
    Request (multipart/form-data):
        - order_number: string (required)
        - screenshot: file (image, required)
        - transaction_id: string (optional)

    Effect: payment.status -> under_review
            order.status stays pending_payment
            No stock change (stays reserved)

    UPDATED (Sep 2026 — QR rejection flow change): after the 1st or 2nd
    rejection the order is still "pending_payment" (payment.status ==
    "rejected"), so a fresh upload is simply accepted — payment goes back
    to under_review, order stays pending_payment, stock stays reserved
    (nothing was released, so nothing to re-reserve). After the 3rd
    rejection the order is permanently cancelled and any further upload
    is refused. Any other cancelled order is refused too.
    """
    # NEW (Dec 2026 - guest checkout): a guest can also reach this with the
    # secure order link (X-Order-Token) - for THIS order only.
    authentication_classes = ORDER_LINK_AUTHENTICATION
    permission_classes = [permissions.IsAuthenticated, OrderLinkScope]
    order_link_allowed = True

    def post(self, request):
        order_number = request.data.get("order_number")
        screenshot = request.FILES.get("screenshot")
        transaction_id = request.data.get("transaction_id", "")

        if not order_number:
            return Response(
                {"error": "order_number is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not screenshot:
            return Response(
                {"error": "screenshot is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check if image is valid
        if not screenshot.content_type.startswith("image/"):
            return Response(
                {"error": "File must be an image"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            order = Order.objects.get(
                order_number=order_number,
                customer__user=request.user,
            )
        except Order.DoesNotExist:
            return Response(
                {"error": "Order not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Order then payment are locked (same order as the timeout job and
        # approve / reject), so two requests can't both act on old state.
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order.pk)
            payment = Payment.objects.select_for_update().filter(order=order).first()
            return self._save_proof(
                request, order, payment, screenshot, transaction_id
            )

    def _save_proof(self, request, order, payment, screenshot, transaction_id):
        order_number = order.order_number

        payment = getattr(order, "payment", None)
        if payment is None:
            return Response(
                {"error": "This order has no payment record."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # QR payment only
        if payment.payment_method != "qr":
            return Response(
                {"error": "This order is not a QR payment order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Check if order is already paid
        if payment.status == "paid":
            return Response(
                {"error": "This order has already been paid."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # UPDATED (Sep 2026 — QR rejection flow change): a cancelled order
        # is always final here. The only cancellation that comes from a
        # QR rejection is the 3rd one (MAX_QR_REJECTION_ATTEMPTS), so if
        # the order is cancelled and its payment is "rejected", it is the
        # permanent "max attempts reached" case — the customer gets a
        # specific message pointing them to support. Any other cancelled
        # order (customer/admin cancelled it, timeout, ...) gets the
        # generic message.
        #
        # An order that is still pending_payment with payment "rejected"
        # (rejection 1 or 2) passes this check and is treated as a
        # normal retry below.
        if payment.status in Payment.REFUND_STATUSES:
            return Response(
                {"error": "This payment has been refunded or is being refunded."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # NEW: the account the customer paid into. Optional until the
        # frontend sends it (set QR_REQUIRE_PAYMENT_ACCOUNT = True after).
        paid_to = None
        accounts = PaymentAccount.objects.filter(store=order.store, is_active=True)
        account_id = str(request.data.get("account_id") or "").strip()
        if account_id:
            if account_id.isdigit():
                paid_to = accounts.filter(pk=int(account_id)).first()
            if paid_to is None:
                return Response(
                    {"error": "Selected payment account was not found."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif not payment.paid_to_method:
            only = list(accounts[:2])
            if len(only) == 1:
                paid_to = only[0]
            elif only and getattr(settings, "QR_REQUIRE_PAYMENT_ACCOUNT", False):
                return Response(
                    {"error": "Please select the account you paid into."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        is_retry_after_rejection = (
            order.status != "cancelled" and payment.status == "rejected"
        )

        # ============================================================
        # NEW (Sep 2026 — QR 10-minute upload window): an order sits in
        # "order_placed" (payment.status == "") from checkout until proof
        # is uploaded or the window (10 min, +5 min if the customer used
        # their one-time extension) runs out. cancel_stale_payments
        # normally auto-cancels it once that deadline passes, but this is
        # a safety net in case the upload request lands in the tiny
        # window before that scheduled job has run.
        # ============================================================
        if order.status == "order_placed":
            deadline = payment.qr_upload_deadline

            if deadline and timezone.now() > deadline:
                with transaction.atomic():
                    locked_order = Order.objects.select_for_update().get(pk=order.pk)
                    locked_payment = Payment.objects.select_for_update().get(pk=payment.pk)

                    if locked_order.status == "order_placed":
                        release_reserved_stock_for_order(locked_order)
                        locked_order.status = "cancelled"
                        locked_order.cancellation_reason = (
                            "QR payment proof was not submitted within "
                            "the allowed time window."
                        )
                        locked_order.save()

                        # NEW (Sep 2026 — order status history)
                        OrderStatusHistory.record(
                            locked_order,
                            "cancelled",
                            note=locked_order.cancellation_reason,
                        )

                return Response(
                    {
                        "error": (
                            "The time window to upload payment proof for "
                            "this order has expired and the order has "
                            "been cancelled."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Still within the window: move the order into the normal
            # review pipeline. payment.status goes straight from "" to
            # "under_review" a few lines below, same single step as
            # every other QR upload.
            order.status = "pending_payment"
            order.save(update_fields=["status", "updated_at"])

            # NEW (Sep 2026 — order status history)
            OrderStatusHistory.record(order, "pending_payment", note="Payment proof uploaded")

            # NEW (Sep 2026 — cart-preservation fix): this is the moment
            # the cart actually gets cleared for a QR order now, instead
            # of at checkout — see CheckoutView's CLEAR CART section for
            # why. Only for orders that actually came from the cart (not
            # Buy Now, and only once — this whole block only runs on the
            # very first accepted upload, since order.status is only ever
            # "order_placed" before that).
            if order.clear_cart_on_qr_proof:
                cart = Cart.objects.filter(user=request.user).first()
                if cart:
                    cart.items.all().delete()
                    cart.coupon = None
                    cart.save()


        if order.status == "cancelled":
            if (
                payment.status == "rejected"
                and payment.qr_rejection_count >= MAX_QR_REJECTION_ATTEMPTS
            ):
                return Response(
                    {
                        "error": (
                            "Maximum re-upload attempts "
                            f"({MAX_QR_REJECTION_ATTEMPTS}) reached for "
                            "this order. It has been permanently "
                            "cancelled — please contact support."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response(
                {"error": "This order has been cancelled."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # A new upload while under review replaces the current proof.
        is_replacement = payment.status == "under_review"
        old_proof = current_proof(payment)
        replacement_number = 0
        if is_replacement:
            used = old_proof.replacement_number if old_proof else 0
            if used >= MAX_PROOF_REPLACEMENTS:
                return Response(
                    {
                        "error": (
                            f"You have already replaced this payment proof "
                            f"{MAX_PROOF_REPLACEMENTS} times. Please wait for "
                            "it to be reviewed."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            replacement_number = used + 1

        # ============================================================
        # Duplicate proof detection (Part 3.6)
        # ============================================================
        duplicate_warning = False

        # Hash the screenshot file
        file_hash = hashlib.sha256(screenshot.read()).hexdigest()
        screenshot.seek(0)  # Reset file pointer

        # Check for duplicate image hash
        duplicate_by_hash = Payment.objects.filter(
            qr_image_hash=file_hash,
            order__isnull=False,
        ).exclude(order=order).exists()

        # Check for duplicate transaction_id
        duplicate_by_transaction = False
        if transaction_id:
            duplicate_by_transaction = Payment.objects.filter(
                qr_transaction_id=transaction_id,
                order__isnull=False,
            ).exclude(order=order).exists()

        # Also check other orders' replaced / rejected proofs.
        history = PaymentProof.objects.exclude(payment=payment)
        duplicate_by_hash = (
            duplicate_by_hash or history.filter(image_hash=file_hash).exists()
        )
        if transaction_id:
            duplicate_by_transaction = (
                duplicate_by_transaction
                or history.filter(transaction_id=transaction_id).exists()
            )

        if duplicate_by_hash or duplicate_by_transaction:
            duplicate_warning = True

        # ============================================================
        # Save screenshot
        # ============================================================
        # Generate unique filename
        ext = os.path.splitext(screenshot.name)[1]
        filename = f"qr_proofs/{order_number}_{timezone.now().strftime('%Y%m%d%H%M%S')}{ext}"
        file_path = default_storage.save(filename, ContentFile(screenshot.read()))
        screenshot_url = default_storage.url(file_path)

        # ============================================================
        # Update payment
        # (Sep 2026 — QR rejection flow change: no order/stock changes
        # needed here anymore. The order never left "pending_payment"
        # after a 1st/2nd rejection and its stock was never released.)
        # ============================================================
        payment.status = "under_review"
        payment.qr_screenshot_url = screenshot_url
        payment.qr_transaction_id = transaction_id or None
        # A replacement keeps the original submission time (queue position).
        if not (is_replacement and payment.qr_submitted_at):
            payment.qr_submitted_at = timezone.now()
        payment.qr_image_hash = file_hash
        payment.qr_duplicate_warning = duplicate_warning
        payment.qr_reject_reason = None  # Clear previous rejection reason
        if paid_to is not None:
            payment.paid_to_account = paid_to
            payment.paid_to_method = paid_to.method
            payment.paid_to_label = " - ".join(
                p for p in (paid_to.title, paid_to.account_number) if p
            )[:200]
        payment.save()

        payment.proofs.filter(state="current").update(state="replaced")
        proof = PaymentProof.objects.create(
            payment=payment,
            screenshot_url=screenshot_url,
            transaction_id=transaction_id or "",
            image_hash=file_hash,
            duplicate_warning=duplicate_warning,
            replacement_number=replacement_number,
        )

        if is_replacement:
            OrderStatusHistory.record(
                order, order.status, note="Payment proof replaced by customer"
            )
            push(admin_store_group(order.store_id), "qr_proof_replaced", {
                "order_id": order.id,
                "order_number": order_number,
                "store_id": order.store_id,
                "proof_id": proof.id,
                "replacements_left": MAX_PROOF_REPLACEMENTS - replacement_number,
                "duplicate_warning": duplicate_warning,
                "uploaded_at": proof.uploaded_at.isoformat(),
            })

        word = "replaced" if is_replacement else "submitted"
        customer_title = f"QR Payment Proof {word.title()}"
        customer_text = (
            f"Your payment proof for order #{order_number} has been {word} "
            "and is under review."
        )

        # ============================================================
        # Notification to customer
        # ============================================================
        create_notification(
            user=request.user,
            store=order.store,
            title=customer_title,
            message=customer_text,
            notification_type="system",
            reference_type="order",
            reference_id=order_number,
        )

        # NEW (Sep 2026 — order status update emails)
        # Sent after commit, so a rolled-back upload sends no e-mail.
        transaction.on_commit(lambda: threading.Thread(
            target=send_order_status_email,
            args=(order, customer_title, customer_text),
            daemon=True,
        ).start())

        # NEW (Notification Triggers Addendum, Item 14): "New QR payment
        # proof submitted" — the store's admin must also be notified,
        # separately from the customer notification above.
        #
        # UPDATED (v4.0): store.owner removed — a store now has multiple,
        # equal admins (store.admins M2M) instead of one owner. Notify
        # every admin of the store instead of a single owner.
        for admin in order.store.admins.all():
            create_notification(
                user=admin,
                store=order.store,
                title=(
                    "QR payment proof replaced" if is_replacement
                    else "New QR payment proof submitted"
                ),
                message=(
                    f"The customer replaced the payment screenshot for order "
                    f"{order_number}. Please review the latest one."
                    if is_replacement else
                    f"Order {order_number} has a new payment screenshot "
                    "awaiting verification."
                ),
                section="qr_payments",
                notification_type="order",
                reference_type="order",
                reference_id=order_number,
            )

        # ============================================================
        # Response
        # ============================================================
        return Response({
            "order_number": order_number,
            "order_status": order.status,
            "payment": {
                "status": "under_review",
                "screenshot_url": screenshot_url,
                "replacements_left": replacements_left(payment),
                "proofs": serialize_proofs(payment),
            },
            "proof_id": proof.id,
            "replaced_previous": is_replacement,
            "duplicate_warning": duplicate_warning,
            # Kept under the same key for frontend compatibility: True
            # when this upload is a retry after an earlier rejection.
            "reopened_after_rejection": is_retry_after_rejection,
        }, status=status.HTTP_200_OK)


# NEW (Sep 2026 — QR 10-minute upload window): the customer's "Need more
# time?" action — gives ONE +5 minute extension to upload their QR proof
# before cancel_stale_payments' scheduled job auto-cancels the order.
class ExtendQRUploadTimeView(APIView):
    """
    POST /api/v1/payments/qr/extend-time/
    Request body: { "order_number": "..." }

    Only usable once per order, and only while the order is still
    "order_placed" (i.e. no proof uploaded yet). Extends
    payment.qr_upload_deadline to 5 minutes from NOW (not from the
    original deadline) and marks the extension as used.
    """
    # NEW (Dec 2026 - guest checkout): a guest can also reach this with the
    # secure order link (X-Order-Token) - for THIS order only.
    authentication_classes = ORDER_LINK_AUTHENTICATION
    permission_classes = [permissions.IsAuthenticated, OrderLinkScope]
    order_link_allowed = True

    def post(self, request):
        order_number = request.data.get("order_number")

        if not order_number:
            return Response(
                {"error": "order_number is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            order = Order.objects.get(
                order_number=order_number,
                customer__user=request.user,
            )
        except Order.DoesNotExist:
            return Response(
                {"error": "Order not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        payment = getattr(order, "payment", None)
        if payment is None or payment.payment_method != "qr":
            return Response(
                {"error": "This order is not a QR payment order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if order.status != "order_placed":
            return Response(
                {
                    "error": (
                        "This order is no longer waiting for payment "
                        "proof — an extension is not needed (or no "
                        "longer possible)."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if payment.qr_extension_used:
            return Response(
                {"error": "You have already used your one-time extension for this order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        payment.qr_upload_deadline = timezone.now() + timedelta(minutes=5)
        payment.qr_extension_used = True
        payment.save(update_fields=["qr_upload_deadline", "qr_extension_used", "updated_at"])

        return Response(
            {
                "message": "You have been given 5 more minutes to upload your payment proof.",
                "qr_upload_deadline": payment.qr_upload_deadline.isoformat(),
            },
            status=status.HTTP_200_OK,
        )


class AdminQRPaymentPendingView(APIView):
    """
    GET /api/v1/admin/payments/qr/pending/
    Paginated, standard shape {count, next, previous, results}
    Each result: {order_number, customer, amount, screenshot_url, transaction_id, submitted_at, duplicate_warning}
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def get(self, request):
        # Get all QR payments with status "under_review"
        payments = Payment.objects.filter(
            payment_method="qr",
            status="under_review",
        ).select_related(
            "order", "order__customer", "order__customer__user"
        ).prefetch_related("proofs").order_by("qr_submitted_at")

        # FIX (Cross-check, Sep 2026): this was returning every matching
        # payment in one response with count hardcoded to len(results) and
        # next/previous always null — not actually paginated, even though
        # the spec calls for the standard {count, next, previous, results}
        # paginated shape. Same StandardResultsPagination class every
        # other admin list endpoint in this project already uses.
        paginator = StandardResultsPagination()
        page = paginator.paginate_queryset(payments, request, view=self)

        results = []
        for payment in page:
            order = payment.order
            customer = order.customer
            # UPDATED (Oct 2026): name / phone come from the customer's
            # account first (see customer_info.py).
            customer_name, customer_phone = customer_name_phone(order)

            results.append({
                "order_number": order.order_number,
                "customer": {
                    "id": customer.id,
                    "name": customer_name,
                    "phone": customer_phone,
                },
                "amount": str(order.total_amount),
                "screenshot_url": payment.qr_screenshot_url,
                "transaction_id": payment.qr_transaction_id or "",
                "submitted_at": payment.qr_submitted_at.isoformat() if payment.qr_submitted_at else None,
                "duplicate_warning": payment.qr_duplicate_warning,
                # FIX (12-scenario QA completeness check, Sep 2026): so
                # the admin can see "this is a retry" (Scenario 4/6) and
                # how close it is to the 3-attempt cap (Scenario 7)
                # directly in the review queue, not just after acting.
                "rejection_count": payment.qr_rejection_count,
                "order_status": order.status,
                "replacements_left": replacements_left(payment),
                "proofs": serialize_proofs(payment),
            })

        return paginator.get_paginated_response(results)


def _lock_for_review(request, order):
    """Call inside transaction.atomic(). Re-reads order and payment under a
    lock and checks the optional proof_id.
    Returns (order, payment, current_proof, error_response)."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    payment = Payment.objects.select_for_update().get(order=order)

    if payment.status != "under_review":
        return order, payment, None, Response(
            {"error": f"Payment status is {payment.status}, not under_review."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    proof = current_proof(payment)
    proof_id = request.data.get("proof_id")
    if proof_id not in (None, "") and (not proof or str(proof_id) != str(proof.id)):
        return order, payment, proof, Response(
            {
                "error": (
                    "This is no longer the current payment proof. Refresh and "
                    "review the latest one."
                ),
                "current_proof_id": proof.id if proof else None,
            },
            status=status.HTTP_409_CONFLICT,
        )
    return order, payment, proof, None


class AdminQRPaymentApproveView(APIView):
    """
    PUT /api/v1/admin/payments/qr/{order_number}/approve/
    Body (optional): {"proof_id": 12} -> 409 if it is not the current proof.
    Effect:
        payment.status -> paid
        order.status -> confirmed
        total_stock -= qty, reserved_stock -= qty (Transition 2)
        Customer notification

    UPDATED (Supervisor Scenario 5, Sep 2026): approving now also works
    on a re-review — order.status may be "on_hold" (a re-uploaded proof
    after a prior rejection), not just the original "pending_payment" —
    both lead to the exact same outcome above.
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def put(self, request, order_number):
        try:
            order = Order.objects.get(order_number=order_number)
        except Order.DoesNotExist:
            return Response(
                {"error": "Order not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        payment = getattr(order, "payment", None)
        if payment is None:
            return Response(
                {"error": "This order has no payment record."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # QR payment only
        if payment.payment_method != "qr":
            return Response(
                {"error": "This order is not a QR payment order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Must be under_review
        if payment.status != "under_review":
            return Response(
                {"error": f"Payment status is {payment.status}, not under_review."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Order must be pending_payment (first review) or on_hold (a
        # retry review after an earlier rejection)
        if order.status not in ("pending_payment", "on_hold"):
            return Response(
                {"error": f"Order status is {order.status}, not pending_payment or on_hold."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            order, payment, proof, error = _lock_for_review(request, order)
            if error:
                return error
            if order.status not in ("pending_payment", "on_hold"):
                return Response(
                    {"error": f"Order status is {order.status}, not pending_payment or on_hold."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Update payment
            payment.status = "paid"
            payment.paid_at = timezone.now()
            payment.save()

            # Update order
            order.status = "confirmed"
            order.save()

            # NEW (Sep 2026 — order status history)
            OrderStatusHistory.record(order, "confirmed", note="QR payment proof approved by admin")

            # ============================================================
            # Transition 2: total_stock -= qty, reserved_stock -= qty
            # ============================================================
            confirm_stock_for_order(order)

            # FIX (Dashboard revenue caching — see DASHBOARD_CACHE_KEY note
            # above): this order just entered Order.REVENUE_STATUSES —
            # without this the admin Dashboard's Total Revenue card kept
            # showing the pre-approval number for up to 5 minutes even
            # though the order was correctly confirmed right away.
            cache.delete(DASHBOARD_CACHE_KEY)

        # ============================================================
        # Customer notification (reference_type: "order")
        # ============================================================
        create_notification(
            user=order.customer.user,
            store=order.store,
            title="QR Payment Approved",
            message=f"Your QR payment for order #{order_number} has been approved. Your order is now confirmed.",
            notification_type="system",
            reference_type="order",
            reference_id=order_number,
        )

        # NEW (Sep 2026 — order status update emails)
        threading.Thread(
            target=send_order_status_email,
            args=(
                order,
                "QR Payment Approved",
                f"Your QR payment for order #{order_number} has been approved. Your order is now confirmed.",
            ),
            daemon=True,
        ).start()

        # FIX (Frontend Bug Report — Audit Logs, Sep 2026): no admin write
        # endpoint besides Adjust Stock was writing to the shared AuditLog
        # table (API 82 / System Activity Logs). Logged here now.
        log_admin_action(
            store=order.store,
            user=request.user,
            action="approve_qr_payment",
            entity="payment",
            entity_id=payment.id,
            old_data={"status": "under_review"},
            new_data={"status": "paid"},
            request=request,
        )

        return Response({
            "order_number": order_number,
            "payment_status": "paid",
            "order_status": "confirmed",
            "message": "QR payment approved successfully.",
        }, status=status.HTTP_200_OK)


class AdminQRPaymentRejectView(APIView):
    """
    PUT /api/v1/admin/payments/qr/{order_number}/reject/
    Request body: {"reason": "string"} (mandatory)
    Effect (UPDATED — Sep 2026, QR rejection flow change):
        payment.status -> rejected
        payment.qr_rejection_count += 1

        Rejection 1 and 2:
            order.status -> pending_payment (stays / goes back to it)
            Reserved stock is KEPT (order is still alive)
            Customer is told to re-upload proof (attempts left shown)

        Rejection 3 (qr_rejection_count >= MAX_QR_REJECTION_ATTEMPTS):
            order.status -> cancelled (permanent)
            Reserved stock is released
            QRProofUploadView refuses any further upload
            The customer's Track Order / Cancel Order options disappear
            (can_track / can_cancel are False for cancelled orders)

    Works identically for a first review and a retry review: this view
    only checks payment.status == "under_review", not order.status.
    """
    permission_classes = [permissions.IsAuthenticated, IsAdmin]

    def put(self, request, order_number):
        reason = request.data.get("reason", "").strip()

        if not reason:
            return Response(
                {"error": "reason is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            order = Order.objects.get(order_number=order_number)
        except Order.DoesNotExist:
            return Response(
                {"error": "Order not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        payment = getattr(order, "payment", None)
        if payment is None:
            return Response(
                {"error": "This order has no payment record."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # QR payment only
        if payment.payment_method != "qr":
            return Response(
                {"error": "This order is not a QR payment order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Must be under_review
        if payment.status != "under_review":
            return Response(
                {"error": f"Payment status is {payment.status}, not under_review."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            order, payment, proof, error = _lock_for_review(request, order)
            if error:
                return error
            # Never bring a cancelled / already confirmed order back.
            if order.status not in ("pending_payment", "on_hold"):
                return Response(
                    {"error": f"Order status is {order.status}, not pending_payment or on_hold."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            old_order_status = order.status
            if proof:
                proof.state = "rejected"
                proof.save(update_fields=["state"])

            # Update payment
            payment.status = "rejected"
            payment.qr_reject_reason = reason
            payment.qr_rejection_count += 1
            payment.save()

            max_attempts_reached = (
                payment.qr_rejection_count >= MAX_QR_REJECTION_ATTEMPTS
            )

            if max_attempts_reached:
                # 3rd rejection: order is permanently cancelled and its
                # reserved stock goes back to available.
                order.status = "cancelled"
                order.cancellation_reason = (
                    f"QR payment proof was rejected "
                    f"{MAX_QR_REJECTION_ATTEMPTS} times."
                )
                order.save()
                release_reserved_stock_for_order(order)

                # NEW (Sep 2026 — order status history)
                OrderStatusHistory.record(order, "cancelled", note=order.cancellation_reason)

                # FIX (Dashboard revenue caching — see DASHBOARD_CACHE_KEY
                # note above): a cancellation can never remove revenue that
                # was never counted in the first place here (the order was
                # still pending_payment/under_review, never confirmed), but
                # clearing the cache keeps every order-status-changing path
                # consistent rather than leaving this one silently
                # dependent on the others to eventually refresh it.
                cache.delete(DASHBOARD_CACHE_KEY)
            else:
                # 1st / 2nd rejection: order goes back to (or stays in)
                # pending_payment so the customer can upload a new proof.
                # Stock stays reserved — nothing to release.
                order.status = "pending_payment"
                order.save()

                # NEW (Sep 2026 — order status history): recorded even
                # though the status value itself may be unchanged, since
                # a rejection is a meaningful event on the timeline.
                OrderStatusHistory.record(
                    order,
                    "pending_payment",
                    note=f"QR payment proof rejected: {reason}",
                )

        # ============================================================
        # Customer notification includes reason text + what happens next.
        # After the final rejection the order is permanently cancelled,
        # so the customer is told to contact support instead.
        # ============================================================
        attempts_left = MAX_QR_REJECTION_ATTEMPTS - payment.qr_rejection_count

        if max_attempts_reached:
            customer_message = (
                f"Your QR payment for order #{order_number} has been "
                f"rejected. Reason: {reason}. This order has reached "
                f"the maximum of {MAX_QR_REJECTION_ATTEMPTS} rejected "
                "attempts and has been permanently cancelled — please "
                "contact support for help."
            )
        else:
            customer_message = (
                f"Your QR payment for order #{order_number} has been "
                f"rejected. Reason: {reason}. Please re-upload a valid "
                f"payment proof — you have {attempts_left} attempt(s) "
                "left before this order is cancelled. "
                # NEW (Sep 2026 — QR rejection notice missing the
                # re-upload deadline): the customer previously wasn't
                # told the actual time limit, only that "attempts" were
                # left — but cancel_stale_payments.py auto-cancels the
                # order 1 hour after this rejection regardless of
                # attempts remaining, so the notice now says so
                # explicitly.
                f"You have {QR_REUPLOAD_WINDOW_HOURS} hour to re-upload "
                "your payment proof, or this order will be "
                "automatically cancelled."
            )

        create_notification(
            user=order.customer.user,
            store=order.store,
            title="QR Payment Rejected",
            message=customer_message,
            notification_type="system",
            reference_type="order",
            reference_id=order_number,
        )

        # NEW (Sep 2026 — order status update emails)
        threading.Thread(
            target=send_order_status_email,
            args=(order, "QR Payment Rejected", customer_message),
            daemon=True,
        ).start()

        log_admin_action(
            store=order.store,
            user=request.user,
            action="reject_qr_payment",
            entity="payment",
            entity_id=payment.id,
            old_data={"status": "under_review", "order_status": old_order_status},
            new_data={
                "status": "rejected",
                "reason": reason,
                "order_status": order.status,
                "rejection_count": payment.qr_rejection_count,
                "permanently_cancelled": max_attempts_reached,
            },
            request=request,
        )

        return Response({
            "order_number": order_number,
            "payment_status": "rejected",
            "order_status": order.status,
            "rejection_count": payment.qr_rejection_count,
            "permanently_cancelled": max_attempts_reached,
            "reason": reason,
            "attempts_left": attempts_left,
            "message": (
                "QR payment rejected. Maximum attempts reached — order "
                "is permanently cancelled."
                if max_attempts_reached
                else (
                    "QR payment rejected. Order is still pending payment — "
                    f"customer can re-upload proof ({attempts_left} "
                    "attempt(s) left)."
                )
            ),
        }, status=status.HTTP_200_OK)
