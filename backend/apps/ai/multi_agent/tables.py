# PATH: apps/ai/multi_agent/tables.py
"""
Chat ke jawab ki list ("- ..." ya "1. ...") ko markdown table banata hai.
Sirf dikhane ke liye: asal text metadata["plain"] mein rehta hai aur AI ki history usi se banti hai.
"""
import re

_ITEM = re.compile(r"^\s*(?:[-*•]|(\d{1,3})[.)])\s+(.+?)\s*$")
_LABEL = r"[A-Za-z][A-Za-z _]{0,30}"
_NEXT_PAIR = re.compile(rf", (?={_LABEL}: )")
_PRODUCT = re.compile(r"^(.+?): (Rs [^,]+)(?:, stock ([^,]+))?(?:, SKU (.+))?$")
# "Naam: Rs 2000 (Eid Sale mein 20% off, pehle Rs 2500)"
_OFFER = re.compile(r"^\**(.+?)\**: (Rs [\d,.]+)\s*\((.*?)(?:,\s*)?(?:pehle|was|before)\s*(Rs [\d,.]+)\)\.?$", re.I)


def _title(label):
    label = label.strip().replace("_", " ")
    return label[:1].upper() + label[1:]


def _pairs(text):
    """'order number: X, amount: 5' -> {'Order number': 'X', 'Amount': '5'}, warna None."""
    out = {}
    for part in _NEXT_PAIR.split(text):
        found = re.match(rf"^({_LABEL}): (.*)$", part)
        if not found:
            return None
        out[_title(found[1])] = found[2]
    return out


def _render(headers, rows):
    def line(cells):
        return "| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |"

    return [line(headers), "|" + "---|" * len(headers), *(line(r) for r in rows)]


def _table(items):
    """items: [(number ya None, text)]"""
    texts = [text for _, text in items]

    offers = [_OFFER.match(t) for t in texts]
    plain = [_PRODUCT.match(t) for t in texts]
    if any(offers) and all(o or p for o, p in zip(offers, plain)):
        rows = [[o[1], o[2], o[4], o[3].strip() or "-"] if o else [p[1], p[2], "-", "-"]
                for o, p in zip(offers, plain)]
        return _render(["Product", "Price", "Old price", "Offer"], rows)

    # products: "Naam: Rs 100, stock 3, SKU x"
    products = [_PRODUCT.match(t) for t in texts]
    if all(products):
        headers, columns = ["Product", "Price"], [1, 2]
        for index, name in ((3, "Stock"), (4, "SKU")):
            if any(p[index] for p in products):
                headers.append(name)
                columns.append(index)
        return _render(headers, [[p[i] or "-" for i in columns] for p in products])

    pairs = [_pairs(t) for t in texts]
    if all(pairs):
        # har line mein kai fields: har field aik column
        if any(len(p) > 1 for p in pairs):
            headers = list(dict.fromkeys(key for p in pairs for key in p))
            return _render(headers, [[p.get(h, "-") for h in headers] for p in pairs])
        return _render(["Detail", "Value"], [next(iter(p.items())) for p in pairs])

    numbered = items[0][0] is not None
    return _render(["#", "Option" if numbered else "Name"],
                   [[number or i, text] for i, (number, text) in enumerate(items, 1)])


def tabulate(text):
    """Do ya zyada list lines -> table. Baqi text waisa hi rehta hai."""
    if not isinstance(text, str) or not text:
        return text
    out, items, raw = [], [], []

    def flush(following=""):
        if len(items) >= 2 or (items and (_PRODUCT.match(items[0][1]) or _OFFER.match(items[0][1]))):
            if out and out[-1].strip():
                out.append("")          # table se pehle khali line zaroori hai
            out.extend(_table(items))
            if following.strip():
                out.append("")
        else:
            out.extend(raw)
        items.clear()
        raw.clear()

    for line in text.split("\n"):
        found = _ITEM.match(line)
        if found:
            items.append((found[1], found[2]))
            raw.append(line)
        else:
            flush(line)
            out.append(line)
    flush()
    return "\n".join(out)
