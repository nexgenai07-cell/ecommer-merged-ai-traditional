# PATH: apps/ai/multi_agent/old_agent.py
"""
Purane shopping agent ka SWITCH (.env: OLD_AGENT_OFF=1). Delete kuch nahi hota: 0 karte hi
pehle jaisa.

Switch on ho to purana agent SIRF in ke liye: policy / FAQ type sawal aur image wale message.
Baqi jo naye agents se reh jaye us ka tayyar jawab (route "help"; dekhne ke liye
python manage.py ai_report --missed).
"""
import logging
import os
import re

logger = logging.getLogger("ai.multi_agent")

_FAQ = re.compile(
    r"polic|\bfaq\b|deliver|shipping|payment|\bpay\b|refund|return|exchange|warranty|guarantee|account|password|"
    r"contact|support|coupon|cancel\w*.{0,20}(kaise|kese|how)|(kaise|kese|how).{0,30}(order|cancel|track)", re.I)
_MY_ORDERS = re.compile(r"\borders?\b|\btrack|\bORD-|parcel", re.I)


def off():
    return os.getenv("OLD_AGENT_OFF", "0").strip() == "1"


def reply_without_old(message, user, image, session_key):
    """None = purana agent chalao (FAQ / image). Warna (text, products, suggestions)."""
    if image or _FAQ.search(message or ""):
        return None

    from apps.ai.agents.shopping_agent import resolve_language_for_turn
    code, _, just_selected = resolve_language_for_turn(message, session_key)
    english = code == "english"
    if just_selected:
        if english:
            return "Sure, we'll chat in English. How can I help?", [], []
        if code and "roman" not in str(code) and "urdu" in str(code):
            return "جی ضرور، اب ہم اردو میں بات کریں گے۔ میں کیا مدد کروں؟", [], []
        return "Ji zaroor, ab Roman Urdu mein baat karte hain. Kya madad karoon?", [], []

    if (user is None or not user.is_authenticated) and _MY_ORDERS.search(message or ""):
        return (("Please log in to see your orders. Guest orders can be opened from the link in your email."
                 if english else
                 "Apne orders dekhne ke liye login karein. Guest order ka link aap ki email mein hota hai."), [], [])

    return (("I did not understand. You can ask: 'show deals', 'trending products', 'compare shoes and jeans', "
             "a product name, or 'checkout'." if english else
             "Main samajh nahi saka. Aap ye pooch sakte hain: 'show deals', 'trending products', "
             "'shoes aur jeans compare karo', kisi product ka naam, ya 'checkout'."),
            [], ["Show deals", "Trending products"])


# ------------------------------------------------------------------ admin chat
def admin_off():
    """Purana ADMIN agent band? Naye badlav wale tools on hon tabhi, warna admin kaam na kar sake."""
    return all(os.getenv(name, "0").strip() == "1"
               for name in ("OLD_ADMIN_AGENT_OFF", "MULTI_AGENT_ENABLED", "MULTI_AGENT_EXTENDED"))


def admin_help(message):
    """(text, metadata, suggestions) jab naye admin agents se koi jawab na bane."""
    chips = ["View sales report", "Check low stock", "Pending payments"]
    if re.match(r"^\s*(hi|hello|hey|salam|assalam\s*[ou]?\s*alaikum|aoa)\W*$", message or "", re.I):
        return "Wa alaikum assalam! Store mein kya manage karna hai?", None, chips
    logger.warning("[admin_help] samajh nahi aaya: %r", str(message)[:100])
    return ("Main samajh nahi saka. Poora kaam likhein, jaise 'sales report dikhao', 'products dikhao', "
            "'product 12 ki price 1500 kar do', 'category Toys banao' ya "
            "'ORD-2026-00001 payment approve karo'."), None, chips
