# PATH: apps/ai/multi_agent/full_list.py
"""
Admin: orders ki POORI list aik sath (saare pages), bina model. "baqi dikhao" par wo jo abhi nahi dikhaye.
"""
import re

from .tool_runner import run_tool

_STATUS = (
    ("pending_payment", r"pending([\s_-]*payment)?"), ("confirmed", r"confirmed"), ("processing", r"processing"),
    ("shipped", r"shipped"), ("out_for_delivery", r"out[\s_-]*for[\s_-]*delivery"), ("delivered", r"delivered"),
    ("cancelled", r"cancell?ed"),
)
# status ka lafz likha ho par "order" na likha ho to ye cheezein kisi aur list ki hain
_NOT_ORDERS = re.compile(r"product|item|return|complain|refund|review|discount|categor|customer", re.I)
_ORDERS = re.compile(r"\borders\b|\borders?\b.*\b(dikha\w*|show|list)\b|\b(dikha\w*|show|list|sar[aie]|saar[aie]|all)\b.*\borders?\b", re.I)
_MORE = re.compile(r"\b(baqi|baki|remaining|next|agl[aei]|reh\s*g\w+|rehte)\b", re.I)
# ye sawal is list ke nahi: aik order, report, ginti ya badlav
_OTHER = re.compile(r"ORD-|\b(report|revenue|profit|sales?|count|kitne|kitni|total|return\w*|complain\w*|customers?|"
                    r"approve|reject|update|change|delete|remove|mark|kar\s*do|today|aaj|kal|month|week|mahin\w*|haft\w*)\b|\d{4}-\d{2}", re.I)


def _statuses(text):
    """Message mein likhe saare status, usi tarteeb mein."""
    found = []
    for status, pattern in _STATUS:
        match = re.search(rf"\b({pattern})\b", text, re.I)
        if match:
            found.append((match.start(), status))
    return [status for _, status in sorted(found)]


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
    history = chat_history or []
    asked = next((str(m.content) for m in reversed(history)
                  if m.type != "ai" and re.search(r"\borders?\b", str(m.content), re.I)), "")
    last = next((str(m.content) for m in reversed(history) if m.type == "ai"), "")
    statuses, shown = _statuses(text), set()
    # "shipped wale dikhao aur delivered wale bhi": orders ki baat chal rahi ho
    follow = bool(statuses and (asked or "ORD-" in last) and not _NOT_ORDERS.search(text)
                  and not re.search(r"\bpayments?\b", text, re.I))
    if _MORE.search(text):
        shown = set(re.findall(r"ORD-\d{4}-\d+", last))
        if not shown or re.search(r"product|item|customer", text, re.I):
            return None
        statuses = statuses or _statuses(asked)
    elif not (_ORDERS.search(text) or follow):
        return None

    chips = ["View sales report", "Check low stock", "Pending payments"]
    blocks = []
    for status in statuses or [""]:
        rows = _fetch(status, user)
        if status:      # sirf wahi status jo maanga gaya
            rows = [r for r in rows if str(r.get("status") or status).lower() == status]
        left = [r for r in rows if r.get("order_number") not in shown]
        label = f"{status} " if status else ""
        if not left:
            blocks.append(f"Koi {label}order {'baqi ' if shown else ''}nahi hai (total {len(rows)}).")
            continue
        head = (f"Baqi {len(left)} {label}orders (total {len(rows)}):" if shown
                else f"Total {len(rows)} {label}orders:")
        blocks.append(f"{head}\n\n{table(left)}")
    return "\n\n".join(blocks), None, chips


def mine(message, user):
    """Login customer ke apne orders, maange gaye status ke mutabiq. (text, [], []) ya None."""
    text = message or ""
    statuses = _statuses(text)
    if (not statuses or user is None or not user.is_authenticated or getattr(user, "role", None) != "customer"
            or not re.search(r"\borders\b|\borders?\b.*\b(dikha\w*|show|list)\b|\b(dikha\w*|show|list)\b.*\borders?\b", text, re.I)
            or re.search(r"ORD-|\b(kar|karo|kardo|krdo|kr\s*do|kaise|how|policy)\b", text, re.I)):
        return None
    data = run_tool("list_my_orders", {}, user=user).get("data")
    rows = data.get("results", []) if isinstance(data, dict) else (data or [])
    blocks = []
    for status in statuses:
        found = [r for r in rows if str(r.get("status")).lower() == status]
        if not found:
            blocks.append(f"Aap ka koi {status} order nahi mila.")
            continue
        lines = ["| Order | Total | Status |", "|---|---|---|"]
        lines += [f"| {r.get('order_number')} | Rs {r.get('total_amount') or r.get('total')} | {status} |" for r in found]
        blocks.append(f"Aap ke {len(found)} {status} orders:\n\n" + "\n".join(lines))
    if isinstance(data, dict) and data.get("next"):
        blocks.append("Ye aap ke recent orders mein se hain. Purane orders My Orders page par dekhein.")
    return "\n\n".join(blocks), [], []
