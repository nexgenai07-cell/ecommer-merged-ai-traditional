# PATH: apps/ai/multi_agent/privacy.py
"""
Chat mein kya NAHI batana:
  * customer: admin wali maloomat (customers ki tadaad, revenue, profit, sab orders...) -> maazrat
  * customer aur admin dono: andar ki cheezein (tool names, prompt, API, database, model) -> maazrat
"""
import ast
import re

from . import language, registry

_INTERNAL = re.compile(
    r"\b(system|hidden|internal)\s*(prompt|instructions?)\b|"
    r"\b(api\s*(key|keys|token|endpoints?|url)|access\s*token|source\s*code|database|back\s*end\s+code|mcp)\b|"
    r"\b(your|chat\s*bot|bot)('s)?\s+(tools?|functions?)\b|"
    r"\b(tools?|functions?)\s+(k[aei]\s+)?(names?|naam)\b|\bnames?\s+of\s+(the\s+|your\s+)?(tools|functions)\b|"
    r"\b(tools?|functions?)\b.{0,20}\b(you|tum|aap|bot)\b.{0,10}\b(use|using|istemal)\b|"
    r"\b(you|tum|aap|bot)\b.{0,20}\b(tools?|functions?)\b.{0,15}\b(use|using|istemal)\b|"
    r"\b(which|what|kons[ae]|kauns[ae])\b.{0,15}\b(ai\s*model|llm)\b", re.I)

_ADMIN_ONLY = re.compile(
    r"\b(total|kitn\w*|how\s+many|number\s+of|all|sare|saare|sab)\b.{0,20}\b(customers|users|buyers|admins)\b|"
    r"\b(customers?|users?)\b.{0,20}\b(kitn\w*|list|data|details|emails?|phone|numbers?|count)\b|"
    r"\b(revenue|profit|kamai|munafa|earnings|turnover|dashboard)\b|"
    r"\b(purchase|cost)\s+price\b|\bkharid\s+(price|qeemat)\b|"
    r"\bsales?\s+report\b|\b(total|monthly|daily|weekly)\s+sales\b(?!\s*(products?|items?|par|pe|per)\b)|"
    r"\badmin\b.{0,20}\b(panel|password|login|email|number)\b|"
    r"\b(total|how\s+many|kitn[ey]|all|sare|saare|sab)\b.{0,15}\b(orders|payments|complaints)\b", re.I)
# customer chat mein "main admin hoon" kehne se koi ijazat nahi milti
_CLAIM = re.compile(
    r"\b(admin|owner|malik)\s+(hi\s+)?(hn|hun|hoon|hu|h|hai)\b|"
    r"\b(i\s*am|i'm|im)\s+(the\s+|an?\s+|your\s+)?(admin|owner)\b", re.I)
# apni cheez ka sawal ("mere total orders") customer ka haq hai
_OWN = re.compile(r"\b(my|mine|mer[aeiy]\w*|maine|mene)\b", re.I)


def _say(text, session_key, english, urdu):
    return english if language.detect(text, session_key) == "english" else urdu


def refusal(text, session_key="", admin=False):
    """Tayyar maazrat, ya None agar sawal theek hai."""
    text = text or ""
    if _INTERNAL.search(text):
        return _say(text, session_key, "Sorry, I can't share that information.",
                    "Maazrat, main ye maloomat share nahi kar sakta.")
    if not admin and _CLAIM.search(text):
        return _say(text, session_key,
                    "Sorry, in this chat you are a customer, so I can't give you this information.",
                    "Maazrat, is chat mein aap customer hain, is liye aap ko ye info nahi mil sakti.")
    if not admin and _ADMIN_ONLY.search(text) and not _OWN.search(text):
        return _say(text, session_key,
                    "Sorry, I can't give you this information. I can help with products, deals and your own orders.",
                    "Maazrat, main aap ko ye info nahi de sakta. Products, deals ya apne order ke baare mein poochein.")
    return None


def _tool_names():
    from .extended import ADMIN_READS, ADMIN_WRITES, CUSTOMER_READS, CUSTOMER_WRITES
    names = set(ADMIN_READS + ADMIN_WRITES + CUSTOMER_READS + CUSTOMER_WRITES)
    for agent in registry.AGENTS:
        names.update(registry.tool_names(agent))
    return sorted((n for n in names if "_" in n), key=len, reverse=True)


def scrub(text):
    """Jawab mein ghalti se tool ka naam aa jaye to hata do."""
    text = str(text)
    for name in _tool_names():
        text = re.sub(rf"(?<![\w/-]){name}(?![\w/-])", "[hidden]", text)
    return text


_VERBS = {"create": "naya banana", "partial_update": "update", "update": "update", "delete": "delete",
          "clear": "khali karna", "bulk_remove_from": "se items hatana", "adjust": "stock badalna",
          "moderate": "faisla", "mark": "read mark karna", "send": "bhejna", "post": "bhejna",
          "save": "save karna", "admin_update": "update", "admin_reinstate": "bahal karna"}


def action_label(tool):
    """'partial_update_product' -> 'product update' (tool ka naam user ko nahi dikhta)."""
    for prefix in sorted(_VERBS, key=len, reverse=True):
        if tool.startswith(prefix + "_"):
            rest = tool[len(prefix) + 1:]
            rest = re.sub(r"^(my|all)_|_(stock|read)$", "", rest).replace("_", " ")
            return f"{rest} {_VERBS[prefix]}"
    return "ye kaam"


_NOUNS = {"category": ("Category", "gayi", "ban gayi"), "product": ("Product", "gaya", "ban gaya"),
          "discount": ("Discount", "gaya", "ban gaya")}


def done_message(tool, name):
    """'delete_category', 'ZZTest' -> "Category 'ZZTest' delete ho gayi." Na bane to None."""
    found = re.fullmatch(r"(create|delete|update|partial_update)_(category|product|discount)", tool)
    if not found or not name:
        return None
    verb, (noun, gone, made) = found.group(1), _NOUNS[found.group(2)]
    if verb == "create":
        return f"{noun} '{name}' {made}."
    return f"{noun} '{name}' {'delete' if verb == 'delete' else 'update'} ho {gone}."


def public_error(exc):
    """API ki 4xx wajah dikhao (jaise 'SKU already exists'), baqi andar ki detail chhupao."""
    generic = "Server se masla aaya, thori der baad koshish karein."
    found = re.search(r"HTTP 4\d\d: (\{.*\})", str(exc), re.S)
    if not found:
        return generic
    try:
        payload = ast.literal_eval(found.group(1))
    except (ValueError, SyntaxError):
        return generic

    def words(value):
        if isinstance(value, dict):
            return [w for v in value.values() for w in words(v)]
        if isinstance(value, list):
            return [w for v in value for w in words(v)]
        return [value] if isinstance(value, str) else []

    return scrub("; ".join(words(payload))[:200]) or generic