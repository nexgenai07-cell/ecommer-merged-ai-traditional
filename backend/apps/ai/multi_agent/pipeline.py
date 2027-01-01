# PATH: apps/ai/multi_agent/pipeline.py
"""
Customer chat ka aik hi darwaza:
guardrails -> salam/shukriya (bina model) -> cache -> checkout -> guest cart -> compare -> sales -> trending -> naya agent -> purana agent
-> output guard -> trace.
"""
import re

from . import base, guardrails, language, multi, observe, old_agent, privacy, reply_cache, scope, typo
from .catalog import try_catalog
from .checkout import try_checkout
from .compare import try_compare
from .guest_cart import try_guest_cart
from .sales import try_sales
from .trending import try_trending


def respond(user_message, fallback, chat_history=None, user=None, image=None, session_key="", use_cache=True,
            translate=True):
    """Jawab hamesha customer ki zuban me."""
    # chat checkout sab se pehle: address / email kisi model ko na jayein, na comma par toote
    if base.enabled():
        from apps.ai.language_preference import get_language_preference
        from .chat_checkout import handle as chat_checkout
        try:
            done = chat_checkout(user_message, user, session_key, image=image,
                                 english=get_language_preference(session_key) == "english")
        except Exception:
            observe.logger.exception("[multi_agent] chat checkout fail")
            done = None
        if done is not None:
            return done
    if base.enabled() and not image and not guardrails.check_input(user_message):
        user_message, chat_history, question = typo.check(user_message, chat_history, session_key)
        if question:
            return question, [], ["haan", "nahi"]
    # admin jaisa tukron mein torna sirf tab jab customer ne "aur / and / ," se do kaam likhe hon
    joined = re.search(r"\b(aur|and|phir|then)\b|[,;\n]", user_message or "", re.I)
    parts = multi.split(user_message) if base.enabled() and not image and joined else None
    if parts and not any(write for _, write in parts) and not guardrails.check_input(user_message):
        replies = [_respond(part, fallback, chat_history, user, None, session_key, False) for part, _ in parts]
        reply = ("\n\n".join(r[0] for r in replies), [c for r in replies for c in (r[1] or [])], replies[-1][2])
    else:
        reply = _respond(user_message, fallback, chat_history, user, image, session_key, use_cache)
    if not (translate and base.enabled()):
        return reply
    try:
        text, products, suggestions = reply
        return language.localize(text, user_message, session_key), products, suggestions
    except Exception:
        observe.logger.exception("[multi_agent] translate fail")
        return reply


def _respond(user_message, fallback, chat_history=None, user=None, image=None, session_key="", use_cache=True):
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

        # customer / guest ke apne kaam (data usi user ke JWT se, is liye privacy check se pehle)
        if not image and not privacy._INTERNAL.search(user_message or ""):
            from .customer_intents import handle as intents
            handled = intents(user_message, user, session_key)
            if handled is not None:
                observe.finish(trace, "intent", handled[0])
                return handled

        secret = privacy.refusal(user_message, session_key)
        if secret:
            observe.finish(trace, "guard:private", secret)
            return secret, [], []

        from apps.ai.language_preference import get_language_preference
        english = (get_language_preference(session_key) == "english"
                   or language.guess(user_message) == "english")
        answer = None if image else scope.small_talk(user_message, english)
        if answer:
            observe.finish(trace, "no_model", answer)
            return answer, [], []

        # add to cart / buy: variants -> add -> checkout
        if not image:
            from .chat_cart import handle as chat_cart
            added = chat_cart(user_message, user, session_key, english)
            if added is not None:
                observe.finish(trace, "chat_cart", added[0])
                return added

        # jin ka MCP tool nahi: seedha API
        if not image:
            from .direct_api import handle as direct_api
            direct = direct_api(user_message, user, session_key=session_key)
            if direct is not None:
                observe.finish(trace, "direct_api", direct[0])
                return direct[0], [], direct[2]

        # apne orders status ke mutabiq, aur category ke products (aik se zyada bhi)
        if not image:
            from .category_products import handle as category_products
            from .full_list import mine
            try:
                listed = mine(user_message, user) or category_products(user_message, user, chat_history, admin=False)
            except Exception:
                observe.logger.exception("[multi_agent] order / category list fail")
                listed = None
            if listed is not None:
                observe.finish(trace, "filtered_list", listed[0])
                return listed

        # saare / baqi products (cache se pehle: "next" pichli baat par depend karta hai)
        if not image:
            from .product_list import handle as product_list
            listed = product_list(user_message, chat_history, session_key=session_key)
            if listed is not None:
                observe.finish(trace, "product_list", listed[0])
                return listed

        cacheable = use_cache and reply_cache.usable(user_message, user, image)
        if cacheable:
            saved = reply_cache.get(user_message, session_key)
            if saved:
                observe.finish(trace, "cache", saved[0])
                return saved

        route = "checkout"
        reply = try_checkout(user_message, user=user, image=image, session_key=session_key)
        if reply is None:
            route = "guest_cart"
            reply = try_guest_cart(user_message, chat_history=chat_history, user=user, image=image,
                                   session_key=session_key)
        if reply is None:
            route = "compare"
            reply = try_compare(user_message, chat_history=chat_history, image=image, session_key=session_key)
        if reply is not None:
            cacheable = False   # pichli baat par depend kar sakta hai
        else:
            route = "sales"
            reply = try_sales(user_message, chat_history=chat_history, image=image, session_key=session_key)
        if reply is None:
            route = "trending"
            reply = try_trending(user_message, image=image, session_key=session_key)
        # store se bahar ka sawal: na naya agent, na purana
        if reply is None and not image and scope.off_topic(user_message, chat_history):
            answer = scope.REFUSAL_EN if english else scope.REFUSAL
            observe.finish(trace, "guard:off_topic", answer)
            return answer, [], []
        if reply is None:
            route = "new_agent"
            reply = try_catalog(user_message, chat_history=chat_history, user=user, image=image,
                                session_key=session_key)
        if reply is None:
            reply = old_agent.faq_reply(user_message, image)
            if reply is not None:
                route, cacheable = "faq_off", False
        if reply is None and old_agent.off():
            reply = old_agent.reply_without_old(user_message, user, image, session_key)
            if reply is not None:
                route, cacheable = "help", False
        if reply is None:
            route, cacheable = "old_agent", False
            reply = fallback()

        text, products, suggestions = reply
        reply = (privacy.scrub(guardrails.clean_output(text)), products, suggestions)
        if cacheable:
            reply_cache.put(user_message, session_key, reply)
        observe.finish(trace, route, reply[0])
        return reply
    except Exception as exc:
        observe.finish(trace, "error", error=f"{type(exc).__name__}: {exc}")
        raise