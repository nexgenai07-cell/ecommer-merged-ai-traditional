"""
AI providers ka EK hi darwaza (chat/services/ai_client.py): Gemini (pehla) + Groq (backup).

Baqi code pehle jaisa likhta hai:  client.with_options(timeout=..).chat.completions.create(model=.., ...)
Model ke naam se provider tay hota hai: "gemini..." -> Gemini, baqi sab -> Groq.

API keys (.env) - ek ya kai (comma se alag):
    GEMINI_API_KEYS=key1,key2        (ya GEMINI_API_KEY=key1)
    GROQ_API_KEYS=key1,key2          (ya GROQ_API_KEY=key1)

Rotation: kisi key par 429 (limit) / 401 / 403 aaye to usi waqt agli key try hoti hai aur wo key thori der chhor di jati
hai. 5xx / timeout par key nahi badalti: error upar jata hai aur caller agla MODEL try karta hai.
Note: Gemini / Groq ki limit aam taur par project / organization par hoti hai, is liye ek hi project ki kai keys se
limit nahi barhti.
"""
import base64
import logging
import os
import threading
import time

import requests
from openai import OpenAI

from . import observe

logger = logging.getLogger(__name__)

PROVIDERS = {
    # paid model (.env: NEXGEN_MODEL, NEXGEN_API_KEY). Default Claude API ka OpenAI-compatible URL.
    "nexgen": {"base": "https://api.anthropic.com/v1/", "env": "NEXGEN"},
    "gemini": {"base": "https://generativelanguage.googleapis.com/v1beta/openai/", "env": "GEMINI"},
    "groq": {"base": "https://api.groq.com/openai/v1", "env": "GROQ"},
}
GEMINI_NATIVE_BASE = "https://generativelanguage.googleapis.com/v1beta/models/"

DEFAULT_TIMEOUT = 60.0
MIN_OUTPUT_TOKENS = 1024     # reasoning models sochne ke tokens bhi isi hadd me ginte hain
RATE_COOLDOWN = 60           # 429 ke baad key itne second chhor do
BAD_KEY_COOLDOWN = 3600      # ghalat / band key
BUSY_COOLDOWN = 120          # model 503 (busy) de to itne second usay chhor kar agla model
SKIP_SIGNATURE = "skip_thought_signature_validator"

_lock = threading.Lock()
_cooldown = {}               # (provider, key, model) -> kab tak chhorni hai
_turn = {}                   # provider -> agli baari kis key ki
_busy = {}                   # model -> kab tak chhorna hai (503)


class ModelBusy(RuntimeError):
    """Model abhi 503 de chuka hai: dobara intezar ke bajaye foran agla model."""
    status_code = 503


class AIConfigError(RuntimeError):
    """Is provider ki koi API key .env me nahi."""


def provider_of(model):
    if str(model) == os.getenv("NEXGEN_MODEL", "").strip() or str(model).startswith("claude"):
        return "nexgen"
    return "gemini" if str(model).startswith("gemini") else "groq"


def api_keys(provider):
    prefix = PROVIDERS[provider]["env"]
    raw = os.getenv(f"{prefix}_API_KEYS", "") + "," + os.getenv(f"{prefix}_API_KEY", "")
    if provider == "nexgen" and not raw.strip(", "):
        raw = os.getenv("ANTHROPIC_API_KEY", "")
    keys = []
    for key in (k.strip() for k in raw.split(",")):
        if key and key not in keys:
            keys.append(key)
    return keys


def base_url(provider):
    return os.getenv(f"{PROVIDERS[provider]['env']}_BASE_URL", "").strip() or PROVIDERS[provider]["base"]


def _ordered_keys(provider, model):
    """Baari baari (round robin); jo key cooldown me hai wo aakhir me nahi, chhor di jati hai."""
    keys = api_keys(provider)
    if not keys:
        env = PROVIDERS[provider]["env"]
        raise AIConfigError(f"{env}_API_KEYS .env me set nahi hai")
    with _lock:
        start = _turn.get(provider, 0) % len(keys)
        _turn[provider] = start + 1
        keys = keys[start:] + keys[:start]
        now = time.monotonic()
        ready = [k for k in keys if _cooldown.get((provider, k, model), 0) <= now]
    return ready or keys[:1]     # sab cooldown me hon to bhi ek koshish


def _key_problem(status, text):
    """Is error par agli key try karni chahiye? Han to cooldown ke second, warna None."""
    if "request too large" in text.lower():
        return None              # request hi limit se bari hai: doosri key ya intezar se kuch nahi hoga
    if status == 429:
        return RATE_COOLDOWN
    if status in (401, 403) or (status == 400 and "api key" in text.lower()):
        return BAD_KEY_COOLDOWN
    return None


def _mark(provider, key, model, seconds):
    with _lock:
        _cooldown[(provider, key, model)] = time.monotonic() + seconds
    logger.warning("[ai] %s key ...%s (%s) %ss ke liye chhor di", provider, key[-4:], model, seconds)


def _fix_tool_history(provider, messages):
    """
    Gemini 3 pichle tool calls ke saath `thought_signature` wapas mangta hai (na ho to 400). Groq ke banaye hue calls me
    wo hota hi nahi, is liye Google ka bataya hua skip value lagate hain. Groq ko ye extra field nahi bhejte.
    """
    out = []
    for message in messages:
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        if not calls:
            out.append(message)
            continue
        fixed = []
        for index, call in enumerate(calls):
            call = dict(call)
            if provider != "gemini":
                call.pop("extra_content", None)
            elif index == 0 and not (call.get("extra_content") or {}).get("google", {}).get("thought_signature"):
                call["extra_content"] = {"google": {"thought_signature": SKIP_SIGNATURE}}
            fixed.append(call)
        out.append({**message, "tool_calls": fixed})
    return out


def _default_effort(model):
    if "qwen" in model:
        return "none"
    if "gpt-oss" in model or model.startswith("gemini"):
        return os.getenv("AI_REASONING_EFFORT", "").strip() or "low"
    return None


def prepare(model, kwargs):
    """Provider ke hisab se request saaf karo (nayi dict; caller ki cheezein nahi badalti)."""
    provider = provider_of(model)
    params = dict(kwargs)
    params.pop("extra_body", None)
    if provider == "nexgen":
        params.pop("temperature", None)   # paid Claude model isay 400 se wapas kar deta hai
    if "messages" in params:
        params["messages"] = _fix_tool_history(provider, params["messages"])
    effort = _default_effort(model)
    if effort:
        params.setdefault("reasoning_effort", effort)
    if params.get("max_tokens") and params.get("reasoning_effort") != "none":
        params["max_tokens"] = max(params["max_tokens"], MIN_OUTPUT_TOKENS)
    return params


def _without_rejected_option(params, exc):
    """400 / 422 me koi optional cheez reject hui ho to us ke baghair wali params, warna None."""
    if getattr(exc, "status_code", None) not in (400, 422):
        return None
    text = str(exc).lower()
    if "temperature" in params and "temperature" in text:
        return {k: v for k, v in params.items() if k != "temperature"}
    if "reasoning_effort" in params and ("reasoning" in text or "thinking" in text):
        return {k: v for k, v in params.items() if k != "reasoning_effort"}
    if params.get("tool_choice") == "required" and "tool_choice" in text:
        return {**params, "tool_choice": "auto"}
    return None


class _Completions:
    def __init__(self, owner):
        self.owner = owner

    def create(self, *, model, **kwargs):
        started = time.monotonic()
        ok = False
        try:
            result = self._create(model=model, **kwargs)
            ok = True
            return result
        finally:   # observability: kaun sa model chala, kitni der
            observe.step("model", model, ok, int((time.monotonic() - started) * 1000))

    def _create(self, *, model, **kwargs):
        provider = provider_of(model)
        if _busy.get(model, 0) > time.monotonic():
            raise ModelBusy(f"{model} abhi busy hai")
        params = prepare(model, kwargs)
        last_error = None
        for key in _ordered_keys(provider, model):
            sdk = OpenAI(base_url=base_url(provider), api_key=key,
                         timeout=self.owner.timeout, max_retries=self.owner.max_retries)
            try:
                try:
                    return sdk.chat.completions.create(model=model, **params)
                except Exception as exc:
                    retry = _without_rejected_option(params, exc)
                    if retry is None:
                        raise
                    return sdk.chat.completions.create(model=model, **retry)
            except Exception as exc:
                if getattr(exc, "status_code", None) == 503:
                    _busy[model] = time.monotonic() + BUSY_COOLDOWN
                    raise
                seconds = _key_problem(getattr(exc, "status_code", None), str(exc))
                if seconds is None:
                    raise
                _mark(provider, key, model, seconds)
                last_error = exc
        raise last_error


class _Chat:
    def __init__(self, owner):
        self.completions = _Completions(owner)


class AIClient:
    """OpenAI client jaisi shakal: .chat.completions.create() aur .with_options()."""

    def __init__(self, timeout=DEFAULT_TIMEOUT, max_retries=0):
        self.timeout = timeout
        self.max_retries = max_retries
        self.chat = _Chat(self)

    def with_options(self, timeout=None, max_retries=None):
        return AIClient(self.timeout if timeout is None else timeout,
                        self.max_retries if max_retries is None else max_retries)


client = AIClient()


# ------------------------------------------------------------------ Gemini native (TTS, image generation)
class GeminiHTTPError(RuntimeError):
    def __init__(self, status_code, text):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}: {text[:300]}")


def gemini_generate(model, body, timeout=60):
    """models/{model}:generateContent (OpenAI-compat me TTS / image nahi, is liye seedha REST). Keys rotate hoti hain."""
    url = (os.getenv("GEMINI_NATIVE_URL", "").strip() or GEMINI_NATIVE_BASE) + f"{model}:generateContent"
    last_error = None
    for key in _ordered_keys("gemini", model):
        resp = requests.post(url, headers={"x-goog-api-key": key}, json=body, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
        last_error = GeminiHTTPError(resp.status_code, resp.text)
        seconds = _key_problem(resp.status_code, resp.text)
        if seconds is None:
            raise last_error
        _mark("gemini", key, model, seconds)
    raise last_error


def inline_data(response):
    """generateContent ke jawab se pehla (bytes, mime). Na ho to (None, '')."""
    for candidate in response.get("candidates") or []:
        for part in (candidate.get("content") or {}).get("parts") or []:
            data = part.get("inlineData") or part.get("inline_data")
            if data and data.get("data"):
                return base64.b64decode(data["data"]), data.get("mimeType") or data.get("mime_type") or ""
    return None, ""


# ------------------------------------------------------------------ Speech to text
def _models(env_name, default):
    items = [m.strip() for m in os.getenv(env_name, "").split(",") if m.strip()]
    return items or default


def transcribe(wav_bytes, language=None, timeout=30):
    """Pehle Groq Whisper (STT ke liye tez), na chale to Gemini (audio input). language None = khud pehchane."""
    errors = []
    for model in _models("STT_MODELS", ["whisper-large-v3", "gemini-3.5-flash-lite"]):
        try:
            if provider_of(model) == "groq":
                return _whisper(model, wav_bytes, language, timeout)
            return _gemini_transcribe(model, wav_bytes, language, timeout)
        except Exception as exc:
            errors.append(f"{model}: {str(exc)[:200]}")
            logger.warning("[ai] STT %s failed: %s", model, exc)
    raise RuntimeError("STT fail: " + " | ".join(errors))


def _whisper(model, wav_bytes, language, timeout):
    last_error = None
    for key in _ordered_keys("groq", model):
        sdk = OpenAI(base_url=base_url("groq"), api_key=key, timeout=timeout, max_retries=0)
        extra = {"language": language} if language else {}
        try:
            result = sdk.audio.transcriptions.create(model=model, file=("voice.wav", wav_bytes, "audio/wav"), **extra)
            return (result.text or "").strip()
        except Exception as exc:
            seconds = _key_problem(getattr(exc, "status_code", None), str(exc))
            if seconds is None:
                raise
            _mark("groq", key, model, seconds)
            last_error = exc
    raise last_error


def _gemini_transcribe(model, wav_bytes, language, timeout):
    hint = " The speech is in English; write it in English." if language == "en" else ""
    completion = client.with_options(timeout=timeout).chat.completions.create(
        model=model,
        temperature=0,
        max_tokens=2000,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": "Transcribe this audio word for word. Output only the transcript, "
                                     "or nothing if there is no speech." + hint},
            {"type": "input_audio",
             "input_audio": {"data": base64.b64encode(wav_bytes).decode("ascii"), "format": "wav"}},
        ]}],
    )
    return (completion.choices[0].message.content or "").strip()