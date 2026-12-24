# PATH: apps/ai/multi_agent/pipeline.py
"""
Customer chat ka aik hi darwaza:
guardrails -> salam/shukriya (bina model) -> cache -> sales -> naya agent -> purana agent
-> output guard -> trace.
"""
import re

from . import base, guardrails, observe, reply_cache
from .catalog import try_catalog
from .sales import try_sales

# ROUTING: in ke liye model ki zaroorat hi nahi
_GREETING = re.compile(r"^\s*(hi|hello|hey|salam|salaam|assalam\s*o?\s*alaikum|aoa)\W*$", re.I)
_THANKS = re.compile(r"^\s*(thanks|thank\s+you|shukriya|jazakallah)\W*$", re.I)


def respond(user_message, fallback, chat_history=None, user=None, image=None, session_key="", use_cache=True):
    """(text, products_metadata, suggestions). fallback() purana shopping agent chalata hai."""
    if not base.enabled():
        return fallback()

    trace = observe.start(user_message, user, session_key)
    try:
        blocked = guardrails.check_input(user_message)
        if blocked and not image:
            reason, answer = blocked
            observe.finish(trace, f"guard:{reason}", answer)
            return answer, [], []

        if not image and _GREETING.match(user_message or ""):
            answer = "Wa alaikum assalam! Main aap ki kya madad karoon: products, deals ya apna order?"
            observe.finish(trace, "no_model", answer)
            return answer, [], []
        if not image and _THANKS.match(user_message or ""):
            answer = "Khushi hui! Aur kuch chahiye to batayein."
            observe.finish(trace, "no_model", answer)
            return answer, [], []

        cacheable = use_cache and reply_cache.usable(user_message, user, image)
        if cacheable:
            saved = reply_cache.get(user_message, session_key)
            if saved:
                observe.finish(trace, "cache", saved[0])
                return saved

        route = "sales"
        reply = try_sales(user_message, chat_history=chat_history, image=image, session_key=session_key)
        if reply is None:
            route = "new_agent"
            reply = try_catalog(user_message, chat_history=chat_history, user=user, image=image,
                                session_key=session_key)
        if reply is None:
            route, cacheable = "old_agent", False
            reply = fallback()

        text, products, suggestions = reply
        reply = (guardrails.clean_output(text), products, suggestions)
        if cacheable:
            reply_cache.put(user_message, session_key, reply)
        observe.finish(trace, route, reply[0])
        return reply
    except Exception as exc:
        observe.finish(trace, "error", error=f"{type(exc).__name__}: {exc}")
        raise
