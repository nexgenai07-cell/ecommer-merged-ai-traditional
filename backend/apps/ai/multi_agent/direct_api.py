# PATH: apps/ai/multi_agent/direct_api.py
"""
Jin cheezon ka MCP tool nahi, un ka jawab seedha API se (bina model).
Call usi user ke JWT se jati hai, is liye ijazat API hi check karti hai.
Is file mein sirf PADHNE (GET) wale raaste hain; badlav wale direct_actions.py mein hain.
Sirf mehfooz fields dikhte hain (token / secret / password kabhi nahi).

Naya endpoint jodna ho to ADMIN ya CUSTOMER list mein aik Route add karein.
"""
import logging
import re
from typing import NamedTuple, Optional

from rest_framework_simplejwt.tokens import AccessToken

from . import language
from .tool_runner import _load

logger = logging.getLogger("ai.multi_agent")


class Route(NamedTuple):
    title: str
    pattern: str
    path: str                          # "{id}" pattern ke (?P<id>...) se bharta hai
    fields: Optional[tuple] = None     # None = saare mehfooz fields
    params: tuple = ()                 # pattern ke named groups jo query params banenge
    public: bool = False               # True = login ke baghair bhi
    static: tuple = ()                 # hamesha jane wale query params


_CHANGE = re.compile(r"\b(add|create|bana\w*|delete|remove|hata\w*|update|change|badal\w*|edit|set|approve|reject|"
                     r"connect|publish|schedule|complete|mark|lagao|send|bhej\w*)\b", re.I)
_ACCOUNTS = (r"\b(qr|payment|easypaisa|jazz\s*cash|bank)\b.{0,20}\baccounts?\b|"
             r"\baccounts?\b.{0,20}\b(qr|easypaisa|jazz\s*cash|bank)\b")
_ACCOUNT_FIELDS = ("id", "method_display", "title", "account_holder_name", "account_number", "bank_name", "iban",
                   "is_active")
_SALE_FIELDS = ("id", "name", "discount_type", "discount_value", "scope", "status", "starts_at", "ends_at")
_POST_FIELDS = ("id", "platform", "status", "caption", "scheduled_at", "published_at")
_PHONE = r"(?:.*?(?P<phone_number>(?<!\d)(?:\+?92|0)3\d{9}(?!\d)))?"

# "sales dikhao" = sale campaigns. Report / kamai / tareekh wale sawal yahan se nahi, sales report se.
_SALES = (r"^(?!.*\b(report|revenue|profit|kamai|total|summary|analytics|dashboard|aaj|today|kal|yesterday|"
          r"week\w*|hafte?|month\w*|mahin\w*|year\w*|saal|daily|best|trend\w*|order\w*|price)\b)"
          r"(?=.*\b(sales|campaigns?|sale(?=.*\b(dikha\w*|show|list|kon\w*|kitn\w*|chal\w*|lagi|khatam|scheduled)\b))\b)")

# Tarteeb aham hai: khaas (specific) raasta upar, aam neeche.
ADMIN = (
    # ---- payments
    Route("Payment account", r"\bpayment\s+account\s*#?\s*(?P<id>\d+)\b",
          "admin/payments/accounts/{id}/", _ACCOUNT_FIELDS),
    Route("Payment accounts", _ACCOUNTS, "admin/payments/accounts/", _ACCOUNT_FIELDS),
    # ---- social
    Route("Social calendar", r"\b(social|content|insta\w*|facebook|posts?)\b.{0,15}\bcalendar\b",
          "social/posts/calendar/", _POST_FIELDS),
    Route("Post analytics",
          r"^(?=.*\b(analytics|likes|reach|shares|insights)\b).*?\bpost\s*#?\s*(?P<id>\d+)\b",
          "social/analytics/{id}/"),
    Route("Social post", r"\b(social|insta\w*|facebook)\s+post\s*#?\s*(?P<id>\d+)\b",
          "social/posts/{id}/", _POST_FIELDS + ("hashtags",)),
    Route("Social accounts", r"\b(social|instagram|facebook|insta)\b.{0,15}\baccounts?\b", "social/accounts/",
          ("platform", "account_name", "is_active", "token_expiry")),
    Route("Social posts", r"\b(social|instagram|facebook|insta)\b.{0,10}\bposts?\b", "social/posts/", _POST_FIELDS),
    # ---- audit logs
    Route("Audit log entities", r"\baudit\b.{0,20}\bentit\w*", "admin/audit-logs/entities/"),
    Route("Audit log users", r"\baudit\b.{0,20}\busers?\b", "admin/audit-logs/users/", ("id", "name", "email")),
    Route("Audit logs", r"\baudit\b|\bactivity\s*logs?\b", "admin/audit-logs/",
          ("created_at", "user_name", "action", "entity", "entity_name", "source")),
    # ---- WhatsApp
    Route("WhatsApp sessions", r"\bwhats\s*app\b.{0,20}\bsessions?\b" + _PHONE, "admin/whatsapp/sessions/",
          ("phone_number", "is_admin", "current_flow", "last_active")),
    Route("WhatsApp conversations", r"\bwhats\s*app\b.{0,20}\b(conversations?|chats?)\b" + _PHONE,
          "admin/whatsapp/conversations/", None, ("phone_number",)),
    Route("WhatsApp logs", r"\bwhats\s*app\b.{0,20}\b(logs?|messages?)\b" + _PHONE, "admin/whatsapp/logs/",
          ("created_at", "phone_number", "direction", "message"), ("phone_number",)),
    # ---- refunds, sale campaigns, store setup
    Route("Pending refunds", r"\brefunds?\b", "admin/orders/refunds/pending/",
          ("order_number", "amount", "payment_method", "customer_name", "customer_phone")),
    Route("Sale", r"\b(?:campaign|sale)\s*#?\s*(?P<id>\d+)\b(?!\s*(?:%|percent))", "products/sales/{id}/",
          _SALE_FIELDS + ("products", "categories", "allow_coupons")),
    Route("Chal rahi sales", _SALES + r"(?=.*\b(live|active|chal\w*|lagi|running)\b).*", "products/sales/",
          _SALE_FIELDS, static=(("status", "live"),)),
    Route("Scheduled sales", _SALES + r"(?=.*\b(scheduled|upcoming|aane\s*wali)\b).*", "products/sales/",
          _SALE_FIELDS, static=(("status", "scheduled"),)),
    Route("Khatam ho chuki sales", _SALES + r"(?=.*\b(ended|expired|finished|khatam|khtm)\b).*", "products/sales/",
          _SALE_FIELDS, static=(("status", "ended"),)),
    Route("Paused sales", _SALES + r"(?=.*\b(paused|ruki)\b).*", "products/sales/",
          _SALE_FIELDS, static=(("status", "paused"),)),
    Route("Sales", _SALES + r".*", "products/sales/", _SALE_FIELDS),
    Route("Store setup", r"\bonboarding\b|\bstore\s+setup\b", "stores/me/onboarding/"),
)
CUSTOMER = (
    Route("Payment accounts", _ACCOUNTS + r"|\b(easypaisa|jazz\s*cash)\b.{0,20}\b(number|details?)\b",
          "payments/accounts/", tuple(f for f in _ACCOUNT_FIELDS if f not in ("id", "is_active"))),
    Route("Price range", r"^(?!.*\d).*\bprice\s*range\b", "products/price-range/", None, public=True),
    Route("Milte julte products",
          r"^(?=.*\b(related|similar|milt\w*)\b).*?\bproduct\s*#?\s*(?P<id>\d+)\b",
          "products/{id}/related/", ("id", "name", "price", "final_price"), public=True),
    Route("Aap ke order stats", r"\border\s+stats\b|\b(my|mera|meri)\s+(total\s+)?(spending|spent|kharcha)\b",
          "orders/stats/"),
    Route("Aap ka account summary", r"\b(my|mera|meri)\s+(account\s+|order\s+)?(summary|dashboard)\b",
          "orders/dashboard-summary/"),
    Route("Aap ke orders ki ginti",
          r"\b(kitn\w*|total|how\s+many|count)\b.{0,20}\borders?\b|\border\s+status\s+counts?\b",
          "orders/status-counts/"),
)
_SECRET_KEY = re.compile(r"token$|secret|password|otp|session|_url$|^url$|image|hash|state_data|metadata", re.I)
_PAGE_ROWS = 50


def call(method, path, user, params=None, body=None, files=None, data=None):
    """API call isi user ke JWT se (user None = guest). Jawab ka andar wala data."""
    _, token_override = _load()
    from common.api_client import client
    token = str(AccessToken.for_user(user)) if user is not None and user.is_authenticated else None
    ctx = token_override.set(token)
    try:
        extra = {"files": files, "data": data} if files else {}
        data = client.request(method, path, params=params, json=body, **extra)
    finally:
        token_override.reset(ctx)
    data = data.get("data") if isinstance(data, dict) and "status_code" in data else data
    # kuch endpoints {"success":..., "data": {...}} dete hain
    if isinstance(data, dict) and isinstance(data.get("data"), (dict, list)):
        data = data["data"]
    return data


def _value(value):
    if isinstance(value, bool):
        return "haan" if value else "nahi"
    if isinstance(value, dict):
        return "; ".join(_pairs(value, None))
    if isinstance(value, list):
        names = [str(v.get("name")) for v in value if isinstance(v, dict) and v.get("name")]
        if names:
            return ", ".join(names[:10]) + (f" (+{len(names) - 10})" if len(names) > 10 else "")
        if all(isinstance(v, (str, int)) for v in value):
            return ", ".join(str(v) for v in value[:20])
        return len(value)
    return value


def _pairs(row, fields):
    if not isinstance(row, dict):
        return [str(row)]
    keys = fields or [k for k in row if not _SECRET_KEY.search(k)]
    out = []
    for key in keys:
        value = row.get(key)
        if value in (None, "", [], {}):
            continue
        label = "active" if key == "is_active" else key.replace("_display", "").replace("_", " ")
        out.append(f"{label}: {_value(value)}")
    return out


def _rows(data):
    """(rows, total) ya (None, None) agar jawab list nahi."""
    if isinstance(data, list):
        return data, len(data)
    if isinstance(data, dict):
        for key in ("results", "accounts", "entities", "users"):
            if isinstance(data.get(key), list):
                return data[key], data.get("count", len(data[key]))
    return None, None


def handle(text, user, admin=False, session_key=""):
    """(text, None, suggestions) ya None."""
    text = (text or "").strip()
    if _CHANGE.search(text):
        return None
    match = route = None
    for route in (ADMIN if admin else CUSTOMER):
        match = re.search(route.pattern, text, re.I | re.S)
        if match:
            break
    if not match:
        return None
    english = language.detect(text, session_key) == "english"
    if not route.public and (user is None or not user.is_authenticated):
        return ("Please log in to see this." if english else "Ye dekhne ke liye login karein."), None, []

    groups = match.groupdict()
    path = route.path.format(**groups) if "{" in route.path else route.path
    params = {"page_size": _PAGE_ROWS}
    params.update({k: groups[k] for k in route.params if groups.get(k)})
    params.update(dict(route.static))
    try:
        data = call("GET", path, user, params=params)
    except Exception as exc:
        logger.warning("[multi_agent] direct api %s fail: %s", path, exc)
        return (("I couldn't load that right now, please try again." if english
                 else "Ye data abhi load nahi ho saka, dobara koshish karein."), None, [])

    title = route.title
    if isinstance(data, dict) and data.get("next"):      # saare pages
        from .pages import rest

        data = rest(data, (user,))
    rows, total = _rows(data)
    if rows is None:
        lines = [f"- {pair}" for pair in _pairs(data or {}, route.fields)]
        return (f"{title}:\n" + "\n".join(lines) if lines else f"{title}: koi data nahi mila."), None, []
    if not rows:
        return f"{title}: koi record nahi hai.", None, []
    head = f"{title}: {total}"
    if total > len(rows):
        head += f" (pehle {len(rows)} ye hain)" if not english else f" (showing the first {len(rows)})"
    return head + "\n" + "\n".join("- " + ", ".join(_pairs(row, route.fields)) for row in rows), None, []