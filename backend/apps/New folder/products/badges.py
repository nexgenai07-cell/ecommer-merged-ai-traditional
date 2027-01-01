# PATH: apps/products/badges.py
#
# Storefront badges ("Best Seller", "Trending", "New Arrival" ...), worked
# out from real data on every request, so nothing has to be updated by hand
# and no badge goes stale.
#
# The list is ordered by importance; the first one is the main badge.
# Thresholds can be changed in settings.py, e.g.
#     PRODUCT_BADGE_RULES = {"new_days": 30}

from datetime import timedelta

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

DEFAULT_RULES = {
    "new_days": 14,           # "New Arrival" for this many days
    "trending_days": 7,       # "Trending": at least trending_units sold
    "trending_units": 5,      #             in the last trending_days
    "best_seller_top": 10,    # "Best Seller": among the store's top N ...
    "best_seller_units": 20,  #                with at least this many sold
    "popular_units": 10,      # "Popular": total units sold
    "top_rated_rating": 4.5,  # "Top Rated": average rating ...
    "top_rated_reviews": 3,   #              from at least this many reviews
    "max_badges": 3,
}


def _paid_items():
    from apps.orders.models import Order, OrderItem

    return OrderItem.objects.filter(order__status__in=Order.REVENUE_STATUSES)


def _best_seller_ids(store_id, rules, cache):
    key = ("best", store_id)
    if key not in cache:
        rows = (
        _paid_items()
            .filter(product__store_id=store_id, product__is_delete=False,
                    product__is_active=True)
            .values("product_id")
            .annotate(sold=Sum("quantity"))
            .order_by("-sold", "product_id")[: rules["best_seller_top"]]
        )
        cache[key] = {row["product_id"] for row in rows}
    return cache[key]


def _recent_sold(rules, now, cache):
    """{product_id: units sold in the last trending_days}, one query."""
    if "recent" not in cache:
        rows = (
            _paid_items()
            .filter(order__created_at__gte=now - timedelta(days=rules["trending_days"]))
            .values("product_id")
            .annotate(sold=Sum("quantity"))
        )
        cache["recent"] = {row["product_id"]: row["sold"] for row in rows}
    return cache["recent"]


def get_product_badges(product, *, quote, total_sold, average_rating, review_count, cache):
    """
    Returns [{"type": ..., "label": ...}, ...], most important first.
    `cache` is a dict shared by one response (the serializer context), so a
    page of cards costs two queries in total, not two per card.
    """
    rules = {**DEFAULT_RULES, **getattr(settings, "PRODUCT_BADGE_RULES", {})}
    now = timezone.now()
    available = product.total_stock - product.reserved_stock

    # Nothing else matters for a product that cannot be bought.
    if available <= 0:
        return [{"type": "sold_out", "label": "Sold Out"}]

    badges = []

    def add(badge_type, label):
        badges.append({"type": badge_type, "label": label})

    # Typed by the admin, e.g. "Try Now" / "Editor's Choice".
    if product.custom_badge:
        add("custom", product.custom_badge)

    if quote.sale is not None:
        add("sale", quote.sale.name)

    if available <= product.low_stock_threshold:
        add("low_stock", f"Only {available} Left")

    best_seller = (
        total_sold >= rules["best_seller_units"]
        and product.pk in _best_seller_ids(product.store_id, rules, cache)
    )
    if best_seller:
        add("best_seller", "Best Seller")

    recent_sold = _recent_sold(rules, now, cache).get(product.pk, 0)
    if recent_sold >= rules["trending_units"]:
        add("trending", "Trending")

    released = product.publish_at or product.created_at
    if released >= now - timedelta(days=rules["new_days"]):
        add("new_arrival", "New Arrival")

    if (
        review_count >= rules["top_rated_reviews"]
        and average_rating >= rules["top_rated_rating"]
    ):
        add("top_rated", "Top Rated")

    if not best_seller and total_sold >= rules["popular_units"]:
        add("popular", "Popular")

    return badges[: rules["max_badges"]]
