"""
Best-effort article body fetcher.

Ported from the Australia-Pacific brief. The problem it solves is the same
here: Google News search feeds carry a title and almost nothing else, so the
model was writing two- and three-sentence bodies from a headline. That is the
worst possible setup for SOURCE-OR-SKIP, because every specific the reader
wants (a figure, a named official, a dated commitment, a quote) has to come
from somewhere, and a headline does not carry it.

Fetching the real article text gives the model grounded material. It cannot
make the brief less accurate: the model may still only use what is in front of
it, and this puts more real text in front of it, not less.

Design notes carried over:
  - Fetch ONLY canonical URLs. A Google News redirect returns an interstitial.
    Run resolve.py first.
  - Paywalled outlets still contribute: the <meta>/og:description sits before
    the wall, so WSJ, NYT, FT, Bloomberg and the Economist each give a sentence
    of real detail even though the body is unreachable.
  - Fetch in parallel, with a short timeout, and never fail the run.

Enriched summaries are stored in collected.json, so --from-cache reruns reuse
them. Disable with FULLTEXT=0. Stdlib only.
"""
import concurrent.futures as cf
import os
import re
import time
import urllib.request

ENABLED = os.environ.get("FULLTEXT", "1") not in ("0", "false", "False", "")

# Dec 4 2026, test 2: 160 articles were fetched, chosen by outlet prestige,
# while the prompt carried about 206 chosen by digest.py's ranker; 101 were
# enriched and the headline-only gate then deleted nine items the model had
# picked. The fetch list is now the ranker's own (digest.fulltext_priority,
# passed in as `priority`): every article that can reach a prompt, the head
# of every block first. 600 covers the split prompts' candidates with room to
# spare; the wall-clock budget is what actually bounds the stage.
MAX_ITEMS = int(os.environ.get("FULLTEXT_MAX_ITEMS", "800"))  # 600 left India 22 usable articles (test 7)
WORKERS = 16
BUDGET_SECONDS = int(os.environ.get("FULLTEXT_BUDGET_SECONDS", "240"))
# A feed summary this long is already article text; such an item is fetched
# after the ones that have only a headline.
_HAS_TEXT_CHARS = 600
BODY_CHARS = 2200
TIMEOUT = 6

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                     "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
       "Accept": "text/html,application/xhtml+xml"}

# Bodies sit behind a wall, so take the meta description and stop.
PAYWALLED = (
    "wsj.com", "nytimes.com", "ft.com", "economist.com", "bloomberg.com",
    "washingtonpost.com", "telegraph.co.uk", "thetimes.co.uk", "caixinglobal.com",
    "asia.nikkei.com", "foreignaffairs.com", "sinocism.com", "scmp.com",
)

_PRESTIGE_HINTS = (
    "WSJ", "NYT", "WaPo", "FT", "Reuters", "Bloomberg", "AP ", "AFP", "Economist",
    "CNN", "CNBC", "CSIS", "Sinocism", "Nikkei",
)

_SCRIPT_RE = re.compile(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_REGION_RE = re.compile(r"<(article|main)[^>]*>(.*?)</\1>", re.DOTALL | re.IGNORECASE)
_P_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_ARTICLE_BODY_RE = re.compile(r'"articleBody"\s*:\s*"((?:[^"\\]|\\.){200,})"')
_META_A = re.compile(
    r'<meta[^>]+?(?:name|property)=["\'](?:og:)?description["\'][^>]+?content=["\']([^"\']+)["\']',
    re.IGNORECASE)
_META_B = re.compile(
    r'<meta[^>]+?content=["\']([^"\']+)["\'][^>]+?(?:name|property)=["\'](?:og:)?description["\']',
    re.IGNORECASE)
_DENSE_RE = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u4e00-\u9fff]")
_ENTITY_MAP = {"&amp;": "&", "&quot;": '"', "&#39;": "'", "&apos;": "'",
               "&lt;": "<", "&gt;": ">", "&nbsp;": " ", "&#8217;": "'",
               "&#8216;": "'", "&#8220;": '"', "&#8221;": '"'}


def _clean(text: str) -> str:
    text = text or ""
    for k, v in _ENTITY_MAP.items():
        text = text.replace(k, v)
    return re.sub(r"\s+", " ", text).strip()


def is_gnews(url: str) -> bool:
    return "news.google.com" in (url or "").lower()


def _is_paywalled(url: str) -> bool:
    u = (url or "").lower()
    return any(p in u for p in PAYWALLED)


def extract_meta(html: str) -> str:
    for rx in (_META_A, _META_B):
        m = rx.search(html or "")
        if m:
            return _clean(m.group(1))
    return ""


def extract_body(html: str) -> str:
    """Readable paragraph text from an article page, best-effort."""
    if not html:
        return ""
    raw = html
    html = _SCRIPT_RE.sub(" ", html)
    m = _REGION_RE.search(html)
    region = m.group(2) if m else html
    def _paras(block: str) -> str:
        paras = [_clean(_TAG_RE.sub(" ", pm.group(1))) for pm in _P_RE.finditer(block)]
        # The 40-character floor drops nav links, bylines and share prompts.
        # CJK, Thai, Burmese, Khmer and Lao say as much in far fewer
        # characters, so a paragraph in those scripts is kept from 15.
        return " ".join(p for p in paras
                        if len(p) >= 40 or (len(p) >= 15 and _DENSE_RE.search(p)))

    body = _paras(region)
    if len(body) < 120 and m:
        # An <article> or <main> wrapper that holds only the headline: the
        # paragraphs are elsewhere on the page.
        body = max(body, _paras(html), key=len)
    if len(body) < 120:
        # Pages that render their text from structured data.
        jm = _ARTICLE_BODY_RE.search(raw)  # before the script strip removed it
        if jm:
            try:
                import json
                body = max(body, _clean(json.loads('"' + jm.group(1) + '"')), key=len)
            except Exception:                               # noqa: BLE001
                pass
    return body[:BODY_CHARS].strip()


def extract(html: str, want_body: bool = True) -> str:
    desc = extract_meta(html)
    body = extract_body(html) if want_body else ""
    combined = f"{desc} {body}".strip() if desc else body
    return combined[:BODY_CHARS].strip()


def _decode(raw: bytes, content_type: str = "") -> str:
    """UTF-8 unless the response or the page says otherwise (Big5 and
    Windows-874 pages decoded as UTF-8 come out as nothing usable)."""
    m = re.search(r"charset=([\w-]+)", content_type or "", re.IGNORECASE) \
        or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:4096], re.IGNORECASE)
    enc = "utf-8"
    if m:
        g = m.group(1)
        enc = (g.decode("ascii", "ignore") if isinstance(g, bytes) else g).lower()
    try:
        return raw.decode(enc, "ignore")
    except (LookupError, ValueError):
        return raw.decode("utf-8", "ignore")


def _fetch(url: str, want_body: bool, timeout: int = TIMEOUT) -> str:
    try:
        req = urllib.request.Request(url, headers=_UA)
        resp = urllib.request.urlopen(req, timeout=timeout)
        raw = resp.read(600_000)
        return extract(_decode(raw, resp.headers.get("Content-Type", "")), want_body)
    except Exception:                                       # noqa: BLE001
        return ""


def _is_prestige(item: dict) -> bool:
    if item.get("prestige_outlet"):
        return True
    src = item.get("source", "") or ""
    return any(h in src for h in _PRESTIGE_HINTS)


def _rank(item: dict):
    # Prestige first, then the items carrying the least text.
    return (_is_prestige(item), bool(item.get("flagged_journalist")),
            -len(item.get("summary") or ""))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w ]+", " ", (text or "").lower())).strip()


def _adds_text(item: dict, body: str) -> bool:
    """Whether fetched text says anything the title does not. A page whose
    description repeats its headline is still a headline."""
    title, got = _norm(item.get("title") or ""), _norm(body)
    rest = got.replace(title, " ").strip() if title else got
    return len(rest) >= (20 if _DENSE_RE.search(rest) else 40)


def _apply(item: dict, body: str) -> bool:
    if not _adds_text(item, body):
        return False
    base = item.get("summary") or ""
    # Do not duplicate a meta description that the feed already carried.
    if base and body.startswith(base[:80]):
        merged = body
    else:
        merged = f"{base} {body}".strip() if base else body
    item["summary"] = merged[:2400]
    item["fulltext"] = True
    return True


def enrich(items: list, limit: int = MAX_ITEMS, priority: list | None = None,
           budget: float | None = None, fetch=None) -> dict:
    """Append fetched article text to each item's `summary`, in place.

    `priority` is a list of URLs in the order they matter (the articles that
    can reach a prompt, best first); they are fetched before anything else.
    The stage stops submitting work after `budget` seconds: whatever has come
    back is applied and the rest stay headline-only, which the prompt marks
    and the gate enforces. `fetch` is for tests.
    """
    stats = {"considered": 0, "fetched": 0, "enriched": 0, "gnews_skipped": 0,
             "priority": 0, "priority_with_text": 0, "timed_out": 0, "seconds": 0}
    if not ENABLED:
        print("  [fulltext] disabled (FULLTEXT=0)")
        return stats
    fetch = fetch or _fetch
    budget = BUDGET_SECONDS if budget is None else budget
    order = {u: i for i, u in enumerate(priority or [])}

    seen = set()
    cands = []
    for it in items:
        u = it.get("url") or ""
        if not u or is_gnews(u):
            stats["gnews_skipped"] += 1
            continue
        if it.get("fulltext"):
            continue        # already enriched (from-cache rerun)
        if u in seen:
            continue
        seen.add(u)
        cands.append(it)
    # Prompt candidates first, in the ranker's order. Among them and after
    # them: an item that has only a headline before one whose feed already
    # carried text, then prestige as before.
    cands.sort(key=lambda it: (order.get(it["url"], len(order)),
                               len(it.get("summary") or "") >= _HAS_TEXT_CHARS,
                               tuple(-int(x) if isinstance(x, bool) else x for x in _rank(it)[:2]),
                               len(it.get("summary") or "")))
    cands = cands[:limit]
    stats["considered"] = len(cands)

    fetched: dict[str, str] = {}
    t0 = time.time()
    if cands:
        ex = cf.ThreadPoolExecutor(max_workers=WORKERS)
        futs = {ex.submit(fetch, it["url"], not _is_paywalled(it["url"])): it for it in cands}
        try:
            for fut in cf.as_completed(futs, timeout=max(1.0, budget)):
                url = futs[fut]["url"]
                try:
                    fetched[url] = fut.result() or ""
                except Exception:                           # noqa: BLE001
                    fetched[url] = ""
        except cf.TimeoutError:
            stats["timed_out"] = len(futs) - len(fetched)
        finally:
            # Do not wait for stragglers: queued fetches are cancelled, the
            # ones in flight end at their own socket timeout.
            ex.shutdown(wait=False, cancel_futures=True)
    stats["fetched"] = len(fetched)
    stats["seconds"] = round(time.time() - t0)
    # Apply to every item sharing that URL (the same story can sit in two lists).
    for it in items:
        body = fetched.get(it.get("url") or "", "")
        if body and not it.get("fulltext") and _apply(it, body):
            stats["enriched"] += 1
    if order:
        stats["priority"] = len(order)
        by_url = {}
        for it in items:
            if it.get("url") in order:
                by_url[it["url"]] = by_url.get(it["url"], False) or bool(it.get("fulltext")) \
                    or len(it.get("summary") or "") >= _HAS_TEXT_CHARS
        stats["priority_with_text"] = sum(1 for v in by_url.values() if v)

    print(f"  [fulltext] {stats['fetched']} of {stats['considered']} canonical items fetched in "
          f"{stats['seconds']}s, {stats['enriched']} enriched, "
          f"{stats['gnews_skipped']} unresolved skipped"
          + (f", {stats['timed_out']} not reached inside the {budget:.0f}s budget"
             if stats["timed_out"] else "")
          + (f"; {stats['priority_with_text']} of {stats['priority']} prompt candidates have text"
             if order else ""))
    return stats


def enrich_payload(payload: dict, priority: list | None = None) -> dict:
    """Enrich every article list in a collected payload. `priority` is
    digest.fulltext_priority(payload): the URLs that can reach a prompt."""
    if not ENABLED:
        print("  [fulltext] disabled (FULLTEXT=0)")
        return payload
    pool = []
    for key in ("tier1", "tier2", "tier3", "tier4",
                "xi_tracker_articles", "hidden_reach_articles", "gray_zone_articles"):
        pool.extend(payload.get(key) or [])
    payload["fulltext_stats"] = enrich(pool, priority=priority)
    return payload


if __name__ == "__main__":
    html = (
        '<html><head>'
        '<meta property="og:description" content="Beijing tied the next tranche of '
        'chip subsidies to fab milestones, the ministry said.">'
        '</head><body><nav><p>Home</p></nav>'
        '<article>'
        '<p>China will release the next tranche of semiconductor subsidies only '
        'once SMIC reaches an agreed milestone, the ministry said on Tuesday.</p>'
        '<p>Short.</p>'
        '<p>A second substantial paragraph carrying more than forty characters of real '
        'text, so the extractor keeps it as body content rather than navigation.</p>'
        '</article></body></html>'
    )
    assert extract_meta(html).startswith("Beijing tied"), extract_meta(html)
    body = extract_body(html)
    assert "China will release" in body, body
    assert "Home" not in body and "Short." not in body, body
    both = extract(html, want_body=True)
    assert both.startswith("Beijing tied") and "China will release" in both
    meta_only = extract(html, want_body=False)
    assert "Beijing tied" in meta_only and "second substantial" not in meta_only
    assert is_gnews("https://news.google.com/rss/search?q=x")
    assert _is_paywalled("https://www.wsj.com/world/china/x")
    print("fulltext.py self-test passed")
