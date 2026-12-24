# PATH: apps/ai/multi_agent/reply_cache.py
"""
CACHING: GUEST ke aam product sawal ka jawab thori der yaad rakhta hai (dobara model call nahi).
Login user ka jawab kabhi cache nahi hota. TTL chhota hai kyunke price / stock badalte hain.
AI_CACHE_SECONDS=0 se band.
"""
import hashlib
import os
import re

from django.core.cache import cache

# pichli baat par depend karne wale sawal cache nahi hote
_CONTEXT = re.compile(r"\b(is|iska|iski|us|uska|uski|ye|yeh|wo|woh|it|that|this|them|ilawa|aur|more|other)\b|^\W*\w{1,4}\W*$", re.I)


def _seconds():
    try:
        return int(os.getenv("AI_CACHE_SECONDS", "120"))
    except ValueError:
        return 120


def _key(message, session_key):
    from apps.ai.language_preference import get_language_preference
    text = " ".join(re.findall(r"\w+", message.lower()))
    raw = f"{get_language_preference(session_key)}|{text}"
    return "multi_agent:reply:" + hashlib.sha256(raw.encode()).hexdigest()


def usable(message, user, image):
    guest = user is None or not user.is_authenticated
    return bool(_seconds() > 0 and guest and not image and message and not _CONTEXT.search(message))


def get(message, session_key):
    try:
        return cache.get(_key(message, session_key))
    except Exception:
        return None


def put(message, session_key, reply):
    try:
        cache.set(_key(message, session_key), reply, _seconds())
    except Exception:
        pass
