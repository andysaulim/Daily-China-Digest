"""
China Daily Brief — Pipeline Entry Point
Orchestrates collect → resolve → enrich → digest → post-process → validate
(regenerate on failure) → trackers → render → archive → send → ledger → metrics.

Posture, carried over from the Korea, Japan and Australia briefs after each of
them learned it the hard way:

  * SOURCE-OR-SKIP is enforced in code, not only in the prompt. An item whose
    URL is not in the collected corpus is repaired by headline match or
    deleted. Nothing unsourced ships.
  * The send is fail-closed. A CRITICAL validation finding regenerates (Sonnet,
    then Opus); if it persists the brief is rendered for review, NOT sent, and
    the run exits non-zero so the failure alert fires. The previous version
    printed the failures and sent anyway.
  * Trackers, the published ledger and last_sent.txt are written only after
    validation passes and (for the ledger and marker) only after the email
    actually went out, so a failed run cannot poison state or block a retry.
"""
import argparse
import json
import os
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import wordcount


# ─────────────────────────────────────────────────────────────────────────────
# PATHS
# ─────────────────────────────────────────────────────────────────────────────

ROOT = Path(__file__).parent
COLLECTED_JSON = ROOT / "collected.json"
DIGEST_JSON = ROOT / "digest.json"
DIGEST_HTML = ROOT / "digest.html"
PUBLIC_DIR = ROOT / "public"
LEDGER_JSON = ROOT / "published_ledger.json"
LAST_SENT_TXT = ROOT / "last_sent.txt"
VISITS_JSON = ROOT / "visits_tracker.json"
METRICS_JSONL = ROOT / "metrics.jsonl"

_LEDGER_WINDOW_DAYS = 14
MAX_VALIDATION_RETRIES = 2

ET = ZoneInfo("America/New_York")


# ─────────────────────────────────────────────────────────────────────────────
# SECTION MAPS
# ─────────────────────────────────────────────────────────────────────────────

# The schema (section list, caps, word band) is defined once, in wordcount.py.
# These names are kept here because the rest of this module, the smoke test
# and metrics.jsonl all refer to them as run.X.
REGION_SECTIONS = wordcount.REGION_SECTIONS
GOVERNMENT_SECTIONS = wordcount.GOVERNMENT_SECTIONS
PRESS_SECTIONS = wordcount.PRESS_SECTIONS
_SECTION_REGION = wordcount.SECTION_REGION

# Every list section whose items carry a url. Placement priority order: an item
# whose URL appears twice is kept in the earlier section. A ministry's own
# statement outranks a press report of it, so the government lists come first.
# A top story's `coverage` entries are article items too; they are not a
# section, so every pass that walks these lists also walks _coverage_entries().
# There is no wire section: `also_today` was dropped on Dec 4 2026, and every
# gate that used to move an item there now moves it to the right list or a top
# story's coverage when that is correct, and otherwise deletes it and logs why.
_DEDUPE_ORDER = (
    "top_stories",
    "taiwan_government", "india_government", "sea_government",
    "cn_investment",
    "taiwan_press", "india_press", "sea_press", "sea_party", "sea_business",
    "editorials", "official_line",
)
_ALL_ITEM_SECTIONS = _DEDUPE_ORDER

# Sections where an item IS an article and therefore MUST carry a URL from the
# corpus: everything except official_line, which may quote a PRC statement
# reported inside an article that is used elsewhere. A Local Analysis item is
# an article: a quoted line with no collected source behind it is deleted.
# Built from the schema (Dec 10 2026): the hand-kept tuple never gained
# sea_party and sea_business when they were added on Dec 8, so their items
# skipped the URL gate, the cross-day check and the ledger, and the Dec 9
# Megaspeed business item ran again on Dec 10 from the same link.
_ARTICLE_SECTIONS = ("top_stories",) + tuple(wordcount.REGION_SECTIONS) + (
    "editorials",) + tuple(s for s in wordcount.ITEM_SECTIONS if s == "cn_investment")

# The visits tracker. Its entries are gated like articles (URL in today's
# corpus, or a URL already in visits_tracker.json for an entry carried
# forward), but they are not deduplicated against the lists, not ledgered and
# never trimmed: a visit stays on the page until it ends.
VISITS_SECTION = "prc_visits"
VISIT_STATUSES = ("announced", "under way", "concluded")
VISIT_NO_DATE_EXPIRY_DAYS = 4      # an undated announcement, carried this long (was 10 until Dec 10 2026)

COVERAGE_MAX = wordcount.COVERAGE_CAP[1]
COVERAGE_LINE_WORDS = 30

# Statements ABOUT a story are not duplicates of it. These two sections are
# deduplicated only against themselves, on the quotation.
_QUOTE_SECTIONS = ("official_line", "editorials")
_QUOTE_FIELD = {"official_line": "statement", "editorials": "quote"}
_ORIGINAL_FIELD = {"official_line": "original_zh", "editorials": "original_quote"}

# (min, max) per section. Minimums are the only thing that forces a
# regeneration, so they are low on purpose: top_stories 3, taiwan_press 1,
# sea_press 1, official_line 1, morning_memo 3, everything else 0.
SECTION_CAPS = wordcount.SECTION_CAPS

# Collector region -> the name a reader sees (a coverage entry's `place`).
_REGION_PLACE = {"taiwan": "Taiwan", "india": "India", "sea": "Southeast Asia"}

# Also the order the Southeast Asia lists are sorted in (the renderer groups
# them by country); anything else sorts last.
SEA_COUNTRIES = ("Philippines", "Vietnam", "Indonesia", "Malaysia", "Singapore", "Thailand",
                 "Cambodia", "Myanmar", "Laos", "Brunei", "Timor-Leste", "ASEAN")

# 2,200-3,400 is the band the prompt states (wordcount.py). The blocking floor
# is 1,200 (wordcount.WORD_FLOOR_CRITICAL) until the new regional feeds have a
# week of history. What did not change: the words buy MORE ITEMS, never
# longer bodies.
WORD_FLOOR_CRITICAL = wordcount.WORD_FLOOR_CRITICAL
WORD_TARGET_LOW = wordcount.WORD_TARGET_LOW
# The trim does not start at the top of the prompt's band: a brief that lands
# at 3,450 is inside its intended shape, and cutting a sourced item to save
# fifty words costs more than it saves. 3,600 (raised from 3,250 on Dec 4 2026
# with the longer Southeast Asia lists) is the point past which the model is
# padding rather than covering.
WORD_TARGET_HIGH = 3600
WORD_CEILING = 3600

# Sections the length trim may cut from, each with a floor: the trim stops at
# the floor even if the digest is still long. It works in STAGES
# (_TRIM_STAGES): first the three press lists, then Local Analysis down to
# two (that strand is core now, so it is no longer cut first), then the
# governments' own words, and last of all the coverage lines on the top
# stories, never below one for a story that has any. Inside a stage the cut
# comes from the list with the most items above its floor, so the long
# Southeast Asia list gives first but is not emptied before Taiwan and India
# give anything. top_stories, official_line and prc_visits are never trimmed.
# Within a list the trim drops the LOWEST-RANKED item (by the collector's
# relevance score for its URL), not the last one: run 118 cut Xi's New Delhi
# visit because it happened to be listed after a Volvo sales story.
_TRIM_ORDER = (
    ("sea_press", 4),
    ("sea_business", 0),
    ("sea_party", 0),
    ("india_press", 1),
    ("taiwan_press", 2),
    ("editorials", 2),
    ("cn_investment", 2),
    ("sea_government", 1),
    ("india_government", 0),
    ("taiwan_government", 0),
)
_TRIM_STAGES = (
    ("sea_press", "sea_business", "sea_party", "india_press", "taiwan_press"),
    ("editorials", "cn_investment"),
    ("sea_government", "india_government", "taiwan_government"),
)
_TRIM_FLOOR = dict(_TRIM_ORDER)
COVERAGE_TRIM_FLOOR = 1

# No outlet more than this many times in one press list. The lists exist to
# show the spread of outlets; three items from one paper is that paper's feed.
PRESS_SOURCE_CAP = 2

# Gmail truncates a message body over 102 KB and shows "[Message clipped] View
# entire message", which on this brief would cut the tail sections off mid-item
# for every Gmail reader, silently. The June-era issues never came close; the
# relaunch issue hit 79,924 bytes at 2,833 words (~28 bytes/word), and the
# Chinese text in official_line costs three bytes per character. So: warn with
# room to spare, and block the send outright before Gmail can mangle it.
GMAIL_CLIP_BYTES = 102_400
EMAIL_BYTES_WARN = 78_000
EMAIL_BYTES_CRITICAL = 96_000
# The size trim (_trim_to_bytes) starts when the rendered email passes this,
# and cuts until it is this far under it: the Listen bar is added to the email
# after the trim has measured it. Measured by the renderer on Dec 4 2026:
# about 21 KB fixed, 1.0-1.2 KB a regional item, 0.75 KB a coverage row,
# 1.1 KB a Local Analysis entry or visit, 1.35 KB a Beijing statement. An
# issue at every cap is about 110 KB, so this trim is required, not a
# courtesy. The warning (78 KB) and the block (96 KB) are unchanged.
EMAIL_BYTES_TRIM = 90_000
EMAIL_BYTES_HEADROOM = 1_500


def check_email_size(html: str) -> list[str]:
    """Guard against Gmail clipping the message body."""
    n = len(html.encode("utf-8"))
    pct = 100 * n / GMAIL_CLIP_BYTES
    if n >= EMAIL_BYTES_CRITICAL:
        return [f"EMAIL SIZE CRITICAL: {n:,} bytes ({pct:.0f}% of Gmail's "
                f"{GMAIL_CLIP_BYTES:,}-byte clipping limit); Gmail would truncate the "
                f"brief mid-item. Shorten the digest."]
    if n >= EMAIL_BYTES_WARN:
        return [f"EMAIL SIZE: {n:,} bytes ({pct:.0f}% of Gmail's clipping limit)"]
    return []

# The English prose fields, from the one definition. The original_* fields are
# deliberately absent: they are another outlet's words in its own script, and
# the style pass (emoji, em-dash) must not touch a verbatim original.
_TEXT_FIELDS = wordcount.TEXT_FIELDS
_COVERAGE_TEXT_FIELDS = wordcount.COVERAGE_TEXT_FIELDS
_VERBATIM_ORIGINALS = ("original_headline", "original_quote", "original_zh")
# The only item fields in which **name** / *figure* emphasis is allowed.
_EMPHASIS_FIELDS = ("body", "body_text")
_EMPHASIS_RE = re.compile(r"\*{1,2}([^*\n]+?)\*{1,2}")

_STOP_WORDS = frozenset({
    "the", "a", "an", "in", "on", "of", "to", "for", "and", "is", "at", "by", "as",
    "with", "from", "that", "this", "its", "it", "are", "was", "be", "has", "have",
    "after", "over", "into", "amid", "says", "said", "china", "chinese", "beijing",
    "chinas", "us", "new", "will", "more", "than", "not", "but", "about",
})

_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U0001F900-\U0001F9FF]")

_HOLLOW_RE = re.compile(
    r"(held (its|a|the) (daily|regular|routine) (press )?(briefing|conference)|"
    r"specific (topics|details) were not (detailed|provided|disclosed)|"
    r"no (further|additional) details were (provided|available|given)|"
    r"addressed (a range of|several|various) (topics|issues|questions)|"
    r"details (remain|were) (unclear|unavailable)|"
    r"published a piece (on|about)|carried a piece (on|about))",
    re.IGNORECASE,
)


# ─────────────────────────────────────────────────────────────────────────────
# SMALL HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _count_words(digest: dict) -> int:
    """Words the reader sees. Defined once in wordcount.py so the prompt target,
    this gate and the rendered header cannot drift apart (they did: run 114
    counted 1,787 here and 2,253 in the validator for the same digest)."""
    return wordcount.count_words(digest)


def _item_url(item: dict) -> str:
    return (item.get("url") or "").strip() if isinstance(item, dict) else ""


def _coverage_entries(digest: dict):
    """Yield (top story, its coverage list) for every top story that has one."""
    for ts in (digest.get("top_stories") or []):
        if isinstance(ts, dict) and isinstance(ts.get("coverage"), list):
            yield ts, ts["coverage"]


def _note_drop(section: str, item, reason: str) -> None:
    """Record an item a gate deleted, so the post-send report can name it.
    There is no wire section to catch what a gate removes, so every removal
    is logged here and surfaced by validate_digest as DROPPED BY GATES."""
    title = _primary_title(item) if isinstance(item, dict) else str(item)
    src = str(item.get("source") or "") if isinstance(item, dict) else ""
    _PP_STATS.setdefault("dropped_log", []).append(
        f"{section}: '{title[:70]}'" + (f" [{src[:40]}]" if src else "") + f" ({reason})")


def _primary_title(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    for f in ("headline", "topic", "quote", "statement", "line", "official"):
        v = item.get(f)
        if v and isinstance(v, str):
            return v.strip()
    return ""


def _norm_title(text: str) -> str:
    """Lower-cased letters and digits of ANY script, single-spaced.

    This used to keep only a-z, 0-9 and CJK, which normalised a Hindi, Thai,
    Vietnamese, Khmer, Burmese, Tamil or Bengali headline to the empty string:
    no vernacular item could ever be matched to its article by title, so a
    one-character URL slip deleted it.
    """
    t = re.sub(r"[^\w ]+", " ", (text or "").lower()).replace("_", " ")
    return re.sub(r"\s+", " ", t).strip()


def _headline_tokens(text: str) -> set[str]:
    return {w for w in re.split(r"\W+", (text or "").lower())
            if len(w) > 3 and w not in _STOP_WORDS}


def _all_text(digest: dict):
    """Yield (location, text) for every string field the reader will see."""
    for i, m in enumerate(digest.get("morning_memo") or []):
        if isinstance(m, str):
            yield f"morning_memo[{i}]", m
    for key in ("re_line",):
        if isinstance(digest.get(key), str):
            yield key, digest[key]
    for section in _ALL_ITEM_SECTIONS + (VISITS_SECTION,):
        for i, item in enumerate(digest.get(section) or []):
            if isinstance(item, dict):
                for f in _TEXT_FIELDS:
                    if isinstance(item.get(f), str):
                        yield f"{section}[{i}].{f}", item[f]
    for i, (_ts, cov) in enumerate(_coverage_entries(digest)):
        for j, entry in enumerate(cov):
            if isinstance(entry, dict):
                for f in _COVERAGE_TEXT_FIELDS:
                    if isinstance(entry.get(f), str):
                        yield f"top_stories[{i}].coverage[{j}].{f}", entry[f]


def _corpus(payload: dict) -> list:
    """Every collected article. One definition, shared with the prompt builder
    (digest.corpus_articles), so the URL allowlist below is exactly the set of
    articles that could have been shown to the model, under whatever payload
    keys the collector files them."""
    from digest import corpus_articles
    return corpus_articles(payload or {})


def _article_index(payload: dict) -> dict:
    """url -> collected article."""
    return {a["url"]: a for a in _corpus(payload) if a.get("url")}


def _region_of(a: dict) -> str:
    from digest import region_of
    return region_of(a)


def _kind_of(a: dict) -> str:
    from digest import kind_of
    return kind_of(a)


def _has_tags(payload: dict) -> bool:
    """True once the collector is emitting region tags. A cached payload from
    before the restructure has none, and nothing may be moved or dropped on
    the strength of a tag that was never set."""
    return any(a.get("region") for a in _corpus(payload))


# ─────────────────────────────────────────────────────────────────────────────
# POST-PROCESSING: the code-level SOURCE-OR-SKIP
# ─────────────────────────────────────────────────────────────────────────────

_PP_STATS: dict = {}


def _strip_style(digest: dict) -> list[str]:
    """Remove emojis; turn em-dashes into plain punctuation. Reports counts."""
    log = []
    emoji_n = dash_n = 0

    def _fix(s: str):
        nonlocal emoji_n, dash_n
        if not isinstance(s, str):
            return s
        n = len(_EMOJI_RE.findall(s))
        if n:
            emoji_n += n
            s = _EMOJI_RE.sub("", s)
        d = s.count("—")
        if d:
            dash_n += d
            s = re.sub(r"\s*—\s*", ", ", s)
        return s

    # The prompt allows **name** and *figure* in body text and the memo only,
    # and the renderer converts them there. Anywhere else (a headline, a
    # quote, a context line) the asterisks would be printed literally, so they
    # are removed here rather than trusted to every render path.
    star_n = 0

    def _unstar(s: str):
        nonlocal star_n
        out = _EMPHASIS_RE.sub(lambda m: m.group(1), s)
        if out != s:
            star_n += 1
        return out

    for i, m in enumerate(digest.get("morning_memo") or []):
        if isinstance(m, str):
            digest["morning_memo"][i] = _fix(m)
    for key in ("re_line",):
        if isinstance(digest.get(key), str):
            digest[key] = _unstar(_fix(digest[key]))
    for section in _ALL_ITEM_SECTIONS + (VISITS_SECTION, "calendar_watch"):
        for item in (digest.get(section) or []):
            if isinstance(item, dict):
                for f in _TEXT_FIELDS:
                    if isinstance(item.get(f), str):
                        item[f] = _fix(item[f])
                        if f not in _EMPHASIS_FIELDS:
                            item[f] = _unstar(item[f])
    for v in (digest.get(VISITS_SECTION) or []):
        if isinstance(v, dict):
            for f in ("official", "title", "destination", "from", "dates", "source"):
                if isinstance(v.get(f), str):
                    v[f] = _unstar(_fix(v[f]))
    for _ts, cov in _coverage_entries(digest):
        for entry in cov:
            if isinstance(entry, dict):
                for f in _COVERAGE_TEXT_FIELDS + ("source",):
                    if isinstance(entry.get(f), str):
                        entry[f] = _unstar(_fix(entry[f]))
    ks = digest.get("key_stat")
    if isinstance(ks, dict):
        for f in ("label", "context", "number", "source"):
            if isinstance(ks.get(f), str):
                ks[f] = _unstar(_fix(ks[f]))
    if star_n:
        log.append(f"    - style: removed emphasis markup from {star_n} non-body field(s)")
    if emoji_n:
        log.append(f"    - style: stripped {emoji_n} emoji(s)")
    if dash_n:
        log.append(f"    - style: replaced {dash_n} em-dash(es)")
    return log


def _repair_and_gate_urls(digest: dict, payload: dict,
                          tracker_urls: set | None = None) -> list[str]:
    """Exact-URL allowlist with headline repair; unsourced article items are deleted.

    The previous sanitiser allowed any URL whose *domain* had been collected,
    so a hallucinated reuters.com path passed, and it blanked everything else
    to "" while leaving the item in place. Both are wrong: the reader got an
    unverifiable item either way.

    A top story's coverage entries are article items and go through the same
    gate. prc_visits entries do too, with ONE exemption: a URL that is already
    in visits_tracker.json (`tracker_urls`). That file is written only from
    entries that passed this gate on the day they were reported, so the
    exemption admits nothing that was never sourced; it exists because a visit
    announced on Monday must still be on the page on Wednesday, when Monday's
    article is no longer in the corpus.
    """
    log = []
    corpus = _corpus(payload)
    valid_urls = {a.get("url", "") for a in corpus if a.get("url")}
    gnews_to_real = {a.get("gnews_url"): a.get("url") for a in corpus if a.get("gnews_url")}
    index = [(a.get("url", ""), _headline_tokens(a.get("title", "")),
              _norm_title(a.get("title", "")))
             for a in corpus if a.get("url")]
    repaired = dropped = kept_unsourced = 0

    def _match(item: dict):
        title = _primary_title(item)
        # A vernacular item's `headline` is a translation; the collected title
        # is the original. Try the original first: it is the exact string.
        for cand_title in (item.get("original_headline"), title):
            nt = _norm_title(cand_title if isinstance(cand_title, str) else "")
            if nt:
                for cand_url, _, cand_nt in index:
                    if cand_nt and cand_nt == nt:
                        return cand_url, 1.0
        tokens = _headline_tokens(title)
        if len(tokens) < 3:
            return None, 0.0
        best_url, best = None, 0.0
        for cand_url, cand_tokens, _ in index:
            if not cand_tokens:
                continue
            score = len(tokens & cand_tokens) / min(len(tokens), len(cand_tokens))
            if score > best:
                best_url, best = cand_url, score
        return best_url, best

    def _process(section: str, items: list) -> list:
        nonlocal repaired, dropped, kept_unsourced
        out = []
        for item in items:
            if not isinstance(item, dict):
                continue
            url = _item_url(item)
            if url in gnews_to_real:
                item["url"] = url = gnews_to_real[url]
            if url and url in valid_urls:
                out.append(item)
                continue
            cand, score = _match(item)
            if cand and score >= 0.6:
                item["url"] = cand
                repaired += 1
                log.append(f"    - {section}: '{_primary_title(item)[:50]}' -> repaired URL ({score:.0%})")
                out.append(item)
                continue
            if section == VISITS_SECTION and url and url in (tracker_urls or ()):
                out.append(item)          # carried by the tracker; see the docstring
                continue
            if section in _ARTICLE_SECTIONS + (VISITS_SECTION, "coverage"):
                dropped += 1
                log.append(f"    - {section}: DROPPED unsourced item '{_primary_title(item)[:60]}'"
                           + (f" (url {url[:50]})" if url else " (no url)"))
                _note_drop(section, item, "url not in the collected articles")
                continue
            # Non-article sections: keep the item but never ship an unknown URL.
            if url:
                item["url"] = ""
            kept_unsourced += 1
            out.append(item)
        return out

    for section in _ALL_ITEM_SECTIONS + (VISITS_SECTION,):
        if isinstance(digest.get(section), list):
            digest[section] = _process(section, digest[section])
    for ts in (digest.get("top_stories") or []):
        if isinstance(ts, dict) and "coverage" in ts:
            cov = ts.get("coverage")
            ts["coverage"] = _process("coverage", cov) if isinstance(cov, list) else []
    _PP_STATS.update({"urls_repaired": repaired, "items_dropped_unsourced": dropped,
                      "unsourced_kept_nonarticle": kept_unsourced})
    if repaired or dropped:
        log.insert(0, f"    - urls: {repaired} repaired by headline, {dropped} unsourced item(s) deleted")
    return log


def _article_place(art: dict) -> str:
    """The `place` a reader sees for an article: "Taiwan", "India", or the
    Southeast Asian country (or "ASEAN") from the article's country tag."""
    region = _region_of(art)
    if region == "sea":
        return str(art.get("country") or "").strip() or "Southeast Asia"
    return _REGION_PLACE.get(region, "")


def _analysis_kind(art: dict) -> str:
    from digest import analysis_kind_of
    return analysis_kind_of(art)


def _label_state_linked(item: dict) -> bool:
    changed = False
    for f in ("source", "src_line"):
        v = item.get(f)
        if isinstance(v, str) and v.strip() and "state-linked" not in v.lower():
            item[f] = f"{v.strip()} (state-linked)"
            changed = True
    if not item.get("source"):
        item["source"] = "(state-linked)"
        changed = True
    item["state_linked"] = True
    return changed


def _label_lean(digest: dict, payload: dict) -> list[str]:
    """Append a Taiwan outlet's party lean to its source line, from
    collect.TAIWAN_LEAN_HOSTS by the article's URL: "Liberty Times
    (pan-green)", "China Times (state-linked, pan-blue)". Code, never the model."""
    try:
        import collect
        lean_of = collect.taiwan_lean
    except Exception:                                        # noqa: BLE001
        return []
    n = 0

    def _tag(item: dict):
        nonlocal n
        lean = lean_of(_item_url(item))
        if not lean:
            return
        item["lean"] = lean
        for f in ("source", "src_line"):
            v = item.get(f)
            if not isinstance(v, str) or not v.strip() or lean in v:
                continue
            v = v.strip()
            if v.endswith("(state-linked)"):
                item[f] = v[:-1] + f", {lean})"
            else:
                item[f] = f"{v} ({lean})"
            n += 1
    for sec in ("top_stories", "editorials") + tuple(
            f"{r}_{k}" for r in ("taiwan", "india", "sea") for k in ("government", "press")):
        for it in digest.get(sec) or []:
            if isinstance(it, dict):
                _tag(it)
    for _ts, cov in _coverage_entries(digest):
        for e in cov:
            if isinstance(e, dict):
                _tag(e)
    _PP_STATS["lean_labelled"] = n
    return [f"    - lean: {n} Taiwan source line(s) labelled pan-green or pan-blue"] if n else []


_INLINE_QUOTE_RE = re.compile(r'[“"]([^”"]{6,200})[”"]')


def _verify_inline_quotes(digest: dict, payload: dict) -> list[str]:
    """Each item carries the source's own words in quotation marks (THEIR OWN
    WORDS). For an English article with text in hand, a quoted phrase that is
    not in the article loses its quotation marks: the words stay, they are no
    longer presented as the source's. A vernacular article's quotes are
    translations and are not checked here."""
    import digest as _d
    if not _d.corpus_has_fulltext(payload):
        return []
    arts = _article_index(payload)
    fixed, checked, with_quote, items = 0, 0, 0, 0

    def _fix(item: dict, fields):
        nonlocal fixed, checked, with_quote, items
        art = arts.get(_item_url(item))
        items += 1
        found_any = False
        for f in fields:
            v = item.get(f)
            if not isinstance(v, str):
                continue
            if _INLINE_QUOTE_RE.search(v):
                found_any = True
            if not art or _is_vernacular(art) or not _d.article_has_text(art):
                continue
            text = f"{art.get('title') or ''} {art.get('summary') or ''}"

            def _one(m):
                nonlocal fixed, checked
                phrase = m.group(1).strip()
                if len(phrase.split()) < 2:
                    return m.group(0)
                checked += 1
                if _quote_in_text(phrase, text):
                    return m.group(0)
                fixed += 1
                return phrase
            item[f] = _INLINE_QUOTE_RE.sub(_one, v)
        if found_any:
            with_quote += 1
    for sec in ("top_stories",) + tuple(
            f"{r}_{k}" for r in ("taiwan", "india", "sea") for k in ("government", "press")):
        for it in digest.get(sec) or []:
            if isinstance(it, dict):
                _fix(it, ("body", "body_text"))
    for _ts, cov in _coverage_entries(digest):
        for e in cov:
            if isinstance(e, dict):
                _fix(e, ("line",))
    _PP_STATS["own_words"] = {"items": items, "with_quote": with_quote,
                              "checked": checked, "unquoted": fixed}
    log = [f"    - own words: {with_quote} of {items} item(s) quote the source"]
    if fixed:
        log.append(f"    - own words: {fixed} quoted phrase(s) not found in the article "
                   "lost their quotation marks")
    return log


def _headline_from_page_title(title: str) -> str:
    """The headline inside a page title that carries site chrome. Test 4
    printed "全球資訊網- 新聞與公告- 新聞稿- 本部 - 國防部發布新聞稿，… - 中華民國
    國防部- 全球資訊網" as an original headline, and "…林佳龍致謝| 政治"."""
    t = str(title or "").strip()
    segs = [x.strip() for x in re.split(r"\s*[|｜]\s*|\s+-\s*|-\s+", t) if x.strip()]
    if len(segs) >= 3:
        return max(segs, key=len)
    if len(segs) == 2 and len(segs[1]) <= 6 and len(segs[0]) > len(segs[1]):
        return segs[0]
    return t


def _set_lang_from_article(item: dict, art: dict) -> bool:
    """lang / original_headline come from the ARTICLE, never from the model."""
    art_lang = str(art.get("lang") or "EN").strip().upper()
    title = _headline_from_page_title((art.get("title") or "").strip())
    if art_lang in ("", "EN"):
        if item.get("lang") or item.get("original_headline"):
            item.pop("lang", None)
            item.pop("original_headline", None)
            return True
        return False
    if not title:
        return False
    had = str(item.get("original_headline") or "")
    # Verbatim means the collected title, character for character. A feed
    # title can carry a trailing " - Outlet"; a model original that is a
    # prefix of the title is the same headline.
    ok = had and (_norm_title(had) == _norm_title(title)
                  or (len(_norm_title(had)) >= 6
                      and _norm_title(title).startswith(_norm_title(had))))
    if ok and str(item.get("lang") or "").upper() == art_lang:
        return False
    item["lang"] = art_lang
    if not ok:
        item["original_headline"] = title
    return True


def _enforce_tags(digest: dict, payload: dict) -> list[str]:
    """Make the item agree with the article it cites. Runs after the URL gate,
    so every article item here has a URL that is in the corpus.

    The prompt states these rules; this is what makes them true when the model
    gets one wrong, without a regeneration:

      * lang / original_headline come from the ARTICLE. A vernacular article's
        item carries its lang tag and its title verbatim; an English article's
        item carries neither. The model may not invent an "original".
      * state_linked articles say so in the source line.
      * sea_* items carry the ARTICLE's country, overwriting the model's.
      * an item sits in the list its article's region and kind name. A
        misfiled item is moved when the right list has room, else deleted. A
        PRC or wire article in a regional list is deleted: there is no wire
        section to move it to, and it is not regional coverage.
      * a coverage entry is a regional article: place, kind, source, lang and
        original_headline are set from it, and a wire or PRC article is not
        one.
      * a Local Analysis item comes from the pool the collector tagged
        `editorial`; kind is the article's analysis_kind, country its place,
        and there is at most one per outlet.
    """
    log: list[str] = []
    arts = _article_index(payload)
    tagged = _has_tags(payload)
    stats = {"lang_fixed": 0, "state_linked_labelled": 0, "moved": 0,
             "misfiled_dropped": 0, "wire_in_press": 0, "country_filled": 0,
             "relayed_attributed": 0, "coverage_dropped": 0, "analysis_dropped": 0}

    def _fix_item(section: str, item: dict):
        art = arts.get(_item_url(item))
        if not art:
            return
        # A relayed government article is a press report of the ministry's
        # words: the item is attributed to the outlet that ran it, and says so.
        if section in GOVERNMENT_SECTIONS and art.get("relayed"):
            item["relayed"] = True
            pub = str(art.get("publisher") or "").strip()
            if pub and pub.lower() not in str(item.get("source") or "").lower():
                item["source"] = pub
                stats["relayed_attributed"] += 1
        if art.get("state_linked") and _label_state_linked(item):
            stats["state_linked_labelled"] += 1
        if section in ("official_line", VISITS_SECTION):
            return
        art_lang = str(art.get("lang") or "EN").strip().upper()
        if section == "editorials":
            # An analysis item's original is its quoted sentence, not its
            # title; only the lang tag can be checked against the article.
            if art_lang in ("", "EN"):
                if item.get("lang"):
                    item.pop("lang", None)
                    stats["lang_fixed"] += 1
            elif str(item.get("lang") or "").upper() != art_lang:
                item["lang"] = art_lang
                stats["lang_fixed"] += 1
            return
        if _set_lang_from_article(item, art):
            stats["lang_fixed"] += 1
            log.append(f"    - {section}: lang/original_headline set from the article "
                       f"for '{_primary_title(item)[:40]}'")

    for section in _ALL_ITEM_SECTIONS + (VISITS_SECTION,):
        for item in (digest.get(section) or []):
            if isinstance(item, dict):
                _fix_item(section, item)

    def _drop(section: str, item: dict, reason: str, stat: str = "misfiled_dropped"):
        stats[stat] += 1
        log.append(f"    - {section}: dropped '{_primary_title(item)[:45]}' ({reason})")
        _note_drop(section, item, reason)

    if tagged:
        for section in REGION_SECTIONS:
            items = digest.get(section)
            if not isinstance(items, list):
                continue
            is_gov = section in GOVERNMENT_SECTIONS
            kept = []
            for item in items:
                art = arts.get(_item_url(item)) if isinstance(item, dict) else None
                if not art:
                    kept.append(item)
                    continue
                region, kind = _region_of(art), _kind_of(art)
                name = _primary_title(item)[:45]
                if region == "wire":
                    if not is_gov:
                        stats["wire_in_press"] += 1
                    _drop(section, item, "a wire article is not a regional "
                          + ("government source" if is_gov else "outlet"))
                    continue
                if region == "prc":
                    _drop(section, item, "PRC source in a regional list")
                    continue
                # An article from the analysis pool is opinion: never a
                # government item, and not news reporting either.
                if is_gov and (art.get("editorial") or _looks_like_opinion(
                        str(art.get("title") or ""), _item_url(item))):
                    _drop(section, item, "an opinion piece is never a government item")
                    continue
                # A press article in a government list is allowed only when it
                # reports a named ministry's statement, which the item shows by
                # naming that ministry in its kicker.
                gov_ok = (kind == "government") or bool(str(item.get("kicker") or "").strip())
                right_kind = "government" if (is_gov and gov_ok) or \
                    (not is_gov and kind == "government") else "press"
                target = f"{region}_{right_kind}"
                if section in ("sea_business", "sea_party") and right_kind == "press" and region == "sea":
                    target = section          # a press article on business or a party stays here
                if target == section:
                    kept.append(item)
                    continue
                dest = digest.setdefault(target, [])
                if isinstance(dest, list) and len(dest) < SECTION_CAPS[target][1]:
                    dest.append(item)
                    stats["moved"] += 1
                    log.append(f"    - {section}: moved '{name}' to {target} "
                               f"(article is {region}/{kind})")
                else:
                    _drop(section, item, f"belongs in {target}, which is full")
            digest[section] = kept

    # Local Analysis: a REGIONAL paper's editorial, a regional columnist or a
    # regional think tank. A wire, a PRC outlet, a ministry page or an untagged
    # news story cannot be one, whatever the item claims.
    eds = digest.get("editorials")
    if isinstance(eds, list):
        kept, seen_outlets = [], set()
        for item in eds:
            if not isinstance(item, dict):
                continue
            art = arts.get(_item_url(item))
            if art and tagged:
                if _region_of(art) not in ("taiwan", "india", "sea") \
                        or art.get("government_primary"):
                    _drop("editorials", item, f"source is {_region_of(art)}/{_kind_of(art)}, "
                          f"not regional analysis", "analysis_dropped")
                    continue
                # The collector tags what came from an opinion section or a
                # regional think tank. An untagged article is a news story.
                if not art.get("editorial"):
                    _drop("editorials", item, "the article is not tagged editorial",
                          "analysis_dropped")
                    continue
                item["kind"] = _analysis_kind(art)
                place = _article_place(art)
                if place and place != "Southeast Asia":
                    item["country"] = place
            if str(item.get("kind") or "").strip().lower() not in wordcount.ANALYSIS_KINDS:
                item["kind"] = "editorial"
            else:
                item["kind"] = str(item["kind"]).strip().lower()
            author = item.get("author")
            if item["kind"] == "editorial" or not (isinstance(author, str) and author.strip()) \
                    or author.strip().lower() in ("null", "none", "n/a", "unsigned", "staff"):
                item["author"] = None        # an unsigned leader has no byline
            else:
                item["author"] = author.strip()
            outlet = _normalize_source(str(item.get("source") or ""))
            if outlet and outlet in seen_outlets:
                _drop("editorials", item, "one analysis item per outlet", "analysis_dropped")
                continue
            if outlet:
                seen_outlets.add(outlet)
            kept.append(item)
        digest["editorials"] = kept

    # Coverage entries: one regional article each, described from the article.
    for ts, cov in _coverage_entries(digest):
        ts_url = _item_url(ts)
        kept = []
        for entry in cov:
            if not isinstance(entry, dict):
                continue
            line = str(entry.get("line") or "").strip()
            url = _item_url(entry)
            art = arts.get(url)
            reason = None
            if not line:
                reason = "no line"
            elif url and url == ts_url:
                reason = "the top story's own article"
            elif art and tagged and _region_of(art) not in ("taiwan", "india", "sea"):
                reason = f"a {_region_of(art)} article is not regional coverage"
            if reason:
                stats["coverage_dropped"] += 1
                log.append(f"    - coverage: dropped '{line[:45]}' ({reason})")
                _note_drop("coverage", entry, reason)
                continue
            if art and tagged:
                place = _article_place(art)
                if place:
                    entry["place"] = place
                if _kind_of(art) == "government":
                    entry["kind"] = "government"
                    if art.get("relayed") and art.get("publisher"):
                        # A paper's report of a ministry: name the ministry and the
                        # paper, so the paper is never printed as the government
                        # (test 3: "Philippines Inquirer.net, Government").
                        ministry = _feed_label(str(art.get("source") or ""))
                        paper = str(art["publisher"]).strip()
                        entry["source"] = f"{ministry}, via {paper}" if ministry else paper
                elif art.get("editorial"):
                    entry["kind"] = "editorial"
                else:
                    entry["kind"] = "press"
                if not str(entry.get("source") or "").strip():
                    entry["source"] = str(art.get("publisher") or art.get("source") or "")
                if art.get("state_linked") and _label_state_linked(entry):
                    stats["state_linked_labelled"] += 1
                if _set_lang_from_article(entry, art):
                    stats["lang_fixed"] += 1
            if str(entry.get("kind") or "").strip().lower() not in wordcount.COVERAGE_KINDS:
                entry["kind"] = "press"
            entry["line"] = line
            # Compared by the article's feed (a ministry) or outlet when the
            # article is known, since the model's source text varies: test 4
            # printed "Taiwan MND" and "國防部 Taiwan MND (ZH)" under one story.
            if art and tagged:
                key_src = (art.get("source") if _kind_of(art) == "government"
                           else art.get("publisher") or art.get("source"))
                who = _coverage_who({"source": key_src})
            else:
                who = _coverage_who(entry)
            entry["_who"] = who
            if who and any(k.get("_who") == who for k in kept):
                stats["coverage_dropped"] += 1
                log.append(f"    - coverage: dropped '{line[:45]}' (the same outlet twice under one story)")
                _note_drop("coverage", entry, "the same outlet twice under one story")
                continue
            kept.append(entry)
        for k in kept:
            k.pop("_who", None)
        # Coverage is how OTHER capitals carried the story: at most two lines
        # from the story's own place (test 4 ran three Taiwan lines under a
        # Taiwan story and nothing from Manila or New Delhi).
        ts_art = arts.get(ts_url)
        home = (_article_place(ts_art) if ts_art and tagged else "") \
            or str(ts.get("category_tag") or "").strip()
        if home:
            same = 0
            capped = []
            for k in kept:
                if str(k.get("place") or "").strip().lower() == home.lower():
                    same += 1
                    if same > COVERAGE_HOME_CAP:
                        stats["coverage_dropped"] += 1
                        reason = f"a third line from {home} under a {home} story"
                        log.append(f"    - coverage: dropped '{str(k.get('line'))[:45]}' ({reason})")
                        _note_drop("coverage", k, reason)
                        continue
                capped.append(k)
            kept = capped
        ts["coverage"] = kept

    # Southeast Asia items say which country, and it is the ARTICLE's country
    # (for a relayed article, the country of the ministry's feed), because the
    # renderer groups these lists by it. Done after the moves, so an item that
    # has just arrived in a sea list is covered too.
    for section in ("sea_government", "sea_press"):
        for item in (digest.get(section) or []):
            art = arts.get(_item_url(item)) if isinstance(item, dict) else None
            want = str((art or {}).get("country") or "").strip()
            if want and str(item.get("country") or "").strip() != want:
                item["country"] = want
                stats["country_filled"] += 1

    _PP_STATS["tag_enforcement"] = stats
    return log


# ─────────────────────────────────────────────────────────────────────────────
# CONTRACT GATES (Dec 4 2026): publisher region, headline-only, same story
# ─────────────────────────────────────────────────────────────────────────────

_PUBLISHER_LOOKUP: dict | None = None


def _host(url: str) -> str:
    m = re.match(r"https?://([^/?#]+)", str(url or "").strip().lower())
    host = m.group(1) if m else ""
    return host[4:] if host.startswith("www.") else host


def _name_aliases(name: str) -> set:
    """The ways a feed name can be written: whole, without a parenthesis, and
    its Latin and non-Latin halves ("自由時報 Liberty Times")."""
    n = re.sub(r"\s*\(.*?\)\s*", " ", str(name or "")).strip()
    out = {n}
    latin = " ".join(re.findall(r"[A-Za-z0-9][A-Za-z0-9&.'\-]*", n))
    other = re.sub(r"[A-Za-z0-9&.'\-]+", " ", n)
    out.update((latin, other))
    norm = set()
    for a in out:
        a = re.sub(r"^the\s+", "", _norm_title(a))
        if len(a) >= 3:
            norm.add(a)
    return norm


def _looks_like_opinion(title: str, url: str) -> bool:
    """collect.looks_like_opinion on the article's headline and its RESOLVED
    URL (at collection time the URL was still a Google News redirect)."""
    try:
        import collect
        fn = getattr(collect, "looks_like_opinion", None)
        return bool(fn(title, url)) if callable(fn) else False
    except Exception:                                        # noqa: BLE001
        return False


def _build_publisher_lookup() -> dict:
    """{"names": {alias: (region, country)}, "hosts": {host: (region, country)}}
    from collect.FEEDS: every feed's name and every domain its candidates name
    (the native RSS host and each `site:` in a Google News query). A press
    feed's entry wins over a government feed's for the same name or host."""
    names, hosts = {}, {}
    try:
        import collect
        feeds = getattr(collect, "FEEDS", {}) or {}
    except Exception:                                        # noqa: BLE001
        feeds = {}
    from urllib.parse import unquote_plus
    for kind_first in ("government", "press"):
        for name, spec in feeds.items():
            if spec.get("kind") != kind_first:
                continue
            val = (spec.get("region"), spec.get("country") or "")
            if kind_first == "press":
                for alias in _name_aliases(name):
                    names[alias] = val
            for cand in spec.get("candidates") or []:
                c = unquote_plus(str(cand))
                for dom in re.findall(r"site:([A-Za-z0-9.\-]+)", c):
                    hosts[dom.lower().removeprefix("www.")] = val
                if "news.google.com" not in c:
                    h = _host(c)
                    if h:
                        hosts[h] = val
    return {"names": names, "hosts": hosts}


def _publisher_place(name: str = "", url: str = "") -> tuple:
    """(region, country) of the outlet that published an article, or
    (None, "") when it is not an outlet the collector knows.

    The collector's own helper, collect.publisher_region(name_or_url), is
    asked first when it exists; the lookup built here from collect.FEEDS is
    the fallback and also supplies the country.
    """
    global _PUBLISHER_LOOKUP
    if _PUBLISHER_LOOKUP is None:
        _PUBLISHER_LOOKUP = _build_publisher_lookup()
    look = _PUBLISHER_LOOKUP
    mine = (None, "")
    alias = re.sub(r"^the\s+", "", _norm_title(re.sub(r"\s*\(.*?\)\s*", " ", name or "")))
    if alias and alias in look["names"]:
        mine = look["names"][alias]
    else:
        host = _host(url)
        while host and "." in host:
            if host in look["hosts"]:
                mine = look["hosts"][host]
                break
            host = host.split(".", 1)[1]
    try:
        import collect
        fn = getattr(collect, "publisher_region", None)
    except Exception:                                        # noqa: BLE001
        fn = None
    if callable(fn):
        for arg in (name, url):
            if not arg:
                continue
            try:
                got = fn(arg)
            except Exception:                                # noqa: BLE001
                got = None
            if got in ("taiwan", "india", "sea", "prc", "wire"):
                return (got, mine[1] if mine[0] == got else "")
    return mine


def _gate_relayed_government(digest: dict, payload: dict) -> list[str]:
    """Selection rule 4. A government list takes the ministry's own page, or a
    report of the ministry's words BY AN OUTLET OF THAT REGION.

    The Dec 4 2026 test issue filed a Hong Kong paper under the Cambodian
    government and an outlet from outside the region under the Indian Navy,
    because the relay search finds reporting about a ministry wherever it is
    published. A relayed article whose publisher is an outlet of another of
    the three regions moves to that region's press list; one whose publisher
    is a wire or a PRC outlet is deleted (it used to go to the wire section,
    which no longer exists).
    """
    log: list[str] = []
    if not _has_tags(payload):
        return log
    arts = _article_index(payload)
    moved = dropped = unknown = 0
    for section in GOVERNMENT_SECTIONS:
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        want = _SECTION_REGION[section]
        kept = []
        for item in items:
            art = arts.get(_item_url(item)) if isinstance(item, dict) else None
            # Only an article found through a relay search or a multi-site
            # search has a publisher that can differ from its feed's region.
            if not art or art.get("government_primary") or not (
                    art.get("relayed") or art.get("publisher")):
                kept.append(item)
                continue
            pub = str(art.get("publisher") or "").strip()
            region, country = _publisher_place(pub, _item_url(item))
            # An outlet nobody recognizes is unknown, not out of region: the
            # collector has already filtered what its relay searches return,
            # so the item stays and the log names it for the post-send report.
            if region == want or region is None:
                kept.append(item)
                if region is None:
                    unknown += 1
                    log.append(f"    - {section}: kept '{_primary_title(item)[:45]}' "
                               f"(publisher {pub or _host(_item_url(item)) or '?'} is not "
                               f"a known outlet; check it is a {want} one)")
                continue
            name = _primary_title(item)[:45]
            who = pub or _host(_item_url(item)) or "its publisher"
            target = f"{region}_press" if region in ("taiwan", "india", "sea") else None
            dest = digest.setdefault(target, []) if target else None
            if target and isinstance(dest, list) and len(dest) < SECTION_CAPS[target][1] \
                    and (region != "sea" or country):
                item.pop("relayed", None)
                if region == "sea":
                    item["country"] = country
                item["source"] = pub or item.get("source", "")
                dest.append(item)
                moved += 1
                log.append(f"    - {section}: moved '{name}' to {target} ({who} is a "
                           f"{region} outlet, not a {want} one)")
            else:
                dropped += 1
                reason = (f"relayed by {who}, which is not recognizably a {want} outlet"
                          if not target else f"relayed by {who}; {target} has no room for it")
                log.append(f"    - {section}: dropped '{name}' ({reason})")
                _note_drop(section, item, reason)
        digest[section] = kept
    _PP_STATS["relayed_gate"] = {"moved": moved, "dropped": dropped, "unknown": unknown}
    return log


def _article_has_text(art: dict) -> bool:
    """True when the article carries something beyond its own title. One
    definition (digest.article_has_text): the prompt marks an article
    "headline only" by the same test this gate deletes by."""
    from digest import article_has_text
    return article_has_text(art)


def _gate_headline_only(digest: dict, payload: dict) -> list[str]:
    """Selection rule 5. An item written from a title alone is not an item.

    A top story, a regional list item or a coverage entry whose article has
    no body text (fulltext did not enrich it and the feed summary is empty or
    repeats the title) is deleted and logged. The Dec 4 2026 test issue ran a
    dozen bodies of the form "X reported that <the headline>".

    Skipped, with a note, when NO article in the corpus was enriched: that is
    a fulltext outage, and deleting every Google News item for it would turn
    one failed fetch into no brief at all.
    """
    log: list[str] = []
    corpus = _corpus(payload)
    if not corpus:
        return log
    if not any(a.get("fulltext") for a in corpus):
        _PP_STATS["headline_only"] = {"dropped": 0, "skipped": "no article was enriched"}
        log.append("    - headline-only gate skipped: no collected article has fulltext")
        return log
    arts = _article_index(payload)
    dropped = 0

    def _bare(item) -> bool:
        art = arts.get(_item_url(item)) if isinstance(item, dict) else None
        return bool(art) and not _article_has_text(art)

    for section in ("top_stories",) + REGION_SECTIONS:
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            if _bare(item):
                dropped += 1
                log.append(f"    - {section}: dropped headline-only item "
                           f"'{_primary_title(item)[:50]}'")
                _note_drop(section, item, "headline only: the article has no text beyond its title")
                continue
            kept.append(item)
        digest[section] = kept
    for ts, cov in _coverage_entries(digest):
        kept = []
        for entry in cov:
            if _bare(entry):
                dropped += 1
                log.append(f"    - coverage: dropped headline-only entry "
                           f"'{_primary_title(entry)[:50]}'")
                _note_drop("coverage", entry, "headline only")
                continue
            kept.append(entry)
        ts["coverage"] = kept
    _PP_STATS["headline_only"] = {"dropped": dropped}
    return log


# ── Same story ───────────────────────────────────────────────────────────────
#
# Selection rule 1: one story once per list, and a regional list never repeats
# a top story. The test below decides "same story" and it is deliberately
# conservative, because a wrong merge deletes a sourced item and a missed
# merge only repeats one.
#
# What it compares. Each item has a HEAD (headline plus kicker) and a FULL
# text (head, body, and the collected article's title and opening when the
# URL is in the corpus). For each direction it takes the content words of one
# item's HEAD that also occur in the other item's FULL text.
#
# What does not count:
#   * stop words: countries, capitals and regions; ministries, councils,
#     militaries and coast guards; titles (spokesperson, minister, deputy);
#     the verbs of news (says, urges, warns, visit, talks). Two stories share
#     these all the time.
#   * a name counts ONCE. Words that sit in one capitalized run in either
#     item ("Liang Wen-chieh", "Jensen Huang", "Scarborough Shoal") are one
#     anchor, so two different stories quoting the same spokesperson share one
#     anchor, not three.
#
# Two items are the same story when, in either direction,
#   (a) three or more anchors are shared and one of them is a proper name, or
#   (b) two or more are shared, one is a proper name, and they are at least
#       40 percent of the head's anchors, or
#   (c) three or more are shared and they are at least half the head's anchors.
#
# On the Dec 4 2026 issue this merges the four India items on one US Senate
# hearing and the two Southeast Asia items on one state visit, and leaves the
# three Liang Wen-chieh items (mini three links, a magistrate-elect's Beijing
# trip, the Puma Shen remark) as three: each pair shares the spokesperson and
# nothing else that counts. The smoke test holds both directions.

_STORY_STOP = _STOP_WORDS | frozenset("""
    taiwan taiwanese taipei india indian delhi philippine philippines filipino manila vietnam
    vietnamese hanoi indonesia indonesian jakarta malaysia malaysian singapore singaporean
    thailand thai bangkok cambodia cambodian myanmar laos brunei timor asean asia asian
    southeast south north east west sea strait island region regional mainland prc
    japan japanese tokyo korea korean seoul pyongyang america american washington europe
    european germany german berlin france french britain british london russia russian
    moscow australia australian canada united kingdom hong kong
    ministry minister ministers government council office agency department bureau commission
    cabinet parliament legislature court police customs military army navy naval force forces
    coastguard guard embassy administration authority authorities officials official
    mac tao mnd mofa mea dfa mfa
    spokesperson spokesman spokeswoman deputy head chief director chair chairman president
    premier secretary leader leaders lawmaker legislator ambassador envoy ceo executive
    say tell told report reports reported reporting call calls called urge urges urged warn
    warns warned question questions questioned ask asks asked claim claims announce announces
    announced statement respond responds response react reacts reaction comment comments
    visit visits meet meets meeting talk talks summit trip hold holds held make makes made
    take takes took give gives during before since while when where which what their they
    them there were been being would could should also still only other another first last
    week month year today yesterday tomorrow recent recently time times days day amid
    story piece article outlet paper newspaper news media press editorial analysis opinion
    carried published according source sources issue issues case move moves plan plans
    country countries state states nation national international people public
""".split())
# Actors that are in a dozen stories a day: they count as an anchor, never as
# the proper name a merge needs.
_STORY_WEAK = frozenset("pla plan ccg pcg ccp cpc kmt dpp tpp brics apec quad".split())
_STORY_COMPOUNDS = (("coast guard", "coastguard"), ("water cannon", "watercannon"),
                    ("median line", "medianline"), ("rare earth", "rareearth"),
                    ("export control", "exportcontrol"))
# A capitalized run that contains one of these is the name of an institution
# ("Mainland Affairs Council", "Taiwan Affairs Office", "General Administration
# of Customs"): none of its words is an anchor.
_STORY_INSTITUTION = frozenset("""
    ministry council office agency department bureau commission administration authority
    coastguard navy army force command committee secretariat parliament court cabinet
""".split())
_STORY_WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")


def _story_norm(word: str) -> str:
    w = word.lower().replace("’", "'")
    if w.endswith("'s"):
        w = w[:-2]
    w = w.replace("'", "")
    if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    return w


def _story_scan(text: str, run_base: int = 0):
    """(tokens, runs, proper) for a text: the content words, a map from each
    word to the ids of the capitalized runs it sits in, and the words that are
    written as proper names."""
    t = str(text or "")
    for a, b in _STORY_COMPOUNDS:
        t = re.sub(a, b, t, flags=re.IGNORECASE)
    tokens: set = set()
    runs: dict = {}
    proper: set = set()
    run_id = run_base
    institution_runs: set = set()
    prev_end, prev_cap, in_run_len = -1, False, 0
    sentence_start = True
    for m in _STORY_WORD_RE.finditer(t):
        raw = m.group(0)
        gap = t[prev_end:m.start()] if prev_end >= 0 else ""
        if prev_end >= 0 and re.search(r"[.!?;:]\s", gap + " "):
            sentence_start = True
        is_cap = raw[0].isupper()
        acronym = len(raw) >= 2 and raw.isupper()
        # A hyphen joins whatever follows it ("Wen-chieh", "Li-wun"); a space
        # joins two capitalized words.
        joined = prev_end >= 0 and prev_cap and (gap == "-" or (is_cap and gap == " "))
        if joined:
            is_cap = True
        if joined:
            in_run_len += 1
        else:
            run_id += 1
            in_run_len = 1
        w = _story_norm(raw)
        if len(w) > 2 and w not in _STORY_STOP:
            tokens.add(w)
            runs.setdefault(w, set()).add(run_id)
            if is_cap and (acronym or joined or not sentence_start):
                proper.add(w)
            if joined:
                # the word that opened the run is proper too
                for other, ids in runs.items():
                    if run_id in ids:
                        proper.add(other)
        if w in _STORY_INSTITUTION:
            institution_runs.add(run_id)
        prev_end, prev_cap = m.end(), is_cap
        sentence_start = False
    # Words that occur only inside an institution's name are not anchors.
    for w in list(tokens):
        if runs[w] and runs[w] <= institution_runs:
            tokens.discard(w)
            proper.discard(w)
            runs.pop(w, None)
    return tokens, runs, proper, run_id


def _story_sig(item: dict, art: dict | None = None) -> dict:
    """What _same_story compares: the item's head and its full text."""
    head = " . ".join(str(item.get(f) or "") for f in ("headline", "kicker", "topic"))
    body = " . ".join(str(item.get(f) or "") for f in ("body", "body_text", "line"))
    extra = ""
    if art:
        extra = f"{art.get('title') or ''} . {(art.get('summary') or '')[:600]}"
    h_tok, h_runs, h_prop, last = _story_scan(head)
    f_tok, f_runs, f_prop, _ = _story_scan(f"{head} . {body} . {extra}", run_base=last + 1000)
    return {"head": h_tok, "head_runs": h_runs, "full": f_tok, "full_runs": f_runs,
            "proper": (h_prop | f_prop) - _STORY_WEAK,
            "title_tokens": _headline_tokens(_primary_title(item))}


def _anchor_count(words: set, *run_maps: dict) -> int:
    """How many separate anchors a set of words is: words that share a
    capitalized run in any of the run maps are one."""
    parent = {w: w for w in words}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for rm in run_maps:
        by_run: dict = {}
        for w in words:
            for rid in rm.get(w, ()):
                by_run.setdefault(rid, []).append(w)
        for group in by_run.values():
            for w in group[1:]:
                parent[find(w)] = find(group[0])
    return len({find(w) for w in words})


def _same_story(a: dict, b: dict) -> bool:
    """True when two story signatures (_story_sig) are the same story. See the
    block comment above for the rule and what it is tested against."""
    ta, tb = a["title_tokens"], b["title_tokens"]
    if len(ta) >= 4 and len(tb) >= 4 and len(ta & tb) / min(len(ta), len(tb)) >= 0.6:
        return True
    for x, y in ((a, b), (b, a)):
        shared = x["head"] & y["full"]
        if len(shared) < 2:
            continue
        n = _anchor_count(shared, x["head_runs"], y["full_runs"], y["head_runs"], x["full_runs"])
        if n < 2:
            continue
        total = _anchor_count(x["head"], x["head_runs"]) or 1
        strong = bool(shared & (x["proper"] | y["proper"]))
        share = n / total
        if (n >= 3 and strong) or (n >= 2 and strong and share >= 0.4) \
                or (n >= 3 and share >= 0.5):
            return True
    return False


def _first_sentence(text: str, max_words: int = COVERAGE_LINE_WORDS) -> str:
    """One sentence of at most `max_words` words, for a coverage line built
    from a list item's body."""
    t = re.sub(r"\*{1,2}([^*\n]+?)\*{1,2}", r"\1", str(text or "")).strip()
    # The renderer's sentence finder skips abbreviations and quotations: the
    # Dec 5 issue printed "PCG spokesperson for the West Philippine Sea Rear
    # Adm." and a line cut inside a quotation, both split here at a period.
    try:
        import render
        sent = render._v2_first_sentence(t, min_rest=0).strip()
    except Exception:                                        # noqa: BLE001
        m = re.search(r"(?<=[.!?])[\"”']?\s+(?=[A-Z“\"])", t)
        sent = t[:m.start()].strip() if m else t
    if sent.count('"') % 2 or sent.count("“") != sent.count("”"):
        sent = t                 # never leave a quotation open; keep the whole text
    words = sent.split()
    if len(words) <= max_words:
        return sent
    cutoff = " ".join(words[:max_words])
    comma = cutoff.rfind(",")
    if comma > len(cutoff) * 0.5:
        return cutoff[:comma].rstrip() + "."
    return cutoff.rstrip(",;:") + " ..."


def _collapse_same_story(digest: dict, payload: dict | None = None) -> list[str]:
    """Selection rule 1: one story once per list, and no regional list repeats
    a top story.

    Inside one regional list, items on the same story are collapsed to the
    best-ranked one (collector score, then list order). An item on the same
    story as a TOP story leaves the list: it becomes a line in that story's
    coverage when coverage has room and it adds an outlet or a place the story
    does not already show, and is deleted otherwise. A list is never taken
    below its minimum by this gate: a blocked send costs more than a repeat.
    """
    log: list[str] = []
    arts = _article_index(payload) if payload else {}
    rank = _rank_by_url(payload)
    stats = {"to_coverage": 0, "dropped": 0}

    def sig(item):
        return _story_sig(item, arts.get(_item_url(item)))

    tops = [(ts, sig(ts)) for ts in (digest.get("top_stories") or []) if isinstance(ts, dict)]

    def _place_of(item, section=None):
        art = arts.get(_item_url(item))
        if art and _region_of(art) in _REGION_PLACE:
            return _article_place(art)
        if section in ("sea_government", "sea_press"):
            return str(item.get("country") or "Southeast Asia")
        return _REGION_PLACE.get(_SECTION_REGION.get(section, ""), "")

    def _to_coverage(ts: dict, item: dict, section: str) -> bool:
        cov = ts.setdefault("coverage", [])
        if not isinstance(cov, list):
            ts["coverage"] = cov = []
        if len(cov) >= COVERAGE_MAX or not str(item.get("body_text") or "").strip():
            return False
        outlet = _normalize_source(str(item.get("source") or ""))
        place = _place_of(item, section)
        # One outlet or ministry once per story, compared by feed (the Dec 5
        # issue showed Taiwan's defense ministry twice under one story), and at
        # most two lines from the story's own place.
        def _who_of(x):
            a = arts.get(_item_url(x)) or {}
            if a:
                return _coverage_who({"source": a.get("source") if _kind_of(a) == "government"
                                      else a.get("publisher") or a.get("source")})
            return _coverage_who(x)
        mine = _who_of(item)
        if mine and any(_who_of(c) == mine for c in cov if isinstance(c, dict)):
            return False
        home = _place_of(ts)
        if home and place == home and sum(1 for c in cov if isinstance(c, dict)
                                          and str(c.get("place") or "") == home) >= COVERAGE_HOME_CAP:
            return False
        shown_outlets = {_normalize_source(str(ts.get("source") or ""))} | {
            _normalize_source(str(c.get("source") or "")) for c in cov if isinstance(c, dict)}
        shown_places = {_place_of(ts)} | {str(c.get("place") or "") for c in cov
                                          if isinstance(c, dict)}
        if outlet in shown_outlets and place in shown_places:
            return False
        art = arts.get(_item_url(item)) or {}
        kind = "government" if section in GOVERNMENT_SECTIONS else (
            "editorial" if art.get("editorial") else "press")
        entry = {"place": place, "kind": kind, "source": item.get("source", ""),
                 "line": _first_sentence(item.get("body_text")), "url": item.get("url", "")}
        for f in ("lang", "original_headline", "state_linked"):
            if item.get(f):
                entry[f] = item[f]
        cov.append(entry)
        return True

    for section in REGION_SECTIONS:
        items = digest.get(section)
        if not isinstance(items, list) or not items:
            continue
        floor = SECTION_CAPS[section][0]
        sigs = [sig(it) if isinstance(it, dict) else None for it in items]
        gone: dict = {}                      # index -> reason
        left = len(items)

        # 1. The list against the top stories.
        for i, it in enumerate(items):
            if sigs[i] is None or left <= floor:
                continue
            for ts, tsig in tops:
                if _item_url(ts) and _item_url(ts) == _item_url(it):
                    continue                 # the URL dedup owns that case
                if _same_story(sigs[i], tsig):
                    name = _primary_title(it)[:45]
                    if _to_coverage(ts, it, section):
                        stats["to_coverage"] += 1
                        gone[i] = "coverage"
                        log.append(f"    - {section}: '{name}' is the top story "
                                   f"'{_primary_title(ts)[:35]}'; moved to its coverage")
                    else:
                        stats["dropped"] += 1
                        gone[i] = "dropped"
                        log.append(f"    - {section}: dropped '{name}' (repeats the top story "
                                   f"'{_primary_title(ts)[:35]}'; its coverage has no room "
                                   f"or already shows that outlet)")
                        _note_drop(section, it, "repeats a top story")
                    left -= 1
                    break

        # 2. The list against itself: best-ranked first, each later item on a
        #    story already kept is removed.
        order = sorted((i for i in range(len(items)) if i not in gone and sigs[i] is not None),
                       key=lambda i: (-rank.get(_item_url(items[i]), 0), i))
        # A group is every item on one story; an item joins a group when it
        # matches ANY member (four outlets on one hearing need not all match
        # the first), and only a group's first, best-ranked member is kept.
        groups: list = []
        for i in order:
            home = next((g for g in groups if any(_same_story(sigs[i], sigs[k]) for k in g)),
                        None)
            if home is None:
                groups.append([i])
                continue
            home.append(i)
            if left > floor:
                stats["dropped"] += 1
                gone[i] = "dropped"
                left -= 1
                log.append(f"    - {section}: dropped '{_primary_title(items[i])[:45]}' "
                           f"(same story as '{_primary_title(items[home[0]])[:35]}')")
                _note_drop(section, items[i], f"same story as "
                           f"'{_primary_title(items[home[0]])[:50]}' in the same list")
        digest[section] = [it for i, it in enumerate(items) if i not in gone]
    _PP_STATS["same_story"] = stats
    return log


def _sort_sea_by_country(digest: dict) -> list[str]:
    """Order the Southeast Asia lists by country, in SEA_COUNTRIES order, with
    anything else last. Stable, so rank order holds inside a country. The
    renderer groups these lists by country; this keeps each group together."""
    order = {c.lower(): i for i, c in enumerate(SEA_COUNTRIES)}
    for section in ("sea_government", "sea_press"):
        items = digest.get(section)
        if isinstance(items, list):
            items.sort(key=lambda it: order.get(
                str(it.get("country") or "").strip().lower() if isinstance(it, dict) else "",
                len(order)))
    return []


def _enforce_section_caps(digest: dict) -> list[str]:
    """Truncate any section over its maximum.

    Being over a cap is a counting mistake, not an editorial one, and the model
    cannot fix it more cheaply than a slice can. Run 116 spent a whole $0.80
    regeneration because it returned 7 op-eds against a cap of 6, then came
    back with the same length problem it started with. Under-cap still
    regenerates: too few items is a real content shortfall.
    """
    log = []
    for section, (_min_ct, max_ct) in SECTION_CAPS.items():
        items = digest.get(section)
        if isinstance(items, list) and len(items) > max_ct:
            log.append(f"    - {section}: trimmed {len(items)} -> {max_ct} (cap)")
            for extra in items[max_ct:]:
                _note_drop(section, extra, f"over the cap of {max_ct}")
            digest[section] = items[:max_ct]
    for ts, cov in _coverage_entries(digest):
        if len(cov) > COVERAGE_MAX:
            log.append(f"    - coverage: trimmed {len(cov)} -> {COVERAGE_MAX} (cap) on "
                       f"'{_primary_title(ts)[:40]}'")
            ts["coverage"] = cov[:COVERAGE_MAX]
    return log


def _rank_by_url(payload: dict | None) -> dict:
    """url -> the collector's relevance score, so the trim can drop the weakest."""
    if not payload:
        return {}
    try:
        from digest import _relevance_score
    except Exception:                                        # noqa: BLE001
        return {}
    out = {}
    for a in _corpus(payload):
        u = (a.get("url") or "").strip()
        if u:
            out[u] = _relevance_score(a)
    return out


def _trim_one(digest: dict, rank: dict | None = None):
    """Remove ONE item, following _TRIM_STAGES, and return a description of
    it, or None when everything trimmable is at its floor.

    Inside a stage the cut comes from the list with the most items above its
    floor; inside the list it is the lowest-ranked item (collector score for
    its URL, ties to the tail). After the lists: one coverage line, from the
    story that has the most, never below COVERAGE_TRIM_FLOOR for a story that
    has any. top_stories, official_line and prc_visits are never touched.
    """
    rank = rank or {}

    def _weakest(items):
        best_i, best_score = len(items) - 1, None
        for i, it in enumerate(items):
            sc = rank.get((it.get("url") or "").strip(), 0) if isinstance(it, dict) else 0
            if best_score is None or sc < best_score or (sc == best_score and i > best_i):
                best_i, best_score = i, sc
        return best_i

    for stage in _TRIM_STAGES:
        best, surplus = None, 0
        for section in stage:
            items = digest.get(section)
            if isinstance(items, list) and len(items) - _TRIM_FLOOR[section] > surplus:
                best, surplus = section, len(items) - _TRIM_FLOOR[section]
        if best:
            items = digest[best]
            dropped = items.pop(_weakest(items))
            _note_drop(best, dropped, "cut for length")
            return f"{best}: '{_primary_title(dropped)[:50]}'"
    longest = None
    for ts, cov in _coverage_entries(digest):
        if len(cov) > COVERAGE_TRIM_FLOOR and (longest is None or len(cov) > len(longest[1])):
            longest = (ts, cov)
    if longest:
        ts, cov = longest
        dropped = cov.pop(_weakest(cov))
        _note_drop("coverage", dropped, "cut for length")
        return f"coverage of '{_primary_title(ts)[:30]}': '{_primary_title(dropped)[:40]}'"
    return None


def _trim_to_length(digest: dict, rank: dict | None = None) -> list[str]:
    """Cut items until the digest is inside the length target.

    The prompt asks for 2,200-3,400 words and the model reliably overshoots
    (run 116: 2,322 against a 1,900 target, after a regeneration that was
    itself meant to fix length). Trimming here is deterministic, free, and
    follows _TRIM_STAGES: the press lists, Local Analysis down to two, the
    government lists, then coverage lines; never top_stories, official_line
    or prc_visits.
    """
    log = []
    start = _count_words(digest)
    if start <= WORD_TARGET_HIGH:
        return log
    removed = 0
    while _count_words(digest) > WORD_TARGET_HIGH:
        what = _trim_one(digest, rank)
        if what is None:
            break
        removed += 1
        log.append(f"    - length: dropped from {what}")
    end = _count_words(digest)
    if removed:
        log.insert(0, f"    - length: {start} -> {end} words "
                      f"({removed} item(s) cut to reach {WORD_TARGET_HIGH})")
    if end > WORD_CEILING:
        log.append(f"    - length: {end} words, over the ceiling but the trimmable "
                   f"lists are already at their floors")
    _PP_STATS["words_before_trim"] = start
    _PP_STATS["items_trimmed_for_length"] = removed
    return log


def _trim_to_bytes(digest: dict, render, rank: dict | None = None,
                   limit: int | None = None, max_cuts: int = 60) -> tuple[str, list[str]]:
    """Cut items, in the same order as the length trim, until the rendered
    email is under EMAIL_BYTES_TRIM (90 KB). Returns (html, log). Bounded:
    at most `max_cuts` cuts, and it stops when every list is at its floor.

    A full issue at the Dec 2026 caps does not fit: the Southeast Asia lists
    grew to 8 and 14, vernacular originals cost three bytes a character, and
    the first test issue was already 84.7 KB against a 96 KB block. The word
    trim cannot see that, because original-language text is not counted as
    words. `render` is render_html; it is called once per cut.
    """
    limit = EMAIL_BYTES_TRIM if limit is None else limit
    log: list[str] = []
    html = render(digest)
    start = len(html.encode("utf-8"))
    cuts = 0
    while len(html.encode("utf-8")) >= limit and cuts < max_cuts:
        what = _trim_one(digest, rank)
        if what is None:
            break
        cuts += 1
        log.append(f"    - size: dropped from {what}")
        html = render(digest)
    if cuts:
        log.insert(0, f"    - size: {start:,} -> {len(html.encode('utf-8')):,} bytes "
                      f"({cuts} item(s) cut to get under {limit:,})")
    _PP_STATS["items_trimmed_for_size"] = cuts
    return html, log


def _dedupe_within(digest: dict) -> list[str]:
    """One article = one entry.

      * the same URL anywhere is kept once: top stories first, then their
        coverage entries, then the lists in _DEDUPE_ORDER. A coverage entry
        may not reuse any top story's URL;
      * the same headline, exactly, anywhere (a syndicated copy);
      * a near-identical headline (60 percent of tokens) INSIDE one list.

    Whether two differently worded items are the same STORY is decided by
    _collapse_same_story, which runs after this. Quote sections are
    deduplicated only against themselves, on the quotation.
    """
    log = []
    seen_urls: dict[str, str] = {}
    seen_sigs: list[tuple[str, set, str]] = []
    seen_quotes: dict[str, set] = {}
    removed = 0

    for ts in (digest.get("top_stories") or []):
        if isinstance(ts, dict) and _item_url(ts):
            seen_urls.setdefault(_item_url(ts), "top_stories")
    for ts, cov in _coverage_entries(digest):
        kept = []
        for entry in cov:
            url = _item_url(entry) if isinstance(entry, dict) else ""
            if not url or url in seen_urls:
                removed += 1
                log.append(f"    - coverage: removed '{_primary_title(entry)[:50]}' "
                           f"({'same URL as ' + seen_urls[url] if url else 'no url'})")
                continue
            seen_urls[url] = "coverage"
            kept.append(entry)
        ts["coverage"] = kept

    for section in _DEDUPE_ORDER:
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            if not isinstance(item, dict):
                continue
            url = _item_url(item)
            title = _primary_title(item)
            if section in _QUOTE_SECTIONS:
                q = _norm_title(item.get(_QUOTE_FIELD[section]) or "")
                bucket = seen_quotes.setdefault(section, set())
                # A Local Analysis item is also an article: no URL twice.
                if (q and q in bucket) or (section == "editorials" and url
                                           and url in seen_urls):
                    removed += 1
                    log.append(f"    - {section}: removed '{title[:50]}' (already quoted or used)")
                    continue
                if q:
                    bucket.add(q)
                if section == "editorials" and url:
                    seen_urls.setdefault(url, section)
                kept.append(item)
                continue
            toks = _headline_tokens(title)
            nt = _norm_title(title)
            dup_reason = None
            if section == "top_stories":
                first = sum(1 for k in kept if _item_url(k) == url) == 0
                if url and not first:
                    dup_reason = "same URL as top_stories"
            elif url and url in seen_urls:
                dup_reason = f"same URL as {seen_urls[url]}"
            if not dup_reason:
                for prev_sec, prev_toks, prev_title in seen_sigs:
                    if nt and nt == _norm_title(prev_title):
                        dup_reason = f"same headline as {prev_sec}"
                        break
                    if len(toks) < 4 or not prev_toks or prev_sec != section:
                        continue
                    overlap = len(toks & prev_toks) / min(len(toks), len(prev_toks))
                    if overlap >= 0.6:
                        dup_reason = f"near-duplicate of {prev_sec}: '{prev_title[:40]}'"
                        break
            if dup_reason:
                removed += 1
                log.append(f"    - {section}: removed '{title[:50]}' ({dup_reason})")
                continue
            kept.append(item)
            if url:
                seen_urls.setdefault(url, section)
            seen_sigs.append((section, toks, title))
        digest[section] = kept
    _PP_STATS["duplicates_removed"] = removed
    return log


def _drop_hollow_items(digest: dict) -> list[str]:
    log = []
    n = 0
    for section in REGION_SECTIONS + ("official_line",):
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            text = " ".join(str(item.get(f, "")) for f in ("headline", "body", "body_text",
                                                             "detail", "statement", "context")
                            if isinstance(item, dict))
            body = " ".join(str(item.get(f, "")) for f in ("body", "body_text", "detail", "statement")
                            if isinstance(item, dict))
            if _HOLLOW_RE.search(text) and len(body.split()) < 45:
                n += 1
                log.append(f"    - {section}: dropped hollow item '{_primary_title(item)[:50]}'")
                _note_drop(section, item, "hollow: the body says nothing happened")
                continue
            kept.append(item)
        digest[section] = kept
    _PP_STATS["hollow_dropped"] = n
    return log


_MONTH_NUM = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def _drop_stale_calendar(digest: dict, today) -> list[str]:
    log = []
    items = digest.get("calendar_watch")
    if not isinstance(items, list):
        return log
    kept = []
    for it in items:
        if not isinstance(it, dict):
            continue
        mon = str(it.get("month", "")).strip().lower()[:3]
        day = it.get("day")
        try:
            if mon in _MONTH_NUM and day:
                from datetime import date as _date
                year = today.year
                d = _date(year, _MONTH_NUM[mon], int(day))
                # A January entry seen in December is next year's.
                if d < today - timedelta(days=60):
                    d = _date(year + 1, _MONTH_NUM[mon], int(day))
                if d < today:
                    log.append(f"    - calendar_watch: dropped past date "
                               f"'{(it.get('headline') or '')[:50]}' ({mon.upper()} {day})")
                    continue
        except (ValueError, TypeError):
            pass
        text = f"{it.get('headline') or ''} {it.get('detail') or ''}"
        if not (_mentions_visit_place(text) or _CALENDAR_ALLOWED_RE.search(text)):
            # Test 5 printed Nanjing Massacre Day again although the prompt
            # forbids PRC commemorations: the calendar is the region's.
            log.append(f"    - calendar_watch: dropped '{(it.get('headline') or '')[:50]}' "
                       "(not Taiwan, India, Southeast Asia or ASEAN)")
            _note_drop("calendar_watch", it, "not Taiwan, India, Southeast Asia or ASEAN")
            continue
        kept.append(it)
    digest["calendar_watch"] = kept
    return log


# China's own calendar events that bear on the whole region.
_CALENDAR_ALLOWED_RE = re.compile(
    r"lunar new year|south china sea|\bnpc\b|two sessions|national people's congress|"
    r"party congress|plenum", re.IGNORECASE)

_NUM_WORDS = {str(i): w for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}


def _gate_key_stat(digest: dict) -> list[str]:
    """The stat of the day adds a fact: a number that a top story already
    carries, about the same thing, is dropped (tests 3 to 5 printed the
    lead story's own count). The renderer leaves the slot out when it is
    null."""
    ks = digest.get("key_stat")
    if not isinstance(ks, dict):
        return []
    num = re.sub(r"[^\d.]", "", str(ks.get("number") or ""))
    if not num:
        return []
    label = _headline_tokens(f"{ks.get('label') or ''}")
    pats = [rf"(?<![\d.]){re.escape(num)}(?![\d.])"]
    if num in _NUM_WORDS:
        pats.append(rf"\b{_NUM_WORDS[num]}\b")
    for ts in digest.get("top_stories") or []:
        if not isinstance(ts, dict):
            continue
        text = f"{ts.get('headline') or ''} {ts.get('body') or ''}"
        same_url = _item_url(ts) and _item_url(ts) == _item_url(ks)
        if same_url or (any(re.search(p, text, re.IGNORECASE) for p in pats)
                        and len(label & _headline_tokens(str(ts.get("headline") or ""))) >= 2):
            digest["key_stat"] = None
            _note_drop("key_stat", ks, "repeats a top story's figure")
            return [f"    - key_stat: dropped '{ks.get('number')} {str(ks.get('label'))[:40]}' "
                    "(repeats a top story's figure)"]
    return []


_OTD_RE = re.compile(r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})")


_SOURCE_SUFFIX_RE = re.compile(r"(\s*\(direct\)|\s+China|\s+Asia|\s*ZH\)|\s+EN)\s*$", re.IGNORECASE)


def _normalize_source(src: str) -> str:
    s = (src or "").strip()
    s = re.sub(r"\s*\(.*?\)\s*", " ", s)
    s = _SOURCE_SUFFIX_RE.sub("", s).strip().lower()
    return s or (src or "").lower()


def _enforce_source_diversity(digest: dict, cap: int = PRESS_SOURCE_CAP) -> list[str]:
    """No outlet more than `cap` times in one press list.

    A press list is there to show which outlets carried a story and how. The
    third item from one paper is deleted and logged (it used to move to the
    wire section). Government lists are not capped: one ministry can properly
    make three statements in a day.
    """
    log = []
    for section in PRESS_SECTIONS:
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        counts: dict[str, int] = {}
        kept = []
        for item in items:
            key = _normalize_source(item.get("source", "") if isinstance(item, dict) else "")
            counts[key] = counts.get(key, 0) + 1
            if key and counts[key] > cap:
                log.append(f"    - source cap: dropped '{_primary_title(item)[:40]}' "
                           f"({item.get('source')}) from {section}")
                _note_drop(section, item, f"a third item from one outlet (cap {cap})")
                continue
            kept.append(item)
        digest[section] = kept
    return log


# ── Cross-day memory ─────────────────────────────────────────────────────────

def _load_ledger() -> list:
    try:
        data = json.loads(LEDGER_JSON.read_text(encoding="utf-8"))
        return data.get("entries", []) if isinstance(data, dict) else []
    except Exception:
        return []


def _ledger_recent(entries: list, today, window: int = _LEDGER_WINDOW_DAYS):
    """URLs, normalised titles and display headlines published in the window,
    excluding today's own entries so a same-day rerun is not starved."""
    cutoff = today - timedelta(days=window)
    urls, titles, headlines = set(), set(), []
    for e in entries:
        try:
            d = datetime.strptime(str(e.get("date", "")), "%Y-%m-%d").date()
        except Exception:
            continue
        if d < cutoff or d >= today:
            continue
        if e.get("url"):
            urls.add(e["url"])
        if e.get("title"):
            titles.add(e["title"])
        if e.get("headline"):
            headlines.append(f"{d.strftime('%b %-d')}: {e['headline']}")
    return urls, titles, headlines


def _ledger_recent_leads(entries: list, today, issues: int = 2) -> list[str]:
    """Headlines that led the last `issues` issues: top stories and visits.
    Entries written before Dec 10 2026 carry no section; for those days every
    entry counts, which errs toward a fresher lead."""
    days = sorted({str(e.get("date")) for e in entries
                   if str(e.get("date") or "") < today.isoformat()}, reverse=True)[:issues]
    out = []
    for e in entries:
        if str(e.get("date")) not in days or not e.get("headline"):
            continue
        if e.get("section") in (None, "top_stories", VISITS_SECTION):
            out.append(str(e["headline"]))
    return list(dict.fromkeys(out))


LEAD_MAX_AGE_HOURS = 36


INVESTMENT_SECTION = "cn_investment"
INVESTMENT_STATUSES = ("announced", "signed", "approved", "construction", "opened")


def _gate_investment(digest: dict, payload: dict) -> list[str]:
    """Chinese investment announced in the region (Dec 10 2026). An item is a
    Southeast Asian article (a wire or PRC article never fills it), its
    country is the article's own tag, it names a Chinese investor or China,
    and its status is one the renderer knows. The same article is not also
    printed under Business or Press: _dedupe_within gives this list first
    claim."""
    log = []
    items = digest.get(INVESTMENT_SECTION)
    if not isinstance(items, list):
        return log
    arts = _article_index(payload)
    kept = []
    for it in items:
        if not isinstance(it, dict):
            continue
        art = arts.get(_item_url(it)) or {}
        reason = ""
        if not art:
            reason = "no collected article"
        elif art.get("region") and _region_of(art) != "sea":
            reason = f"not the region's own reporting (tagged {_region_of(art)})"
        else:
            text = " ".join(str(x or "") for x in (it.get("investor"), it.get("headline"), it.get("body_text"),
                                                     art.get("title"), (art.get("summary") or "")[:600]))
            if not _china_in(text, str(art.get("lang") or "EN")):
                reason = "names no Chinese investor"
            elif not (str(it.get("investor") or "").strip() or str(it.get("project") or "").strip()):
                reason = "no investor or project"
        if reason:
            log.append(f"    - {INVESTMENT_SECTION}: dropped '{_primary_title(it)[:50]}' ({reason})")
            _note_drop(INVESTMENT_SECTION, it, reason)
            continue
        if art.get("country"):
            it["country"] = str(art["country"])
        st = str(it.get("status") or "").strip().lower()
        it["status"] = st if st in INVESTMENT_STATUSES else "announced"
        kept.append(it)
    digest[INVESTMENT_SECTION] = kept
    return log


def _add_usd(digest: dict, payload: dict) -> list[str]:
    """A US dollar figure after each local-currency amount, from the morning's
    rates (fx.py). Dec 10 2026, from the Freeman Chair: local currency first,
    dollars beside it."""
    import fx
    rates = fx.rates_from_markets(payload.get("market_indicators") or digest.get("market_indicators"))
    n = fx.apply(digest, rates)
    _PP_STATS["usd_added"] = n
    if rates:
        digest["fx_as_of"] = next((v.get("as_of") for k, v in (payload.get("market_indicators") or {}).items()
                                   if k.startswith("usd_") and isinstance(v, dict) and v.get("as_of")), "")
    return [f"    - money: a dollar figure added in {n} field(s) ({len(rates)} rates)"] if n else []


def _demote_repeat_leads(digest: dict, payload: dict, now: datetime | None = None) -> list[str]:
    """A top story is a NEW action by China. One that is the same story as a
    lead or a visit of the last two issues, or that rests on an article
    published more than LEAD_MAX_AGE_HOURS before the run, goes to the back of
    the list and is cut unless the list would fall below its minimum. Dec 10
    2026 led with a Dec 8 article on the water-cannon incident that led Dec 9."""
    log = []
    tops = [t for t in (digest.get("top_stories") or []) if isinstance(t, dict)]
    if not tops:
        return log
    if now is None:
        # The collection time, not the clock: a rerun from cache, or a test
        # fixture, is judged against the morning its articles were gathered.
        try:
            now = datetime.fromisoformat(str(payload.get("collected_at")).replace("Z", "+00:00"))
        except ValueError:
            now = None
    arts = _article_index(payload)
    leads = [_story_sig({"headline": h}) for h in (payload.get("recent_leads") or [])]
    fresh, stale = [], []
    for ts in tops:
        why = ""
        art = arts.get(_item_url(ts)) or {}
        pub = str(art.get("pub_date") or "")
        try:
            if now is not None and pub:
                age = (now - datetime.fromisoformat(pub.replace("Z", "+00:00"))).total_seconds() / 3600
                if age > LEAD_MAX_AGE_HOURS:
                    why = f"article {age:.0f}h old"
        except (ValueError, TypeError):
            pass
        if not why and leads:
            sig = _story_sig(ts, art or None)
            if any(_same_story(sig, l) or _same_story(l, sig) for l in leads):
                why = "led a recent issue"
        (stale if why else fresh).append((ts, why))
    floor = SECTION_CAPS["top_stories"][0]
    keep = [t for t, _ in fresh] + [t for t, _ in stale][:max(0, floor - len(fresh))]
    for ts, why in stale:
        state = "moved to the back" if ts in keep else "cut"
        log.append(f"    - top_stories: '{_primary_title(ts)[:50]}' {state} ({why})")
        if ts not in keep:
            _note_drop("top_stories", ts, why)
    digest["top_stories"] = keep
    _PP_STATS["repeat_leads"] = len(stale)
    return log


def _dedupe_cross_day(digest: dict, prev_urls: set, prev_titles: set) -> list[str]:
    """Drop items already published in a recent edition (same URL or identical
    headline). Follow-up coverage with a new article still comes through."""
    log = []
    removed = 0
    for section in _ARTICLE_SECTIONS:
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        kept = []
        for it in items:
            u, t = _item_url(it), _norm_title(_primary_title(it))
            if (u and u in prev_urls) or (t and t in prev_titles):
                removed += 1
                log.append(f"    - {section}: already published '{_primary_title(it)[:50]}'")
                continue
            kept.append(it)
        digest[section] = kept
    for ts, cov in _coverage_entries(digest):
        kept = []
        for entry in cov:
            if _item_url(entry) and _item_url(entry) in prev_urls:
                removed += 1
                log.append(f"    - coverage: already published '{_primary_title(entry)[:50]}'")
                continue
            kept.append(entry)
        ts["coverage"] = kept
    _PP_STATS["cross_day_removed"] = removed
    return log


def _record_ledger(digest: dict, today_iso: str) -> None:
    entries = _load_ledger()
    for section in _ARTICLE_SECTIONS:
        for it in (digest.get(section) or []):
            if not isinstance(it, dict):
                continue
            u, t = _item_url(it), _primary_title(it)
            if u or t:
                entries.append({"date": today_iso, "url": u, "title": _norm_title(t),
                                "headline": t[:120], "section": section})
    # A visit printed in full today is a lead tomorrow's frame must not repeat.
    for v in (digest.get(VISITS_SECTION) or []):
        if isinstance(v, dict) and not v.get("carried"):
            t = " ".join(x for x in (str(v.get("official") or ""), "to",
                                     str(v.get("destination") or ""), str(v.get("dates") or "")) if x)
            # No URL: the visit's article must stay usable, so a visit stays
            # on the page; the entry only tells tomorrow's frame what led.
            entries.append({"date": today_iso, "url": "", "title": "visit " + _norm_title(t),
                            "headline": t[:120], "section": VISITS_SECTION})
    # A coverage entry is an article that ran: tomorrow's brief must not run
    # it again. Its ledger title is its original headline, or its line.
    for _ts, cov in _coverage_entries(digest):
        for entry in cov:
            if isinstance(entry, dict) and _item_url(entry):
                t = str(entry.get("original_headline") or entry.get("line") or "")
                entries.append({"date": today_iso, "url": _item_url(entry),
                                "title": _norm_title(t), "headline": t[:120], "section": "coverage"})
    cutoff = datetime.strptime(today_iso, "%Y-%m-%d").date() - timedelta(days=_LEDGER_WINDOW_DAYS)
    pruned = []
    for e in entries:
        try:
            if datetime.strptime(str(e.get("date", "")), "%Y-%m-%d").date() >= cutoff:
                pruned.append(e)
        except Exception:
            continue
    LEDGER_JSON.write_text(json.dumps({"entries": pruned}, ensure_ascii=False, indent=1),
                           encoding="utf-8")
    print(f"   ✓ Published ledger updated ({len(pruned)} entries, last {_LEDGER_WINDOW_DAYS}d)")


# A quotation section whose quotations are three words long is not reporting.
# The prompt asks for twelve words or more; this is what makes that true when
# the model returns a fragment anyway.
_MIN_QUOTE_WORDS = 8


def _drop_stub_quotes(digest: dict) -> list[str]:
    """Remove quote items whose quotation is too short to carry a claim."""
    log, dropped = [], 0
    for section, field in _QUOTE_FIELD.items():
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        kept = []
        for it in items:
            if not isinstance(it, dict):
                continue
            q = str(it.get(field) or "").strip().strip('"“”')
            # "Per <source>:" prefixed paraphrases are allowed to be short;
            # they are labelled as paraphrase, not offered as a quotation.
            if q.lower().startswith("per ") or len(q.split()) >= _MIN_QUOTE_WORDS:
                kept.append(it)
            else:
                dropped += 1
        digest[section] = kept
    if dropped:
        log.append(f"   ✓ Dropped {dropped} quote(s) under {_MIN_QUOTE_WORDS} words")
    return log


# ─────────────────────────────────────────────────────────────────────────────
# VISITS TRACKER (prc_visits)
# ─────────────────────────────────────────────────────────────────────────────
#
# CLAUDE.md says "No trackers". That note removed the TRACKERS chapter of
# Sep 2026: tables rebuilt on every run from hard-coded baselines in the
# source code (_TRADE_BASELINES, bp_tracker.json), which printed months-old
# figures as current fact. This is a different thing. Every entry here was
# reported in a collected article and passed the URL gate on the day it was
# reported; nothing is ever written to visits_tracker.json from anything but a
# gated digest item; and an entry leaves the page when its dates pass. It is
# memory of the brief's own sourced reporting, not standing furniture.

VISIT_DIRECTIONS = ("to_region", "to_china")
_VISIT_DATE_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})"
    r"(?:\s*(?:-|–|to|through|and)\s*(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+)?"
    r"(\d{1,2}))?", re.IGNORECASE)
_VISIT_DATE_DMY_RE = re.compile(
    r"\b(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s+"
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*", re.IGNORECASE)


def _visit_key(v: dict) -> str:
    """direction + official + destination: one trip to one place."""
    direction = str(v.get("direction") or "to_region").strip().lower()
    return "|".join((direction, _norm_title(str(v.get("official") or "")),
                     _norm_title(str(v.get("destination") or ""))))


# The places this brief covers, for the visits scope test. Test 3 printed
# Poland's prime minister and Germany's foreign minister in Beijing.
_VISIT_PLACES = (
    "taiwan", "kinmen", "matsu", "penghu", "taipei", "india", "new delhi", "philippines",
    "manila", "vietnam", "viet nam", "hanoi", "indonesia", "jakarta", "bali", "malaysia",
    "kuala lumpur", "singapore", "thailand", "bangkok", "cambodia", "phnom penh",
    "myanmar", "naypyitaw", "yangon", "laos", "lao", "vientiane", "brunei",
    "timor-leste", "timor leste", "east timor", "dili", "asean")


def _mentions_visit_place(text: str) -> bool:
    low = " " + _norm_title(text) + " "
    return any(f" {_norm_title(p)} " in low for p in _VISIT_PLACES)


def _visit_in_scope(v: dict, direction: str) -> bool:
    """A visit to China by someone from Taiwan, India or Southeast Asia, or a
    Chinese official's visit to one of them."""
    if direction == "to_china":
        return _mentions_visit_place(f"{v.get('from') or ''} {v.get('title') or ''}")
    return _mentions_visit_place(str(v.get("destination") or ""))


def _visit_event(v: dict) -> str:
    """direction + destination + dates + visitor's country: two officials at
    one meeting are one visit (test 3 printed the Fujian party secretary and
    the Thai foreign minister as two visits to the same Xiamen meeting). ""
    when the dates are unknown, so undated entries are never merged."""
    dates = _norm_title(_normalize_visit_dates(str(v.get("dates") or "")))
    if not dates:
        return ""
    return "event|" + "|".join((str(v.get("direction") or ""),
                                _norm_title(str(v.get("destination") or "")), dates,
                                _norm_title(str(v.get("from") or ""))))


COVERAGE_HOME_CAP = 2


def _coverage_who(entry: dict) -> str:
    """The outlet or ministry of a coverage entry, compared in its Latin
    letters when it has any: "國防部 Taiwan MND (ZH)" and "Taiwan MND" are one
    speaker (test 3 printed both under one story)."""
    src = re.sub(r"\s*\(.*?\)", "", str(entry.get("source") or ""))
    src = re.split(r",\s*via\s", src)[0]
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z&./'\-]*", src.lower())
             if w not in _GENERIC_OUTLET_WORDS]
    return " ".join(words) or _normalize_source(src)


# "ABS-CBN" and "ABS-CBN News" are one outlet (test 4).
_GENERIC_OUTLET_WORDS = {"news", "online", "the", "net", "network", "tv", "daily", "com"}


_HEAD_TITLE_RE = re.compile(
    r"(?<!deputy )(?<!vice )(?<!vice-)\b(?:prime minister|president|premier|chancellor|state counsellor)\b",
    re.IGNORECASE)


def _merge_one_meeting(visits: list, china_trips: list | None = None) -> tuple:
    """Test 9 printed one Xiamen meeting three times: the Thai prime minister,
    his foreign minister who travelled with him, and Fujian's party secretary
    as a 'Chinese official in Thailand' though he hosted it at home. Two rules:
    an official travelling with a head of government on the same day to the
    same city is part of that visit; a host named in a visit to China is not
    also a Chinese official visiting the region."""
    log = []
    heads = [v for v in list(visits) + list(china_trips or []) if v.get("direction") == "to_china"
             and _HEAD_TITLE_RE.search(str(v.get("title") or ""))
             and _normalize_visit_dates(str(v.get("dates") or ""))]
    out = []
    for v in visits:
        drop = None
        for h in heads:
            if h is v:
                continue
            same_trip = (v.get("direction") == "to_china"
                         and _norm_title(str(v.get("from") or "")) == _norm_title(str(h.get("from") or ""))
                         and _norm_title(str(v.get("destination") or "")) == _norm_title(str(h.get("destination") or ""))
                         and _normalize_visit_dates(str(v.get("dates") or "")) ==
                         _normalize_visit_dates(str(h.get("dates") or "")))
            host = (v.get("direction") == "to_region"
                    and _norm_title(str(v.get("destination") or "")) == _norm_title(str(h.get("from") or ""))
                    and any(f" {w} " in " " + _norm_title(f"{h.get('detail') or ''}") + " "
                            for w in _norm_title(str(v.get("official") or "")).split() if len(w) > 2))
            if same_trip and not _HEAD_TITLE_RE.search(str(v.get("title") or "")):
                drop = f"travelled with {h.get('official')}"
            elif host:
                drop = f"the host of {h.get('official')}'s visit to China, not a visit to the region"
            if drop:
                break
        if drop:
            log.append(f"    - prc_visits: dropped '{_primary_title(v)[:40]}' ({drop})")
            _note_drop(VISITS_SECTION, v, drop)
            continue
        out.append(v)
    return out, log


def _same_meeting(v: dict, earlier: list) -> bool:
    """Whether a visit on the same day to the same place by people of the same
    country is one of the earlier ones: one names the other. Test 7 merged the
    KMT vice chairman's Beijing meeting with Kinmen's magistrate-elect's,
    two trips that happened to share a date."""
    def _names(x):
        return {w for w in _norm_title(str(x.get("official") or "")).split() if len(w) > 2}
    def _text(x):
        return " " + _norm_title(f"{x.get('detail') or ''} {x.get('title') or ''}") + " "
    mine = _names(v)
    for e in earlier:
        theirs = _names(e)
        if (mine and any(f" {n} " in _text(e) for n in mine)) or \
           (theirs and any(f" {n} " in _text(v) for n in theirs)):
            return True
    return False


def _visit_end_date(dates: str, ref):
    """The last day named in a visit's `dates` text ("Dec 8-10", "Dec 30 to
    Jan 2", "8-10 December"), or None when no date can be read. The year is
    the one that puts the date nearest `ref`."""
    from datetime import date as _date
    text = str(dates or "")
    mon = day = None
    m = _VISIT_DATE_RE.search(text)
    if m:
        mon = _MONTH_NUM[(m.group(3) or m.group(1)).lower()[:3]]
        day = int(m.group(4) or m.group(2))
    else:
        m = _VISIT_DATE_DMY_RE.search(text)
        if m:
            mon = _MONTH_NUM[m.group(3).lower()[:3]]
            day = int(m.group(2) or m.group(1))
    if not mon:
        return None
    best = None
    for year in (ref.year - 1, ref.year, ref.year + 1):
        try:
            d = _date(year, mon, day)
        except ValueError:
            continue
        if best is None or abs((d - ref).days) < abs((best - ref).days):
            best = d
    return best


def _str_l(x) -> str:
    return str(x or "").strip().lower()


def _same_official(a: dict, b: dict) -> bool:
    """One person, one destination: "To Lam" and "To Lam, General Secretary
    and State President of Vietnam" to China were stored as two visits."""
    na = re.sub(r",.*$", "", _str_l(a.get("official")))
    nb = re.sub(r",.*$", "", _str_l(b.get("official")))
    return bool(na) and na == nb and _str_l(a.get("destination")) == _str_l(b.get("destination"))


def _visit_expired(v: dict, today) -> bool:
    end = _visit_end_date(v.get("dates"), today)
    if end is not None:
        return end < today
    try:
        last = datetime.strptime(str(v.get("last_reported") or v.get("first_reported")),
                                 "%Y-%m-%d").date()
    except Exception:                                        # noqa: BLE001
        return True
    return (today - last).days > VISIT_NO_DATE_EXPIRY_DAYS


def _load_visits(path: Path | None = None) -> list:
    try:
        data = json.loads((path or VISITS_JSON).read_text(encoding="utf-8"))
        visits = data.get("visits") if isinstance(data, dict) else None
        return [v for v in (visits or []) if isinstance(v, dict)]
    except Exception:                                        # noqa: BLE001
        return []


def _gate_visits(digest: dict, payload: dict, stored: list | None, today) -> list[str]:
    """Shape and scope of today's prc_visits entries, then carry forward the
    stored visits that have not ended.

    Today's entries have already been through the URL gate. Here: the fields
    the block needs are present, the status and direction are ones the
    renderer knows, a wire article is not a source (a PRC article is, as are
    regional government and press articles), and "Taiwan" is never the
    destination of a Chinese official. first_reported is set by code.
    """
    log: list[str] = []
    arts = _article_index(payload)
    tagged = _has_tags(payload)
    stored = [v for v in (stored or []) if isinstance(v, dict)]
    by_key = {_visit_key(v): v for v in stored}
    today_iso = today.isoformat()
    kept, seen, events, china_trips = [], set(), {}, []
    for v in (digest.get(VISITS_SECTION) or []):
        if not isinstance(v, dict):
            continue
        reason = None
        direction = str(v.get("direction") or "to_region").strip().lower().replace(" ", "_")
        status = str(v.get("status") or "").strip().lower().replace("underway", "under way")
        art = arts.get(_item_url(v))
        if not all(str(v.get(f) or "").strip() for f in ("official", "destination", "detail")):
            reason = "official, destination or detail missing"
        elif direction == "to_china":
            # Dec 8 2026: the panel tracks only Chinese visits to the region.
            reason = "a trip to China; the panel lists only Chinese visits to the region"
            china_trips.append({**v, "direction": "to_china"})
        elif direction not in VISIT_DIRECTIONS:
            reason = f"unknown direction '{direction}'"
        elif status not in VISIT_STATUSES:
            reason = f"unknown status '{v.get('status')}'"
        elif direction == "to_region" and _norm_title(str(v["destination"])) in (
                "china", "prc", "hong kong", "macau", "mainland china", "beijing"):
            reason = "not a destination for a Chinese official's visit to the region"
        elif direction == "to_china" and not str(v.get("from") or "").strip():
            reason = "a visit to China needs the visitor's country in `from`"
        elif art and tagged and _region_of(art) == "wire":
            reason = "a wire article is not a source for the visits tracker"
        elif not _visit_in_scope(v, direction):
            reason = ("not Taiwan, India or Southeast Asia: the visitor's country"
                      if direction == "to_china" else
                      "not Taiwan, India or Southeast Asia: the destination")
        key = _visit_key({**v, "direction": direction})
        event = _visit_event({**v, "direction": direction})
        if not reason and key in seen:
            reason = "the same visit twice"
        elif not reason and event and event in events and _same_meeting(v, events[event]):
            reason = "the same visit twice"
        if reason:
            log.append(f"    - prc_visits: dropped '{_primary_title(v)[:40]}' ({reason})")
            _note_drop(VISITS_SECTION, v, reason)
            continue
        seen.add(key)
        if event:
            events.setdefault(event, []).append(v)
        v["direction"], v["status"] = direction, status
        had_dates = str(v.get("dates") or "").strip()
        v["dates"] = _normalize_visit_dates(had_dates)
        if had_dates and v["dates"] != had_dates:
            log.append(f"    - prc_visits: dates '{had_dates[:40]}' written as "
                       f"'{v['dates']}' for '{_primary_title(v)[:30]}'")
        if direction == "to_region":
            v.pop("from", None)
        prior = by_key.get(key)
        v["first_reported"] = (prior or {}).get("first_reported") or today_iso
        v.pop("carried", None)
        kept.append(v)

    # Trips to China are not listed, but they still identify a host: Fujian's
    # party secretary meeting the Thai prime minister in Xiamen is not a visit
    # to Thailand.
    kept, merged_log = _merge_one_meeting(kept, china_trips)
    log += merged_log
    carried = 0
    for v in sorted(stored, key=lambda x: str(x.get("last_reported") or ""), reverse=True):
        key = _visit_key(v)
        if key in seen or _visit_expired(v, today) or not _item_url(v):
            continue
        # Dec 10 2026: the Dec 9 and 10 panels were six of seven carried
        # entries, among them trips TO China, a concluded visit and one visit
        # listed twice, because nothing below re-checked what the tracker held
        # from before the panel became Chinese visits only. A carried entry
        # passes the same tests as a new one.
        if _str_l(v.get("direction")) != "to_region" or not _visit_in_scope(v, "to_region"):
            continue
        if _str_l(v.get("status")) == "concluded":
            continue
        event = _visit_event(v)
        if event and event in events and _same_meeting(v, events[event]):
            continue
        if any(_same_official(v, k) for k in kept):
            continue
        seen.add(key)
        if event:
            events.setdefault(event, []).append(v)
        entry = {k: v[k] for k in ("direction", "official", "title", "destination", "from",
                                   "dates", "status", "detail", "source", "url",
                                   "first_reported") if v.get(k)}
        entry["carried"] = True
        if entry.get("dates"):
            entry["dates"] = _normalize_visit_dates(entry["dates"])
        kept.append(entry)
        carried += 1
    if carried:
        log.append(f"    - prc_visits: {carried} visit(s) carried forward from the tracker")
    if kept or VISITS_SECTION in digest:
        digest[VISITS_SECTION] = kept
    _PP_STATS["visits"] = {"today": len(kept) - carried, "carried": carried}
    return log


def _update_visits_tracker(digest: dict, today, path: Path | None = None) -> int:
    """Merge today's gated prc_visits into visits_tracker.json. Called on a
    LIVE run only, after the send succeeded (state is written on success; a
    test or dry run reads this file and never writes it). Entries carried
    forward keep their stored record; expired ones are pruned."""
    path = path or VISITS_JSON
    today_iso = today.isoformat()
    stored = {_visit_key(v): v for v in _load_visits(path)}
    for v in (digest.get(VISITS_SECTION) or []):
        if not isinstance(v, dict) or v.get("carried") or not _item_url(v):
            continue
        key = _visit_key(v)
        rec = {k: v[k] for k in ("direction", "official", "title", "destination", "from",
                                 "dates", "status", "detail", "source", "url") if v.get(k)}
        rec["first_reported"] = (stored.get(key) or {}).get("first_reported") \
            or v.get("first_reported") or today_iso
        rec["last_reported"] = today_iso
        stored[key] = rec
    # Only Chinese visits to the region are tracked (Dec 8 2026); a concluded
    # visit has nothing left to carry.
    live = [v for v in stored.values() if not _visit_expired(v, today)
            and _str_l(v.get("direction")) == "to_region" and _str_l(v.get("status")) != "concluded"]
    live.sort(key=lambda v: (str(v.get("first_reported") or ""), _visit_key(v)))
    path.write_text(json.dumps({"visits": live}, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8")
    print(f"   ✓ Visits tracker updated ({len(live)} open visit(s))")
    return len(live)


# ─────────────────────────────────────────────────────────────────────────────
# ROUND 3 GATES (Dec 4 2026, second test issue)
# ─────────────────────────────────────────────────────────────────────────────
#
# The second test issue passed every gate above and still printed: a Twin-City
# Forum line as "coverage" of a Kinmen bridge story; a Manila paper's report of
# Xi Jinping's message to Kim Jong Un as a Philippine government item with Xi
# as the speaker; a US Senate hearing as something China did; a Hong Kong
# murder case as Southeast Asian press on China; and a "Local Analysis" quote
# that was the article's own headline. The prompt now states each rule and the
# four gates below enforce them. Each compares the ITEM with the ARTICLE it
# cites, each logs what it removes through _note_drop (DROPPED BY GATES), and
# none of them writes a word of the brief except a kicker or a source name
# taken from the collected article or the feed registry.

def _clean_title(art: dict) -> str:
    """The article's title without a trailing " - Outlet"."""
    title = str(art.get("title") or "").strip()
    for name in (art.get("publisher"), art.get("source")):
        n = str(name or "").strip()
        if n and re.search(r"\s[-|–]\s*" + re.escape(n) + r"\s*$", title, re.IGNORECASE):
            return re.sub(r"\s[-|–]\s*" + re.escape(n) + r"\s*$", "", title,
                          flags=re.IGNORECASE).strip()
    return title


def _is_vernacular(art: dict) -> bool:
    return str(art.get("lang") or "EN").strip().upper() not in ("", "EN")


def _gate_coverage_story(digest: dict, payload: dict) -> list[str]:
    """A coverage line reports the SAME ACTION as its top story.

    The entry's article has to pass the same-story anchor test (_same_story)
    against the top story. The article's own title and opening are compared,
    not the model's line, which is written to fit; for a vernacular article
    the line is the only English there is, so it stands in for the title.
    An entry that fails is a different story: it moves to the regional list
    its article belongs in when that list has room (it still has to pass the
    gates that follow), else it is dropped and logged.
    """
    log: list[str] = []
    arts = _article_index(payload)
    tagged = _has_tags(payload)
    top_urls = {_item_url(ts) for ts in (digest.get("top_stories") or [])}
    moved = dropped = 0
    for ts, cov in _coverage_entries(digest):
        ts_sig = _story_sig(ts, arts.get(_item_url(ts)))
        kept = []
        for entry in cov:
            url = _item_url(entry) if isinstance(entry, dict) else ""
            art = arts.get(url)
            if not art:
                kept.append(entry)
                continue
            vern = _is_vernacular(art)
            head = str(entry.get("line") or "") if vern else _clean_title(art)
            # The entry is judged by its own headline (or, for a vernacular
            # article, its line), not by the whole article text: test 7 kept a
            # Thai line on Fujian cooperation under Indonesia's South China Sea
            # story because the Thai article's summary shared enough words.
            if _same_story(ts_sig, _story_sig({"headline": head})):
                kept.append(entry)
                continue
            line = str(entry.get("line") or "").strip()
            region, kind = _region_of(art), _kind_of(art)
            target = None
            if tagged and not vern and region in ("taiwan", "india", "sea") \
                    and not art.get("editorial") and url not in top_urls \
                    and (region != "sea" or art.get("country")):
                target = f"{region}_{'government' if kind == 'government' else 'press'}"
            dest = digest.setdefault(target, []) if target else None
            if target and isinstance(dest, list) and len(dest) < SECTION_CAPS[target][1] \
                    and not any(_item_url(x) == url for x in dest):
                item = {"url": url,
                        "source": str(entry.get("source") or art.get("publisher")
                                      or art.get("source") or ""),
                        "kicker": "", "headline": _clean_title(art), "body_text": line}
                if region == "sea":
                    item["country"] = str(art.get("country"))
                if art.get("relayed") and kind == "government":
                    item["relayed"] = True
                if entry.get("state_linked"):
                    item["state_linked"] = True
                dest.append(item)
                moved += 1
                log.append(f"    - coverage: moved '{line[:45]}' to {target} (a different "
                           f"story from '{_primary_title(ts)[:35]}')")
            else:
                dropped += 1
                reason = (f"not the same story as the top story '{_primary_title(ts)[:40]}'"
                          + ("" if not target else f"; {target} has no room for it"))
                log.append(f"    - coverage: dropped '{line[:45]}' ({reason})")
                _note_drop("coverage", entry, reason)
        ts["coverage"] = kept
    _PP_STATS["coverage_gate"] = {"moved": moved, "dropped": dropped}
    return log


# Who spoke. The label a government item carries is written here, from the
# feed registry or the leadership reference, never taken from the model.
_GOV_LABELS = {
    "陸委會 MAC": "Mainland Affairs Council", "Taiwan MAC": "Mainland Affairs Council",
    "陸委會 赴陸交流": "Mainland Affairs Council", "海基會 SEF": "Straits Exchange Foundation",
    "經濟部 MOEA": "Ministry of Economic Affairs", "調查局 MJIB": "Investigation Bureau",
    "Taiwan Presidential": "Presidential Office",
    "विदेश मंत्रालय MEA (Hindi)": "India MEA", "India MEA Briefings": "India MEA",
    "रक्षा मंत्रालय MoD (Hindi)": "India MoD", "PIB हिंदी": "PIB",
    "संसद: लोकसभा / राज्यसभा (Hindi)": "Indian Parliament",
    "Indian Parliament (Lok Sabha / Rajya Sabha)": "Indian Parliament",
    "Bộ Ngoại giao Việt Nam": "Vietnam MOFA",
    "Chính phủ Việt Nam (Cổng TTĐT Chính phủ)": "Government of Vietnam",
    "Bộ Quốc phòng Việt Nam": "Vietnam Ministry of National Defence",
    "Kemlu RI": "Indonesia MFA", "Bakamla RI": "Bakamla",
    "Sekretariat Kabinet RI": "Indonesia Cabinet Secretariat",
    "Maritim Malaysia (MMEA)": "MMEA",
}
# Search feeds that are a topic, not one body: the label is the matched name.
_GOV_NO_LABEL = frozenset({
    "Taiwan Officials (MAC/MOFA/MND)", "India-China summits and talks",
    "India-China border mechanisms", "भारत-चीन वार्ता (Hindi)",
    "India trade measures on Chinese goods", "India border states",
    "Pamahalaan ng Pilipinas (Tagalog)", "Lao Party and Government leaders",
})
# A ministry named right after one of these is that country's ministry, not
# the region's: "China's foreign ministry", "中國國防部", "the US State Department".
_FOREIGN_QUALIFIER_RE = re.compile(
    r"(?:\b(?:chinese|china's|beijing's|prc's|mainland|japanese|japan's|tokyo's|korean|"
    r"korea's|seoul's|pyongyang's|u\.s\.|us|american|washington's|russian|russia's|moscow's|"
    r"australian|australia's|british|uk|european|eu|pakistani|pakistan's|israeli|iranian|"
    r"ukrainian)\s+(?:[a-z]+\s+){0,2}"
    r"|(?:中國|中国|中方|大陸|大陆|中共|陸方|日本|美國|美国|韓國|韩国|北韓|朝鲜|朝鮮|俄羅斯|俄罗斯|चीन\s*(?:के|की|का)?\s*))$",
    re.IGNORECASE)
_OFFICE_RE = (r"(?:president|vice president|prime minister|premier|foreign (?:minister|ministry|"
              r"secretary|affairs (?:ministry|department|secretary))|external affairs (?:minister|"
              r"ministry)|defen[cs]e (?:minister|ministry|secretary|chief|department)|"
              r"(?:ministry|department|minister|secretary) of [a-z ]{4,40}?|"
              r"coast guard|navy|army|air force|armed forces|military|government|cabinet|"
              r"embassy|ambassador|parliament|legislature|senate|national security (?:council|"
              r"adviser|advisor)|presidential office|spokesperson|spokesman|spokeswoman|officials?)")


def _feed_label(name: str) -> str:
    """The English name a government feed is shown under, or "" for a search
    feed that is a topic and not one body."""
    name = str(name or "").strip()
    if name in _GOV_NO_LABEL:
        return ""
    if name in _GOV_LABELS:
        return _GOV_LABELS[name]
    base = re.sub(r"\s*\(.*?\)\s*", " ", name)
    return " ".join(re.findall(r"[A-Za-z][A-Za-z&./'\-]*", base)).strip()


def _gov_feeds(place: str) -> list:
    """[(feed name, spec)] for every government feed of one place."""
    try:
        import collect
        feeds = getattr(collect, "FEEDS", {}) or {}
    except Exception:                                        # noqa: BLE001
        return []
    return [(n, s) for n, s in feeds.items()
            if s.get("kind") == "government" and str(s.get("country") or "") == place]


def _place_office_regex(place: str):
    import digest as _d
    names = [re.escape(t.rstrip("$")) for t in _d.PLACE_TERMS.get(place, ())
             if re.match(r"[a-z]", t) and " " not in t.rstrip("$") and len(t.rstrip("$")) >= 4]
    if not names:
        return None
    pl = r"(?:" + "|".join(names) + r")[a-z]*(?:'s|’s)?"
    return re.compile(
        r"\b" + pl + r"\s+(?:[a-z]+\s+){0,2}?" + _OFFICE_RE
        + r"|\b" + _OFFICE_RE + r"\s+(?:of|for)\s+(?:the\s+)?" + pl, re.IGNORECASE)


_RELAY_RX_CACHE: dict = {}


def _relay_first_group(name: str, spec: dict):
    """A pattern for the body a relay search names, for a feed that carries
    no relay_who: the first group of its `relay` query ("陸委會", "Mainland
    Affairs Council"). None when the feed has no relay search."""
    if name in _RELAY_RX_CACHE:
        return _RELAY_RX_CACHE[name]
    rx = None
    relay = spec.get("relay")
    if isinstance(relay, str) and relay.strip():
        try:
            import collect
            groups = collect._query_groups(relay)
        except Exception:                                    # noqa: BLE001
            groups = []
        terms = [t for t in (groups[0] if groups else []) if len(t) >= 2]
        if terms:
            parts = [(r"(?<!\w)" + re.escape(t).replace(r"\ ", r"\s+") + r"(?!\w)")
                     if re.match(r"[A-Za-z]", t) else re.escape(t) for t in terms]
            rx = re.compile("|".join(parts), re.IGNORECASE)
    _RELAY_RX_CACHE[name] = rx
    return rx


def _who_spoke(art: dict, place: str) -> tuple:
    """(proved, kicker). Whether the article's title or text names a leader,
    ministry, minister or spokesperson OF `place`, and the label to print.

    Three proofs, in order: a leader of that place from the leadership
    reference; a name from that place's ministry searches (the collector's
    relay_who patterns) that is not introduced as another country's; the
    place followed by an office ("Vietnam's foreign ministry").

    A title that names a PRC official or a third country and nothing of the
    place fails before any of them: a Manila paper reporting what Xi told Kim
    is not the Philippine government speaking, even when its tenth paragraph
    mentions the Palace.
    """
    import digest as _d
    title = _clean_title(art)
    raw = f"{title} . {art.get('summary') or ''}"
    low = _d.norm_text(raw)
    low_title = _d.norm_text(title)
    feeds = _gov_feeds(place)
    own = art.get("source")
    feeds.sort(key=lambda ns: ns[0] != own)          # the article's own feed first

    def _who_match(text: str):
        for name, spec in feeds:
            rx = spec.get("relay_who")
            if not hasattr(rx, "finditer"):
                rx = _relay_first_group(name, spec)
            if rx is None:
                continue
            for m in rx.finditer(text):
                if _FOREIGN_QUALIFIER_RE.search(
                        text[max(0, m.start() - 40):m.start()].replace("’", "'")):
                    continue
                return name, m.group(0)
        return None

    title_own = (_d.has_terms(low_title, _d.place_terms(place))
                 or _who_match(title) is not None)
    foreign_title = (_d.has_terms(low_title, _d.prc_official_terms())
                     or any(t in low_title for t in _d._THIRD_COUNTRY_TERMS
                            if t not in _AMBIGUOUS_THIRD.get(place, ())))
    if foreign_title and not title_own:
        return False, ""
    # A ministry, agency or spokesperson named in the TITLE outranks a leader
    # named somewhere in the text: test 4 printed "President Ferdinand
    # Marcos" over a coast guard spokesperson's item whose body mentioned him.
    def _leader_in(text_low: str):
        for office, name in _d.leaders_by_place().get(place, []):
            terms = [name.lower() + "$"] if re.match(r"[A-Za-z]", name) else [name]
            last = name.split()[-1].lower()
            if re.match(r"[A-Za-z]", name) and len(name.split()) > 1 and len(last) >= 6:
                terms.append(last + "$")
            if _d.has_terms(text_low, terms):
                latin = next((n for o, n in _d.leaders_by_place().get(place, [])
                              if o == office and re.match(r"[A-Za-z]", n)), name)
                return f"{office} {latin}"
        return None

    lead_t = _leader_in(low_title)
    if lead_t:
        return True, lead_t
    hit = _who_match(title)
    if hit:
        label = _feed_label(hit[0])
        if not label and re.match(r"[A-Za-z]", hit[1]):
            label = hit[1] if hit[1][:1].isupper() else f"{place}: {hit[1]}"
        if label:
            return True, label
    for office, name in _d.leaders_by_place().get(place, []):
        terms = [name.lower() + "$"] if re.match(r"[A-Za-z]", name) else [name]
        last = name.split()[-1].lower()
        if re.match(r"[A-Za-z]", name) and len(name.split()) > 1 and len(last) >= 6:
            terms.append(last + "$")
        if _d.has_terms(low, terms):
            latin = next((n for o, n in _d.leaders_by_place().get(place, [])
                          if o == office and re.match(r"[A-Za-z]", n)), name)
            return True, f"{office} {latin}"
    hit = _who_match(raw)
    if hit:
        label = _feed_label(hit[0])
        if not label and re.match(r"[A-Za-z]", hit[1]):
            label = hit[1] if hit[1][:1].isupper() else f"{place}: {hit[1]}"
        return True, label
    rx = _place_office_regex(place)
    flat = raw.replace("’", "'")
    m = rx.search(flat) if rx else None
    if m and not _FOREIGN_QUALIFIER_RE.search(flat[max(0, m.start() - 40):m.start()]):
        return True, re.sub(r"\s+", " ", m.group(0)).strip()
    return False, ""


_AMBIGUOUS_THIRD = {"India": ("congress",), "Philippines": ("senate", "congress")}


def _gate_government_voice(digest: dict, payload: dict) -> list[str]:
    """A government list is that government speaking, and code says who.

    The ministry's own page (a government feed, not relayed) is taken as is
    and its kicker is the feed's name. Anything else in a government list (a
    relayed press report, a state news agency, a paper the model filed here)
    has to show, in its title or text, a leader, ministry, minister or
    spokesperson of THAT place (_who_spoke). One that does not is a press
    story: it moves to the region's press list when it qualifies and there is
    room, else it is dropped. The kicker the model wrote is discarded either
    way, so a foreign leader can never be printed as the speaker.
    """
    log: list[str] = []
    if not _has_tags(payload):
        return log
    import digest as _d
    arts = _article_index(payload)
    stats = {"kicker_set": 0, "moved": 0, "dropped": 0, "foreign_speaker": 0}
    for section in GOVERNMENT_SECTIONS:
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        region = _SECTION_REGION[section]
        kept = []
        for item in items:
            art = arts.get(_item_url(item)) if isinstance(item, dict) else None
            if not art:
                kept.append(item)
                continue
            place = _article_place(art)
            if place in ("", "Southeast Asia"):
                place = str(item.get("country") or "").strip() or place
            had = str(item.get("kicker") or "").strip()
            if had and _d.has_terms(_d.norm_text(had), _d.prc_official_terms()):
                stats["foreign_speaker"] += 1
                log.append(f"    - {section}: the model named a PRC official as the speaker "
                           f"('{had[:40]}') on '{_primary_title(item)[:40]}'")
            primary = bool(art.get("government_primary")) or (
                _kind_of(art) == "government" and not art.get("relayed"))
            if primary:
                label = _feed_label(art.get("source")) or _who_spoke(art, place)[1]
                ok = True
            else:
                ok, label = _who_spoke(art, place)
            if ok:
                if label != had:
                    stats["kicker_set"] += 1
                item["kicker"] = label
                kept.append(item)
                continue
            name = _primary_title(item)[:45]
            target = f"{region}_press"
            dest = digest.setdefault(target, [])
            pub = str(art.get("publisher") or "").strip()
            opinion = art.get("editorial") or _looks_like_opinion(
                str(art.get("title") or ""), _item_url(item))
            if isinstance(dest, list) and len(dest) < SECTION_CAPS[target][1] and not opinion \
                    and (pub or _kind_of(art) == "press") \
                    and not any(_item_url(x) == _item_url(item) for x in dest):
                item.pop("relayed", None)
                item["kicker"] = ""
                if pub:
                    item["source"] = pub + (" (state-linked)" if art.get("state_linked") else "")
                dest.append(item)
                stats["moved"] += 1
                log.append(f"    - {section}: moved '{name}' to {target} (the article names "
                           f"no ministry, minister, spokesperson or leader of {place})")
            else:
                stats["dropped"] += 1
                reason = (f"names no ministry, minister, spokesperson or leader of {place}, "
                          f"and does not qualify for {target}")
                log.append(f"    - {section}: dropped '{name}' ({reason})")
                _note_drop(section, item, reason)
        digest[section] = kept
    _PP_STATS["government_voice"] = stats
    return log


_TABLOID_RE = re.compile(
    r"\b(?:murder(?:ed|s|er)?|dismember\w*|socialite|actress|actor|singer|celebrit\w+|"
    r"influencer|pop star|k-?pop|idol|beauty queen|reality show|box office|film star|"
    r"girlfriend|boyfriend|divorce|love affair)\b", re.IGNORECASE)
_GOV_ACTS_RE = re.compile(
    r"\b(?:ministry|minister|government|embassy|consulate|summon\w*|sanction\w*|"
    r"deport\w*|extradit\w*|spokesperson|foreign affairs|parliament|bans?|banned)\b",
    re.IGNORECASE)


def _looks_like_opinion(title: str, url: str) -> bool:
    try:
        import collect
        return bool(collect.looks_like_opinion(title, url))
    except Exception:                                        # noqa: BLE001
        return True


def _china_in(text: str, lang: str = "EN") -> bool:
    import digest as _d
    if _d.has_terms(_d.norm_text(text), _d.CHINA_TERMS):
        return True
    try:
        import collect
        fn = getattr(collect, "has_china_term", None)
        return bool(fn(text, lang)) if callable(fn) else False
    except Exception:                                        # noqa: BLE001
        return False


def _relevance_reason(section: str, item: dict, art: dict) -> str | None:
    """Why a regional item is off the brief's aim, or None."""
    import digest as _d
    is_gov = section in GOVERNMENT_SECTIONS
    if is_gov and (art.get("government_primary")
                   or (_kind_of(art) == "government" and not art.get("relayed"))):
        return None                     # the ministry's own page
    text = _d.article_text(art)
    title = _d.norm_text(_clean_title(art))
    place = _article_place(art)
    lang = str(art.get("lang") or "EN").strip().upper() or "EN"
    if _d.article_has_text(art) and not _d.about_china(art, text) \
            and not _china_in(str(item.get("headline") or ""), "EN"):
        return "the article does not mention China"
    own = _d.count_terms(text, _d.place_terms(place)) if place else 1
    if not is_gov:
        if place and own == 0 and _d.article_has_text(art):
            return f"the article never mentions {place}: not that place's reporting on China"
        third = [t for t in _d._THIRD_COUNTRY_TERMS
                 if t in title and t not in _AMBIGUOUS_THIRD.get(place, ())]
        if third and own < 2 and not any(t in title for t in _d._REGIONAL_ANCHORS):
            return f"a third-country story ('{third[0]}' in the title, {place} barely in the text)"
        if _TABLOID_RE.search(title) and not _GOV_ACTS_RE.search(text[:900]):
            return "a crime or celebrity story in which no government acts"
    return None


_BEIJING_REGION_EXTRA = (
    "south china sea", "南海", "黄岩", "黃岩", "huangyan", "scarborough", "spratly", "南沙",
    "西沙", "中沙", "paracel", "asean", "东盟", "東盟", "台湾", "台灣", "两岸", "兩岸", "金门",
    "金門", "印度", "印尼", "菲律宾", "菲律賓", "越南", "马来西亚", "馬來西亞", "泰国", "泰國",
    "缅甸", "緬甸", "柬埔寨", "老挝", "寮國", "新加坡", "文莱", "汶萊", "东帝汶", "東帝汶")


def _drop_coverage_url_repeats(digest: dict) -> list[str]:
    """A coverage entry whose article is already used elsewhere in the brief
    (a list, Local analysis, What Beijing said, the visits) is dropped here,
    not sent back for a whole regeneration. The Dec 6 live run paid $0.95 to
    regenerate every request because the Beijing request quoted the ETtoday
    article that the frame had used as a coverage line."""
    used = set()
    # The same sections the validator checks (_ALL_ITEM_SECTIONS): a visit may
    # share an article with a coverage line.
    for sec in _ALL_ITEM_SECTIONS:
        if sec == "top_stories":
            continue
        for it in digest.get(sec) or []:
            if isinstance(it, dict) and _item_url(it):
                used.add(_item_url(it))
    for ts in digest.get("top_stories") or []:
        if isinstance(ts, dict) and _item_url(ts):
            used.add(_item_url(ts))
    log, seen = [], set()
    for ts, cov in _coverage_entries(digest):
        keep = []
        for e in cov:
            u = _item_url(e) if isinstance(e, dict) else ""
            if u and (u in used or u in seen):
                log.append(f"    - coverage: dropped '{str(e.get('line'))[:45]}' (its article is used elsewhere)")
                _note_drop("coverage", e, "its article is used elsewhere in the brief")
                continue
            if u:
                seen.add(u)
            keep.append(e)
        ts["coverage"] = keep
    return log


def _gate_official_scope(digest: dict) -> list[str]:
    """What Beijing said is Beijing on Taiwan, India, Southeast Asia or the
    South China Sea. Test 11 carried Germany's foreign minister's visit and a
    PLA Weibo post on Ming dynasty tribute. A statement whose topic, words and
    addressee name none of the region goes, unless it is the last one."""
    import digest as _d
    items = digest.get("official_line")
    if not isinstance(items, list) or len(items) <= 1:
        return []
    terms = tuple(_d.any_region_terms()) + _BEIJING_REGION_EXTRA
    log, kept = [], []
    for it in items:
        if not isinstance(it, dict):
            continue
        text = " ".join(str(it.get(f) or "") for f in
                        ("topic", "statement", "original_zh", "addressed_to", "context"))
        addressed = str(it.get("addressed_to") or "").strip().lower()
        regional = _d.has_terms(_d.norm_text(text), terms) and addressed != "other"
        if not regional:
            log.append(f"    - official_line: dropped '{str(it.get('topic'))[:50]}' "
                       "(not about Taiwan, India, Southeast Asia or the South China Sea)")
            _note_drop("official_line", it, "not about the region")
            continue
        kept.append(it)
    if not kept:                       # keep the first rather than an empty section
        kept = [items[0]]
    digest["official_line"] = kept
    return log


def _gate_relevance(digest: dict, payload: dict) -> list[str]:
    """Selection rule 2, in code. Cheap term tests on the ARTICLE.

    Top stories: the story names China and a place in the region, and its
    title is not about a third country alone. Regional items: the article
    names China; a press article names its own country, people, capital or
    leaders; it is not a third-country story a regional paper reprinted, nor
    a crime or celebrity story with no government in it. A ministry's own
    page is exempt. Nothing is dropped below a section's floor: on a thin day
    a weak item beats an empty section, and validation sees the list.
    """
    log: list[str] = []
    if not _has_tags(payload):
        return log
    import digest as _d
    arts = _article_index(payload)
    dropped = spared = 0

    def _apply(section: str, reason_of):
        nonlocal dropped, spared
        items = digest.get(section)
        if not isinstance(items, list):
            return
        floor = SECTION_CAPS[section][0]
        verdicts = [reason_of(it) if isinstance(it, dict) else None for it in items]
        room = len(items) - floor
        kept = []
        # The tail goes first when only some can go: the model lists by weight.
        drop_idx = set()
        for i in range(len(items) - 1, -1, -1):
            if verdicts[i] and room > 0:
                drop_idx.add(i)
                room -= 1
        for i, it in enumerate(items):
            if i in drop_idx:
                dropped += 1
                log.append(f"    - {section}: dropped '{_primary_title(it)[:45]}' ({verdicts[i]})")
                _note_drop(section, it, verdicts[i])
                continue
            if verdicts[i]:
                spared += 1
                log.append(f"    - {section}: kept '{_primary_title(it)[:45]}' at the section "
                           f"floor although {verdicts[i]}")
            kept.append(it)
        digest[section] = kept

    def _top_reason(ts: dict):
        art = arts.get(_item_url(ts)) or {}
        names = [art.get("source"), art.get("publisher"), ts.get("source")]
        vis = _d._strip_names(_d.norm_text(
            f"{ts.get('headline') or ''} . {ts.get('body') or ''} . {art.get('title') or ''} . "
            f"{(art.get('summary') or '')[:1500]}"), names)
        lang = str(art.get("lang") or "EN").strip().upper() or "EN"
        if not (_d.has_terms(vis, _d.CHINA_TERMS) or _china_in(vis, lang)):
            return "the story does not mention China"
        if not _d.has_terms(vis, _d.any_region_terms()):
            return "the story names no place in Taiwan, India or Southeast Asia"
        title = _d.norm_text(f"{ts.get('headline') or ''} . {_clean_title(art)}")
        third = [t for t in _d._THIRD_COUNTRY_TERMS if t in title]
        if third and not any(t in title for t in _d._REGIONAL_ANCHORS):
            return f"a third-country story ('{third[0]}'), not an action by the PRC in the region"
        return None

    _apply("top_stories", _top_reason)
    for section in REGION_SECTIONS:
        _apply(section, lambda it, s=section: (
            _relevance_reason(s, it, arts[_item_url(it)]) if _item_url(it) in arts else None))
    _PP_STATS["relevance_gate"] = {"dropped": dropped, "kept_at_floor": spared}
    return log


MIN_ANALYSIS_QUOTE_WORDS = 12
_ANALYSIS_SUFFIX_RE = re.compile(
    r"\s+(?:opinion|editorials?|columns?|columnists?|voices|commentary|comment|op-?eds?|"
    r"analysis|社論|社评|社評|評論|评论)\s*$", re.IGNORECASE)


def _quote_in_text(quote: str, text: str, by_char: bool = False) -> bool:
    """Whether `quote` stands in `text`, letters and digits only. Exact, or
    one unbroken run covering 80 percent of the quote: an extractor drops a
    word at a tag boundary, and the model may trim the end of a sentence."""
    import difflib
    q, t = _norm_title(quote), _norm_title(text)
    if not q or not t:
        return False
    if q in t:
        return True
    if by_char:
        a, b = q.replace(" ", ""), t.replace(" ", "")
    else:
        a, b = q.split(), t.split()
    if not a:
        return False
    m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(
        0, len(a), 0, len(b))
    if m.size / len(a) >= 0.8:
        return True
    if m.size == 0:
        return False
    # One word lost or changed in the middle splits the run in two: align the
    # quote against the stretch of text around its longest run and count
    # every matching word there.
    lo = max(0, m.b - m.a - 3)
    win = b[lo:lo + len(a) + 6]
    hit = sum(blk.size for blk in difflib.SequenceMatcher(
        None, a, win, autojunk=False).get_matching_blocks())
    return hit / len(a) >= 0.85


def _analysis_source(art: dict) -> str:
    """The outlet or institute, from the article: its publisher, else its
    feed's name without the section ("The Hindu Opinion" is The Hindu)."""
    name = str(art.get("publisher") or "").strip()
    if not name:
        name = re.sub(r"\s*\(.*?\)\s*", " ", str(art.get("source") or "")).strip()
        name = _ANALYSIS_SUFFIX_RE.sub("", name).strip() or name
    if name and art.get("state_linked"):
        name += " (state-linked)"
    return name


def _gate_english(digest: dict) -> list[str]:
    """What the English repair could not fix: an item whose reader-facing text
    is still not English is dropped, a coverage line is dropped from its
    story. A top story is never dropped for it; its text is left for the
    validator to flag."""
    import digest as _d
    log: list[str] = []
    sections = dict(_d.ENGLISH_FIELDS)
    for region in _d.REGIONAL_REGIONS:
        for kind in ("government", "press"):
            sections[f"{region}_{kind}"] = _d._REGIONAL_ENGLISH
    for sec, fields in sections.items():
        items = digest.get(sec)
        if not isinstance(items, list):
            continue
        if sec == "top_stories":
            for ts in items:
                cov = ts.get("coverage") if isinstance(ts, dict) else None
                if isinstance(cov, list):
                    keep = []
                    for c in cov:
                        if isinstance(c, dict) and _d.not_english(c.get("line")):
                            log.append(f"    - coverage: dropped '{str(c.get('line'))[:40]}' (not in English)")
                            _note_drop("coverage", c, "not in English")
                            continue
                        keep.append(c)
                    ts["coverage"] = keep
            continue
        keep = []
        for it in items:
            if isinstance(it, dict) and any(_d.not_english(it.get(f)) for f in fields):
                log.append(f"    - {sec}: dropped '{_primary_title(it)[:40]}' (not in English)")
                _note_drop(sec, it, "not in English")
                continue
            keep.append(it)
        digest[sec] = keep
    return log


def _gate_local_analysis(digest: dict, payload: dict) -> list[str]:
    """Local Analysis is a sentence the piece actually says.

    The article has body text; the quote is not the headline or a rewording
    of it; it is at least 12 words; it is found in the article text (for a
    piece not in English, original_quote is what is looked for); the piece is
    about China and the region and is not a statement or press release. The
    source name is set from the article. The text checks are skipped on a
    fulltext outage, like the headline-only gate.
    """
    log: list[str] = []
    eds = digest.get("editorials")
    if not isinstance(eds, list):
        return log
    import digest as _d
    arts = _article_index(payload)
    enriched = _d.corpus_has_fulltext(payload)
    tagged = _has_tags(payload)
    kept, seen, dropped = [], set(), 0
    for item in eds:
        if not isinstance(item, dict):
            continue
        art = arts.get(_item_url(item))
        if not art:
            kept.append(item)
            continue
        quote = str(item.get("quote") or "").strip().strip('"“”「」')
        title = _clean_title(art)
        nq = _norm_title(quote)
        heads = [h for h in (_norm_title(title), _norm_title(str(item.get("headline") or "")))
                 if len(h) >= 12]
        qt = _headline_tokens(quote)
        body = str(art.get("summary") or "")
        # A rewording of the headline: it carries most of the headline's words
        # (or is mostly headline words) and is not a sentence of the body.
        reworded = any(
            len(qt) >= 3 and (
                len(qt & _headline_tokens(h)) / len(qt) >= 0.8
                or (len(_headline_tokens(h)) >= 3
                    and len(qt & _headline_tokens(h)) / len(_headline_tokens(h)) >= 0.8
                    and not _quote_in_text(quote, body)))
            for h in heads)
        vern = _is_vernacular(art)
        reason = None
        if enriched and not _d.article_has_text(art):
            reason = "the article has no body text to quote"
        elif any(nq == h or nq in h or (h in nq and len(h) >= 0.6 * len(nq)) for h in heads) or reworded:
            reason = "the quote is the article's headline"
        elif len(quote.split()) < MIN_ANALYSIS_QUOTE_WORDS:
            reason = f"the quote is under {MIN_ANALYSIS_QUOTE_WORDS} words"
        elif _d.looks_like_statement(title):
            reason = "a statement or press release is not analysis"
        elif tagged and not _d.about_china(art):
            reason = "the piece is not about China"
        elif tagged and not _d.has_terms(
                _d.norm_text(f"{title} {item.get('headline') or ''} {quote} "
                             f"{item.get('original_quote') or ''} {body[:800]}"),
                _d.any_region_terms()):
            # Test 4 ran a Manila Times column on US space security twice: the
            # region was in its tenth paragraph. It must be in the headline,
            # the quote or the opening.
            reason = "the piece is not about Taiwan, India or Southeast Asia"
        elif tagged and not _china_in(f"{title} {item.get('headline') or ''} {quote} "
                                      f"{item.get('original_quote') or ''} {body[:800]}",
                                      str(art.get("lang") or "EN")):
            reason = "China is not in the headline, the quote or the opening"
        elif (tagged and _analysis_kind(art) in ("editorial", "column")
              and "news.google.com" not in _item_url(item)
              and not _looks_like_opinion(title, _item_url(item))):
            # Test 4 filed a CNA news story as a "column": the commentary feed
            # also carried news. An opinion page says so in its URL or title.
            reason = "not on an opinion page (a news story from an opinion feed)"
        elif enriched and vern:
            orig = str(item.get("original_quote") or "").strip().strip('"“”「」')
            if not orig:
                reason = "a translated quote without the original sentence"
            elif not _quote_in_text(orig, body, by_char=True):
                reason = "the original sentence is not in the article text"
        elif enriched and not _quote_in_text(quote, body):
            reason = "the quote is not in the article text"
        if not reason:
            src = _analysis_source(art)
            if src:
                item["source"] = src
            outlet = _normalize_source(str(item.get("source") or ""))
            if outlet and outlet in seen:
                reason = "one analysis item per outlet"
            elif outlet:
                seen.add(outlet)
        if reason:
            dropped += 1
            log.append(f"    - editorials: dropped '{_primary_title(item)[:45]}' ({reason})")
            _note_drop("editorials", item, reason)
            continue
        kept.append(item)
    digest["editorials"] = kept
    _PP_STATS["analysis_gate"] = {"dropped": dropped}
    return log


_MON_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_VISIT_ISO_RE = re.compile(r"\b\d{4}-(\d{2})-(\d{2})\b")


def _normalize_visit_dates(dates) -> str:
    """ "Dec 3", "Dec 3-5" or "Dec 30-Jan 2"; an empty string for anything
    that is not a calendar date ("two days after the election", "not
    stated", "next week"). The block prints this field as written."""
    text = str(dates or "").strip()
    if not text:
        return ""
    m1 = d1 = m2 = d2 = None
    m = _VISIT_DATE_RE.search(text)
    if m and not text[m.end(2):m.end(2) + 1].isdigit():
        m1, d1 = _MONTH_NUM[m.group(1).lower()[:3]], int(m.group(2))
        if m.group(4) and not text[m.end(4):m.end(4) + 1].isdigit():
            m2 = _MONTH_NUM[m.group(3).lower()[:3]] if m.group(3) else m1
            d2 = int(m.group(4))
    else:
        m = _VISIT_DATE_DMY_RE.search(text)
        if m:
            m1 = _MONTH_NUM[m.group(3).lower()[:3]]
            d1 = int(m.group(1))
            if m.group(2):
                m2, d2 = m1, int(m.group(2))
        else:
            iso = _VISIT_ISO_RE.findall(text)
            if iso:
                m1, d1 = int(iso[0][0]), int(iso[0][1])
                if len(iso) > 1:
                    m2, d2 = int(iso[1][0]), int(iso[1][1])
    if not m1 or not (1 <= m1 <= 12 and 1 <= d1 <= 31):
        return ""
    first = f"{_MON_ABBR[m1 - 1]} {d1}"
    if not d2 or not (1 <= (m2 or 0) <= 12 and 1 <= d2 <= 31) or (m2 == m1 and d2 == d1):
        return first
    return f"{first}-{d2}" if m2 == m1 else f"{first}-{_MON_ABBR[m2 - 1]} {d2}"


def _postprocess_digest(digest: dict, payload: dict, prev_urls: set, prev_titles: set,
                        today, visits: list | None = None) -> tuple[dict, list[str]]:
    """`visits` is the stored tracker (run._load_visits()); None means none."""
    _PP_STATS.clear()
    log = []
    if payload.get("market_indicators") and not digest.get("market_indicators"):
        digest["market_indicators"] = payload["market_indicators"]
    # The wire section is gone. A model that still returns one loses it here,
    # before anything can read it.
    if "also_today" in digest:
        old = digest.pop("also_today")
        n = len(old) if isinstance(old, list) else 0
        if n:
            log.append(f"    - also_today: stripped {n} item(s) (the wire section was dropped)")
            _PP_STATS["also_today_stripped"] = n
    log += _strip_style(digest)
    log += _repair_and_gate_urls(digest, payload,
                                 tracker_urls={_item_url(v) for v in (visits or [])})
    # Tags next: the gate has just made every article item's URL trustworthy,
    # and everything after this (dedup, caps, trim) should see each item in
    # the list it belongs to.
    log += _enforce_tags(digest, payload)
    log += _gate_relayed_government(digest, payload)
    log += _gate_headline_only(digest, payload)
    # Round 3: coverage first (it can hand an entry to a regional list), then
    # who spoke in the government lists (it can hand an item to a press
    # list), then relevance over everything that is now in place.
    log += _gate_english(digest)
    log += _gate_coverage_story(digest, payload)
    log += _gate_government_voice(digest, payload)
    log += _gate_relevance(digest, payload)
    log += _gate_official_scope(digest)
    log += _drop_coverage_url_repeats(digest)
    log += _gate_local_analysis(digest, payload)
    log += _dedupe_cross_day(digest, prev_urls, prev_titles)
    log += _demote_repeat_leads(digest, payload)
    log += _dedupe_within(digest)
    log += _collapse_same_story(digest, payload)
    log += _drop_hollow_items(digest)
    log += _drop_stub_quotes(digest)
    log += _drop_stale_calendar(digest, today)
    log += _gate_key_stat(digest)
    log += _enforce_source_diversity(digest)
    log += _gate_visits(digest, payload, visits, today)
    log += _gate_investment(digest, payload)
    log += _verify_inline_quotes(digest, payload)
    log += _label_lean(digest, payload)
    log += _add_usd(digest, payload)
    # Caps first (a slice), then the Southeast Asia lists into country order,
    # then length (drops the weakest items). All three run after the filters
    # above so they measure what will actually ship.
    log += _enforce_section_caps(digest)
    log += _sort_sea_by_country(digest)
    log += _trim_to_length(digest, rank=_rank_by_url(payload))
    digest["source_count"] = len({a.get("source") for a in _corpus(payload) if a.get("source")})
    return digest, log


# ─────────────────────────────────────────────────────────────────────────────
# LIVE URL CHECK (advisory)
# ─────────────────────────────────────────────────────────────────────────────

def _check_url(url: str, timeout: float = 5.0) -> tuple[str, bool, str]:
    """HEAD-check a URL. Only 404 and 410 count as dead: 403, 405, 429 and 451
    are normal for paywalled publishers and bot-protected servers."""
    import requests
    try:
        resp = requests.head(url, timeout=timeout, allow_redirects=True,
                             headers={"User-Agent": "Mozilla/5.0 CSIS-China-Brief-Validator/1.0"})
        if resp.status_code in (404, 410):
            return (url, False, f"HTTP {resp.status_code}")
        return (url, True, "")
    except Exception as e:                                   # noqa: BLE001
        return (url, False, type(e).__name__)


def _validate_urls(urls: list[str], limit: int = 40) -> list[tuple[str, str]]:
    broken = []
    urls = [u for u in urls if u.startswith("http") and "news.google.com" not in u][:limit]
    if not urls:
        return broken
    try:
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = {pool.submit(_check_url, u): u for u in urls}
            for fut in as_completed(futures, timeout=40):
                url, ok, reason = fut.result()
                if not ok and reason.startswith("HTTP"):
                    broken.append((url, reason))
    except Exception:
        pass
    return broken


# ─────────────────────────────────────────────────────────────────────────────
# VALIDATION GATE
# ─────────────────────────────────────────────────────────────────────────────

def _is_must_place(a: dict) -> bool:
    """The "every important story makes it" set. In this brief the important
    stories are the regional governments' own statements; a flagged
    correspondent or prestige tag, where the collector still sets one, counts
    too. Defined on tags, never on outlet names."""
    if a.get("prestige_outlet") or a.get("flagged_journalist"):
        return True
    return _region_of(a) in ("taiwan", "india", "sea") and _kind_of(a) == "government"


def _banned_phrases(digest: dict) -> list[str]:
    """Interpretation words and national-mood generalisations the prompt
    forbids. Advisory: a quoted source may legitimately use one of them."""
    hits = []
    for loc, text in _all_text(digest):
        field = loc.rsplit(".", 1)[-1]
        if field in ("quote", "statement", "headline", "topic"):
            continue                       # the source's own words
        for rx in (_ANALYSIS_RE, _GENERALISE_RE):
            m = rx.search(text)
            if m:
                hits.append(f"{loc}: '{m.group(0)}'")
    return hits


_ANALYSIS_RE = re.compile(
    r"\b(signals?|signall?ing|suggests?|suggesting|underscor(?:es|ed|ing)|"
    r"comes amid|came amid|marks a shift|sets the stage)\b", re.IGNORECASE)
_GENERALISE_RE = re.compile(
    r"\b(?:taiwan(?:ese)?|indian?|philippine|filipino|vietnam(?:ese)?|indonesian?|"
    r"malaysian?|singapore(?:an)?|thai|southeast asian|regional|local)\s+"
    r"(?:media|press|newspapers|outlets|commentators|public|opinion)\s+"
    r"(?:think|thinks|see|sees|view|views|fear|fears|believe|believes|feel|feels|"
    r"worry|worries|reacted|react|reacts|responded|welcomed|condemned)\b", re.IGNORECASE)


def validate_digest(digest: dict, payload: dict | None = None, today=None,
                    check_links: bool = True) -> list[str]:
    """Pre-send quality gate. Returns findings; anything containing CRITICAL blocks the send."""
    w: list[str] = []
    today = today or datetime.now(ET).date()

    for section, (min_ct, max_ct) in SECTION_CAPS.items():
        items = digest.get(section) or []
        label = section.upper().replace("_", " ")
        if min_ct and len(items) < min_ct:
            w.append(f"{label} CRITICAL: only {len(items)} (min {min_ct})")
        elif len(items) > max_ct:
            w.append(f"{label} CRITICAL: {len(items)} items (max {max_ct})")

    memo = digest.get("morning_memo") or []
    texts = [str(m).strip() for m in memo]
    if len(texts) >= 2 and len(set(texts)) < len(texts):
        w.append("MORNING MEMO CRITICAL: duplicate items, all 3 must be distinct")

    re_line = digest.get("re_line")
    if not re_line or len(str(re_line).strip()) < 10:
        w.append("RE: LINE CRITICAL: missing or too short")

    word_count = _count_words(digest)
    if word_count < WORD_FLOOR_CRITICAL:
        w.append(f"WORD COUNT CRITICAL: ~{word_count} words (hard minimum {WORD_FLOOR_CRITICAL}, "
                 f"target {WORD_TARGET_LOW}-{WORD_TARGET_HIGH})")
    elif word_count < WORD_TARGET_LOW:
        w.append(f"WORD COUNT: ~{word_count} words (target {WORD_TARGET_LOW}-{WORD_TARGET_HIGH})")
    elif word_count > WORD_CEILING:
        w.append(f"WORD COUNT: ~{word_count} words, over the {WORD_CEILING} ceiling; "
                 f"the trimmable lists are at their floors")

    dropped = _PP_STATS.get("items_dropped_unsourced", 0)
    if dropped >= 4:
        w.append(f"UNSOURCED CRITICAL: {dropped} items had URLs not in the input and were deleted; "
                 f"copy urls verbatim from the input data")
    elif dropped:
        w.append(f"UNSOURCED: {dropped} item(s) deleted for URLs not in the input")

    if len(digest.get("calendar_watch") or []) < 3:
        w.append("CALENDAR: fewer than 3 upcoming events after date filtering")

    digest_date = digest.get("digest_date", "")
    today_str = today.strftime("%A, %B %-d, %Y")
    if digest_date and digest_date != today_str:
        w.append(f"DATE MISMATCH CRITICAL: digest_date='{digest_date}' vs today='{today_str}'")
    for field in ("re_line", "digest_date"):
        if str(digest.get(field)).strip() == "None":
            w.append(f'NONE STRING: "{field}" contains literal "None"')

    seen_urls: dict[str, str] = {}
    bad_urls = thin = 0
    source_counts: dict[str, int] = {}
    for section in _ALL_ITEM_SECTIONS:
        for item in (digest.get(section) or []):
            if not isinstance(item, dict):
                continue
            url = _item_url(item)
            if url and (url == "#" or not url.startswith("http")):
                bad_urls += 1
            if url.startswith("http"):
                seen_urls.setdefault(url, section)
            body = (item.get("body") or item.get("body_text") or item.get("statement")
                    or item.get("quote") or item.get("detail") or "").strip()
            if section in _ARTICLE_SECTIONS and len(body) < 20:
                thin += 1
            if section in ("top_stories",) + PRESS_SECTIONS:
                key = _normalize_source(item.get("source", ""))
                if key:
                    source_counts[key] = source_counts.get(key, 0) + 1
    # Coverage entries are article items: same URL rules, and their own shape.
    cov_total, cov_places, long_lines, stories_with = 0, set(), 0, 0
    for ts, cov in _coverage_entries(digest):
        if len(cov) > COVERAGE_MAX:
            w.append(f"COVERAGE CRITICAL: {len(cov)} entries on one top story (max {COVERAGE_MAX})")
        stories_with += 1 if cov else 0
        for entry in cov:
            if not isinstance(entry, dict):
                continue
            cov_total += 1
            url = _item_url(entry)
            if not url.startswith("http"):
                bad_urls += 1
            elif url in seen_urls:
                w.append(f"COVERAGE CRITICAL: a coverage entry repeats a URL used in "
                         f"{seen_urls[url]}: {url[:80]}")
            else:
                seen_urls[url] = "coverage"
            if entry.get("place"):
                cov_places.add(str(entry["place"]))
            if len(str(entry.get("line") or "").split()) > COVERAGE_LINE_WORDS + 8:
                long_lines += 1
    n_top = len(digest.get("top_stories") or [])
    if n_top and not cov_total:
        w.append("COVERAGE: no top story carries a coverage entry; the brief shows no story "
                 "as reported across the region")
    elif cov_total:
        if len(cov_places) == 1 and cov_total >= 3:
            w.append(f"COVERAGE: all {cov_total} coverage entries are from {next(iter(cov_places))}")
        if long_lines:
            w.append(f"COVERAGE: {long_lines} line(s) well over {COVERAGE_LINE_WORDS} words")
    if bad_urls:
        w.append(f"BAD URLS: {bad_urls} placeholder or invalid URL(s)")
    if thin:
        w.append(f"THIN BODIES: {thin} article item(s) with under 20 characters")
    for src, n in source_counts.items():
        if n > 7:
            w.append(f"SOURCE DIVERSITY: '{src}' appears {n} times across top stories "
                     f"and the press lists")

    # Verbatim-quote check: a quote must appear in some collected text, in
    # English or (for a translated quote) in its kept original.
    if payload:
        haystack = " ".join((a.get("summary") or "") + " " + (a.get("title") or "")
                            for a in _corpus(payload)).lower()
        haystack = re.sub(r"\s+", " ", haystack)
        unverifiable = 0
        for section, field in _QUOTE_FIELD.items():
            for item in (digest.get(section) or []):
                if not isinstance(item, dict):
                    continue
                q = str(item.get(field, "")).strip().strip('"“”')
                if len(q) < 25:
                    continue
                probe = re.sub(r"\s+", " ", q.lower())[:60]
                orig = str(item.get(_ORIGINAL_FIELD[section]) or "").strip().lower()
                if probe not in haystack and not (orig and orig[:20] in haystack):
                    unverifiable += 1
        if unverifiable:
            w.append(f"QUOTES: {unverifiable} quote(s) not found verbatim in collected text "
                     f"(translation or paraphrase); flagged for review")

    long_q = sum(1 for it in (digest.get("editorials") or [])
                 if isinstance(it, dict) and len(str(it.get("quote") or "").split()) > 40)
    if long_q:
        w.append(f"EDITORIALS: {long_q} quote(s) over 40 words; the section is one line each")
    eds = [it for it in (digest.get("editorials") or []) if isinstance(it, dict)]
    bad_kind = sum(1 for it in eds if it.get("kind") not in wordcount.ANALYSIS_KINDS)
    if bad_kind:
        w.append(f"LOCAL ANALYSIS: {bad_kind} item(s) without a kind of "
                 f"{', '.join(wordcount.ANALYSIS_KINDS)}")
    if len(eds) >= 3 and len({str(it.get("country") or "") for it in eds}) == 1:
        w.append(f"LOCAL ANALYSIS: all {len(eds)} items are from "
                 f"{eds[0].get('country') or 'one place'}")
    if "also_today" in digest:
        w.append("WIRE SECTION CRITICAL: the digest still carries also_today, which was dropped")
    bad_visit = sum(1 for v in (digest.get(VISITS_SECTION) or [])
                    if not isinstance(v, dict) or v.get("status") not in VISIT_STATUSES
                    or v.get("direction") not in VISIT_DIRECTIONS
                    or not str(v.get("url") or "").startswith("http")
                    or not v.get("first_reported"))
    if bad_visit:
        w.append(f"VISITS CRITICAL: {bad_visit} prc_visits entr(ies) without a known status, "
                 f"direction, url or first_reported date")

    # Regional shape. None of this blocks: a quiet day in one capital is not a
    # reason to withhold the brief. It is here so a brief that is all Taiwan
    # says so in the run log and in metrics.jsonl.
    per_region = {r: sum(len(digest.get(sec) or []) for sec in REGION_SECTIONS
                         if _SECTION_REGION[sec] == r) for r in ("taiwan", "india", "sea")}
    for r, label in (("india", "INDIA"), ("sea", "SOUTHEAST ASIA"), ("taiwan", "TAIWAN")):
        if per_region[r] == 0:
            w.append(f"REGIONAL BALANCE: no {label} items in the government or press lists")
    total_regional = sum(per_region.values())
    if total_regional >= 8 and per_region["taiwan"] > 0.6 * total_regional:
        w.append(f"REGIONAL BALANCE: Taiwan is {per_region['taiwan']} of {total_regional} "
                 f"regional items")
    sea_items = [it for sec in ("sea_government", "sea_press")
                 for it in (digest.get(sec) or []) if isinstance(it, dict)]
    no_country = sum(1 for it in sea_items if not str(it.get("country") or "").strip())
    if no_country:
        w.append(f"SEA COUNTRY: {no_country} Southeast Asia item(s) with no country")
    sea_countries = {str(it.get("country")).strip() for it in sea_items if it.get("country")}
    if len(sea_items) >= 4 and len(sea_countries) == 1:
        w.append(f"REGIONAL BALANCE: every Southeast Asia item is from "
                 f"{next(iter(sea_countries))}")
    if len(sea_items) >= 6 and len(sea_countries) < 3:
        w.append(f"SEA BREADTH: {len(sea_items)} Southeast Asia items from only "
                 f"{len(sea_countries)} countr(ies)")
    per_country: dict[str, int] = {}
    for it in (digest.get("sea_press") or []):
        if isinstance(it, dict) and it.get("country"):
            per_country[str(it["country"])] = per_country.get(str(it["country"]), 0) + 1
    crowded = [f"{c} ({n})" for c, n in per_country.items() if n > 3]
    if crowded and len(per_country) < 5:
        w.append(f"SEA BREADTH: more than three sea_press items from {', '.join(crowded)}")
    no_orig = sum(1 for sec in REGION_SECTIONS for it in (digest.get(sec) or [])
                  if isinstance(it, dict) and it.get("lang")
                  and not str(it.get("original_headline") or "").strip())
    if no_orig:
        w.append(f"VERNACULAR: {no_orig} item(s) with a lang tag and no original_headline")

    te = _PP_STATS.get("tag_enforcement") or {}
    if te.get("wire_in_press"):
        w.append(f"WIRES: {te['wire_in_press']} wire article(s) deleted from a regional press list")
    if te.get("misfiled_dropped"):
        w.append(f"MISFILED: {te['misfiled_dropped']} item(s) dropped for sitting in a list "
                 f"their article's region/kind tags do not name")

    # There is no wire section to catch what the gates remove, so the report
    # names it: every item a gate deleted, with the reason.
    dropped_log = _PP_STATS.get("dropped_log") or []
    if dropped_log:
        more = f" (+{len(dropped_log) - 8} more)" if len(dropped_log) > 8 else ""
        w.append(f"DROPPED BY GATES: {len(dropped_log)} item(s): "
                 + "; ".join(dropped_log[:8]) + more)

    banned = _banned_phrases(digest)
    if banned:
        w.append(f"ANALYSIS LANGUAGE: {len(banned)} instance(s) of interpretation or "
                 f"generalization the prompt forbids: {'; '.join(banned[:4])}")

    # Every important story makes it: name the regional government statements
    # (and any flagged or prestige item) that were shown to the model and not
    # placed anywhere. Named, not counted, so the reader of the run log can
    # judge whether the omission was right. Advisory: a ministry feed also
    # carries statements that are not about China.
    if payload:
        used = set(seen_urls) | {_item_url(v) for v in (digest.get(VISITS_SECTION) or [])
                                 if isinstance(v, dict)}
        try:
            from digest import prompt_urls
            shown = prompt_urls(payload)
        except Exception:                                    # noqa: BLE001
            shown = None
        left_out = [a for a in _corpus(payload)
                    if _is_must_place(a) and a.get("url") and a["url"] not in used
                    and (shown is None or a["url"] in shown) and not a.get("seen_before")]
        if left_out:
            shown_txt = "; ".join(f"{a.get('source', '?')}: {(a.get('title') or '')[:60]}"
                                  for a in left_out[:5])
            more = f" (+{len(left_out) - 5} more)" if len(left_out) > 5 else ""
            w.append(f"UNPLACED: {len(left_out)} regional government / flagged item(s) shown "
                     f"to the model and not used: {shown_txt}{more}")

    if check_links and seen_urls:
        for url, reason in _validate_urls(list(seen_urls))[:5]:
            w.append(f"BROKEN URL ({reason}): {url[:80]} in {seen_urls.get(url, '?')}")

    return w


# ─────────────────────────────────────────────────────────────────────────────
# ARCHIVE, METRICS
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_WEB_URL = "https://andysaulim.github.io/Daily-China-Digest"


def _web_base() -> str:
    return (os.environ.get("WEB_URL") or DEFAULT_WEB_URL).rstrip("/")


def _build_archive_index(archive: list) -> str:
    """The house archive page. Layout and search both live in archive_page,
    which every edition shares, so the four cannot drift apart again."""
    import archive_page
    return archive_page.build(archive, title="China Daily Brief",
                              chair="CSIS Freeman Chair", accent="#EF4027",
                              latest_href="index.html")


def _web_page_html(digest: dict, email_html: str, date_str: str) -> str:
    """The published page for an issue: web_page.build(digest, email_html,
    date_slug). The email HTML is the fallback, never nothing: a missing or
    broken web_page module must not cost the archive its issue."""
    try:
        import web_page
        page = web_page.build(digest, email_html, date_str)
        if isinstance(page, str) and page.strip():
            return page
        print("   ⚠ web_page.build returned nothing; archiving the email HTML")
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ web_page unavailable ({type(e).__name__}: {e}); "
              f"archiving the email HTML")
    return email_html


def _archive_html(html: str, digest: dict, date_str: str) -> None:
    PUBLIC_DIR.mkdir(exist_ok=True)
    page = _web_page_html(digest, html, date_str)
    (PUBLIC_DIR / f"{date_str}.html").write_text(page, encoding="utf-8")
    (PUBLIC_DIR / "index.html").write_text(page, encoding="utf-8")
    archive_index = PUBLIC_DIR / "archive.json"
    archive = []
    if archive_index.exists():
        try:
            archive = json.loads(archive_index.read_text())
        except json.JSONDecodeError:
            archive = []

    pdf_ok = False
    try:
        from pdf_export import export_pdf
        pdf_ok = export_pdf(PUBLIC_DIR / f"{date_str}.html") is not None
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ PDF export unavailable: {e}")

    entry = {
        "date": date_str,
        "filename": f"{date_str}.html",
        "re_line": digest.get("re_line", ""),
        "top_stories": len(digest.get("top_stories") or []),
        "regional_items": sum(len(digest.get(k) or []) for k in REGION_SECTIONS),
        "word_count": _count_words(digest),
        "sources": digest.get("source_count"),
        "pdf": pdf_ok,
    }
    archive = [a for a in archive if a.get("date") != date_str]
    archive.insert(0, entry)
    archive = archive[:400]
    archive_index.write_text(json.dumps(archive, indent=2))
    (PUBLIC_DIR / "archive.html").write_text(_build_archive_index(archive), encoding="utf-8")
    (PUBLIC_DIR / f"digest_{date_str}.json").write_text(
        json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"📁 Archived to {date_str}.html (+ archive.html, digest_{date_str}.json, {len(archive)} issues)")


def _write_metrics(record: dict) -> None:
    try:
        with METRICS_JSONL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"⚠ metrics.jsonl not written: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# PIPELINE
# ─────────────────────────────────────────────────────────────────────────────

def run_pipeline(args: argparse.Namespace) -> int:
    now = datetime.now(ET)
    today = now.date()
    today_iso = today.isoformat()
    print(f"\n{'=' * 64}")
    print(f"  CHINA DAILY BRIEF — {now.strftime('%A, %B %-d, %Y at %I:%M %p ET')}")
    print(f"{'=' * 64}\n")
    pipeline_start = time.time()
    test_mode = bool(args.send_to)
    metrics: dict = {"date": today_iso, "started": now.isoformat(), "test_mode": test_mode}

    # ─── Collect ─────────────────────────────────────────────────────────
    if args.from_cache and COLLECTED_JSON.exists():
        print("📂 Loading cached collection from disk...")
        payload = json.loads(COLLECTED_JSON.read_text(encoding="utf-8"))
    else:
        print("🌐 Collecting from RSS feeds...")
        from collect import collect_all
        payload = collect_all()
        COLLECTED_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    corpus = _corpus(payload)
    unique_sources = {a.get("source") for a in corpus if a.get("source")}
    print(f"   • {len(corpus)} articles from {len(unique_sources)} unique sources")
    metrics["articles"] = len(corpus)
    metrics["sources"] = len(unique_sources)

    # ─── Resolve Google News redirects, fetch article text ───────────────
    print("\n🔗 Canonicalising Google News URLs...")
    try:
        from resolve import resolve_payload
        payload = resolve_payload(payload)
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ URL resolution failed (non-fatal): {e}")
    metrics["resolve"] = payload.get("resolve_stats")

    # ─── Cross-day memory ────────────────────────────────────────────────
    # Before the text fetch: an article already published is not offered to
    # the model, so it is not worth a fetch either.
    prev_urls, prev_titles, prev_headlines = _ledger_recent(_load_ledger(), today)
    payload["recent_coverage"] = prev_headlines
    payload["recent_leads"] = _ledger_recent_leads(_load_ledger(), today)
    for a in corpus:
        if (a.get("url") in prev_urls) or (_norm_title(a.get("title", "")) in prev_titles):
            a["seen_before"] = True
    if prev_headlines:
        print(f"\n🧠 Cross-day memory: {len(prev_headlines)} headlines from the last "
              f"{_LEDGER_WINDOW_DAYS} days")

    print("\n📄 Fetching article text...")
    try:
        from fulltext import enrich_payload
        # The fetch list is the prompt's own candidate list, best first, so
        # the articles the model is shown are the ones that get their text.
        try:
            from digest import fulltext_priority
            priority = fulltext_priority(payload)
        except Exception as e:                               # noqa: BLE001
            print(f"   ⚠ No prompt priority for the text fetch ({e}); fetching by prestige")
            priority = None
        payload = enrich_payload(payload, priority=priority)
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ Full-text enrichment failed (non-fatal): {e}")
    metrics["fulltext"] = payload.get("fulltext_stats")

    COLLECTED_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.dry_run:
        print(f"\n✅ Dry run complete. Cached to {COLLECTED_JSON.name}")
        _write_metrics({**metrics, "dry_run": True})
        return 0

    # ─── Database context ────────────────────────────────────────────────
    db_context = ""
    try:
        from databases import build_db_context
        db_context = build_db_context()
    except Exception as e:                                   # noqa: BLE001
        print(f"⚠ Database context unavailable: {e}")

    # ─── Generate → post-process → validate (retry with feedback) ────────
    print("\n🤖 Generating digest...")
    from digest import generate_digest, regenerate_digest, TOKEN_LEDGER, run_cost, failed_cost
    try:
        digest = generate_digest(payload, db_context=db_context)
    except Exception:
        # A run that produced no digest still spent money. Record it before
        # the failure propagates to the alert: a missing cost line reads
        # exactly like a cheap day.
        _write_metrics({**metrics, "generation_failed": True,
                        "tokens": list(TOKEN_LEDGER), "cost_usd": run_cost(),
                        "cost_failed_usd": failed_cost(), "calls": len(TOKEN_LEDGER),
                        "calls_failed": sum(1 for e in TOKEN_LEDGER if not e.get("ok", True))})
        print(f"   ✖ Generation failed after {len(TOKEN_LEDGER)} call(s), "
              f"est. cost ${run_cost():.2f} (recorded in metrics.jsonl)")
        raise
    # Read on every run, written only by a live run after the send (below).
    stored_visits = _load_visits()
    digest, pp_log = _postprocess_digest(digest, payload, prev_urls, prev_titles, today,
                                         visits=stored_visits)
    for line in pp_log:
        print(line)
    DIGEST_JSON.write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")

    validation_passed = False
    findings: list[str] = []
    attempts = 0
    for attempt in range(1 + MAX_VALIDATION_RETRIES):
        attempts = attempt + 1
        print(f"\n🔍 Validating digest (attempt {attempts}/{1 + MAX_VALIDATION_RETRIES})...")
        findings = validate_digest(digest, payload=payload, today=today,
                                   check_links=not args.no_link_check)
        critical = [f for f in findings if "CRITICAL" in f]
        advisory = [f for f in findings if f not in critical]
        if not critical:
            print("   ✓ Validation passed" + (" with advisories:" if advisory else ""))
            for f in advisory:
                print(f"     - {f}")
            validation_passed = True
            break
        print("   ✖ BLOCKING:")
        for f in critical:
            print(f"     - {f}")
        if advisory:
            print("   ⚠ also, not blocking:")
            for f in advisory:
                print(f"     - {f}")
        if attempt < MAX_VALIDATION_RETRIES:
            try:
                digest = regenerate_digest(payload, digest, critical, attempt=attempt,
                                           db_context=db_context)
            except Exception as e:                           # noqa: BLE001
                print(f"   ⚠ Regeneration failed: {e}")
                break
            digest, pp_log = _postprocess_digest(digest, payload, prev_urls, prev_titles, today,
                                                 visits=stored_visits)
            for line in pp_log:
                print(line)
            DIGEST_JSON.write_text(json.dumps(digest, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        else:
            print("\n   ✖ CRITICAL findings after all retries. The brief will NOT be sent.")
            print("     HTML is still rendered for review (digest.html).")

    if len(TOKEN_LEDGER) and attempts > 1:
        # generate_digest printed its own calls; this adds the regenerations.
        try:
            from digest import cost_lines
            for line in cost_lines():
                print(line)
        except Exception:                                    # noqa: BLE001
            pass

    post_send_report = [f for f in findings
                        if f.startswith(("DROPPED BY GATES", "UNPLACED"))]
    metrics.update({
        "post_send_report": post_send_report,
        "dropped_by_gates": list(_PP_STATS.get("dropped_log") or []),
        "validation_attempts": attempts,
        "validation_passed": validation_passed,
        "critical": [f for f in findings if "CRITICAL" in f],
        "advisory_count": len([f for f in findings if "CRITICAL" not in f]),
        "postprocess": dict(_PP_STATS),
        "word_count": _count_words(digest),
        "sections": {k: len(digest.get(k) or []) for k in SECTION_CAPS},
        "tokens": list(TOKEN_LEDGER),
        # run_cost() is every call in the ledger, including one that was
        # truncated, refused or unparseable; cost_failed_usd is that part.
        "cost_usd": run_cost(),
        "cost_failed_usd": failed_cost(),
        "calls": len(TOKEN_LEDGER),
        "calls_failed": sum(1 for e in TOKEN_LEDGER if not e.get("ok", True)),
    })

    # ─── Health checks (never block) ─────────────────────────────────────
    print("\n🩺 Health checks...")
    try:
        import pipeline_health
        report = pipeline_health.check(payload, digest)
        pipeline_health.print_report(report)
        metrics["health"] = report
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ Health check failed: {e}")

    # ─── Trackers: only after validation, never on a test send ───────────
    if validation_passed and not args.no_track and not test_mode:
        # bp_tracker persisted monitored_locations, a section that no longer
        # exists. Left on disk in case the satellite watch ever returns.
        for name, mod in (("Xi", "xi_tracker"), ("Xinhua", "xinhua_tracker")):
            try:
                module = __import__(mod)
                module.update_from_digest(digest)
            except Exception as e:                           # noqa: BLE001
                print(f"⚠ {name} tracker update failed (non-fatal): {e}")

    # ─── Render ──────────────────────────────────────────────────────────
    print("\n🎨 Rendering HTML email...")
    from render import render_html
    base = _web_base()
    digest["web_url"] = f"{base}/{today_iso}.html"
    digest["pdf_url"] = f"{base}/{today_iso}.pdf"
    digest["archive_url"] = f"{base}/archive.html"

    # SIZE: a full issue at the Dec 2026 caps does not fit under Gmail's
    # clipping limit, and the word trim cannot see vernacular originals. So the
    # email is rendered once here and, if it is over EMAIL_BYTES_TRIM, items
    # are cut in the same order as the length trim until it is under 90 KB. This
    # runs BEFORE the audio edition so the script reads the brief that ships.
    # The blocking gate (check_email_size, below) is untouched.
    if validation_passed:
        try:
            first_bytes = len(render_html(digest).encode("utf-8"))
            size_log = []
            if first_bytes >= EMAIL_BYTES_TRIM:
                _html, size_log = _trim_to_bytes(digest, render_html, rank=_rank_by_url(payload),
                                                 limit=EMAIL_BYTES_TRIM - EMAIL_BYTES_HEADROOM)
            metrics["html_bytes_before_size_trim"] = first_bytes
            for line in size_log:
                print(line)
            if size_log:
                DIGEST_JSON.write_text(json.dumps(digest, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
                metrics["word_count"] = _count_words(digest)
                metrics["sections"] = {k: len(digest.get(k) or []) for k in SECTION_CAPS}
                metrics["postprocess"] = dict(_PP_STATS)
                metrics["dropped_by_gates"] = list(_PP_STATS.get("dropped_log") or [])
        except Exception as _e:                              # noqa: BLE001
            print(f"   ⚠ Size trim skipped (non-fatal): {_e}")

    # AUDIO: the audio edition is produced HERE, before the render, so the
    # email and the archived page both carry the Listen bar that render.py
    # draws from audio_url / listen_url / audio_minutes (podcast.attach sets
    # them only once an MP3 exists). Live, validated runs that will send and
    # archive only: a test send (--send-to), --no-send and --no-archive never
    # reach it, because it spends on synthesis and writes public/. It is a
    # convenience: nothing in here may block the send or change exit_code.
    if validation_passed and not test_mode and not args.no_send and not args.no_archive:
        try:
            import podcast
            _audio = podcast.attach(digest, PUBLIC_DIR, base, today_iso)
            if _audio:
                for _k in ("audio_seconds", "audio_bytes", "tts_provider", "tts_model",
                           "tts_voice", "tts_chars", "script_words"):
                    metrics[_k] = _audio.get(_k)
            else:
                print("   🎧 Audio: no episode "
                      f"({getattr(podcast, 'LAST_ERROR', '') or 'no voice configured'})")
        except Exception as _e:                              # noqa: BLE001
            print(f"   ⚠ Audio skipped (non-fatal): {_e}")

    html = render_html(digest)
    DIGEST_HTML.write_text(html, encoding="utf-8")
    html_bytes = len(html.encode("utf-8"))
    print(f"   • Wrote {html_bytes:,} bytes to {DIGEST_HTML.name} "
          f"({100 * html_bytes / GMAIL_CLIP_BYTES:.0f}% of Gmail's clipping limit)")
    metrics["html_bytes"] = html_bytes

    size_findings = check_email_size(html)
    for f in size_findings:
        print(f"   {'✖' if 'CRITICAL' in f else '⚠'} {f}")
    if any("CRITICAL" in f for f in size_findings):
        # A clipped brief is a broken brief, so this blocks the send exactly as
        # a validation failure does. The rendered HTML is still on disk.
        validation_passed = False
        findings += size_findings
    metrics["size_findings"] = size_findings

    # ─── Archive + README (real, validated runs only) ────────────────────
    archived = False
    if validation_passed and not args.no_archive and not test_mode:
        _archive_html(html, digest, today_iso)
        archived = True
        try:
            from update_readme import update_readme
            update_readme(metrics)
        except Exception as e:                               # noqa: BLE001
            print(f"⚠ README update failed (non-fatal): {e}")

    # ─── Send (fail-closed) ──────────────────────────────────────────────
    sent = False
    exit_code = 0
    if args.no_send:
        print("\n📭 --no-send: skipping email send.")
    elif not validation_passed and not args.force_send:
        print("\n⛔ Send BLOCKED by validation. Use --force-send to override.")
        exit_code = 2
    else:
        from send_email import send_digest
        recipients = None
        subject = None
        if test_mode:
            recipients = [r.strip() for r in args.send_to.split(",") if r.strip()]
            # Same house format as a live send, with a marker: one shape for
            # the subject line across all four editions and both paths.
            subject = (f"China Daily Brief | {now.strftime('%A, %B %-d, %Y')} (test run)")
            print(f"\n📧 Test send to {', '.join(recipients)}...")
        else:
            print("\n📧 Sending email...")
        sent = send_digest(html, subject=subject, recipients=recipients)
        if sent and not test_mode:
            _record_ledger(digest, today_iso)
            LAST_SENT_TXT.write_text(today_iso + "\n", encoding="utf-8")
            # The visits tracker is state: written here and nowhere else, so a
            # test send, a dry run or a blocked send never changes it.
            if not args.no_track:
                try:
                    _update_visits_tracker(digest, today)
                except Exception as e:                       # noqa: BLE001
                    print(f"⚠ Visits tracker update failed (non-fatal): {e}")
            # (The audio edition is produced before the render; see AUDIO above.)
        elif not sent:
            print("   ❌ Send failed; the run is marked failed so the alert and the next "
                  "catch-up cron can act.")
            exit_code = 3

    elapsed = time.time() - pipeline_start
    metrics.update({"sent": sent, "archived": archived, "seconds": round(elapsed),
                    "exit_code": exit_code})
    _write_metrics(metrics)
    print(f"\n{'=' * 64}")
    status = "✅ Pipeline complete" if exit_code == 0 else f"⚠ Pipeline finished with exit code {exit_code}"
    try:
        from digest import run_cost as _rc, failed_cost as _fc, TOKEN_LEDGER as _tl
        _bad = sum(1 for e in _tl if not e.get("ok", True))
        cost_note = f"est. cost ${_rc():.2f} over {len(_tl)} call(s)" + (
            f", ${_fc():.2f} of it on {_bad} call(s) that returned nothing usable" if _bad else "")
    except Exception:                                        # noqa: BLE001
        cost_note = "est. cost unavailable"
    print(f"  {status} in {elapsed:.0f}s — {cost_note}")
    print(f"{'=' * 64}\n")
    return exit_code


def main():
    parser = argparse.ArgumentParser(description="China Daily Brief — orchestration entry point")
    parser.add_argument("--dry-run", action="store_true", help="Collect + resolve + enrich only")
    parser.add_argument("--from-cache", action="store_true", help="Reuse cached collected.json")
    parser.add_argument("--no-send", action="store_true", help="Generate HTML but don't email")
    parser.add_argument("--no-archive", action="store_true", help="Skip writing to public/")
    parser.add_argument("--no-track", action="store_true", help="Do not update tracker JSON")
    parser.add_argument("--no-link-check", action="store_true", help="Skip live URL HEAD checks")
    parser.add_argument("--force-send", action="store_true",
                        help="Send even if validation has CRITICAL findings")
    parser.add_argument("--send-to", default="",
                        help="Test run: email only these comma-separated addresses; no archive, "
                             "ledger, marker or tracker writes")
    args = parser.parse_args()
    try:
        return run_pipeline(args)
    except KeyboardInterrupt:
        print("\n\n⚠ Interrupted by user")
        return 130
    except Exception as e:                                   # noqa: BLE001
        print(f"\n❌ Pipeline failed: {e}")
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
