# PATH: apps/ai/multi_agent/direct_api.py
"""
Jin cheezon ka MCP tool nahi, un ka jawab seedha API se (sirf GET, bina model).
Call usi user ke JWT se jati hai, is liye ijazat API hi check karti hai.
Sirf yahan likhe fields dikhte hain (token / secret / password kabhi nahi).

Naya endpoint jodna ho to ADMIN ya CUSTOMER list mein aik line add karein.
"""
import logging
import re

from rest_framework_simplejwt.tokens import AccessToken

from . import language
from .tool_runner import _load

logger = logging.getLogger("ai.multi_agent")

_CHANGE = re.compile(r"\b(add|create|bana\w*|delete|remove|hata\w*|update|change|badal\w*|edit|set|approve|reject|"
                     r"connect|publish|schedule|complete|mark|lagao|send|bhej\w*)\b", re.I)
_ACCOUNTS = (r"\b(qr|payment|easypaisa|jazz\s*cash|bank)\b.{0,20}\baccounts?\b|"
             r"\baccounts?\b.{0,20}\b(qr|easypaisa|jazz\s*cash|bank)\b")
_ACCOUNT_FIELDS = ("method_display", "title", "account_holder_name", "account_number", "bank_name", "iban",
                   "is_active")

# (naam, pattern, path, dikhane wale fields; None = saare mehfooz fields)
ADMIN = (
    ("Payment accounts", _ACCOUNTS, "admin/payments/accounts/", _ACCOUNT_FIELDS),
    ("Social accounts", r"\b(social|instagram|facebook|insta)\b.{0,15}\baccounts?\b", "social/accounts/",
     ("platform", "account_name", "is_active", "token_expiry")),
    ("Social posts", r"\b(social|instagram|facebook|insta)\b.{0,10}\bposts?\b", "social/posts/",
     ("id", "platform", "status", "caption", "scheduled_at", "published_at")),
    ("Audit logs", r"\baudit\b|\bactivity\s*logs?\b", "admin/audit-logs/",
     ("created_at", "user_name", "action", "entity", "entity_name", "source")),
    ("Pending refunds", r"\brefunds?\b", "admin/orders/refunds/pending/",
     ("order_number", "amount", "payment_method", "customer_name", "customer_phone")),
    ("Sale campaigns", r"\bcampaigns?\b", "products/sales/",
     ("id", "name", "discount_type", "discount_value", "status", "starts_at", "ends_at")),
    ("Store setup", r"\bonboarding\b|\bstore\s+setup\b", "stores/me/onboarding/", None),
)
CUSTOMER = (
    ("Payment accounts", _ACCOUNTS + r"|\b(easypaisa|jazz\s*cash)\b.{0,20}\b(number|details?)\b",
     "payments/accounts/", _ACCOUNT_FIELDS[:-1]),
    ("Aap ke orders ki ginti",
     r"\b(kitn\w*|total|how\s+many|count)\b.{0,20}\borders?\b|\border\s+(stats|status\s+counts?)\b",
     "orders/status-counts/", None),
)
_SECRET_KEY = re.compile(r"token$|secret|password|otp|session|_url$|^url$|image|hash", re.I)
_PAGE_ROWS = 50


def _get(path, user, params=None):
    _, token_override = _load()
    from common.api_client import client
    ctx = token_override.set(str(AccessToken.for_user(user)))
    try:
        data = client.request("GET", path, params=params)
    finally:
        token_override.reset(ctx)
    data = data.get("data") if isinstance(data, dict) and "status_code" in data else data
    # kuch endpoints {"success":..., "data": {...}} dete hain
    if isinstance(data, dict) and isinstance(data.get("data"), (dict, list)):
        data = data["data"]
    return data


def _pairs(row, fields):
    keys = fields or [k for k in row if not _SECRET_KEY.search(k)]
    out = []
    for key in keys:
        value = row.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, bool):
            value = "haan" if value else "nahi"
        elif isinstance(value, dict):
            value = "; ".join(_pairs(value, None))
        elif isinstance(value, list):
            value = len(value)
        label = "active" if key == "is_active" else key.replace("_display", "").replace("_", " ")
        out.append(f"{label}: {value}")
    return out


def _rows(data):
    """(rows, total) ya (None, None) agar jawab list nahi."""
    if isinstance(data, list):
        return data, len(data)
    if isinstance(data, dict):
        for key in ("results", "accounts"):
            if isinstance(data.get(key), list):
                return data[key], data.get("count", len(data[key]))
    return None, None


def handle(text, user, admin=False, session_key=""):
    """(text, None, suggestions) ya None."""
    text = text or ""
    if _CHANGE.search(text):
        return None
    match = next((r for r in (ADMIN if admin else CUSTOMER) if re.search(r[1], text, re.I)), None)
    if not match:
        return None
    title, _, path, fields = match
    english = language.detect(text, session_key) == "english"
    if user is None or not user.is_authenticated:
        return (("Please log in to see this." if english else "Ye dekhne ke liye login karein."),
                None, [])
    try:
        data = _get(path, user, {"page_size": _PAGE_ROWS})
    except Exception as exc:
        logger.warning("[multi_agent] direct api %s fail: %s", path, exc)
        return (("I couldn't load that right now, please try again." if english
                 else "Ye data abhi load nahi ho saka, dobara koshish karein."), None, [])

    rows, total = _rows(data)
    if rows is None:
        lines = [f"- {pair}" for pair in _pairs(data or {}, fields)]
        return (f"{title}:\n" + "\n".join(lines) if lines else f"{title}: koi data nahi mila."), None, []
    if not rows:
        return f"{title}: koi record nahi hai.", None, []
    head = f"{title}: {total}"
    if total > len(rows):
        head += f" (pehle {len(rows)} ye hain)" if not english else f" (showing the first {len(rows)})"
    return head + "\n" + "\n".join("- " + ", ".join(_pairs(row, fields)) for row in rows), None, []