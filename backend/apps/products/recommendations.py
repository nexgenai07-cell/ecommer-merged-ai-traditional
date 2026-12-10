# PATH: apps/products/recommendations.py
#
# NEW (Dec 2026 - Bug 14): "You May Also Like" suggestions.
#
# Pehle sirf SAME category ke products aate the, isliye jis category mein
# sirf ek product ho wahan list khali aati thi, aur cross-sell (mobile ->
# cover, dress -> shoes) mumkin hi nahi tha.
#
# Ab suggestions 3 sources se fill hote hain (order mein):
#   1. RELATED categories (Category.related_categories - admin set karta hai,
#      jaise Mobile -> Covers, Dress -> Shoes). Limit ka aadha hissa tak.
#   2. SAME category ke baqi products.
#   3. Agar ab bhi limit poori na ho (ya related categories set hi na hon):
#      same store ke best sellers / newest products - list kabhi khali nahi.
#
# Har source ke andar ordering: in-stock pehle, phir best sellers, phir newest.
# Jo products source (cart / detail page) mein hain wo kabhi suggest nahi hote.

from django.db.models import Case, F, IntegerField, Value, When

from apps.categories.models import Category


def get_recommended_products(base_qs, source_products, limit):
    """
    base_qs         : annotate_card_stats() wali active Product queryset
                      (ProductViewSet.get_queryset() se).
    source_products : list/queryset of Product (cart items ya detail page ka
                      product).
    limit           : kitne products chahiye.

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

    # Admin ne in categories ko "related" mark kiya hai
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

    # 3) Related categories se bachi hui jagah bharo
    related_extra = []
    if related_cat_ids:
        related_extra = pick(
            base.filter(category_id__in=related_cat_ids),
            limit - len(related_first) - len(same),
        )

    # 4) Fallback: store ke best sellers / newest
    fallback = pick(base, limit - len(related_first) - len(same) - len(related_extra))

    return same + related_first + related_extra + fallback