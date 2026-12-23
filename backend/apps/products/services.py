# PATH: apps/products/services.py

from django.db import transaction
from django.db.models import F, Sum

import re

from rest_framework.exceptions import ValidationError

from .models import Product, ProductVariant, StockMovement
from apps.notifications.utils import create_notification
from .signals import broadcast_product, broadcast_product_detail   # NEW (Sep 2026): live stock update; Dec 2026: detail page refresh


# NEW (Notification Triggers Addendum, Item 17): "Low stock alert".
# Fires the moment a product's available_stock (total_stock -
# reserved_stock) crosses at/below its own low_stock_threshold — only on
# the crossing (old value above the threshold, new value at/below it),
# never repeatedly while stock stays low. Called from both places
# available_stock can actually move: reserve_stock_for_order() in
# apps/orders/views.py (checkout reserves stock, which is where
# available_stock genuinely drops) and adjust_stock() below (manual
# stock adjustment, API 33).
#
# UPDATED (v4.0): store.owner removed — a store now has multiple, equal
# admins (store.admins M2M) instead of one owner. Every admin of the
# store gets notified, never the customer, never a broadcast to all
# users.
def check_low_stock_notification(product, old_available, new_available):
    threshold = product.low_stock_threshold

    if old_available > threshold and new_available <= threshold:
        for admin in product.store.admins.all():
            create_notification(
                user=admin,
                store=product.store,
                title="Low stock alert",
                message=(
                    f"{product.name} is running low on stock "
                    f"({new_available} left, threshold: {threshold})."
                ),
                notification_type="system",
                reference_type="product",
                reference_id=product.id,
            )


# Safely updates product stock and records every stock movement.
def _write_stock_adjust_audit(*, product, user, previous_stock, delta, reason, note, request):
    # Imported here (not at the top) to avoid a circular import between
    # apps.products and apps.ai. Deliberately NOT wrapped in try/except -
    # it must succeed or roll the adjustment back (see adjust_stock).
    from apps.ai.models import AuditLog
    from apps.ai.audit import get_client_ip

    base = {
        "name": product.name,
        "price": str(product.price),
        "is_active": product.is_active,
    }
    AuditLog.objects.create(
        store=product.store,
        user=user,
        action="update_product",
        entity="product",
        entity_id=product.id,
        old_data={**base, "total_stock": previous_stock},
        new_data={
            **base,
            "total_stock": product.total_stock,
            "adjustment": {
                "delta": delta,
                "reason": reason,
                "note": note or "",
            },
        },
        ip_address=get_client_ip(request),
        source="web",
    )


def adjust_stock(
    *,
    product,
    delta,
    reason,
    changed_by=None,
    note="",
    request=None,
):
    """
    Atomically adjust product stock and record a StockMovement.

    ============================================================
    PDF Part 2 Item 5: Adjust Stock (API 33) delta operates on
    total_stock ONLY. It never touches reserved_stock.
    ============================================================
    """

    if delta == 0:
        raise ValueError("delta cannot be 0.")

# Executes all database operations as a single transaction.
    with transaction.atomic():

        # Lock this product row until transaction completes
        product = (  
            Product.objects
            .select_for_update()  # Locks the product row to prevent simultaneous stock updates.
            .get(pk=product.pk)
        )
     
        # ============================================================
        # NEW: Use total_stock instead of stock
        # ============================================================
        previous_stock = product.total_stock

        if previous_stock + delta < 0:  # Prevents stock from becoming negative.
            raise ValueError(
                f"Cannot reduce stock below 0. "
                f"Current stock: {previous_stock}, "
                f"requested change: {delta}"
            )

        # ============================================================
        # NEW: Update total_stock only - reserved_stock is never touched
        # ============================================================
        Product.objects.filter(
            pk=product.pk
        ).update(
            total_stock=F("total_stock") + delta
        )

        product.refresh_from_db() # Reloads the updated product from the database.

        # NEW (Sep 2026 — live updates): the .update(F(...)) above bypasses
        # Django signals, so the post_save receiver never fires for it.
        # Broadcast manually (sent only after this transaction commits).
        broadcast_product(product)

        # ============================================================
        # NEW: Log with total_stock values
        # ============================================================
        StockMovement.objects.create(
            product=product,
            changed_by=changed_by,
            old_stock=previous_stock,
            new_stock=product.total_stock,
            delta=delta,
            reason=reason,
            note=note,
        )

        # NEW (Oct 2026 - Audit Logs): every successful stock adjustment
        # writes its own audit entry HERE, inside this same transaction, so
        # the log and the stock can never disagree: if the entry cannot be
        # saved the whole adjustment (stock + StockMovement) rolls back, and
        # a failed request (e.g. stock would go below 0 - raised above,
        # before any write) never creates an entry. delta == 0 is rejected
        # before this function, so it never logs either.
        #
        # Shaped exactly like the update_product entry (name / price /
        # total_stock / is_active) so the Audit Log detail screen shows
        # "Total stock: 1779 -> 1799" with no frontend change; delta,
        # reason and note ride along in new_data["adjustment"].
        _write_stock_adjust_audit(
            product=product,
            user=changed_by,
            previous_stock=previous_stock,
            delta=delta,
            reason=reason,
            note=note,
            request=request,
        )

        # NEW (Notification Triggers Addendum, Item 17): reserved_stock is
        # never touched by this endpoint, so available_stock moves 1:1
        # with total_stock here — check for a threshold crossing after
        # the update.
        check_low_stock_notification(
            product,
            old_available=previous_stock - product.reserved_stock,
            new_available=product.total_stock - product.reserved_stock,
        )

        # ============================================================
        # NEW: Return updated stock information with all three fields
        # ============================================================
        return {
            "id": product.id,
            "total_stock": product.total_stock,
            "reserved_stock": product.reserved_stock,
            "available_stock": product.total_stock - product.reserved_stock,
            "previous_stock": previous_stock,
            "delta_applied": delta,
        }


# ============================================================
# NEW (Oct 2026 — product variants)
# ============================================================

# A product that has variants does not have a stock number of its own
# anymore: Product.total_stock / reserved_stock are the SUM of its
# ACTIVE, non-deleted variants' stock (e.g. 4 variants x 2 units = 8;
# sell the first 2 variants -> 4 left, the variants still show 2 / 2).
# This function recomputes those two numbers from the variants and
# writes them to the product row. Call it after ANYTHING changes a
# variant's total_stock / reserved_stock / is_active / is_delete.
#
# Uses .update() on purpose (like adjust_stock above), so it does not
# re-trigger the Product post_save signal — the live broadcast and the
# low-stock check are done here instead.
#
# log=True also writes a product-level StockMovement when the product's
# total_stock actually changes — used for admin actions that change the
# product total without a variant-level movement of their own (first
# variant replacing the old hand-typed stock, deleting a variant).
def sync_product_stock_from_variants(
    product,
    *,
    changed_by=None,
    log=False,
    reason="correction",
    note="",
):
    with transaction.atomic():
        locked = Product.objects.select_for_update().get(pk=product.pk)

        totals = ProductVariant.objects.filter(
            product=locked,
            is_delete=False,
            is_active=True,
        ).aggregate(total=Sum("total_stock"), reserved=Sum("reserved_stock"))

        new_total = totals["total"] or 0
        new_reserved = totals["reserved"] or 0
        old_total = locked.total_stock
        old_reserved = locked.reserved_stock

        if (old_total, old_reserved) == (new_total, new_reserved):
            return locked

        Product.objects.filter(pk=locked.pk).update(
            total_stock=new_total,
            reserved_stock=new_reserved,
        )
        locked.refresh_from_db()

        if log and new_total != old_total:
            StockMovement.objects.create(
                product=locked,
                changed_by=changed_by,
                old_stock=old_total,
                new_stock=new_total,
                delta=new_total - old_total,
                reason=reason,
                note=note,
            )

        broadcast_product(locked)
        # NEW (Dec 2026): variant stock is changed with .update() (no signal), but the
        # product detail page shows each variant's own stock (in_stock / available_stock),
        # so tell the open detail pages to refetch.
        broadcast_product_detail(locked.id, locked.store_id)

        check_low_stock_notification(
            locked,
            old_available=old_total - old_reserved,
            new_available=new_total - new_reserved,
        )

        return locked


# Same idea as adjust_stock() above, but for ONE variant: atomically
# changes that variant's total_stock (never reserved_stock), records a
# StockMovement tied to the variant, then re-syncs the product total.
def adjust_variant_stock(
    *,
    variant,
    delta,
    reason,
    changed_by=None,
    note="",
):
    if delta == 0:
        raise ValueError("delta cannot be 0.")

    with transaction.atomic():
        locked = (
            ProductVariant.objects
            .select_for_update()
            .select_related("product")
            .get(pk=variant.pk)
        )

        previous_stock = locked.total_stock
        new_stock = previous_stock + delta

        if new_stock < 0:
            raise ValueError(
                f"Cannot reduce stock below 0. "
                f"Current stock: {previous_stock}, "
                f"requested change: {delta}"
            )

        if new_stock < locked.reserved_stock:
            raise ValueError(
                f"Cannot reduce stock below the reserved amount "
                f"({locked.reserved_stock} reserved for pending orders). "
                f"Current stock: {previous_stock}, "
                f"requested change: {delta}"
            )

        ProductVariant.objects.filter(pk=locked.pk).update(
            total_stock=F("total_stock") + delta
        )
        locked.refresh_from_db()

        StockMovement.objects.create(
            product=locked.product,
            variant=locked,
            changed_by=changed_by,
            old_stock=previous_stock,
            new_stock=locked.total_stock,
            delta=delta,
            reason=reason,
            note=note,
        )

        product = sync_product_stock_from_variants(locked.product)

        return {
            "variant_id": locked.id,
            "total_stock": locked.total_stock,
            "reserved_stock": locked.reserved_stock,
            "available_stock": locked.total_stock - locked.reserved_stock,
            "previous_stock": previous_stock,
            "delta_applied": delta,
            "product": {
                "id": product.id,
                "total_stock": product.total_stock,
                "reserved_stock": product.reserved_stock,
                "available_stock": product.total_stock - product.reserved_stock,
            },
        }

# NEW (base variant): the first time a product gets an extra variant, the
# product as it was until now is stored as variant #1 (same price, cost and
# stock), so the admin's variants start from #2.
def create_base_variant(product, new_data, base_data=None):
    """
    Call inside a transaction, BEFORE the new variant is saved, and only for
    a product that never had a variant and has nothing reserved.

    new_data:  the admin's new variant (decides if color and/or size are used)
    base_data: optional {"color", "color_hex", "size"} naming variant #1.
               A missing name becomes "Default" (color) / "Standard" (size).

    Returns None when the new variant has neither color nor size (its own
    validation rejects it).
    """
    def _text(data, key):
        return str(data.get(key) or "").strip()

    uses_color = bool(_text(new_data, "color"))
    uses_size = bool(_text(new_data, "size"))
    if not (uses_color or uses_size):
        return None

    base_data = base_data or {}
    color = _text(base_data, "color") or ("Default" if uses_color else "")
    size = _text(base_data, "size") or ("Standard" if uses_size else "")
    color_hex = _text(base_data, "color_hex").upper()

    errors = {}
    if len(color) > 50 or len(size) > 50:
        errors["base_variant"] = ["Color and size can be at most 50 characters."]
    if color_hex and not re.match(r"^#[0-9A-F]{6}$", color_hex):
        errors["base_variant"] = ["Color hex must look like #RRGGBB."]
    if errors:
        raise ValidationError(errors)

    base = ProductVariant.objects.create(
        product=product,
        color=color,
        color_hex=color_hex,
        size=size,
        price=product.price,
        original_price=product.original_price,
        purchase_price=product.purchase_price,
        total_stock=product.total_stock,
    )

    # Existing cart lines and past order items of this product now belong to
    # variant #1: carts are kept, and a later return restocks variant #1.
    from apps.cart.models import CartItem
    from apps.orders.models import OrderItem

    CartItem.objects.filter(product=product, variant__isnull=True).update(variant=base)
    OrderItem.objects.filter(
        product=product, variant__isnull=True, variant_label=""
    ).update(variant=base)
    return base
