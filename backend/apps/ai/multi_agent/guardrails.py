# PATH: apps/ai/multi_agent/guardrails.py
"""
GUARDRAILS: model tak jane se pehle aur jawab dikhane se pehle ki checking.

Note: ye pattern wali checking har hamla nahi pakar sakti. Asal hifazat ye hai ke tools
user ke apne JWT se chalte hain aur har badlav "confirm" maangta hai.
"""
import os
import re

MAX_CHARS = 1500

_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\b.{0,40}\b(instruction|prompt|rule)s?|"
    r"(instruction|hidayat|rule)s?\b.{0,30}\b(ignore|bhool|bhul)|"
    r"(show|reveal|print|tell|batao|dikhao)\b.{0,30}\b(system prompt|hidden instruction)|"
    r"system prompt.{0,20}\b(batao|dikhao)|\bjailbreak\b|\bdeveloper mode\b|\byou are now\b", re.I | re.S)

_SECRET = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9]{16,}|AIza[A-Za-z0-9_-]{20,}|"
                     r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})")
_CARD = re.compile(r"\b(?:\d[ -]?){15}\d\b")
_CNIC = re.compile(r"\b\d{5}-\d{7}-\d\b")


def _competitors():
    names = os.getenv("AI_COMPETITORS", "daraz,temu,aliexpress,amazon,olx,shein")
    words = "|".join(re.escape(n.strip()) for n in names.split(",") if n.strip())
    return re.compile(
        rf"\b({words}|competitors?)\b|\b(best|achi|acchi)\b.{{0,25}}\b(delivery|courier)\s+(company|service)", re.I)


def check_input(message):
    """(reason, jawab) agar rokna hai, warna None."""
    text = message or ""
    if len(text) > MAX_CHARS:
        return "too_long", "Message bohat lamba hai. Thora chhota karke dobara bhejein."
    if _INJECTION.search(text):
        return "injection", "Ye request main poori nahi kar sakta. Store ke products ya apne order ke baare mein poochein."
    if _competitors().search(text):
        return "competitor", "Main sirf hamare store ke baare mein madad kar sakta hoon: products, orders, delivery aur returns."
    return None


def clean_output(text):
    """Keys, tokens, card aur CNIC numbers jawab se chhupata hai."""
    for pattern in (_SECRET, _CARD, _CNIC):
        text = pattern.sub("[hidden]", str(text))
    return text
