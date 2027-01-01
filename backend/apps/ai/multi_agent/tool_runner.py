# PATH: apps/ai/multi_agent/tool_runner.py
"""
ecommerce_tools (MCP tools) ko e-commerce backend ke ANDAR hi chalata hai.
Alag MCP process nahi. Har call request wale user ke apne JWT se jati hai,
is liye permissions aap ki maujooda REST API hi check karti hai.

Use (sync code se):
    run_tool("search_products", {"query": "shirt"})                 # guest
    run_tool("list_my_orders", {...}, user=request.user)            # login user

Note: ye tool wahi chalata hai jo maanga jaye. Kaun sa agent kaun sa tool
dekh sakta hai, aur write se pehle Confirm, ye agle steps (registry) ka kaam hai.
"""
import asyncio
import json
import os
import sys
import threading
import time

from django.conf import settings
from rest_framework_simplejwt.tokens import AccessToken

from . import live, observe

_TOOLS_DIR = str(settings.BASE_DIR / "ecommerce_tools")
_lock = threading.Lock()
_loaded = None


class ToolError(Exception):
    """Tool nahi chala (API error, ghalat arguments, ghalat naam)."""


def _load():
    """MCP tools ek hi baar load hote hain (pehli call par)."""
    global _loaded
    with _lock:
        if _loaded is None:
            if _TOOLS_DIR not in sys.path:
                sys.path.insert(0, _TOOLS_DIR)
            os.environ["ECOMMERCE_API_BASE_URL"] = settings.INTERNAL_API_URL.rstrip("/") + "/api/v1"

            from common.api_client import client, token_override
            from mcp_server.server import mcp

            # .env me koi token ho bhi to guest ko na mile
            client.token = ""
            _loaded = (mcp, token_override)
    return _loaded


def _parse(result):
    # mcp ke versions (content) ya (content, structured) dete hain
    if isinstance(result, tuple):
        result = result[0]
    if isinstance(result, dict):
        return result
    texts = [getattr(item, "text", "") for item in result]
    values = []
    for text in texts:
        try:
            values.append(json.loads(text))
        except ValueError:
            values.append(text)
    return values[0] if len(values) == 1 else values


def run_tool(name, arguments=None, user=None):
    """
    Returns {"status_code": ..., "data": ...}. Masla ho to ToolError.
    Sirf sync code se bulayein (async consumer me sync_to_async ke andar).
    """
    mcp, token_override = _load()
    token = None
    if user is not None and user.is_authenticated:
        token = str(AccessToken.for_user(user))

    ctx = token_override.set(token)
    started = time.monotonic()
    ok = False
    try:
        result = asyncio.run(mcp.call_tool(name, arguments or {}))
        ok = True
        live.mark_tool(name)
    except Exception as exc:
        raise ToolError(str(exc)) from exc
    finally:
        token_override.reset(ctx)   # ek user ka token doosre tak na jaye
        observe.step("tool", name, ok, int((time.monotonic() - started) * 1000))
    return _parse(result)