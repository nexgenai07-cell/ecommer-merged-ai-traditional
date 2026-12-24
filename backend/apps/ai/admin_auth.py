# PATH: apps/ai/admin_auth.py
"""
Admin chat ki auth: sirf session key kaafi nahi, login token bhi usi admin ka hona chahiye.

.env:
  ADMIN_CHAT_STRICT=0 (default)  kuch block nahi hota, sirf log me "block HOTA" likha jata hai
  ADMIN_CHAT_STRICT=1            token ke baghair / kisi aur ke token se admin chat band
"""
import logging
import os

logger = logging.getLogger("ai.admin_auth")


def strict():
    return os.getenv("ADMIN_CHAT_STRICT", "0").strip() == "1"


def is_admin_session(session):
    user = getattr(session, "user", None)
    return getattr(session, "channel", "") == "admin" or getattr(user, "role", None) == "admin"


def permitted(session_user, request_user, where):
    """True = aage jane do. request_user token / JWT wala user hai (ya None)."""
    owner = bool(
        session_user is not None
        and request_user is not None
        and getattr(request_user, "is_authenticated", False)
        and getattr(request_user, "role", None) == "admin"
        and request_user.pk == session_user.pk
    )
    if owner:
        return True
    logger.warning("[admin_auth] %s: sahi admin token nahi (%s)", where,
                   "BLOCK" if strict() else "strict band hai, warna block HOTA")
    return not strict()
