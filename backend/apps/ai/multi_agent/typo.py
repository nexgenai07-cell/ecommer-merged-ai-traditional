# PATH: apps/ai/multi_agent/typo.py
"""
Spelling ghalat ho to pehle andaza kar ke poochna ("Kya aap ne 'orders' ka poocha hai?"),
"haan" aaye to sahi spelling wale message ka jawab dena. Koi model nahi.
"""
import difflib
import re

from django.core.cache import cache

from . import language

# jin lafzon par bot kaam karta hai; naya lafz yahan add kar sakte hain
_WORDS = """order orders revenue profit deal deals discount discounts sale sales offer offers product products
trending checkout cart wishlist return returns refund delivery complaint complaints customer customers
report reports compare payment payments stock category categories dashboard coupon track admin""".split()
# asli lafz jo upar walon se milte julte hain: in ko ghalti na samjha jaye
_REAL = set("rack racks deli dear heal real meal seal card cards care part parts port stack stick tack truck "
            "trace crack sole salt safe same tales dales after often other older border borders profile "
            "turn retain compere details detail detailed retail ideal".split())

_YES = re.compile(r"^\s*(haan?|han|hn|ji|jee|g|yes|yep|yeah|ok|okay|bilkul)(\s+(ji|haan?|han))?\s*[.!]*\s*$", re.I)
_NO = re.compile(r"^\s*(nahi|nhi|nai|no|nope|nahin)\s*[.!]*\s*$", re.I)


def correct(text):
    """(sahi message, andaze wale lafz) ya None."""
    found = []

    def fix(match):
        word = match.group(0)
        low = word.lower()
        if len(low) < 4 or low in _WORDS or low in _REAL:
            return word
        close = difflib.get_close_matches(low, _WORDS, n=1, cutoff=0.85)
        if not close:
            return word
        found.append(close[0])
        return close[0]

    fixed = re.sub(r"(?<![\w-])[A-Za-z]+(?![\w-])", fix, text or "")
    return (fixed, found) if found else None


def check(message, chat_history, session_key):
    """(message, chat_history, sawal). sawal None na ho to wohi customer ko bhejna hai."""
    key = f"multi_agent:typo:{session_key}"
    pending = cache.get(key)
    if pending:
        cache.delete(key)
        if _YES.match(message or ""):
            # "haan": pichla sawal aur jawab history se hata kar sahi message chalao
            return pending, (chat_history or [])[:-2], None
        if _NO.match(message or ""):
            english = language.detect(pending, session_key) == "english"
            return message, chat_history, ("Okay, please type it again." if english
                                           else "Theek hai, dobara likh dein ke aap kya poochna chahte hain.")

    guess = correct(message)
    if not guess:
        return message, chat_history, None
    fixed, words = guess
    cache.set(key, fixed, 5 * 60)
    asked = ", ".join(f"'{w}'" for w in words)
    if language.detect(message, session_key) == "english":
        return message, chat_history, f"I didn't get the spelling. Did you mean {asked}?"
    return message, chat_history, f"Spelling samajh nahi aayi. Kya aap ne {asked} ka poocha hai?"