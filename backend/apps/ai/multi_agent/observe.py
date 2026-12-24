# PATH: apps/ai/multi_agent/observe.py
"""
OBSERVABILITY: har chat message ka aik trace (kis raaste se gaya, kaun sa model / tool, kitna waqt,
error). logs/ai_traces.jsonl me aik line per message. Dekhne ke liye: python manage.py ai_report
"""
import contextvars
import json
import logging
import re
import time
import uuid

from django.conf import settings

logger = logging.getLogger("ai.multi_agent")
_current = contextvars.ContextVar("ai_trace", default=None)
_PRIVATE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\+?\d[\d -]{9,}\d")


def path():
    return settings.BASE_DIR / "logs" / "ai_traces.jsonl"


def mask(text):
    return _PRIVATE.sub("***", str(text or ""))


def start(message, user, session_key):
    trace = {"id": uuid.uuid4().hex[:8], "time": time.strftime("%Y-%m-%d %H:%M:%S"),
             "user": getattr(user, "id", None), "session": str(session_key)[:8],
             "message": mask(message)[:300], "steps": [], "_start": time.monotonic()}
    _current.set(trace)
    return trace


def step(kind, name, ok=True, ms=None):
    trace = _current.get()
    if trace is not None:
        trace["steps"].append({"kind": kind, "name": str(name), "ok": ok, "ms": ms})


def finish(trace, route, reply="", error=""):
    trace.update(route=route, reply=mask(reply)[:300], error=mask(error)[:300],
                 ms=int((time.monotonic() - trace.pop("_start")) * 1000))
    _current.set(None)
    line = json.dumps(trace, ensure_ascii=False)
    logger.warning("[ai_trace] id=%s route=%s ms=%s", trace["id"], route, trace["ms"])
    try:
        path().parent.mkdir(exist_ok=True)
        with open(path(), "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError as exc:   # log na likh sake to chat nahi rukni chahiye
        logger.warning("[ai_trace] file nahi likhi: %s", exc)
