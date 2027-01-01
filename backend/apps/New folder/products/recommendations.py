# PATH: apps/products/recommendations.py
#
# NEW (Dec 2026 - Bug 14): "You May Also Like" suggestions.
#
# Before this, only products of the SAME category were suggested, so a
# category with a single product gave an empty list, and cross-sell
# (mobile -> cover, dress -> shoes) was not possible at all.
#
# Suggestions are now filled from these sources, in order:
#   1. RELATED categories (Category.related_categories - chosen by the admin,
#      e.g. Mobile -> Covers, Dress -> Shoes), up to half of the limit.
#   2. The remaining products of the SAME category.
#   3. If the limit is still not reached (or no related categories are set):
#      the same store's best sellers / newest products - never an empty list.
#
# Inside every source the order is: in stock first, then best sellers, then
# newest. Products that are already the source (cart / detail page) are never
# suggested.

from django.db.models import Case, F, IntegerField, Value, When

from apps.categories.models import Category


def get_recommended_products(base_qs, source_products, limit):
    """
    base_qs         : active Product queryset with annotate_card_stats()
                      applied (from ProductViewSet.get_queryset()).
    source_products : list/queryset of Product (the cart items or the
                      product on the detail page).
    limit           : how many products to return.

    Returns a plain list of Product objects (max `limit`).
    """
    source_products = list(source_products)
    source_ids = {p.pk for p in source_products}
    category_ids = {p.category_id for p in source_products if p.category_id}
    store_ids = {p.store_id for p in source_products}

    base = base_qs.filter(is_active=True, is_delete=False)
    if store_ids:
        base = base.filter(store_id__in=store_ids)

    base = base.annotate(
        _out_of_stock=Case(
            When(total_stock__gt=F("reserved_stock"), then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    ).order_by("_out_of_stock", "-_card_total_sold", "-created_at")

    # Categories the admin marked as "related"
    related_cat_ids = set()
    if category_ids:
        related_cat_ids = set(
            Category.objects.filter(
                related_from__in=category_ids,
                is_active=True,
                is_delete=False,
            ).values_list("pk", flat=True)
        ) - category_ids

    picked_ids = set(source_ids)

    def pick(qs, n):
        if n <= 0:
            return []
        rows = list(qs.exclude(pk__in=picked_ids)[:n])
        picked_ids.update(p.pk for p in rows)
        return rows

    # 1) Cross-sell: related categories (aadha hissa tak)
    related_quota = limit // 2 if related_cat_ids else 0
    related_first = pick(base.filter(category_id__in=related_cat_ids), related_quota)

    # 2) Same category
    same = []
    if category_ids:
        same = pick(
            base.filter(category_id__in=category_ids),
            limit - len(related_first),
        )

    # 3) Fill the remaining room with more related-category products
    related_extra = []
    if related_cat_ids:
        related_extra = pick(
            base.filter(category_id__in=related_cat_ids),
            limit - len(related_first) - len(same),
        )

    # 4) Fallback: the store's best sellers / newest
    fallback = pick(base, limit - len(related_first) - len(same) - len(related_extra))

    return same + related_first + related_extra + fallback