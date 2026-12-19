# PATH: apps/products/signals.py
#
# Product ka koi bhi .save() (admin panel, API, checkout ka stock reserve,
# order cancel pe stock release) -> customers ko live price/stock update.
#
# NOTE: .update() / F() expressions signals fire NAHI karte. Isi liye
# services.adjust_stock() (jo .update(F(...)) use karta hai) broadcast_product()
# ko khud call karta hai.
#
# UPDATED (Oct 2026 - new product / category change not showing on the
# customer's category filter without a refresh): the event used to carry
# only price / stock, so a product that was NOT already on the customer's
# screen (a brand-new product, or one moved into the category being
# viewed) gave the frontend nothing to decide with. It now also carries
#   created              True when the product was just added
#   category_id          the product's category now
#   previous_category_id the category it was in before this save (only set
#                        when the category really changed, else None)
# so the frontend can refetch the list when category_id matches the
# category filter on screen, and drop the product from the list when
# previous_category_id matches it. Event name is unchanged (product_update).
#
# SECURITY: ye group public hai (anonymous bhi sunta hai), isliye yahan
# purchase_price jaisa admin-only field KABHI nahi bhejna.

import logging

from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from apps.notifications.live_events import push, PUBLIC_GROUP, user_group, admin_store_group
from .models import Discount, Product, ProductImage, ProductVariant

logger = logging.getLogger(__name__)


def product_payload(product, created=False):
    return {
        "id": product.id,
        "store_id": product.store_id,
        "name": product.name,
        "category_id": product.category_id,
        "previous_category_id": getattr(product, "_previous_category_id", None),
        "created": created,
        "price": str(product.price),
        "original_price": (
            str(product.original_price) if product.original_price is not None else None
        ),
        "total_stock": product.total_stock,
        "reserved_stock": product.reserved_stock,
        "available_stock": max(product.total_stock - product.reserved_stock, 0),
        "is_active": product.is_active,
        "is_delete": product.is_delete,
    }


def broadcast_product(product, created=False):
    try:
        push(PUBLIC_GROUP, "product_update", product_payload(product, created))
    except Exception:
        logger.exception("broadcast_product failed for product %s", getattr(product, "id", None))


# ------------------------------------------------------------------
# NEW (Dec 2026 - product detail page live refresh)
#
# Admin ne variant / specification / features / description / images /
# name edit kiya -> customer ka product detail page bina refresh ke update
# hona chahiye. "product_update" event sirf price/stock leke jata hai, isliye
# ye naya event hai: "product_detail_update" {product_id, store_id}.
# Payload mein koi data nahi - frontend sirf GET /products/<id>/ dobara
# fetch karta hai (isi tarah purchase_price jaisa private field kabhi leak
# nahi hota, kyunke data wohi public serializer se aata hai).
#
# push() event DB commit ke baad bhejta hai, isliye refetch par naya data milta hai.
# ------------------------------------------------------------------
# Sirf stock wale saves (checkout / cancel / adjust) detail refetch nahi
# karwate - unke liye "product_update" kaafi hai.
STOCK_ONLY_FIELDS = {"total_stock", "reserved_stock", "stock", "updated_at"}


def broadcast_product_detail(product_id, store_id=None):
    # push() khud transaction.on_commit use karta hai, isliye alag se
    # on_commit lagane ki zaroorat nahi.
    try:
        push(
            PUBLIC_GROUP,
            "product_detail_update",
            {"product_id": product_id, "store_id": store_id},
        )
    except Exception:
        logger.exception("broadcast_product_detail failed for product %s", product_id)


# Remembers the category the product had BEFORE this save, so a category
# change can be told to customers who are looking at the old category.
# The extra query only runs when the category could actually change
# (full save, or update_fields that include the category) - the frequent
# stock-only saves (checkout, cancel) skip it.
@receiver(pre_save, sender=Product)
def product_category_before_save(sender, instance, raw=False, update_fields=None, **kwargs):
    instance._previous_category_id = None
    if raw or instance.pk is None:
        return
    if update_fields is not None and not {"category", "category_id"} & set(update_fields):
        return
    try:
        old = (
            Product.objects.filter(pk=instance.pk)
            .values_list("category_id", flat=True)
            .first()
        )
        if old is not None and old != instance.category_id:
            instance._previous_category_id = old
    except Exception:
        logger.exception("could not read previous category for product %s", instance.pk)


# ------------------------------------------------------------------
# NEW (Bug 1 / Bug 13): price change while the customer is checking out.
#
# "product_update" (public) already tells open product pages the new price,
# but a customer sitting in the cart / checkout only found out when the
# order failed with "price has been updated". Now every logged-in customer
# who has the product in their cart ALSO gets a private
#     cart_price_update {product_ids, reason}
# reason = "price_changed" | "sale_changed". The frontend should reload the
# cart (GET /cart/) and show the new total / a notice before they pay.
# ------------------------------------------------------------------
MAX_CART_PRICE_PUSH_USERS = 500


def notify_carts_price_changed(product_ids=None, reason="price_changed",
                               category_ids=None, all_products=False):
    """Pushes cart_price_update to logged-in customers whose cart holds an
    affected product. Affected = the given product_ids, or every product in
    category_ids (sale on categories), or every product (whole-store sale).
    Each customer's payload lists only THEIR affected cart products."""
    try:
        from apps.cart.models import CartItem

        qs = CartItem.objects.filter(cart__user__isnull=False)
        if all_products:
            pass
        elif category_ids:
            qs = qs.filter(product__category_id__in=list(category_ids))
        else:
            product_ids = [pid for pid in set(product_ids or []) if pid]
            if not product_ids:
                return
            qs = qs.filter(product_id__in=product_ids)

        rows = qs.values_list("cart__user_id", "product_id").distinct()[:5000]
        per_user = {}
        for user_id, product_id in rows:
            if user_id in per_user or len(per_user) < MAX_CART_PRICE_PUSH_USERS:
                per_user.setdefault(user_id, set()).add(product_id)
        for user_id, ids in per_user.items():
            push(
                user_group(user_id),
                "cart_price_update",
                {"product_ids": sorted(ids), "reason": reason},
            )
    except Exception:
        logger.exception("cart price live push failed (reason %s)", reason)


@receiver(pre_save, sender=Product)
def product_price_before_save(sender, instance, raw=False, update_fields=None, **kwargs):
    instance._price_changed = False
    if raw or instance.pk is None:
        return
    if update_fields is not None and not {"price", "original_price"} & set(update_fields):
        return
    try:
        old = (
            Product.objects.filter(pk=instance.pk)
            .values_list("price", "original_price")
            .first()
        )
        if old is not None and (old[0] != instance.price or old[1] != instance.original_price):
            instance._price_changed = True
    except Exception:
        logger.exception("could not read previous price for product %s", instance.pk)


@receiver(pre_save, sender=ProductVariant)
def variant_price_before_save(sender, instance, raw=False, update_fields=None, **kwargs):
    instance._price_changed = False
    if raw or instance.pk is None:
        return
    if update_fields is not None and "price" not in set(update_fields):
        return
    try:
        old = ProductVariant.objects.filter(pk=instance.pk).values_list("price", flat=True).first()
        if old is not None and old != instance.price:
            instance._price_changed = True
    except Exception:
        logger.exception("could not read previous price for variant %s", instance.pk)


@receiver(post_save, sender=Product)
def product_saved(sender, instance, created, raw=False, update_fields=None, **kwargs):
    if raw:  # loaddata/fixtures
        return
    broadcast_product(instance, created=created)
    if getattr(instance, "_price_changed", False):
        notify_carts_price_changed([instance.id], "price_changed")
    if update_fields is None or not set(update_fields) <= STOCK_ONLY_FIELDS:
        broadcast_product_detail(instance.id, instance.store_id)


# Variant (color / size / price / is_active / is_delete) ya image
# (add / delete / primary / color change) badle -> detail page refresh.
@receiver(post_save, sender=ProductVariant)
@receiver(post_delete, sender=ProductVariant)
@receiver(post_save, sender=ProductImage)
@receiver(post_delete, sender=ProductImage)
def product_child_changed(sender, instance, raw=False, **kwargs):
    if raw:
        return
    broadcast_product_detail(instance.product_id)
    # Bug 1: a variant price edit must also reach customers who have it in the cart.
    if sender is ProductVariant and getattr(instance, "_price_changed", False):
        notify_carts_price_changed([instance.product_id], "price_changed")


# ------------------------------------------------------------------
# Coupon / discount live update (Oct 2026)
#
# An admin edits, deactivates or deletes a coupon while a customer is
# already on the cart / checkout page with it applied -> the customer's
# screen kept showing the OLD discount until a refresh, and the order was
# then placed with a different amount than the one they had seen.
#
# Sent ONLY to the customers whose cart currently has this coupon applied
# (their private group live_user_<id>), NOT to the public group: coupon
# codes are not public, so they must not be broadcast to every visitor.
# Event name: "coupon_update". On receiving it the frontend should reload
# the cart (GET /cart/) and show the new total.
# ------------------------------------------------------------------
def coupon_payload(discount):
    from django.utils import timezone

    now = timezone.now()
    return {
        "discount_id": discount.id,
        "code": discount.code,
        "type": discount.type,
        "value": str(discount.value),
        "min_order_amount": (
            str(discount.min_order_amount)
            if discount.min_order_amount is not None else None
        ),
        "start_date": discount.start_date.isoformat() if discount.start_date else None,
        "end_date": discount.end_date.isoformat() if discount.end_date else None,
        "is_active": discount.is_active,
        "is_delete": discount.is_delete,
        "is_valid": bool(
            discount.is_active
            and not discount.is_delete
            and discount.start_date <= now <= discount.end_date
        ),
    }


@receiver(post_save, sender=Discount)
def discount_saved(sender, instance, created, raw=False, **kwargs):
    if raw or created:  # a brand-new coupon cannot be on any cart yet
        return
    try:
        from apps.cart.models import Cart
        from apps.notifications.live_events import user_group

        user_ids = set(
            Cart.objects.filter(coupon=instance, user__isnull=False)
            .values_list("user_id", flat=True)
        )
        if not user_ids:
            return
        payload = coupon_payload(instance)
        for user_id in user_ids:
            push(user_group(user_id), "coupon_update", payload)
    except Exception:
        logger.exception("coupon live push failed for discount %s", getattr(instance, "id", None))


# ------------------------------------------------------------------
# Badges depend on reviews ("Top Rated") and orders ("Best Seller",
# "Trending", "Popular"), so tell open pages when those change.
# ------------------------------------------------------------------
# ------------------------------------------------------------------
# NEW (Bug 11): reviews live on BOTH sides.
#
#   review_update {review_id, product_id, store_id, status, action}
#     action = created | updated | moderated | deleted
#   sent to
#     * the store's admins  (live_admin_store_<id>)  -> a new / edited review
#       shows in the admin Reviews list without a refresh
#     * the review's author (live_user_<id>)          -> their review status
#       (pending -> approved / rejected) changes live
#     * everyone (live_public) - but only when it matters to the public
#       page (the review is / was approved), never for a fresh pending one.
#   The payload has no review text; the frontend just refetches its list.
# ------------------------------------------------------------------
def broadcast_review(review, action):
    try:
        store_id = (
            Product.objects.filter(pk=review.product_id)
            .values_list("store_id", flat=True)
            .first()
        )
        data = {
            "review_id": review.id,
            "product_id": review.product_id,
            "store_id": store_id,
            "status": review.status,
            "action": action,
        }
        if store_id:
            push(admin_store_group(store_id), "review_update", data)
        if review.user_id:
            push(user_group(review.user_id), "review_update", data)
        if review.status == "approved" or action != "created":
            push(PUBLIC_GROUP, "review_update", data)
    except Exception:
        logger.exception("review live push failed for review %s", getattr(review, "id", None))


@receiver(post_save, sender="products.Review")
def review_saved(sender, instance, created, raw=False, update_fields=None, **kwargs):
    if raw:
        return
    broadcast_product_detail(instance.product_id)
    if created:
        action = "created"
    elif update_fields is not None and set(update_fields) <= {"status", "updated_at"}:
        action = "moderated"
    else:
        action = "updated"
    broadcast_review(instance, action)


@receiver(post_delete, sender="products.Review")
def review_deleted(sender, instance, raw=False, **kwargs):
    if raw:
        return
    broadcast_product_detail(instance.product_id)
    broadcast_review(instance, "deleted")


@receiver(post_save, sender="orders.Order")
def order_changes_badges(sender, instance, created, raw=False, update_fields=None, **kwargs):
    # A new order is not paid yet; only later status changes count.
    if raw or created:
        return
    if update_fields is not None and "status" not in update_fields:
        return
    try:
        product_ids = set(
            instance.items.exclude(product_id=None).values_list("product_id", flat=True)
        )
        for product_id in product_ids:
            broadcast_product_detail(product_id, instance.store_id)
    except Exception:
        logger.exception("badge live push failed for order %s", instance.pk)
