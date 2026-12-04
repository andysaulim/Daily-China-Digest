"""The four link helpers the renderer needs: who published a URL, and whether a label names it.

The Korea brief keeps these in a 1,300-line link-repair module built around its own outlet
tables. This brief repairs links in run.py, so the renderer needs only the naming helpers.
Nothing here touches the network and nothing raises.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

# Second-level suffixes where the registrable name sits one label further left.
_TWO_PART = {"gov", "com", "co", "org", "net", "edu", "ac", "go", "or", "ne", "nic", "mil"}


def host(url: str) -> str:
    try:
        h = (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def base_domain(url_or_host: str) -> str:
    h = host(url_or_host) if "/" in str(url_or_host or "") else str(url_or_host or "").lower()
    parts = [p for p in h.split(".") if p]
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in _TWO_PART:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


def is_primary_url(url: str) -> bool:
    """True for a government's own domain: the page is the primary document, not a report of it."""
    h = host(url)
    return bool(re.search(r"(^|\.)(gov|gob|go|govt|mil)(\.[a-z]{2})?$", h)
                or h.endswith((".gov.cn", ".gov.tw", ".gov.in", ".nic.in", ".gov.ph", ".gov.vn",
                               ".go.id", ".gov.my", ".gov.sg", ".go.th", ".gov.kh", ".gov.mm",
                               ".gov.la", ".gov.bn", "asean.org")))


def publisher_name(url: str, publisher: str | None = None) -> str:
    if publisher:
        return str(publisher)
    d = base_domain(url)
    return d.split(".")[0].capitalize() if d else ""


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def label_matches_url(label: str, url: str, publisher: str | None = None) -> bool:
    """Whether an anchor label plausibly names the site its link opens."""
    lab, dom = _squash(label), _squash(base_domain(url).split(".")[0])
    if not lab or not dom:
        return False
    return dom in lab or lab in dom or (bool(publisher) and _squash(publisher) in lab)


def split_outlets(label: str) -> tuple[list[str], str]:
    """("Reuters / AP, Dec 3") -> (["Reuters", "AP"], ", Dec 3"): outlet names, then whatever trails them."""
    text = str(label or "")
    m = re.search(r"(,|\s+·|\s+\(|\s+-\s).*$", text)
    head, tail = (text[:m.start()], text[m.start():]) if m else (text, "")
    names = [p.strip() for p in re.split(r"\s*/\s*|\s+and\s+", head) if p.strip()]
    return names, tail
