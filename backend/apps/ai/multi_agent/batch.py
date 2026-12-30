# PATH: apps/ai/multi_agent/batch.py
"""
ADMIN: aik message mein kai kaam. Har kaam maujooda handlers se hi plan aur execute hota hai
(wahi checks), sirf sab ka preview aik table mein aur "confirm" aik baar.
"""
import logging
import re

from django.core.cache import cache

from .admin_actions import _CANCEL, _CONFIRM, PENDING_SECONDS, SUGGESTIONS
from .full_list import _statuses
from .privacy import public_error

logger = logging.getLogger("ai.multi_agent")

MAX_ACTIONS = 10
_VERB = re.compile(
    r"\b(approve\w*|reject\w*|cancel\w*|ship\w*|deliver(ed)?|delete|remove|hata\w*|update|change|badal\w*|add|create|"
    r"bana\w*|set|pause|resume|activate|deactivate|mark|resolve\w*|close\w*|bhej\w*|send|lagao|lagado|karo|krdo|"
    r"kardo|(kar|kr)\s+(do|dein))\b", re.I)
_CHANGE = re.compile(r"\b(kar|kr|karo|kro|krdo|kardo|mark|update|change|approve|reject|cancel|ship|deliver)\b", re.I)
_QUESTION = re.compile(r"\?|\b(kaise|how|kyun|why|kya|dikha\w*|show|list|batao|btao)\b", re.I)
_SPLIT = re.compile(r"(\s*,\s*(?:(?:aur|or|and)\s+)?|\s+(?:aur|or|and|phir|then)\s+)", re.I)
_ORDER_NO = re.compile(r"\bORD-\d{4}-\d+\b", re.I)
_REASON = re.compile(r"\b(?:wajah|reason)\b\s*:?\s*(.+)$", re.I | re.S)


def _clauses(text):
    """Alag alag kaam. Jis tukre mein koi fe'l nahi wo agle (ya pichle) kaam ka hissa hai."""
    out = []
    for line in re.split(r"[;\n]+", text):
        head, colon, tail = line.partition(":")      # ':' ke baad wajah / message: wahan nahi torte
        pieces = _SPLIT.split(head)
        found, carry = [], ""
        for index in range(0, len(pieces), 2):
            carry += pieces[index]
            if _VERB.search(carry):
                found.append(carry.strip())
                carry = ""
            elif index + 1 < len(pieces):
                carry += pieces[index + 1]
        if carry.strip():
            if found:
                found[-1] += " " + carry.strip()
            else:
                found.append(carry.strip())
        if found:
            found[-1] += colon + tail
            out += found
    # bina fe'l wali line ("name: Ali") alag kaam nahi
    merged, waiting = [], ""
    for clause in out:
        if _VERB.search(clause.partition(":")[0]):
            merged.append(f"{waiting}\n{clause}".strip())
            waiting = ""
        elif merged:
            merged[-1] += "\n" + clause
        else:
            waiting = f"{waiting}\n{clause}".strip()
    return merged or ([waiting] if waiting else [])


# in mein ':' ke baad customer / post ke liye likha gaya text hota hai: usay kabhi kaamon mein nahi torte
_FREE_TEXT = re.compile(r"\b(whats\s*app|reply|jawab|respond|notification|message|caption|campaign)\b", re.I)


def _expand(clause):
    """'ORD-1, ORD-2 ki payments reject karo' -> har order ka alag kaam. (commands, sawal)"""
    head = clause.split(":", 1)[0]
    head = _REASON.sub("", head)
    numbers = list(dict.fromkeys(n.upper() for n in _ORDER_NO.findall(head)))
    kind = re.search(r"\b(payment|qr|return)s?\b", head, re.I)
    approve = bool(re.search(r"\b(approve\w*|manzoor)\b", head, re.I))
    reject = bool(re.search(r"\breject\w*\b", head, re.I))
    if not (numbers and kind and approve != reject) or re.search(r"\brefund\b", head, re.I):
        return [clause], None
    noun = "return" if kind[1].lower() == "return" else "payment"
    reason = _REASON.search(clause)
    if noun == "payment" and reject and not reason:
        example = f"'{', '.join(numbers)} ki payments reject karo wajah: ghalat screenshot'"
        return [], f"In payments ko reject karne ki wajah bhi likhein, jaise {example}"
    tail = f" wajah: {reason[1].strip()}" if reason else ""
    verb = "approve" if approve else "reject"
    return [f"{n} {noun} {verb} karo{tail}" for n in numbers], None


def _plan_one(command, user, key, trusted):
    """(slot, pending, preview). pending None ho to preview mein wajah hai."""
    from .admin_actions import handle as admin_actions
    from .direct_actions import handle as direct_actions
    from .discount_create import handle as discount_create
    from .extended import handle as extended
    from .guided import handle as guided

    reply = guided(command, user, key, trusted=trusted)
    if reply is not None:
        state = cache.get(f"multi_agent:guided:{user.id}:{key}") or {}
        cache.delete(f"multi_agent:guided:{user.id}:{key}")
        if "ops" in state:
            return "guided", state, "; ".join(op[2] for op in state["ops"])
        return None, None, reply[0]

    handlers = (
        lambda: direct_actions(command, user, key, trusted=trusted),
        lambda: admin_actions(command, user, key, trusted=trusted),
        lambda: discount_create(command, user, key, trusted=trusted),
        lambda: extended(command, user, key, "admin", None, limited=not trusted),
    )
    for run in handlers:
        reply = run()
        if reply is None:
            continue
        for slot in ("direct", "admin"):
            name = f"multi_agent:{slot}:{user.id}:{key}"
            pending = cache.get(name)
            if pending:
                cache.delete(name)
                return slot, pending, reply[0]
        return None, None, reply[0]
    return None, None, "Ye kaam samajh nahi aaya."


def _cell(text):
    return str(text).replace("|", "/").replace("\n", " ").strip()


def _detail(preview):
    """Akele preview se (pehle → ab, screenshot / warning / note) do cells."""
    changes, amount, notes = [], "", []
    for line in (l.strip() for l in preview.split("\n")):
        if not line or "'confirm'" in line or set(line) <= set("|-"):
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) == 3 and cells[2] != "Ab hoga":
                if cells[0] == "Amount":
                    amount = cells[1]
                elif cells[0] in ("Category", "Product", "Discount"):
                    changes.insert(0, f"{cells[0]}: {cells[1]}")
                elif cells[1] != cells[2]:
                    changes.append(f"{cells[0]}: {cells[1]} → {cells[2]}")
        elif not line.endswith(("hogi:", "hoga:")):
            notes.append(line.lstrip("- "))
    if amount:
        changes.insert(0, amount)
    if not changes:
        changes, notes = notes, []
    return _cell("; ".join(changes)) or "-", _cell("; ".join(notes)) or "-"


def _execute(items, user, session_key, trusted):
    from .admin_actions import handle as admin_actions
    from .direct_actions import handle as direct_actions
    from .guided import handle as guided

    rows, done = [], 0
    for index, item in enumerate(items, 1):
        key = f"{session_key}#batch{index}"
        cache.set(f"multi_agent:{item['slot']}:{user.id}:{key}", item["pending"], PENDING_SECONDS)
        run = {"direct": direct_actions, "admin": admin_actions,
               "guided": lambda text, u, k, trusted: guided(text, u, k, trusted=trusted)}[item["slot"]]
        try:
            reply = run("confirm", user, key, trusted=trusted)
            result = reply[0] if reply else "❌ Ye kaam nahi hua."
        except Exception as exc:
            logger.exception("[multi_agent] batch kaam fail")
            result = f"❌ Ye kaam nahi hua: {public_error(exc)}"
        result = result.split("\n\n|")[0]      # guided ke kai items ka khulasa
        done += result.startswith("✅")
        rows.append(f"| {index} | {_cell(item['command'])} | {_cell(result)} |")
    head = (f"✅ Saare {done} kaam mukammal ho gaye hain." if done == len(items)
            else f"⚠️ {len(items)} mein se {done} kaam mukammal hue, baqi neeche dekhein.")
    return head + "\n\n| # | Kaam | Natija |\n|---|---|---|\n" + "\n".join(rows)


def handle(user_message, user, session_key, trusted=True):
    """(text, None, suggestions) ya None (aik hi kaam: purana raasta)."""
    text = (user_message or "").strip()
    key = f"multi_agent:batch:{user.id}:{session_key}"
    pending = cache.get(key)

    if _CONFIRM.match(text):
        # delete() sirf ek request ko True deta hai: kaam do baar nahi chalta
        if not pending or not cache.delete(key):
            return None
        return _execute(pending, user, session_key, trusted), None, []
    if pending:
        cache.delete(key)
        if _CANCEL.match(text):
            return f"❌ Theek hai, {len(pending)} kaam cancel kar diye gaye hain. Koi badlav nahi hua.", None, []

    head = text.split(":", 1)[0]
    # "cancelled, shipped or delivered orders ki details do": ye dekhna hai, badalna nahi
    if (_statuses(head) and re.search(r"\borders?\b", head, re.I) and not _CHANGE.search(head)):
        return None
    if _QUESTION.search(head) or (":" in text and _FREE_TEXT.search(head)):
        return None
    commands, problems, clauses = [], [], _clauses(text)
    for clause in clauses:
        expanded, problem = _expand(clause)
        commands += expanded
        if problem:
            problems.append(problem)
    if len(commands) + len(problems) < 2:
        return (problems[0], None, []) if problems and len(_ORDER_NO.findall(text)) > 1 else None
    if len(commands) > MAX_ACTIONS:
        return f"Aik message mein zyada se zyada {MAX_ACTIONS} kaam likhein.", None, []

    items = []
    for index, command in enumerate(commands, 1):
        try:
            slot, action, preview = _plan_one(command, user, f"{session_key}#batch{index}", trusted)
        except Exception as exc:
            logger.exception("[multi_agent] batch preview fail")
            slot, action, preview = None, None, public_error(exc)
        if action:
            items.append({"slot": slot, "pending": action, "command": command, "preview": preview})
        else:
            problems.append(f"{command}: {preview}")

    skipped = "\n\n".join(problems)
    if not items:
        return skipped or None, None, []
    # sirf is batch ka "confirm" chale, koi purana pending nahi
    cache.delete_many([f"multi_agent:{n}:{user.id}:{session_key}" for n in ("admin", "direct")])
    cache.set(key, items, PENDING_SECONDS)
    rows = "\n".join("| " + " | ".join([str(i), _cell(x["command"]), *((_cell(x["preview"]), "-") if x["slot"] == "guided" else _detail(x["preview"]))]) + " |"
                     for i, x in enumerate(items, 1))
    out = f"Ye {len(items)} kaam honge:\n\n| # | Kaam | Pehle → Ab | Screenshot / Note |\n|---|---|---|---|\n{rows}"
    if skipped:
        out += f"\n\n⚠️ Ye shamil NAHI hain:\n\n{skipped}"
    return f"{out}\n\nSab karne ke liye 'confirm' likhein, warna 'cancel'.", None, SUGGESTIONS