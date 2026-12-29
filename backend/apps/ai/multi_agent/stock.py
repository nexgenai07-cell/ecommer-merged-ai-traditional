# PATH: apps/ai/multi_agent/stock.py
"""Chat ke product card ke liye stock: True / False, ya None agar API ne bataya hi nahi."""


def in_stock(product):
    if product.get("in_stock") is not None:
        return bool(product["in_stock"])
    for key in ("available_stock", "total_stock", "stock"):
        if product.get(key) is not None:
            try:
                return float(product[key]) > 0
            except (TypeError, ValueError):
                return None
    variants = [v for v in (product.get("variants") or []) if isinstance(v, dict)]
    known = [v["available_stock"] for v in variants if v.get("available_stock") is not None]
    if known and len(known) == len(variants):
        return any(float(n) > 0 for n in known)
    return None
