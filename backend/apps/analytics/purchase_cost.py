# PATH: apps/analytics/purchase_cost.py
#
# NEW (Dec 2026 - Profit Report "Total Cost" = cost of the stock BOUGHT).
#
# Before: Total Cost = purchase_price x units SOLD (COGS). Buying 50 pieces
# and selling 10 showed the cost of only 10 pieces, and with no sales in the
# selected range it showed Rs. 0.
#
# Now: Total Cost = purchase_price x units PURCHASED. It never goes down when
# stock is sold:
#     buy 50 @ Rs.100  ->  Total Cost Rs.5,000 (stays Rs.5,000 after 10 sales)
#     restock +20      ->  Total Cost Rs.7,000
#
# "Units purchased" is rebuilt from the data that already exists, so nothing
# new has to be stored or migrated:
#
#   units purchased = current total_stock
#                     - sum of every stock change that is NOT a purchase
#
# Stock changes that ARE a purchase: positive manual adjustments with reason
# restock / correction / other (and a new variant's "Initial stock" restock).
# Everything else is not a purchase: orders confirmed (-), cancelled / returned
# stock coming back (+), damaged / negative corrections (-; damaged units were
# still paid for, so they stay in the cost).
# The starting stock a product was created with is not logged as a movement,
# but it falls out of the same formula.
#
# A purchase is dated: product / variant creation date for the starting stock,
# the movement's date for each restock - so the date filter and the per-period
# chart show the cost in the period the stock was bought.
#
# Products with variants use their variants' stock; products without variants
# use their own. Each variant is costed at its own purchase_price (the
# product's is used only for an old variant that has none yet). Stock with
# no purchase_price at all is left out.

import datetime as dt
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from apps.products.models import Product, ProductVariant, StockMovement

PURCHASE_REASONS = ("restock", "correction", "other")


def _to_date(value):
    if not value:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def bucket_start(day, period):
    """Same buckets as TruncDate / TruncWeek (Monday) / TruncMonth / TruncYear."""
    if period == "yearly":
        return day.replace(month=1, day=1)
    if period == "monthly":
        return day.replace(day=1)
    if period == "weekly":
        return day - dt.timedelta(days=day.weekday())
    return day


def _local_date(value):
    if isinstance(value, dt.datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        return value.date()
    return value


def purchased_stock_cost(start_date, end_date, period="daily"):
    """
    Returns {"total_cost": Decimal, "units": int, "by_bucket": {date: {"cost", "units"}}}
    for purchases made between start_date and end_date (strings or dates, both
    optional). by_bucket is keyed by the period's bucket start date.
    """
    start = _to_date(start_date)
    end = _to_date(end_date)

    products = {
        p["id"]: p
        for p in Product.objects.values(
            "id", "purchase_price", "total_stock", "created_at"
        )
    }
    result = {"total_cost": Decimal("0.00"), "units": 0, "by_bucket": {}}
    if not products:
        return result

    variants = list(
        ProductVariant.objects.values(
            "id", "product_id", "purchase_price", "total_stock", "created_at"
        )
    )
    variant_product_ids = {v["product_id"] for v in variants}
    variant_costs = {v["id"]: v["purchase_price"] for v in variants}

    # Sum of ALL stock changes per (product, variant). Initial stock is
    # whatever is left of the current stock after removing them.
    delta_sum = {
        (row["product_id"], row["variant_id"]): row["total"] or 0
        for row in StockMovement.objects.filter(product_id__in=products.keys())
        .values("product_id", "variant_id")
        .annotate(total=Sum("delta"))
    }

    events = []  # (unit_cost, date, units)

    def add(product_id, variant_id, when, units):
        day = _local_date(when)
        unit_cost = variant_costs.get(variant_id)
        if unit_cost is None:
            unit_cost = products[product_id]["purchase_price"]
        if units <= 0 or day is None or unit_cost is None:
            return
        events.append((unit_cost, day, units))

    # Starting stock.
    for pid, p in products.items():
        if pid in variant_product_ids:
            continue
        initial = p["total_stock"] - delta_sum.get((pid, None), 0)
        add(pid, None, p["created_at"], max(initial, 0))
    for v in variants:
        initial = v["total_stock"] - delta_sum.get((v["product_id"], v["id"]), 0)
        add(v["product_id"], v["id"], v["created_at"], max(initial, 0))

    # Restocks and other positive manual additions.
    for m in StockMovement.objects.filter(
        product_id__in=products.keys(),
        delta__gt=0,
        reason__in=PURCHASE_REASONS,
    ).values("product_id", "variant_id", "delta", "created_at"):
        has_variants = m["product_id"] in variant_product_ids
        # Variant products are counted from their variants' own movements,
        # plain products from their own (variant-less) movements.
        if has_variants != (m["variant_id"] is not None):
            continue
        add(m["product_id"], m["variant_id"], m["created_at"], m["delta"])

    for unit_cost, day, units in events:
        if start and day < start:
            continue
        if end and day > end:
            continue
        cost = (unit_cost * units).quantize(Decimal("0.01"))
        bucket = result["by_bucket"].setdefault(
            bucket_start(day, period), {"cost": Decimal("0.00"), "units": 0}
        )
        bucket["cost"] += cost
        bucket["units"] += units
        result["total_cost"] += cost
        result["units"] += units

    return result
