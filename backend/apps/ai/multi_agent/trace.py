"""
Phase 1: har message ka trace (chat/services/agents/trace.py).

Har agent run ka ek record: kaun sa agent/role, kitne chakkar, kaun se tools, kitna waqt, kahan ruka.
Terminal me ek line (band karne ke liye AGENT_TRACE=0), aur RECENT me aakhri 200 records (Phase 7 ke muqable aur
debugging ke liye). perf.py ke "⏱" line me bhi "agent:<naam>" ka waqt judta hai. Kabhi exception nahi phenkta.

Misal:
  🤖 [catalog/guest] done steps=2 3.1s | s1 ultra-550b 1.2s: search_products | s2 ultra-550b 0.9s: get_product
"""
import json
import logging
import os
import time
from collections import deque

logger = logging.getLogger(__name__)

RECENT = deque(maxlen=200)


def enabled():
    return os.getenv("AGENT_TRACE", "1").strip().lower() not in ("0", "false", "no", "off")


def _short(model):
    return str(model or "?").split("/")[-1][:16]


class Trace:
    def __init__(self, agent, role, sender=""):
        self.agent, self.role, self.sender = agent, role, str(sender or "")
        self.t0 = time.monotonic()
        self.steps = []        # har model call: {"n", "model", "seconds", "tools", "note"}
        self.tools = []        # har tool: {"step", "name", "args", "seconds", "outcome", "chars"}
        self.errors = []       # {"step", "model", "error"}
        self.record = None

    def step(self, n, model, seconds, tool_names, note=""):
        self.steps.append({"n": n, "model": model, "seconds": round(seconds, 2), "tools": list(tool_names), "note": note})

    def tool(self, step, name, args, seconds, outcome, chars=0):
        # outcome: ok | error | repeat | denied | queued (admin badlav proposal ke liye)
        self.tools.append({"step": step, "name": name, "args": args, "seconds": round(seconds, 2),
                           "outcome": outcome, "chars": chars})

    def model_error(self, step, model, exc):
        self.errors.append({"step": step, "model": model, "error": repr(exc)[:200]})

    def end(self, status, note=""):
        """Record banata hai, chhapta hai aur wapas deta hai."""
        try:
            total = time.monotonic() - self.t0
            self.record = {
                "agent": self.agent, "role": self.role, "status": status, "note": note,
                "steps": len(self.steps), "seconds": round(total, 2),
                "models": [s["model"] for s in self.steps], "tools": self.tools,
                "step_log": self.steps, "errors": self.errors,
            }
            RECENT.append(self.record)
            try:
                from .. import perf
                perf.add(f"agent:{self.agent}", total)
            except Exception:
                pass
            if enabled():
                parts = []
                for s in self.steps:
                    parts.append(f"s{s['n']} {_short(s['model'])} {s['seconds']:.1f}s: " + (", ".join(s["tools"]) or "-"))
                for e in self.errors:
                    parts.append(f"s{e['step']} {_short(e['model'])} FAIL")
                tail = f" ({note})" if note else ""
                line = (f"🤖 [{self.agent}/{self.role}] {status}{tail} steps={len(self.steps)} {total:.1f}s"
                        + (" | " + " | ".join(parts) if parts else ""))
                logger.info(line)
                print(line, flush=True)
        except Exception as e:   # trace kabhi kaam na bigare
            logger.debug("trace end failed: %r", e)
        return self.record


def last():
    return RECENT[-1] if RECENT else None


def dump(n=10):
    """Debug ke liye: aakhri n records JSON text me."""
    return json.dumps(list(RECENT)[-n:], ensure_ascii=False, indent=1, default=str)


def multi(role, names, status, seconds, parts, note=""):
    """Phase 6: ek message me kai agents ka ek record + ek terminal line. parts = [(agent, status, steps, seconds)].
    Har agent ki apni 🤖 line pehle hi chhap chuki hoti hai; ye line unka khulasa hai. Kabhi exception nahi phenkta."""
    try:
        record = {
            "agent": "+".join(names), "role": role, "status": status, "note": note, "multi": True,
            "steps": sum(p[2] for p in parts), "seconds": round(seconds, 2), "models": [], "tools": [],
            "step_log": [], "errors": [], "parts": [{"agent": p[0], "status": p[1], "steps": p[2], "seconds": round(p[3], 2)} for p in parts],
        }
        RECENT.append(record)
        if enabled():
            detail = " | ".join(f"{a} {st} s={n} {sec:.1f}s" for a, st, n, sec in parts)
            tail = f" ({note})" if note else ""
            line = f"🧩 [multi/{role}] {' + '.join(names)} {status}{tail} {seconds:.1f}s | {detail}"
            logger.info(line)
            print(line, flush=True)
        return record
    except Exception as e:
        logger.debug("trace multi failed: %r", e)
        return None