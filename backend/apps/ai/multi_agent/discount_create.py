# PATH: apps/ai/multi_agent/discount_create.py
"""
ADMIN: naya discount. Jo maloomat kam ho wo poochta hai, preview dikhata hai,
"confirm" par admin_actions usay banata hai. Koi model nahi.
"""
import datetime
import re

from django.core.cache import cache

SECONDS = 10 * 60

_START = re.compile(r"(?=.*\b(discount|coupon)s?\b)(?=.*\b(create|add|new|naya|nya|bana\w*)\b)", re.I | re.S)
_READ = re.compile(r"\b(dikha\w*|show|list|kitn\w*|kon\w*|delete|remove|update)\b", re.I)
_STOP = re.compile(r"^\s*(cancel(\s+(kar|karo|kar\s*do))?|nahi|no|rehne\s*do)\s*[.!]*\s*$", re.I)
_MONTHS = "january february march april may june july august september october november december".split()
_DATE = re.compile(r"\b(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}\s+(?:%s)[a-z]*\s+\d{4})\b"
                   % "|".join(m[:3] for m in _MONTHS), re.I)
_LABELS = {"code": "code (jaise EID20)", "value": "discount kitna (jaise 20% ya Rs 500)",
           "start_date": "start date (YYYY-MM-DD)", "end_date": "end date (YYYY-MM-DD)"}


def _date(text):
    try:
        if "-" in text:
            return datetime.date(*map(int, text.split("-"))).isoformat()
        day, month, year = text.split()
        number = next(i for i, m in enumerate(_MONTHS, 1) if m.startswith(month[:3].lower()))
        return datetime.date(int(year), number, int(day)).isoformat()
    except (ValueError, StopIteration):
        return None


def parse(text, draft):
    """Message se jo fields milein. draft sirf ye jan'ne ke liye ke kya baqi hai."""
    found = {}
    rest = text
    for match in _DATE.finditer(text):
        value = _date(match.group(1))
        if not value:
            continue
        before = text[:match.start()].lower()[-20:]
        if re.search(r"\b(end|tak|expiry|khatam)\b", before):
            key = "end_date"
        elif re.search(r"\b(start|from|shuru)\b", before):
            key = "start_date"
        else:
            key = "start_date" if not (draft.get("start_date") or found.get("start_date")) else "end_date"
        found[key] = value
    rest = re.sub(r"(?<=\d),(?=\d{3})", "", _DATE.sub(" ", rest))

    minimum = re.search(r"\bmin(?:imum)?(?:\s+order)?(?:\s+amount)?\s*[:=]?\s*(?:rs\.?\s*)?(\d+)", rest, re.I)
    if minimum:
        found["min_order_amount"] = int(minimum.group(1))
        rest = rest[:minimum.start()] + " " + rest[minimum.end():]

    percent = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent|fisad)|\bpercent(?:age)?\s*[:=]?\s*(\d+)", rest, re.I)
    fixed = re.search(r"(?:\brs\.?|\bfixed|\bflat)\s*[:=]?\s*(\d+)|(\d+)\s*(?:rupees?|rs\b|fixed|flat)", rest, re.I)
    if percent:
        found.update(type="percent", value=float(percent.group(1) or percent.group(2)))
    elif fixed:
        found.update(type="fixed", value=float(fixed.group(1) or fixed.group(2)))

    code = (re.search(r"\bcode\s*(?:is\s+|[:=]\s*)?([A-Za-z][A-Za-z0-9_-]{2,19})\b", rest, re.I)
            or re.search(r"\b([A-Z]{2,}\d+[A-Z0-9]*)\b", rest))
    if not code and not draft.get("code"):
        code = re.match(r"^\s*([A-Z][A-Z0-9_-]{2,19})\s*$", rest)
    if code:
        found["code"] = code.group(1).upper()
    return found


def handle(text, user, session_key, trusted=True):
    """(text, None, suggestions) ya None."""
    text = (text or "").strip()
    key = f"multi_agent:discount:{user.id}:{session_key}"
    draft = cache.get(key)
    starting = bool(_START.search(text)) and not _READ.search(text)
    if draft is None and not starting:
        return None
    if draft is not None and _STOP.match(text):
        cache.delete(key)
        return "Theek hai, discount nahi banaya.", None, []

    draft = {} if starting else dict(draft)
    found = parse(text, draft)
    if not starting and not found:
        cache.delete(key)   # admin ne koi aur baat shuru kar di
        return None
    draft.update(found)

    problem = None
    if draft.get("type") == "percent" and not 0 < draft.get("value", 0) <= 100:
        problem = "Percent 1 se 100 ke darmiyan hona chahiye."
        draft.pop("value")
    if draft.get("start_date") and draft.get("end_date") and draft["end_date"] < draft["start_date"]:
        problem = "End date start date se pehle nahi ho sakti."
        draft.pop("end_date")

    missing = [label for field, label in _LABELS.items() if field not in draft]
    if missing:
        cache.set(key, draft, SECONDS)
        ask = "Naye discount ke liye ye batayein:\n" + "\n".join(f"- {label}" for label in missing)
        ask += "\n- minimum order amount (optional, jaise 'min order 2000')"
        return (f"{problem}\n{ask}" if problem else ask), None, ["cancel"]

    cache.delete(key)
    if not trusted:
        from .admin_actions import NEEDS_TOKEN
        return NEEDS_TOKEN, None, []
    off = f"{draft['value']:g}%" if draft["type"] == "percent" else f"Rs {draft['value']:g}"
    lines = ["Ye discount banega:", f"- code: {draft['code']}", f"- discount: {off}",
             f"- minimum order: Rs {draft.get('min_order_amount', 0)}",
             f"- start: {draft['start_date']}", f"- end: {draft['end_date']}",
             "Banane ke liye 'confirm' likhein, warna 'cancel'."]
    cache.set(f"multi_agent:admin:{user.id}:{session_key}",
              {"tool": "create_discount", "args": {"data": dict(draft)},
               "done": f"✅ Discount '{draft['code']}' kamyabi se ban gaya hai."}, 5 * 60)
    return "\n".join(lines), None, ["confirm", "cancel"]