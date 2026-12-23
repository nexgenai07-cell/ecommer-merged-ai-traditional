# PATH: apps/products/search.py
"""
Typo-tolerant product search on product name + category name.

Used by /products/search/, /products/suggestions/ and /products/low-stock/.

Uses edit distance where a swap of two neighbouring letters counts as ONE
mistake ("sheos" -> "shoes"). Trigram similarity scores such swaps too low.
Works on any database: no extension and no migration needed.
"""
import re

from django.db.models import Case, IntegerField, Q, Value, When
from rest_framework import filters

MIN_FUZZY_LENGTH = 3


def _words(text):
    return re.findall(r"\w+", (text or "").casefold())


def edit_distance(a, b):
    """Missing / extra / wrong / swapped letter each cost 1."""
    before_prev, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], before_prev[j - 2] + 1)
        before_prev, prev = prev, cur
    return prev[-1]


def _word_distance(term, words):
    """0 = found as typed, 1 or 2 = typos, None = no match."""
    if any(term in word for word in words):
        return 0
    if len(term) < MIN_FUZZY_LENGTH:
        return None
    allowed = 2 if len(term) >= 8 else 1
    best = None
    for word in words:
        if len(word) < MIN_FUZZY_LENGTH or abs(len(word) - len(term)) > allowed:
            continue
        # 3-letter terms: a wrong letter would match unrelated words
        # ("cat" / "car"), so only swapped, missing or extra letters count.
        if len(term) == 3 and len(word) == 3 and sorted(term) != sorted(word):
            continue
        distance = edit_distance(term, word)
        # Plural typed, singular stored: "sheos" should also find "Shoe".
        if len(term) >= 4 and term.endswith("s"):
            distance = min(distance, edit_distance(term, word + "s"))
        if distance <= allowed and (best is None or distance < best):
            best = distance
    return best


def fuzzy_score(q, name, category_name):
    """Total typos needed for every word of q to match, or None."""
    if len(q.strip()) < MIN_FUZZY_LENGTH:
        return None
    terms = _words(q)
    words = _words(name) + _words(category_name)
    if not terms:
        return None
    total = 0
    for term in terms:
        distance = _word_distance(term, words)
        if distance is None:
            return None
        total += distance
    return total


def apply_product_search(queryset, q):
    """
    Filters the queryset by q and annotates _match_rank:
    0 name starts with q, 1 name contains q, 2 category contains q,
    3 and above fuzzy (fewer typos first).
    """
    exact = Q(name__icontains=q) | Q(category__name__icontains=q)

    by_score = {}
    if len(q) >= MIN_FUZZY_LENGTH:
        rows = queryset.exclude(exact).values_list("pk", "name", "category__name")
        for pk, name, category_name in rows.iterator():
            score = fuzzy_score(q, name, category_name)
            if score is not None:
                by_score.setdefault(score, []).append(pk)

    fuzzy_ids = [pk for ids in by_score.values() for pk in ids]

    return queryset.filter(exact | Q(pk__in=fuzzy_ids)).annotate(
        _match_rank=Case(
            When(name__istartswith=q, then=Value(0)),
            When(name__icontains=q, then=Value(1)),
            When(category__name__icontains=q, then=Value(2)),
            *[
                When(pk__in=ids, then=Value(3 + score))
                for score, ids in by_score.items()
            ],
            default=Value(2),
            output_field=IntegerField(),
        )
    )


class FuzzySearchFilter(filters.SearchFilter):
    """For GET /products/?search=. Keeps DRF's own matches (name,
    description) and adds typo matches on name + category name."""

    def filter_queryset(self, request, queryset, view):
        exact = super().filter_queryset(request, queryset, view)
        term = request.query_params.get(self.search_param, "").strip()
        if len(term) < MIN_FUZZY_LENGTH:
            return exact
        fuzzy = apply_product_search(queryset, term)
        return queryset.filter(
            Q(pk__in=exact.values("pk")) | Q(pk__in=fuzzy.values("pk"))
        )
