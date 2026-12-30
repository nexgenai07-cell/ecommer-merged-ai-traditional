# PATH: apps/ai/multi_agent/pages.py
"""
Lists ke SAARE pages aik sath, aur admin ki customers / complaints / returns / discounts
ki poori table code se (bina model), taake list beech mein na kate.
"""
import logging
import re
from urllib.parse import parse_qsl, urlsplit

from .tool_runner import ToolError, run_tool

logger = logging.getLogger("ai.multi_agent")

MAX_PAGES = 100
_KEYS = ("results", "customers", "returns", "complaints", "discounts", "reviews")


def _unwrap(data):
    while isinstance(data, dict) and isinstance(data.get("data"), (dict, list)):
        data = data["data"]
    return data


def _ident(row):
    if isinstance(row, dict):
        return str(row.get("id") or row.get("order_number") or row)
    return str(row)


def rest(first, again=None):
    """Pehle page ke jawab mein baqi pages jod kar usi shakal mein wapas deta hai."""
    key = next((k for k in _KEYS if isinstance(first, dict) and isinstance(first.get(k), list)), None)
    if not key:
        return first
    rows, seen = list(first[key]), {_ident(r) for r in first[key]}
    total = first.get("count") or first.get("total") or 0
    data = first
    for page in range(2, MAX_PAGES + 1):
        link = data.get("next")
        if not link and not (isinstance(total, int) and total > len(rows)):
            break
        try:
            if isinstance(link, str) and "/api/v1/" in link:
                from .direct_api import call

                url = urlsplit(link.split("/api/v1/", 1)[1])
                data = _unwrap(call("GET", url.path, again[0], params=dict(parse_qsl(url.query))))
            else:
                data = _unwrap(run_tool(again[1], again[2](page), user=again[0]).get("data"))
        except Exception as exc:
            logger.warning("[multi_agent] page %s fail: %s", page, exc)
            break
        batch = data.get(key) if isinstance(data, dict) else None
        new = [r for r in batch or [] if _ident(r) not in seen]
        if not new:
            break
        rows += new
        seen.update(_ident(r) for r in new)
    return {**first, key: rows, "next": None}


def get(tool, args, user):
    """run_tool jaisa, magar list ho to saare pages. Sirf data wapas."""
    def page_args(page):
        if "params" in args:
            return {**args, "params": {**args["params"], "page": page}}
        return {**args, "page": page}

    return rest(_unwrap(run_tool(tool, args, user=user).get("data")), (user, tool, page_args))


# ---------------------------------------------------------------- poori tables
_NAME = ("customer_name", "customer", "user_name", "user")
_LISTS = (
    (r"cus?to?m\w*", "customers", "list_admin_customers", (
        ("Naam", ("name", "full_name", "customer_name", "username")), ("Email", ("email",)),
        ("Phone", ("phone", "phone_number", "mobile")),
        ("Orders", ("total_orders", "order_count", "orders_count")),
        ("Total spent (Rs)", ("total_spent", "total_spend", "lifetime_value")))),
    (r"complain\w*", "complaints", "list_complaints", (
        ("Complaint No.", ("id",)), ("Customer", _NAME), ("Type", ("type", "complaint_type", "category")),
        ("Message", ("message", "description", "subject")), ("Status", ("status",)), ("Priority", ("priority",)))),
    (r"returns?", "returns", "list_returns", (
        ("Return #", ("id",)), ("Order", ("order_number", "order")), ("Customer", _NAME),
        ("Status", ("status",)), ("Refund (Rs)", ("refund_amount", "refund")), ("Wajah", ("reason",)))),
    (r"discounts?|coupons?", "discounts", "list_discounts", (
        ("Code", ("code",)), ("Type", ("type", "discount_type")), ("Value", ("value", "discount_value")),
        ("Active", ("is_active", "status")), ("Start", ("start_date",)), ("End", ("end_date",)))),
)
_FILLER = set("mje mjhe mujhe me sari sare saare sary saray sara sab all total list ki ka ke k details detail do dein "
              "dikhao dikha dikhado batao btao show the of give or aur and b bhi wale baqi baki remaining next "
              "please plz my mere meray hamare store".split())


def _cell(row, keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, dict):
            value = next((value[k] for k in ("name", "full_name", "order_number", "email") if value.get(k)), None)
        if isinstance(value, bool):
            return "haan" if value else "nahi"
        if value not in (None, ""):
            return str(value).replace("|", "/").replace("\r", " ").replace("\n", " ")
    return "-"


def handle(text, user):
    """(text, None, suggestions) ya None. Sirf seedhi "... dikhao" wali list; filter wale sawal agent ke."""
    words = re.findall(r"[a-z]+", (text or "").lower())
    if not words or re.search(r"\d|ORD-", text, re.I):
        return None
    wanted, other = [], []
    for word in words:
        found = next((item for item in _LISTS if re.fullmatch(item[0], word)), None)
        if found:
            if found not in wanted:
                wanted.append(found)
        elif word not in _FILLER:
            other.append(word)
    if not wanted or other:
        return None
    blocks = []
    for _, label, tool, columns in wanted:
        try:
            data = get(tool, {}, user)
        except ToolError as exc:
            logger.warning("[multi_agent] %s fail: %s", tool, exc)
            return None
        rows = data if isinstance(data, list) else next(
            (data[k] for k in _KEYS if isinstance(data, dict) and isinstance(data.get(k), list)), None)
        if rows is None:
            return None
        if not rows:
            blocks.append(f"Abhi koi {label} nahi hain.")
            continue
        cells = [[_cell(r, keys) for _, keys in columns] for r in rows]
        # jo column API deti hi nahi wo na dikhayein
        keep = [i for i in range(len(columns)) if any(line[i] != "-" for line in cells)]
        if len(keep) < 2:
            return None
        lines = ["| " + " | ".join(columns[i][0] for i in keep) + " |", "|" + "---|" * len(keep)]
        lines += ["| " + " | ".join(line[i] for i in keep) + " |" for line in cells]
        blocks.append(f"Total {len(rows)} {label} hain:\n\n" + "\n".join(lines))
    return "\n\n".join(blocks), None, ["View sales report", "Check low stock", "Pending payments"]