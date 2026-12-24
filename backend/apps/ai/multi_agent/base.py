"""
Phase 1: Agent ki definition aur loop ka natija (chat/services/agents/base.py).

Agent = naam + prompt + tools ka group (registry.py) + hadden (steps, waqt, models).
Hadden .env se badal sakti hain (code badalne ki zaroorat nahi):

  MULTI_AGENT_ENABLED=0          # 1 likho to agents chalte hain (abhi koi purane code se juda nahi)
  AGENT_MODELS=a/b,c/d           # loop ke models (pehla pehle; fail ho to agla)
  AGENT_MAX_STEPS_<NAME>=3       # jaise AGENT_MAX_STEPS_CATALOG, AGENT_MAX_STEPS_ADMIN_INVENTORY
  AGENT_BUDGET_SECONDS=12        # poore loop ki kul hadd
  AGENT_CALL_TIMEOUT=8           # ek model call ki hadd
  AGENT_FOLLOWUP=auto            # auto | always | never  (doosra chakkar kab: loop.py ka gate)
  AGENT_TRACE=1                  # 0 likho to terminal me trace line band
"""
import os
from dataclasses import dataclass, field

from . import registry

# .env ka paid model (NEXGEN_MODEL) sab se pehle; baqi sab fallback
_PAID_MODEL = os.getenv("NEXGEN_MODEL", "").strip()
DEFAULT_MODELS = ((_PAID_MODEL,) if _PAID_MODEL else ()) + (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "openai/gpt-oss-120b",        # Groq
)

# AgentResult.status
DONE = "done"            # model ne kaha bas, ya gate ne doosra chakkar nahi diya: natija kaafi hai
WRITE = "write"          # koi badlav wala tool aaya (admin proposal / customer request_* / cart): loop wahin ruk gaya
NO_TOOL = "no_tool"      # pehle chakkar me model ne koi tool nahi chuna: caller purane raaste par jaye
MAX_STEPS = "max_steps"  # steps ki hadd
BUDGET = "budget"        # waqt ki hadd (jo mila us se jawab)
REPEAT = "repeat"        # model wohi tool wohi arguments ke saath dobara maang raha tha
CONTEXT = "context"      # natije bohot bare ho gaye
ERROR = "error"          # sab models fail
DENIED = "denied"        # is role ke liye ye agent band hai


def enabled():
    """MULTI_AGENT_ENABLED=1 ho to hi agents chalte hain (ECOMMERCE_TOOLS_ENABLED jaisa flag)."""
    return os.getenv("MULTI_AGENT_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")


def _env_float(name, default):
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return float(default)


def _env_int(name, default):
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return int(default)


def models_from_env():
    raw = os.getenv("AGENT_MODELS", "").strip()
    items = [m.strip() for m in raw.split(",") if m.strip() and not m.strip().startswith(("nvidia/", "meta/", "poolside/"))]
    return items or list(DEFAULT_MODELS)


@dataclass
class Agent:
    name: str
    prompt: str
    group: str = ""                    # registry ka agent naam (khali ho to name hi)
    max_steps: int = 3                 # loop ke ziyada se ziyada chakkar (model calls)
    models: list = field(default_factory=models_from_env)
    budget_seconds: float = 12.0       # poore loop ki kul hadd
    call_timeout: float = 8.0          # ek model call ki hadd
    min_call_seconds: float = 2.0      # itna waqt na bacha ho to naya model call shuru nahi hota
    max_tokens: int = 1200
    temperature: float = 0.1           # tool chunne me kam (faisle mustaqil rahein)
    first_tool_choice: str = "auto"    # "required" = pehle chakkar me tool call zaroori (admin ke badlav ke hukm)
    followup: str = "auto"             # auto | always | never
    max_calls_per_step: int = 4        # ek chakkar me ziyada se ziyada tool calls
    kinds: tuple = ()                  # khali = group ke saare tools; warna sirf ye qismein (registry.READ wagera). Orders agent: sirf READ
    followup_pattern: str = ""         # is agent ke liye doosre chakkar ka extra lafzi ishara (regex, loop.needs_followup)
    detail_gate: bool = True           # False = loop._DETAIL ("status / review / deliver / images...") doosra chakkar nahi kholta:
                                       # admin_orders / admin_store me ye lafz aam padhne ke jumlon me aate hain ("delivered orders dikhao")
    max_result_chars: int = 4000       # model ko wapas jane wale har natije ki hadd
    max_context_chars: int = 16000     # sab natijon ka kul size

    def __post_init__(self):
        if not self.group:
            self.group = self.name
        if self.group not in registry.AGENTS:
            raise KeyError(f"registry me agent '{self.group}' nahi hai")

    # tools: hamesha registry se aur role check ke saath (router/model ka label kaafi nahi)
    def tool_names(self):
        names = registry.tool_names(self.group)
        if not self.kinds:
            return names
        return tuple(n for n in names if registry.kind_of(n) in self.kinds)

    def schemas(self, role):
        schemas = registry.schemas_for(self.group, role)   # role allowed na ho to AgentPermissionError
        if self.kinds:
            # Qism ki hadd: jo tool is agent ko diya hi nahi gaya wo model ko dikhta nahi, aur loop me "allowed" nahi hota
            schemas = [s for s in schemas if registry.kind_of(s["function"]["name"]) in self.kinds]
        return schemas

    @classmethod
    def from_env(cls, name, prompt, default_steps=3, **kw):
        """Hadden .env se (AGENT_MAX_STEPS_<NAME>, AGENT_BUDGET_SECONDS, AGENT_CALL_TIMEOUT, AGENT_FOLLOWUP)."""
        key = name.upper()
        params = dict(
            max_steps=_env_int(f"AGENT_MAX_STEPS_{key}", default_steps),
            budget_seconds=_env_float("AGENT_BUDGET_SECONDS", 12),
            call_timeout=_env_float("AGENT_CALL_TIMEOUT", 8),
            followup=(os.getenv("AGENT_FOLLOWUP", "auto").strip().lower() or "auto"),
        )
        params.update(kw)
        return cls(name=name, prompt=prompt, **params)


@dataclass
class AgentResult:
    agent: str
    status: str
    blocks: list = field(default_factory=list)       # ["[tool {args}]\nnatija", ...]: LIVE STORE DATA ke liye
    results: list = field(default_factory=list)      # [(tool, args, natija_text)]: direct_reads ke liye
    write_calls: list = field(default_factory=list)  # [(tool, args)]: admin badlav; caller admin_actions.propose_many chalaye
    steps: int = 0                                   # kitne model calls hue
    models_used: list = field(default_factory=list)
    elapsed: float = 0.0
    note: str = ""
    # Phase 6 (kai agents ek message me): har agent ka apna natija, aur wo hisse jo ho nahi sake. Aam (ek agent) natije me khali.
    parts: list = field(default_factory=list)        # [(agent, us ka jumla, AgentResult)]
    failed: list = field(default_factory=list)       # [(agent, us ka jumla)]

    @property
    def usable(self):
        """Caller ke liye: kuch kaam ka mila? Nahi to purane raaste par jaye."""
        return bool(self.blocks or self.write_calls)