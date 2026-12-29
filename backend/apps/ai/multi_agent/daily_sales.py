# PATH: apps/ai/multi_agent/daily_sales.py
"""Admin: "har din kya kya sell hua" -> table, seedha database se (bina model)."""
import re
from datetime import timedelta

from django.db.models import Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

_DAY = re.compile(r"har\s+(din|roz)|daily|day[\s-]*(wise|by)|date[\s-]*wise|per\s+day|with\s+dates", re.I)
_ITEMS = re.compile(r"\b(items?|products?|sold|sell|bik\w*|bech\w*)\b", re.I)
DAYS = 30


def table(rows):
    """[(date, product, qty)] -> markdown table."""
    lines = ["| Date | Product | Qty sold |", "|---|---|---|"]
    for day, name, qty in rows:
        lines.append(f"| {day} | {str(name).replace('|', '/')} | {qty} |")
    return "\n".join(lines)


def handle(message):
    if not (_DAY.search(message or "") and _ITEMS.search(message or "")):
        return None
    from apps.orders.models import OrderItem
    since = timezone.localdate() - timedelta(days=DAYS)
    data = (OrderItem.objects
            .exclude(order__status="cancelled")
            .filter(order__created_at__date__gte=since)
            .annotate(day=TruncDate("order__created_at"))
            .values("day", "product_name")
            .annotate(qty=Sum("quantity"))
            .order_by("day", "-qty"))
    rows = [(r["day"], r["product_name"], r["qty"]) for r in data]
    if not rows:
        return f"Pichle {DAYS} din mein koi item sell nahi hua.", None, []
    return (f"Pichle {DAYS} din ki daily sales (cancelled orders shamil nahi):\n\n{table(rows)}",
            None, ["View sales report", "Check low stock"])
