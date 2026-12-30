# PATH: apps/ai/multi_agent/full_list.py
"""
Admin: orders ki POORI list aik sath (saare pages), bina model. "baqi dikhao" par wo jo abhi nahi dikhaye.
"""
import re

from .tool_runner import run_tool

_STATUS = ("cancelled", "pending", "confirmed", "processing", "shipped", "delivered")
_ORDERS = re.compile(r"\borders\b|\borders?\b.*\b(dikha\w*|show|list)\b|\b(dikha\w*|show|list|sar[aie]|saar[aie]|all)\b.*\borders?\b", re.I)
_MORE = re.compile(r"\b(baqi|baki|remaining|next|agl[aei]|reh\s*g\w+|rehte)\b", re.I)
# ye sawal is list ke nahi: aik order, report, ginti ya badlav
_OTHER = re.compile(r"ORD-|\b(report|revenue|profit|sales?|count|kitne|kitni|total|return\w*|complain\w*|customers?|"
                    r"approve|reject|update|change|delete|remove|mark|kar\s*do|today|aaj|kal|month|week|mahin\w*|haft\w*)\b|\d{4}-\d{2}", re.I)


def _status(text):
    return next((s for s in _STATUS if s in text.lower() or (s == "cancelled" and "canceled" in text.lower())), "")


def _fetch(status, user):
    rows, seen = [], set()
    for page in range(1, 101):
        params = {"page": page}
        if status:
            params["status"] = status
        data = run_tool("filter_admin_orders", {"params": params}, user=user).get("data")
        batch = data.get("results", []) if isinstance(data, dict) else (data or [])
        new = [r for r in batch if r.get("order_number") not in seen]
        rows += new
        seen.update(r.get("order_number") for r in new)
        if not new or not isinstance(data, dict) or not data.get("next"):
            break
    return rows


def _name(row):
    customer = row.get("customer")
    if isinstance(customer, dict):
        customer = customer.get("name") or customer.get("full_name")
    return row.get("customer_name") or customer or "-"


def table(rows):
    lines = ["| Order | Customer | Total | Status | Payment |", "|---|---|---|---|---|"]
    for r in rows:
        total = r.get("total_amount") or r.get("total")
        cells = [r.get("order_number"), _name(r), f"Rs {total}" if total is not None else "-",
                 r.get("status") or "-", r.get("payment_status") or "-"]
        lines.append("| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |")
    return "\n".join(lines)


def handle(message, chat_history, user):
    text = message or ""
    if _OTHER.search(text):
        return None
    shown = set()
    if _MORE.search(text):
        history = chat_history or []
        asked = next((str(m.content) for m in reversed(history)
                      if m.type != "ai" and re.search(r"\borders?\b", str(m.content), re.I)), "")
        last = next((str(m.content) for m in reversed(history) if m.type == "ai"), "")
        shown = set(re.findall(r"ORD-\d{4}-\d+", last))
        if not shown or (re.search(r"product|item|customer", text, re.I)):
            return None
        status = _status(text) or _status(asked)
    elif _ORDERS.search(text):
        status = _status(text)
    else:
        return None

    rows = _fetch(status, user)
    left = [r for r in rows if r.get("order_number") not in shown]
    label = f"{status} " if status else ""
    if not left:
        return f"Koi {label}order baqi nahi (total {len(rows)}).", None, ["View sales report"]
    head = (f"Baqi {len(left)} {label}orders (total {len(rows)}):" if shown
            else f"Total {len(rows)} {label}orders:")
    return f"{head}\n\n{table(left)}", None, ["View sales report", "Check low stock", "Pending payments"]
