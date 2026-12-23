# PATH: apps/orders/serializers.py

import re
from datetime import timedelta

from rest_framework import serializers
from .models import Customer, Order, OrderItem, OrderStatusHistory, Payment
from .locations import check_city_province
from .phone_utils import PHONE_ERROR, is_valid_local_phone, to_local_phone
from .guest_access import is_order_link_request, mask_email, mask_phone
from apps.payments.proofs import replacements_left, serialize_proofs

# Pakistan Post uses 5-digit postal codes. Field stays optional (B18) —
# this only runs when the customer actually typed something in.
POSTAL_CODE_RE = re.compile(r'^\d{4,6}$')

# City must be letters/spaces only (e.g. "Rahim Yar Khan") — no digits,
# no symbols. Max length enforced separately via CharField(max_length=...).
CITY_RE = re.compile(r'^[A-Za-z\s]+$')
CITY_MAX_LENGTH = 30

# NEW (Bug fix, Sep 2026): single source of truth for whether the customer
# should still be offered "Cancel Order" / "Track Order" on an order.
#   - Cancel: only while the order hasn't shipped yet, and obviously not
#     once it's already cancelled (by the customer, by an admin, or
#     automatically after 3 rejected QR proofs).
#   - Track: hidden once the order is cancelled — there is nothing left
#     to track.
# Used by OrderListSerializer / OrderDetailSerializer below (so the
# frontend just reads can_cancel / can_track) and by OrderTrackView in
# views.py (so the API itself also refuses, even if a button is shown).
CUSTOMER_CANCELLABLE_STATUSES = ("order_placed", "pending_payment", "on_hold", "confirmed")


# NEW (Sep 2026 — expected delivery time on order page): matches the
# labels already shown to the customer on the checkout page's shipping
# method cards, so the order detail page tells the same story after the
# order is placed. Keyed by Order.shipping_method ("standard" / "express").
SHIPPING_DELIVERY_ESTIMATES = {
    "standard": {"min_days": 5, "max_days": 7, "label": "5-7 business days"},
    "express": {"min_days": 2, "max_days": 3, "label": "2-3 business days"},
}


def order_can_cancel(order):
    return order.status in CUSTOMER_CANCELLABLE_STATUSES


# NEW (Dec 2026): admin can no longer cancel once the parcel is on its way.
# "delivered" is already final (see AdminOrderStatusUpdateView); the
# refund/cancelled states are handled by their own flows.
ADMIN_CANCEL_BLOCKED_STATUSES = ("out_for_delivery", "delivered")

_ADMIN_FORWARD_SEQUENCE = [
    "pending_payment", "confirmed", "shipped", "out_for_delivery", "delivered",
]
_ADMIN_FINAL_STATUSES = ("cancelled", "delivered", "refund_pending", "refunded")


def admin_allowed_next_statuses(order):
    """
    Statuses the admin may move this order to right now. The frontend
    builds the "Update Order Status" dropdown from this list, so e.g.
    "cancelled" disappears once the order is out for delivery.
    Mirrors the checks in AdminOrderStatusUpdateView.
    """
    if order.status in _ADMIN_FINAL_STATUSES:
        return []
    payment = getattr(order, "payment", None)
    if payment and payment.status == "refunded":
        return []

    paid = bool(payment and payment.status == "paid")
    if order.status in _ADMIN_FORWARD_SEQUENCE:
        start = _ADMIN_FORWARD_SEQUENCE.index(order.status) + 1
    else:
        start = 0
    allowed = []
    for st in _ADMIN_FORWARD_SEQUENCE[start:]:
        if st == "pending_payment" and paid:
            continue
        if st != "pending_payment" and not paid:
            continue
        allowed.append(st)
    if order.status not in ADMIN_CANCEL_BLOCKED_STATUSES:
        allowed.append("cancelled")
    return allowed


def order_can_track(order):
    return order.status != "cancelled"


# NEW (Bug fix, Sep 2026 — Return option kept showing after an order was
# already returned): a delivered order should only offer "Return" once,
# ever. Once ANY Return row exists for the order — pending, approved, OR
# rejected — the option stops being offered for that order, even though
# other delivered orders still show it normally. (Decision confirmed:
# a rejected return does NOT re-open the option.)
#
# Imported lazily inside the function, not at module level, to avoid a
# circular import: apps.returns.models.Return has a string FK to
# "orders.Order", but apps.orders.return_views already imports
# apps.returns.models directly at module level with no issue, so this
# is just being extra safe since serializers.py is imported very early
# (by views.py, admin.py, etc).
def order_can_return(order):
    if order.status != "delivered":
        return False

    from datetime import timedelta

    from .return_views import RETURN_WINDOW_DAYS, order_delivered_at
    from apps.returns.models import Return
    from django.utils import timezone

    # PERFORMANCE (Sep 2026): when the list view has already prefetched
    # status_history / returns for the whole page, read them from memory
    # instead of running 2 extra queries for EVERY delivered order.
    # Without a prefetch (detail view etc.) it falls back to the exact
    # same queries as before, so the result is identical either way.
    prefetched = getattr(order, "_prefetched_objects_cache", {})

    if "status_history" in prefetched:
        delivered_times = [
            h.changed_at for h in order.status_history.all()
            if h.status == "delivered"
        ]
        delivered_at = max(delivered_times) if delivered_times else None
    else:
        delivered_at = order_delivered_at(order)

    if delivered_at is None or timezone.now() > delivered_at + timedelta(days=RETURN_WINDOW_DAYS):
        return False

    if "returns" in prefetched:
        return len(order.returns.all()) == 0

    return not Return.objects.filter(order=order).exists()


# PERFORMANCE (Sep 2026): shared "which image represents this product"
# lookup for OrderItemSerializer and OrderListItemSerializer. It used to
# run 2-3 separate queries PER ITEM (filter(is_primary).first(), then
# images.first()). Now it reads product.images.all() ONCE - a single
# query, or zero when the list view has prefetched them - and picks the
# same image as before: the first primary image, else the first image.
#
# UPDATED (Oct 2026 — per-color images): optional `color` — the color of
# the variant that was ordered. When that color has images of its own, its
# primary (else first) is returned; otherwise the product's general
# primary image, exactly as before.
def _pick_product_image(product, color=""):
    images = list(product.images.all())
    if not images:
        return None

    # Same order .first() used: the model's own ordering, or by id when
    # it has none.
    if not product.images.model._meta.ordering:
        images.sort(key=lambda i: i.pk)

    if color:
        group = [i for i in images if (i.color or "").lower() == color.lower()]
        if group:
            for img in group:
                if img.is_primary:
                    return img
            return group[0]

    for img in images:
        if img.is_primary:
            return img
    return images[0]


# Converts each order item into API response format.
# Used inside OrderDetailSerializer.
class OrderItemSerializer(serializers.ModelSerializer):
    # FIX (B25): product image was completely missing from order items, so
    # the customer had no way to identify what they ordered from the order
    # detail screen. Uses the same primary-image lookup pattern already
    # used in products/serializers.py (ProductListSerializer.get_primary_image)
    # so behaviour stays consistent across the app.
    product_image = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = [
            "id",
            "product",
            # NEW (Oct 2026 — product variants): which variant was bought
            # (null for a product without variants) and its readable
            # label, e.g. "Black / Large".
            "variant",
            "variant_label",
            "product_name",
            "product_image",
            "price",
            "quantity",
            "total_price",
            # NEW (Dec 2026 - sale campaigns): null / "" if not on sale.
            "original_unit_price",
            "sale_name",
        ]

    def get_product_image(self, obj):
        product = obj.product
        # product can be None — OrderItem.product is SET_NULL if the
        # product was later deleted, but the order should still render.
        if not product:
            return None

        # UPDATED (Oct 2026 — per-color images): the ordered variant's
        # color image when it has one.
        color = obj.variant.color if obj.variant_id and obj.variant else ""
        img = _pick_product_image(product, color)
        if not img or not img.image:
            return None

        image = img.image
        if hasattr(image, "url"):
            return image.url.replace("http://", "https://")
        return str(image)


# Converts payment details into API response.
# Used when returning complete order information.

# Converts payment details into API response.
# Used when returning complete order information.
class PaymentSerializer(serializers.ModelSerializer):
    # FIX (Cross-check, Sep 2026): spec locks this field's JSON name as
    # "method" (referenced throughout the PDF as "payment.method", e.g.
    # "the order's payment.method == 'qr'", "payment.method: 'qr'") — the
    # model field is still payment_method internally (source=), only the
    # serialized key changes, so no migration/internal-logic changes are
    # needed.
    method = serializers.CharField(source="payment_method")

    # FIX (Cross-check, Sep 2026 — frontend report on ORD-2026-00063):
    # screenshot_url was already saved correctly on Payment.qr_screenshot_url
    # at proof-upload time (confirmed working — it's already returned by
    # GET /api/v1/admin/payments/qr/pending/), it just was never exposed on
    # this serializer, so it never reached the customer or admin Order
    # Detail responses. SerializerMethodField (not a plain CharField) so a
    # None value comes through as JSON null instead of the literal string
    # "None".
    screenshot_url = serializers.SerializerMethodField()

    # FIX (Sep 2026 — "Card via Stripe" wrongly shown on QR orders): the
    # frontend order-tracking page was hardcoding "Card via Stripe" as the
    # payment label because this serializer never gave it anything to
    # branch on for QR orders — qr_transaction_id (the QR reference the
    # customer entered at proof-upload) was captured on the model but
    # never exposed here. Two additions fix this at the source instead of
    # relying on the frontend guessing a label:
    #   - qr_transaction_id: the raw reference number, only meaningful
    #     when method == "qr" (null for stripe orders).
    #   - reference / method_label: a ready-to-render pair so the
    #     frontend doesn't need its own if/else on method — for stripe,
    #     reference is the Stripe payment_intent id; for qr, it's the
    #     qr_transaction_id.
    reference = serializers.SerializerMethodField()
    method_label = serializers.SerializerMethodField()
    # QR proof history (newest first) and replacements still allowed.
    proofs = serializers.SerializerMethodField()
    replacements_left = serializers.SerializerMethodField()

    class Meta:
        model = Payment
        fields = [
            "id",
            "stripe_payment_intent_id",
            "status",
            "amount",
            "paid_at",
            # NEW (Sep 2026 — refund visibility bug): amount and status
            # were already exposed above (so a "refunded" payment already
            # showed its status and the refunded amount), but refunded_at
            # itself — the one field that actually confirms a refund
            # happened and when — was set on the model at cancellation
            # time (see CustomerOrderCancelView / AdminOrderStatusUpdateView
            # in views.py) but never reached this serializer, so the order
            # detail page had no way to show it.
            "refunded_at",
            # ============================================================
            # NEW: Payment method fields
            # ============================================================
            "method",
            "method_label",
            "reference",
            "qr_transaction_id",
            "refund_method",
            "refund_transaction_reference",
            "screenshot_url",
            "proofs",
            "replacements_left",
            # FIX (12-scenario QA completeness check, Sep 2026): tracked
            # correctly on the model since Scenario 3/7, but was never
            # actually exposed anywhere an admin or customer could see it
            # (order detail, admin pending queue) — only showed up in the
            # reject/re-upload endpoints' own immediate response. Exposed
            # here now under a clearer name so it reads on every order
            # detail view.
            "qr_rejection_count",
            # NEW (Sep 2026 — rejection reason not shown bug): the admin
            # already types a reason on every QR-proof rejection (see
            # AdminQRPaymentRejectView) and it was saved correctly on
            # Payment.qr_reject_reason, but — like qr_rejection_count
            # before the fix above — it was never exposed on this
            # serializer, so it reached neither the admin's nor the
            # customer's order detail page. Both use this same
            # OrderDetailSerializer -> PaymentSerializer, so exposing it
            # here fixes both at once. Null for a payment that was never
            # rejected.
            "qr_reject_reason",
            # NEW (Sep 2026 — QR 10-minute upload window): lets the
            # frontend re-derive/resume the countdown and "need more
            # time?" button state from a normal GET /orders/<order_number>/
            # call too, not just the immediate checkout response. Both are
            # null for Stripe orders and for QR orders past the
            # order_placed stage.
            "qr_upload_deadline",
            "qr_extension_used",
        ]

    def get_proofs(self, obj):
        return serialize_proofs(obj)

    def get_replacements_left(self, obj):
        return replacements_left(obj)

    def get_screenshot_url(self, obj):
        return obj.qr_screenshot_url or None

    def get_method_label(self, obj):
        if obj.payment_method == "qr":
            return "QR Payment"
        return "Card via Stripe"

    def get_reference(self, obj):
        if obj.payment_method == "qr":
            return obj.qr_transaction_id or None
        return obj.stripe_payment_intent_id or None
    

# Returns a lightweight order summary for customer order history.
class OrderListItemSerializer(serializers.ModelSerializer):
    """
    Lightweight item preview used by the customer order-history list.
    Returns only the product name and primary product image.
    """

    product_image = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = [
            "product_name",
            "product_image",
        ]

    def get_product_image(self, obj):
        product = obj.product

        # Product may have been deleted after the order was placed.
        # product_name is still preserved on OrderItem.
        if not product:
            return None

        # UPDATED (Oct 2026 — per-color images): the ordered variant's
        # color image when it has one.
        color = obj.variant.color if obj.variant_id and obj.variant else ""
        img = _pick_product_image(product, color)

        if not img or not img.image:
            return None

        image = img.image

        if hasattr(image, "url"):
            return image.url.replace("http://", "https://")

        return str(image)


class OrderListSerializer(serializers.ModelSerializer):
    """
    Lightweight serializer for customer order history (My Orders).

    items contains only the first 3 OrderItems for thumbnail preview.
    item_count contains the real total number of items in the order.
    """

    items = serializers.SerializerMethodField()
    item_count = serializers.SerializerMethodField()

    # NEW (Bug fix, Sep 2026): tells the frontend whether to show the
    # "Cancel Order" / "Track Order" buttons for this order.
    can_cancel = serializers.SerializerMethodField()
    can_track = serializers.SerializerMethodField()

    # NEW (Bug fix, Sep 2026): tells the frontend whether to show the
    # "Return" option for this order (see order_can_return above).
    can_return = serializers.SerializerMethodField()

    # NEW (Dec 2026 - "new things" #8): My Orders "Rejected" tab. An order is
    # "rejected" when its QR payment proof was rejected by an admin
    # (Payment.status == "rejected"). After the 1st/2nd rejection the order
    # stays pending_payment (customer must re-upload); after the 3rd it is
    # auto-cancelled - both still have payment.status == "rejected".
    payment_status = serializers.SerializerMethodField()
    is_rejected = serializers.SerializerMethodField()
    rejection_count = serializers.SerializerMethodField()
    rejection_reason = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "total_amount",
            "discount_amount",
            "shipping_method",
            "shipping_cost",
            "status",
            "payment_status",
            "is_rejected",
            "rejection_count",
            "rejection_reason",
            "item_count",
            "created_at",
            "items",
            "can_cancel",
            "can_track",
            "can_return",
        ]

    def get_can_cancel(self, obj):
        return order_can_cancel(obj)

    def get_can_track(self, obj):
        return order_can_track(obj)

    def get_can_return(self, obj):
        return order_can_return(obj)

    def get_payment_status(self, obj):
        payment = getattr(obj, "payment", None)
        return payment.status if payment else None

    def get_is_rejected(self, obj):
        payment = getattr(obj, "payment", None)
        return bool(payment and payment.status == "rejected")

    def get_rejection_count(self, obj):
        payment = getattr(obj, "payment", None)
        return payment.qr_rejection_count if payment else 0

    def get_rejection_reason(self, obj):
        payment = getattr(obj, "payment", None)
        if payment and payment.status == "rejected":
            return payment.qr_reject_reason or ""
        return ""

    def get_items(self, obj):
        # Only the first 3 items are needed for the My Orders preview.
        items = list(obj.items.all()[:3])

        return OrderListItemSerializer(
            items,
            many=True,
            context=self.context,
        ).data

    def get_item_count(self, obj):
        # IMPORTANT: this is the real total, NOT len(items) of the 3-item
        # preview. PERFORMANCE: counted from the prefetched items when the
        # list view loaded them (no extra query per order); otherwise the
        # same COUNT query as before.
        if "items" in getattr(obj, "_prefetched_objects_cache", {}):
            return len(obj.items.all())
        return obj.items.count()


# NEW (Sep 2026 — Orders phone number bug): shared by AdminOrderListSerializer
# and OrderDetailSerializer below, so both show the same phone for the same
# order instead of drifting out of sync again.
#
# 3-level fallback, in order of accuracy for THIS specific order:
#   1. order.contact_phone — set fresh at checkout (address book entry,
#      manually-typed number, or default address). The real per-order
#      number, but phone is optional at checkout so this can be blank.
#   2. order.customer.phone — the Customer profile's phone. Also can be
#      blank: it's only a one-time snapshot taken when the Customer row
#      was first created (registration signal or first order — see
#      apps/users/signals.py) and never re-synced afterward.
#   3. order.customer.user.phone — the account's live, always-current
#      phone (if this customer has an account at all; guest checkouts
#      have customer.user = None). Last resort, but better than nothing.
def _resolve_order_phone(order):
    if order.contact_phone:
        return order.contact_phone
    if order.customer.phone:
        return order.customer.phone
    if order.customer.user:
        return order.customer.user.phone
    return None


# Returns order summary with customer information for admin dashboard.
class AdminOrderListSerializer(serializers.ModelSerializer):
    """
    Used for Admin Order List and Admin Order Filter APIs.
    """

    customer = serializers.SerializerMethodField()

    # NEW (Sep 2026 — Orders table missing Payment Status column): the
    # table only ever showed the order status (placed/pending/cancelled/
    # delivered etc.), never the separate payment status
    # (pending/under_review/paid/rejected/refunded), even though the CSV
    # export already includes it. Payment is a OneToOne on Order
    # (related_name="payment"), so it's read straight off that — None
    # for the rare case a payment row doesn't exist yet (e.g. an order
    # created outside the normal checkout flow).
    payment_status = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "customer",
            "total_amount",
            "discount_amount",
            "shipping_method",
            "shipping_cost",
            "status",
            "payment_status",
            "created_at",
        ]

# Formats customer details into a small nested object.
    def get_customer(self, obj):
        return {
            "id": obj.customer.id,
            "name": obj.customer.name,
            # NEW (Sep 2026 — Orders table phone bug, part 2): now uses
            # the shared 3-level fallback (see _resolve_order_phone
            # above) — contact_phone alone left some orders with no
            # phone at all when it was blank AND the Customer profile's
            # phone was also blank (e.g. an account whose Customer row
            # was auto-created with no phone at registration).
            "phone": _resolve_order_phone(obj),
        }

    # NEW (Sep 2026 — Orders table missing Payment Status column)
    def get_payment_status(self, obj):
        payment = getattr(obj, "payment", None)
        return payment.status if payment else None


# NEW (Sep 2026 — order status history / timeline): one entry per status
# change, in order, with an exact date+time — shown on the customer's
# order detail page. See OrderStatusHistory.record() call sites across
# views.py / payments/views.py / cancel_stale_payments.py for how these
# rows get created.
class OrderStatusHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderStatusHistory
        fields = ["status", "note", "changed_at"]


# Returns complete order details including customer, items and payment.
class OrderDetailSerializer(serializers.ModelSerializer):
    customer = serializers.SerializerMethodField()

    items = OrderItemSerializer(
        many=True,
        read_only=True,
    )

    payment = PaymentSerializer(
        read_only=True,
    )

    # NEW (Bug fix, Sep 2026): same flags as OrderListSerializer, so the
    # order detail / tracking page also knows whether to show the
    # "Cancel Order" / "Track Order" buttons.
    can_cancel = serializers.SerializerMethodField()
    can_track = serializers.SerializerMethodField()

    # NEW (Dec 2026): admin status dropdown options (no "cancelled" once
    # out for delivery) + a simple flag for the Cancel option.
    allowed_next_statuses = serializers.SerializerMethodField()
    can_admin_cancel = serializers.SerializerMethodField()

    # NEW (Bug fix, Sep 2026): same "already returned" flag as
    # OrderListSerializer, so the order detail page also stops offering
    # "Return" once a return exists for this order.
    can_return = serializers.SerializerMethodField()

    # NEW (Sep 2026 — expected delivery time on order page): computed from
    # shipping_method + created_at, not stored on the model, so it always
    # reflects SHIPPING_DELIVERY_ESTIMATES above even for older orders.
    expected_delivery = serializers.SerializerMethodField()
    estimated_delivery_from = serializers.SerializerMethodField()
    estimated_delivery_to = serializers.SerializerMethodField()

    # NEW (Sep 2026 — order status history / timeline): ordered oldest ->
    # newest (see OrderStatusHistory.Meta.ordering), so the frontend can
    # render it top-to-bottom as-is.
    status_history = OrderStatusHistorySerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "status",
            "total_amount",
            "discount_amount",
            "shipping_method",
            "shipping_cost",
            "shipping_address",
            "city",
            "postal_code",
            "contact_phone",
            "alternative_phone",
            "tracking_number",
            "notes",
            "cancellation_reason",
            "created_at",
            "updated_at",

            "customer",

            "items",
            "payment",
            "can_cancel",
            "can_track",
            "can_return",
            "allowed_next_statuses",
            "can_admin_cancel",
            "expected_delivery",
            "estimated_delivery_from",
            "estimated_delivery_to",
            "status_history",
        ]

    def get_can_cancel(self, obj):
        return order_can_cancel(obj)

    def get_allowed_next_statuses(self, obj):
        return admin_allowed_next_statuses(obj)

    def get_can_admin_cancel(self, obj):
        return "cancelled" in admin_allowed_next_statuses(obj)

    def get_expected_delivery(self, obj):
        estimate = SHIPPING_DELIVERY_ESTIMATES.get(obj.shipping_method)
        return estimate["label"] if estimate else None

    def get_estimated_delivery_from(self, obj):
        estimate = SHIPPING_DELIVERY_ESTIMATES.get(obj.shipping_method)
        if not estimate:
            return None
        return (obj.created_at + timedelta(days=estimate["min_days"])).date()

    def get_estimated_delivery_to(self, obj):
        estimate = SHIPPING_DELIVERY_ESTIMATES.get(obj.shipping_method)
        if not estimate:
            return None
        return (obj.created_at + timedelta(days=estimate["max_days"])).date()

    def get_can_track(self, obj):
        return order_can_track(obj)

    def get_can_return(self, obj):
        return order_can_return(obj)

# Returns complete customer information for the order.
    def get_customer(self, obj):
        return {
            "id": obj.customer.id,
            "name": obj.customer.name,
            "email": obj.customer.email,
            # NEW (Sep 2026 — Order Details "Customer Info" missing
            # phone bug): this card never had a phone at all before —
            # only name + email. Uses the same shared fallback as the
            # Orders list (see _resolve_order_phone above) so both pages
            # always show the identical number for the same order.
            "phone": _resolve_order_phone(obj),
        }

    # NEW (Dec 2026 - Phase 2, exposure hardening): an order opened with a
    # secure LINK (X-Order-Token, no login) is a bearer-token view, so it
    # gets the minimum: no staff-only fields, and phone / e-mail masked.
    # A logged-in owner or an admin (request.auth is not an order link)
    # gets exactly the same full response as before.
    LINK_HIDDEN_FIELDS = ("allowed_next_statuses", "can_admin_cancel")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not is_order_link_request(self.context.get("request")):
            return data

        for key in self.LINK_HIDDEN_FIELDS:
            data.pop(key, None)
        for key in ("contact_phone", "alternative_phone"):
            if key in data:
                data[key] = mask_phone(data[key])
        customer = data.get("customer")
        if isinstance(customer, dict):
            customer["email"] = mask_email(customer.get("email"))
            customer["phone"] = mask_phone(customer.get("phone"))
        return data


# ============================================================
# UPDATED: CheckoutSerializer with payment_method field
# as per PDF Part 3
# ============================================================
class CheckoutSerializer(serializers.Serializer):
    """POST /api/v1/orders/checkout/

    FIX (B15/B18/B19): shipping_address/city/postal_code/phone are kept
    here (required=False) for one-off manual entry at checkout time.
    shipping_address and city are the only two that are truly mandatory to
    place an order, and that's enforced in CheckoutView once the address
    resolution below has run, not here.

    NEW (Backend Change Request v2, Part 1): address_id (optional) — pick
    one of the customer's saved Address Book entries instead of typing the
    address in manually. CheckoutView resolves the final
    shipping_address/city/postal_code/phone in this order:
      1. address_id, if provided (must belong to this customer)
      2. shipping_address/city/... typed directly into this request
      3. the customer's Address Book entry with is_default=True
    If none of the three yield a shipping_address/city, checkout 400s —
    same "no address available" rule as before.

    REMOVED (Part 1): save_address. It used to write the single address
    straight onto Customer.address/city/postal_code — that was the old
    single-address behaviour the spec explicitly says to stop running in
    parallel with the Address Book. Saving an address is now only ever
    done explicitly via POST /api/v1/addresses/.

    ============================================================
    NEW (PDF Part 3): payment_method field
    ============================================================

    NEW (Sep 2026 — city/province check): province (the dropdown value)
    is now sent together with a manually typed city, and the two must
    match — e.g. city "Gujranwala" with province "Sindh" is rejected
    (Gujranwala is in Punjab). See validate() at the bottom of this class
    and apps/orders/locations.py for the city list. This only runs when
    the address is typed in manually: if the customer picked a saved
    address (address_id) or the city is left blank (falls back to their
    default saved address), there is no typed city/province pair to
    compare. A city that isn't in our list is not rejected.

    NEW (Buy Now): buy_now_product_id / buy_now_quantity — when
    buy_now_product_id is present, CheckoutView builds the order from
    this single product+quantity instead of the persisted cart, and the
    cart is left completely untouched. Both are optional; a normal cart
    checkout (the existing behaviour) keeps working exactly as before
    when they're omitted.
    """

    address_id = serializers.IntegerField(required=False, allow_null=True)

    shipping_address = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
    )
    city = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=CITY_MAX_LENGTH,
    )
    # NEW (Sep 2026): the province dropdown value. Required whenever a
    # city is typed in manually (enforced in validate() below) so the
    # city/province pair can be checked. It is only used for that check —
    # it is not stored on the order.
    province = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=50,
    )
    # FIX (B18): explicitly optional — checkout must not block on this.
    postal_code = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=20,
    )
    # FIX (B15): validated contact number, separate from account phone.
    phone = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=20,
    )

    # NEW (Dec 2026 - "new things" #7): optional alternative contact number.
    # Same Pakistani rule as the main phone (03XXXXXXXXX / +923XXXXXXXXX).
    # The "must differ from your main number" check is in CheckoutView,
    # where the final contact number is resolved.
    alternative_phone = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=20,
    )

    notes = serializers.CharField(
        required=False,
        allow_blank=True,
    )

    # ============================================================
    # NEW: payment_method field (PDF Part 3)
    # ============================================================
    payment_method = serializers.ChoiceField(
        choices=["stripe", "qr"],
        required=True,
        help_text="Payment method: stripe or qr"
    )

    # NEW (Shipping cost fix — Sep 2026): required. ChoiceField already
    # 400s on a missing field or any value other than "standard"/"express",
    # per spec.
    shipping_method = serializers.ChoiceField(
        choices=["standard", "express"],
        required=True,
        help_text="Shipping method: standard (Rs. 299) or express (Rs. 999)",
    )

    # NEW (Buy Now): optional. Present only when the customer clicked
    # "Buy Now" on a product detail page instead of checking out their
    # cart.
    buy_now_product_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text="Buy Now: id of the single product to order, bypassing the cart.",
    )
    buy_now_quantity = serializers.IntegerField(
        required=False,
        min_value=1,
        default=1,
        help_text="Buy Now: quantity of buy_now_product_id to order. Defaults to 1.",
    )
    # NEW (Oct 2026 — product variants): the variant (color / size-kit)
    # of buy_now_product_id. Compulsory when that product has variants,
    # must be left out when it has none (checked in CheckoutView, where
    # the product is loaded).
    buy_now_variant_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text="Buy Now: variant id of buy_now_product_id (required if the product has variants).",
    )

    # NEW (Checkout coupon field): optional. Lets the customer apply a
    # coupon directly from the checkout page, instead of only from the
    # cart page's separate "apply coupon" action.
    # UPDATED (Supervisor request, Sep 2026): now also applies to Buy
    # Now checkouts (validated against the Buy Now product's own
    # price × quantity) — it is only NOT written to the persisted cart
    # in that case, since Buy Now never touches the cart.
    coupon_code = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=50,
        help_text="Optional coupon code to apply at checkout (cart or Buy Now).",
    )

    # NEW (Oct 2026 - coupon changed while the customer was on checkout):
    # the total the customer SAW on the checkout page. Optional, so older
    # frontends keep working. When sent, CheckoutView compares it with the
    # total it just calculated from the current prices / coupon and, if
    # they differ, does NOT place the order - it returns 409 with the new
    # total so the customer can review it first.
    expected_total = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        required=False,
        allow_null=True,
        help_text="Total shown to the customer at checkout (optional price-change guard).",
    )

    # FIX (B19): city/address get real validation instead of none.
    def validate_shipping_address(self, value):
        value = value.strip()
        if value and len(value) < 8:
            raise serializers.ValidationError(
                "Shipping address looks too short — please enter a full address."
            )
        return value

    def validate_city(self, value):
        value = value.strip()
        if value and not CITY_RE.match(value):
            raise serializers.ValidationError(
                "City name should contain letters only (no numbers or symbols)."
            )
        return value

    # FIX (B18/B19): postal code is optional, but if the customer types
    # something in, it has to actually look like a postal code.
    def validate_postal_code(self, value):
        value = value.strip()
        if value and not POSTAL_CODE_RE.match(value):
            raise serializers.ValidationError(
                "Postal code should be 4-6 digits (leave blank if unknown)."
            )
        return value

    def validate_alternative_phone(self, value):
        if value is None or not str(value).strip():
            return ""  # optional
        cleaned = to_local_phone(str(value))
        if not is_valid_local_phone(cleaned):
            raise serializers.ValidationError(PHONE_ERROR)
        return cleaned

    # FIX (B15): this is the "number field bug during checkout" — there
    # was no server-side validation at all before, so malformed numbers
    # (letters, wrong length, missing country/area code) were accepted and
    # silently stored.
    def validate_phone(self, value):
        if not (value or "").strip():
            return ""  # optional
        cleaned = to_local_phone(value)
        if not is_valid_local_phone(cleaned):
            raise serializers.ValidationError(PHONE_ERROR)
        return cleaned

    # NEW (Sep 2026): the typed city must belong to the selected province.
    def validate(self, attrs):
        # A saved Address Book entry was chosen — CheckoutView uses that
        # entry's city and ignores any typed city, so there's nothing to
        # compare here.
        if attrs.get("address_id"):
            return attrs

        city = (attrs.get("city") or "").strip()

        # No city typed: CheckoutView will fall back to the customer's
        # default saved address (or 400 with its own "missing city"
        # message). Nothing typed to compare, so nothing to check.
        if not city:
            return attrs

        province = (attrs.get("province") or "").strip()
        if not province:
            raise serializers.ValidationError(
                {"province": "Please select your province."}
            )

        canonical_province, error = check_city_province(city, province)
        if error:
            raise serializers.ValidationError({"province": error})

        attrs["province"] = canonical_province
        return attrs


# NEW (Backend Change Request v2, Part 2 — Item 1 / Issue 3): optional
# reason on customer-initiated cancellation. Purely additive — sending no
# body at all (reason simply absent) must keep working exactly as before.
class CustomerOrderCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=1000,
    )


# Validates order status updates made by the admin.
class AdminOrderStatusSerializer(serializers.Serializer):
    # FIX (B30): "out_for_delivery" added — was missing, so admins had no
    # matching status to set once a shipment was actually on its way.
    status = serializers.ChoiceField(
        choices=[
            "pending_payment",
            "confirmed",
            "shipped",
            "out_for_delivery",
            "delivered",
            "cancelled",
        ]
    )

    tracking_number = serializers.CharField(
        required=False,
        allow_blank=True,
    )

    # FIX (B27): admin cancelling an order must now give a reason — this
    # is only mandatory when status == "cancelled", enforced in validate()
    # below since a plain field-level required=True would also block every
    # non-cancel status update.
    cancellation_reason = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=1000,
    )

    # NEW (Backend Change Request v2, Part 2 — Item 2 / Issue 5): manual
    # refund proof for QR-paid orders. Both optional at the field level —
    # only actually required when this cancellation is for a QR-paid
    # order, which needs the order's payment.payment_method to check, so
    # that part of the validation happens in AdminOrderStatusUpdateView
    # (has the order loaded already) rather than here.
    refund_method = serializers.ChoiceField(
        choices=["manual", "automatic"],
        required=False,
    )
    refund_transaction_reference = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=255,
    )

    def validate(self, attrs):
        if attrs.get("status") == "cancelled" and not attrs.get("cancellation_reason", "").strip():
            raise serializers.ValidationError(
                {"cancellation_reason": "Please provide a reason for cancelling this order."}
            )
        return attrs

# Serializes saved checkout details returned by the prefill endpoint.
class CheckoutPrefillSerializer(serializers.Serializer):
    shipping_address = serializers.CharField(
        allow_blank=True,
        allow_null=True,
    )
    city = serializers.CharField(
        allow_blank=True,
        allow_null=True,
    )
    postal_code = serializers.CharField(
        allow_blank=True,
        allow_null=True,
    )
    phone = serializers.CharField(
        allow_blank=True,
        allow_null=True,
    )
    # NEW (Sep 2026 — checkout email/phone verification prefill): the
    # account's verified email — always shown read-only/non-editable on
    # the checkout page (changing email still only happens via the
    # profile page's OTP-verified flow, never here).
    email = serializers.CharField(
        allow_blank=True,
        allow_null=True,
    )
    # NEW: tells the frontend whether `phone` above is currently a
    # VERIFIED number. If the customer edits it to something else at
    # checkout, the frontend should call POST
    # /api/v1/auth/send-phone-verification/ and block placing the order
    # until that new number is verified (CheckoutView enforces this
    # server-side too — see views.py).
    phone_verified = serializers.BooleanField()


# Validates the customer's saved-address update request.
# Validates the customer's saved-address update request.
class SaveAddressSerializer(serializers.Serializer):
    shipping_address = serializers.CharField(max_length=500)
    city = serializers.CharField(max_length=CITY_MAX_LENGTH)
    # NEW (Bug 9): province dropdown value - checked against the city (same
    # rule as checkout), not stored.
    province = serializers.CharField(required=False, allow_blank=True, max_length=50)
    postal_code = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=20,
    )
    phone = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=20,
    )

    # FIX: this serializer had no field validation at all — city and
    # postal_code were saved straight to the Customer record as typed,
    # so letters in postal_code or digits/symbols in city went through.
    def validate_city(self, value):
        value = value.strip()
        if value and not CITY_RE.match(value):
            raise serializers.ValidationError(
                "City name should contain letters only (no numbers or symbols)."
            )
        return value

    def validate_postal_code(self, value):
        value = (value or "").strip()
        if value and not POSTAL_CODE_RE.match(value):
            raise serializers.ValidationError(
                "Postal code should be 4-6 digits (leave blank if unknown)."
            )
        return value

    def validate_phone(self, value):
        if not (value or "").strip():
            return ""  # optional
        cleaned = to_local_phone(value)
        if not is_valid_local_phone(cleaned):
            raise serializers.ValidationError(PHONE_ERROR)
        return cleaned

    # NEW (Bug 9): the city must belong to the selected province.
    def validate(self, attrs):
        province = (attrs.pop("province", "") or "").strip()
        if not province:
            raise serializers.ValidationError({"province": "Please select your province."})
        _canonical, error = check_city_province(attrs["city"], province)
        if error:
            raise serializers.ValidationError({"province": error})
        return attrs