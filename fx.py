"""US dollar figures beside local-currency amounts (Dec 10 2026).

Feedback from the Freeman Chair: "local currency first (i.e. 8.52 trillion
RMB / X trillion USD)". The model writes the amount as its source gives it;
this module adds the dollar figure from the morning's exchange rates, so the
conversion is arithmetic the program did, not a number the model produced.

    add_usd("China-ASEAN trade reached ¥8.52 trillion", {"CNY": 7.1})
    -> "China-ASEAN trade reached ¥8.52 trillion ($1.2 trillion)"

An amount that already has a dollar figure beside it, or that sits inside a
quotation, is left alone. A currency with no rate that morning is left alone.
"""
from __future__ import annotations

import re

# Prefix symbols and codes, longest first so "NT$" wins over "$".
_PREFIX = [
    ("NT$", "TWD"), ("HK$", "HKD"), ("S$", "SGD"), ("B$", "BND"),
    ("RMB", "CNY"), ("CNY", "CNY"), ("¥", "CNY"), ("￥", "CNY"),
    ("RM", "MYR"), ("MYR", "MYR"), ("Rp", "IDR"), ("IDR", "IDR"),
    ("฿", "THB"), ("THB", "THB"), ("₱", "PHP"), ("PHP", "PHP"), ("P", None),
    ("VND", "VND"), ("₫", "VND"), ("SGD", "SGD"), ("TWD", "TWD"), ("HKD", "HKD"),
    ("KHR", "KHR"), ("LAK", "LAK"), ("MMK", "MMK"), ("BND", "BND"),
]
# Suffix words after the number.
_SUFFIX = [
    ("yuan", "CNY"), ("renminbi", "CNY"), ("RMB", "CNY"),
    ("ringgit", "MYR"), ("rupiah", "IDR"), ("baht", "THB"),
    ("pesos", "PHP"), ("peso", "PHP"), ("dong", "VND"), ("VND", "VND"), ("₫", "VND"),
    ("riel", "KHR"), ("kip", "LAK"), ("kyat", "MMK"),
    ("New Taiwan dollars", "TWD"), ("Taiwan dollars", "TWD"),
    ("Hong Kong dollars", "HKD"), ("Singapore dollars", "SGD"), ("Brunei dollars", "BND"),
]
_SCALE = {"trillion": 1e12, "tn": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9,
          "million": 1e6, "mn": 1e6, "m": 1e6, "thousand": 1e3}

_NUM = r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?"
_SCALE_RX = r"(?:\s?(trillion|billion|million|thousand|tn|bn|mn)\b|(b|m)\b)?"
_prefix_alt = "|".join(re.escape(p) for p, c in _PREFIX if c)
_suffix_alt = "|".join(re.escape(w) for w, _ in sorted(_SUFFIX, key=lambda x: -len(x[0])))
_RX_PREFIX = re.compile(rf"(?<![A-Za-z$])({_prefix_alt})\s?{_NUM}{_SCALE_RX}")
_RX_SUFFIX = re.compile(rf"(?<![\w$.,]){_NUM}{_SCALE_RX}\s({_suffix_alt})\b")
# Already converted: "(US$1.2 billion)", "($1.2 billion)", "or $1.2 billion", "about USD 1.2 billion".
_HAS_USD = re.compile(r"^\s*(?:\(\s*(?:about\s+|around\s+|roughly\s+|~)?(?:US\$|\$|USD)|,?\s*(?:or|about|around)\s+(?:US\$|\$|USD))")


def rates_from_markets(markets: dict | None) -> dict:
    """{"SGD": 1.29, ...}: units per US dollar, from collect's usd_* entries."""
    out = {}
    for key, v in (markets or {}).items():
        if not key.startswith("usd_") or key == "usd_cnh" or not isinstance(v, dict) or v.get("unavailable"):
            continue
        try:
            rate = float(str(v.get("value", "")).replace(",", ""))
        except ValueError:
            continue
        if rate > 0:
            out[key[4:].upper()] = rate
    if "SGD" in out and "BND" not in out:
        out["BND"] = out["SGD"]                  # the Brunei dollar is pegged at par
    return out


def _usd_text(usd: float) -> str:
    for word, unit in (("trillion", 1e12), ("billion", 1e9), ("million", 1e6)):
        if usd >= unit:
            x = usd / unit
            s = f"{x:,.0f}" if x >= 100 else (f"{x:.1f}" if x >= 10 else f"{x:.2f}")
            s = s.rstrip("0").rstrip(".") if "." in s else s
            return f"${s} {word}"
    if usd >= 100:
        return f"${usd:,.0f}"
    return f"${usd:,.2f}"


def _amount(whole: str, frac: str | None, scale_word: str | None, short: str | None) -> float:
    n = float(whole.replace(",", "") + ("." + frac if frac else ""))
    return n * _SCALE.get((scale_word or short or "").lower(), 1)


def _quoted_spans(text: str) -> list[tuple[int, int]]:
    spans, stack = [], None
    for m in re.finditer(r"[\"“”]", text):
        ch = m.group()
        if stack is None and ch in "\"“":
            stack = m.start()
        elif stack is not None and ch in "\"”":
            spans.append((stack, m.end()))
            stack = None
    return spans


def add_usd(text: str, rates: dict) -> str:
    """The text with "($X)" after each local-currency amount it can convert."""
    if not text or not rates or not isinstance(text, str):
        return text
    quoted = _quoted_spans(text)
    hits = []
    for rx, kind in ((_RX_PREFIX, "p"), (_RX_SUFFIX, "s")):
        for m in rx.finditer(text):
            if any(a <= m.start() < b for a, b in quoted):
                continue
            if kind == "p":
                code = dict((p, c) for p, c in _PREFIX if c)[m.group(1)]
                whole, frac, sw, sh = m.group(2), m.group(3), m.group(4), m.group(5)
            else:
                code = dict(_SUFFIX)[m.group(5)]
                whole, frac, sw, sh = m.group(1), m.group(2), m.group(3), m.group(4)
            if code == "CNY" and re.search(r"\byen\b|Japan", text[max(0, m.start() - 40):m.end() + 20]):
                continue
            rate = rates.get(code)
            if not rate:
                continue
            end = m.end()
            if _HAS_USD.match(text[end:end + 30]):
                continue
            amt = _amount(whole, frac, sw, sh)
            if amt <= 0:
                continue
            hits.append((end, f" ({_usd_text(amt / rate)})"))
    for end, ins in sorted(set(hits), reverse=True):
        text = text[:end] + ins + text[end:]
    return text


# Reader-facing fields that carry money. Quotations (statement, quote,
# original_*) are never touched: a bracket inside a quotation is not the
# speaker's.
FIELDS = ("headline", "body", "body_text", "line", "detail", "context", "so_what", "label", "amount")


def apply(digest: dict, rates: dict) -> int:
    """Convert in place across every list and the stat of the day. Returns the
    number of fields changed."""
    if not rates:
        return 0
    changed = 0

    def fix(item: dict):
        nonlocal changed
        for f in FIELDS:
            v = item.get(f)
            if isinstance(v, str):
                nv = add_usd(v, rates)
                if nv != v:
                    item[f] = nv
                    changed += 1

    for key, val in list(digest.items()):
        if isinstance(val, list):
            for it in val:
                if isinstance(it, dict):
                    fix(it)
                    for c in it.get("coverage") or []:
                        if isinstance(c, dict):
                            fix(c)
    ks = digest.get("key_stat")
    if isinstance(ks, dict):
        # The stat's figure stays as printed; its dollar value goes under it.
        num = str(ks.get("number") or "")
        conv = add_usd(num, rates)
        if conv != num and "(" in conv[len(num) - 1:]:
            ks["number_usd"] = conv[len(num):].strip().strip("()")
            changed += 1
        fix(ks)
    return changed
