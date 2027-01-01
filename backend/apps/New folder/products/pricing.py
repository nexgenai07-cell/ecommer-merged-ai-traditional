# PATH: apps/products/pricing.py
#
# Single source of truth for "what does this product cost right now".
# Product pages, the home page sale section, the cart and checkout must
# all use this file, so the price shown and the price charged never differ.
#
# Rules:
#   - A sale is live when is_active, not deleted and starts_at <= now < ends_at.
#   - Sales never stack: the one giving the lowest price wins
#     (tie -> higher priority).
#   - A fixed discount that is >= the price is ignored (never free / negative).
#   - Variants get the same discount on their own price.
#   - A coupon discounts only "eligible" lines: lines not on sale, or on a
#     sale with allow_coupons=True. Its minimum order amount is still
#     checked against the whole subtotal.
#
# `lines` below is always [(Quote, quantity), ...].

from decimal import Decimal, ROUND_HALF_UP
from typing import NamedTuple, Optional

from django.db.models import Case, DecimalField, F, Q, Value, When
from django.utils import timezone

from .models import Sale

CENT = Decimal("0.01")


class Quote(NamedTuple):
    regular: Decimal          # price without any sale
    final: Decimal            # price the customer pays
    sale: Optional[Sale]      # None when no sale applies

    @property
    def percent_off(self):
        if self.sale is None or self.regular <= 0:
            return 0
        off = (self.regular - self.final) / self.regular * 100
        return int(off.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def apply_discount(price, discount_type, value):
    if discount_type == "percent":
        off = price * value / Decimal("100")
    else:
        off = value
    final = (price - off).quantize(CENT, rounding=ROUND_HALF_UP)
    if final <= 0 or final >= price:
        return None
    return final


class PriceBook:
    """Loads the live sales once, then prices any number of products."""

    def __init__(self, now=None):
        self.now = now or timezone.now()
        self.sales = list(
            Sale.objects.filter(
                is_active=True,
                is_delete=False,
                starts_at__lte=self.now,
                ends_at__gt=self.now,
            )
            .prefetch_related("items", "categories")
            .order_by("-priority", "ends_at", "id")
        )
        self._items = {
            s.id: {i.product_id: i.discount_value for i in s.items.all()}
            for s in self.sales if s.scope == "products"
        }
        self._categories = {
            s.id: {c.id for c in s.categories.all() if c.is_active and not c.is_delete}
            for s in self.sales if s.scope == "categories"
        }

    def _value_for(self, sale, product):
        """Discount value of this sale for this product, None if not included."""
        if sale.store_id != product.store_id:
            return None
        if sale.scope == "all":
            return sale.discount_value
        if sale.scope == "categories":
            if product.category_id in self._categories[sale.id]:
                return sale.discount_value
            return None
        items = self._items[sale.id]
        if product.id not in items:
            return None
        own = items[product.id]
        return sale.discount_value if own is None else own

    def quote(self, product, variant=None, sale=None):
        """Best price for a product / variant. `sale` limits it to one sale."""
        regular = variant.price if variant is not None else product.price
        best_final, best_sale = regular, None
        for candidate in ([sale] if sale is not None else self.sales):
            value = self._value_for(candidate, product)
            if value is None:
                continue
            final = apply_discount(regular, candidate.discount_type, value)
            if final is not None and final < best_final:
                best_final, best_sale = final, candidate
        return Quote(regular, best_final, best_sale)

    def annotate_effective_price(self, queryset):
        """Adds effective_price (what the customer pays) so the database
        can filter and sort on it. Uses quote(), so it can never disagree
        with the price shown on the card."""
        by_price = {}
        if self.sales:
            on_sale = self.filter_products(queryset.model.objects.all()).only(
                "id", "price", "store_id", "category_id"
            )
            for product in on_sale:
                quote = self.quote(product)
                if quote.sale is not None:
                    by_price.setdefault(quote.final, []).append(product.id)

        money = DecimalField(max_digits=10, decimal_places=2)
        if not by_price:
            return queryset.annotate(effective_price=F("price"))
        return queryset.annotate(
            effective_price=Case(
                *[
                    When(pk__in=ids, then=Value(price, output_field=money))
                    for price, ids in by_price.items()
                ],
                default=F("price"),
                output_field=money,
            )
        )

    def filter_products(self, queryset, sales=None):
        """Narrows a Product queryset to products included in the live sales."""
        sales = self.sales if sales is None else sales
        condition = Q(pk__in=[])  # matches nothing
        for sale in sales:
            if sale.scope == "all":
                part = Q()
            elif sale.scope == "categories":
                part = Q(category_id__in=self._categories[sale.id])
            else:
                part = Q(pk__in=list(self._items[sale.id]))
            condition |= Q(store_id=sale.store_id) & part
        return queryset.filter(condition)


COUPON_NOT_ON_SALE = "This coupon cannot be used on sale items."


def lines_subtotal(lines):
    return sum((q.final * qty for q, qty in lines), Decimal("0"))


def coupon_eligible_subtotal(lines):
    return sum(
        (q.final * qty for q, qty in lines if q.sale is None or q.sale.allow_coupons),
        Decimal("0"),
    )


def coupon_discount(coupon, lines):
    if coupon is None:
        return Decimal("0")
    eligible = coupon_eligible_subtotal(lines)
    if coupon.type == "percent":
        amount = eligible * coupon.value / Decimal("100")
    else:
        amount = coupon.value
    return min(amount, eligible).quantize(CENT, rounding=ROUND_HALF_UP)


def coupon_lines_problem(coupon, lines):
    """Why this coupon does not fit these items, or None if it does.
    (Active / date checks stay where they already are.)"""
    if coupon.min_order_amount and lines_subtotal(lines) < coupon.min_order_amount:
        return (
            f"Minimum order amount of Rs. "
            f"{coupon.min_order_amount} required for this coupon."
        )
    if lines and coupon_eligible_subtotal(lines) <= 0:
        return COUPON_NOT_ON_SALE
    return None


def unit_price_for(product, variant=None):
    """One-off helper, e.g. CartItem.unit_price."""
    return PriceBook().quote(product, variant).final