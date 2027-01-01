# PATH: apps/ai/multi_agent/old_agent.py
"""
Purana customer shopping agent hata diya gaya hai. Yahan:
  * customer: jo naye agents na samjhein (ya policy / photo) us ka tayyar jawab
  * admin: jo naye admin agents na samjhein us ka madad wala jawab
"""
import logging
import os
import re

logger = logging.getLogger("ai.multi_agent")

_MY_ORDERS = re.compile(r"\borders?\b|\btrack|\bORD-|parcel", re.I)
_POLICY = re.compile(
    r"polic|\bfaq\b|deliver|shipping|refund|exchange|warranty|guarantee|"
    r"contact|support|password|(kaise|kese|how).{0,30}(order|cancel|track)|cancel\w*.{0,20}(kaise|kese|how)", re.I)


def off():
    """Purana customer agent ab hai hi nahi."""
    return True


def faq_reply(message, image=None):
    """FAQ filhal nahi hai: policy wale sawal ka tayyar jawab."""
    if image or not _POLICY.search(message or ""):
        return None
    return ("Is sawal ki tafseel abhi chat mein nahi hai. Agar kisi order ka masla hai to likhein "
            "'complaint karni hai', main aap se tafseel pooch loonga."), [], ["complaint karni hai"]


def reply_without_old(message, user, image, session_key):
    """(text, products, suggestions): jab koi agent ya handler jawab na de."""
    if image:
        return ("Photo se product dhoondna abhi available nahi hai. Product ka naam likh kar bhejein.", [],
                ["Show deals", "Trending products"])
    policy = faq_reply(message)
    if policy:
        return policy

    from .language import hint as resolve_language_for_turn
    code, _, just_selected = resolve_language_for_turn(message, session_key)
    english = code == "english"
    if just_selected:
        if english:
            return "Sure, we'll chat in English. How can I help?", [], []
        if code == "urdu":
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
    """Purana admin agent ab hai hi nahi."""
    return True


def admin_help(message, session_key=""):
    """(text, metadata, suggestions) jab naye admin agents se koi jawab na bane."""
    from .language import localize
    text, metadata, chips = _admin_help(message)
    return localize(text, message, session_key), metadata, chips


def _admin_help(message):
    chips = ["View sales report", "Check low stock", "Pending payments"]
    if re.match(r"^\s*(hi|hello|hey|salam|assalam\s*[ou]?\s*alaikum|aoa)\W*$", message or "", re.I):
        return "Wa alaikum assalam! Store mein kya manage karna hai?", None, chips
    logger.warning("[admin_help] samajh nahi aaya: %r", str(message)[:100])
    return ("Main aap ki baat poori tarah samajh nahi saka. Aap ko kis cheez mein madad chahiye? "
            "Neeche se koi jumla likh sakte hain:\n\n"
            "| Kaam | Aise likhein |\n|---|---|\n"
            "| Orders dekhna | shipped aur delivered orders dikhao |\n"
            "| Stock dekhna | inventory stock dikhao |\n"
            "| Product banana | naya product banao |\n"
            "| Category badalna | testing category update karo |\n"
            "| Delete | ballon product delete karo |\n"
            "| Payment | ORD-2026-00001 payment approve karo |\n"
            "| Report | is mahine ki sales report |"), None, chips
