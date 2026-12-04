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
from datetime import datetime, timedelta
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
_DEDUPE_ORDER = (
    "top_stories",
    "taiwan_government", "india_government", "sea_government",
    "taiwan_press", "india_press", "sea_press",
    "editorials", "also_today", "official_line",
)
_ALL_ITEM_SECTIONS = _DEDUPE_ORDER

# Sections where an item IS an article and therefore MUST carry a URL from the
# corpus: everything except official_line, which may quote a PRC statement
# reported inside an article that is used elsewhere. An editorial is an
# article: a quoted line with no collected source behind it is deleted.
_ARTICLE_SECTIONS = (
    "top_stories",
    "taiwan_government", "india_government", "sea_government",
    "taiwan_press", "india_press", "sea_press",
    "editorials", "also_today",
)

# Statements ABOUT a story are not duplicates of it. These two sections are
# deduplicated only against themselves, on the quotation.
_QUOTE_SECTIONS = ("official_line", "editorials")
_QUOTE_FIELD = {"official_line": "statement", "editorials": "quote"}
_ORIGINAL_FIELD = {"official_line": "original_zh", "editorials": "original_quote"}

# (min, max) per section. Minimums are the only thing that forces a
# regeneration, so they are low on purpose: top_stories 3, taiwan_press 1,
# sea_press 1, official_line 1, morning_memo 3, everything else 0.
SECTION_CAPS = wordcount.SECTION_CAPS

# also_today categories, and the collector region each one stands for.
WIRE_CATEGORIES = ("Taiwan", "India", "Southeast Asia", "Beijing")
_REGION_CATEGORY = {"taiwan": "Taiwan", "india": "India", "sea": "Southeast Asia",
                    "prc": "Beijing"}

SEA_COUNTRIES = ("Philippines", "Vietnam", "Indonesia", "Malaysia", "Singapore", "Thailand",
                 "Cambodia", "Myanmar", "Laos", "Brunei", "Timor-Leste", "ASEAN")

# 2,000-3,000 is the band the prompt states. The blocking floor is 1,200
# (wordcount.WORD_FLOOR_CRITICAL), down from 1,600, until the new regional
# feeds have a week of history: a floor calibrated on the old US-China corpus
# would block a send for a thin feed day rather than for a bad brief. Raise it
# once metrics.jsonl shows what a normal day yields.
# What did not change: the words buy MORE ITEMS, never longer bodies.
WORD_FLOOR_CRITICAL = wordcount.WORD_FLOOR_CRITICAL
WORD_TARGET_LOW = wordcount.WORD_TARGET_LOW
# The prompt asks for 2,000-3,000. The trim does not start at the top of that
# band: a brief that lands at 3,050 is inside its intended shape, and cutting
# a sourced item to save fifty words costs more than it saves. 3,250 is the
# point past which the model is padding rather than covering.
WORD_TARGET_HIGH = 3250
WORD_CEILING = 3250

# Sections the length trim may cut from, in order, each with a floor: the trim
# stops at the floor even if the digest is still long. Editorial quotes go
# first (they are the one thing here that is a paper's opinion rather than its
# reporting), then the one-line wire down to four, then the press lists, and
# the governments' own words last. top_stories and official_line are never
# trimmed. Within a section the trim drops the LOWEST-RANKED item (by the
# collector's relevance score for its URL), not the last one: run 118 cut Xi's
# New Delhi visit because it happened to be listed after a Volvo sales story.
# Southeast Asia is cut before India before Taiwan only in the sense that it
# has the most items to give (cap 8); each press list keeps a floor.
_TRIM_ORDER = (
    ("editorials", 0),
    ("also_today", 4),
    ("sea_press", 2),
    ("india_press", 1),
    ("taiwan_press", 2),
    ("sea_government", 0),
    ("india_government", 0),
    ("taiwan_government", 0),
)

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
    r"details (remain|were) (unclear|unavailable))",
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


def _primary_title(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    for f in ("headline", "topic", "quote", "statement"):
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
    for section in _ALL_ITEM_SECTIONS:
        for i, item in enumerate(digest.get(section) or []):
            if isinstance(item, dict):
                for f in _TEXT_FIELDS:
                    if isinstance(item.get(f), str):
                        yield f"{section}[{i}].{f}", item[f]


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
    for section in _ALL_ITEM_SECTIONS + ("calendar_watch",):
        for item in (digest.get(section) or []):
            if isinstance(item, dict):
                for f in _TEXT_FIELDS:
                    if isinstance(item.get(f), str):
                        item[f] = _fix(item[f])
                        if f not in _EMPHASIS_FIELDS:
                            item[f] = _unstar(item[f])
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


def _repair_and_gate_urls(digest: dict, payload: dict) -> list[str]:
    """Exact-URL allowlist with headline repair; unsourced article items are deleted.

    The previous sanitiser allowed any URL whose *domain* had been collected,
    so a hallucinated reuters.com path passed, and it blanked everything else
    to "" while leaving the item in place. Both are wrong: the reader got an
    unverifiable item either way.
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
            if section in _ARTICLE_SECTIONS:
                dropped += 1
                log.append(f"    - {section}: DROPPED unsourced item '{_primary_title(item)[:60]}'"
                           + (f" (url {url[:50]})" if url else " (no url)"))
                continue
            # Non-article sections: keep the item but never ship an unknown URL.
            if url:
                item["url"] = ""
            kept_unsourced += 1
            out.append(item)
        return out

    for section in _ALL_ITEM_SECTIONS:
        if isinstance(digest.get(section), list):
            digest[section] = _process(section, digest[section])
    _PP_STATS.update({"urls_repaired": repaired, "items_dropped_unsourced": dropped,
                      "unsourced_kept_nonarticle": kept_unsourced})
    if repaired or dropped:
        log.insert(0, f"    - urls: {repaired} repaired by headline, {dropped} unsourced item(s) deleted")
    return log


_WIRE_CATEGORY = {"taiwan": "Taiwan", "india": "India", "sea": "Southeast Asia"}


def _enforce_tags(digest: dict, payload: dict) -> list[str]:
    """Make the item agree with the article it cites. Runs after the URL gate,
    so every article item here has a URL that is in the corpus.

    The prompt states these rules; this is what makes them true when the model
    gets one wrong, without a regeneration:

      * lang / original_headline come from the ARTICLE. A vernacular article's
        item carries its lang tag and its title verbatim; an English article's
        item carries neither. The model may not invent an "original".
      * state_linked articles say so in the source line.
      * sea_* items carry the article's country.
      * an item sits in the list its article's region and kind name. A
        misfiled item is moved when the right list has room, else dropped. A
        PRC article in a regional list moves to the wire as "Beijing". A wire
        article in a regional PRESS list moves to the wire under that
        region's category and is counted for the report.
    """
    log: list[str] = []
    arts = _article_index(payload)
    tagged = _has_tags(payload)
    stats = {"lang_fixed": 0, "state_linked_labelled": 0, "moved": 0,
             "misfiled_dropped": 0, "wire_in_press": 0, "country_filled": 0,
             "relayed_attributed": 0}

    def _label_state_linked(item: dict):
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
        if section == "also_today" and _region_of(art) == "prc":
            item["category"] = "Beijing"
        if section == "official_line":
            return
        art_lang = str(art.get("lang") or "EN").strip().upper()
        title = (art.get("title") or "").strip()
        if section == "editorials":
            # An editorial's original is its quoted sentence, not its title;
            # only the lang tag can be checked against the article.
            if art_lang in ("", "EN"):
                if item.get("lang"):
                    item.pop("lang", None)
                    stats["lang_fixed"] += 1
            elif str(item.get("lang") or "").upper() != art_lang:
                item["lang"] = art_lang
                stats["lang_fixed"] += 1
            return
        if art_lang in ("", "EN"):
            if item.get("lang") or item.get("original_headline"):
                item.pop("lang", None)
                item.pop("original_headline", None)
                stats["lang_fixed"] += 1
                log.append(f"    - {section}: removed lang/original_headline from "
                           f"'{_primary_title(item)[:40]}' (the article is in English)")
        elif title:
            had = str(item.get("original_headline") or "")
            # Verbatim means the collected title, character for character. A
            # feed title can carry a trailing " - Outlet"; a model original
            # that is a prefix of the title is the same headline.
            ok = had and (_norm_title(had) == _norm_title(title)
                          or (len(_norm_title(had)) >= 6
                              and _norm_title(title).startswith(_norm_title(had))))
            if not ok or str(item.get("lang") or "").upper() != art_lang:
                item["lang"] = art_lang
                if not ok:
                    item["original_headline"] = title
                stats["lang_fixed"] += 1
                log.append(f"    - {section}: lang/original_headline set from the article "
                           f"for '{_primary_title(item)[:40]}'")
        if section in ("sea_government", "sea_press") and not item.get("country") \
                and art.get("country"):
            item["country"] = art["country"]
            stats["country_filled"] += 1

    for section in _ALL_ITEM_SECTIONS:
        for item in (digest.get(section) or []):
            if isinstance(item, dict):
                _fix_item(section, item)

    def _to_wire(item: dict, category: str) -> bool:
        also = digest.setdefault("also_today", [])
        if not isinstance(also, list) or len(also) >= SECTION_CAPS["also_today"][1]:
            return False
        moved = {"headline": item.get("headline", ""),
                 "body_text": item.get("body_text") or item.get("body") or "",
                 "source": item.get("source", ""), "url": item.get("url", ""),
                 "category": category}
        for f in ("lang", "original_headline", "state_linked"):
            if item.get(f):
                moved[f] = item[f]
        also.append(moved)
        return True

    if tagged:
        for section in REGION_SECTIONS:
            items = digest.get(section)
            if not isinstance(items, list):
                continue
            want_region = _SECTION_REGION[section]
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
                    if is_gov:
                        stats["misfiled_dropped"] += 1
                        log.append(f"    - {section}: dropped '{name}' (a wire article is "
                                   f"not a government source)")
                        continue
                    # A wire report under "Taiwan Press" would misstate who
                    # covered it: it goes to the wire under the region's name.
                    stats["wire_in_press"] += 1
                    if _to_wire(item, _WIRE_CATEGORY[want_region]):
                        log.append(f"    - {section}: moved '{name}' to also_today "
                                   f"(a wire article is not regional press)")
                    else:
                        log.append(f"    - {section}: dropped '{name}' (a wire article, "
                                   f"and also_today is full)")
                    continue
                if region == "prc":
                    if _to_wire(item, "Beijing"):
                        stats["moved"] += 1
                        log.append(f"    - {section}: moved '{name}' to also_today "
                                   f"(PRC source, not a regional one)")
                    else:
                        stats["misfiled_dropped"] += 1
                        log.append(f"    - {section}: dropped '{name}' (PRC source in a "
                                   f"regional list; the wire is full)")
                    continue
                # A press article in a government list is allowed only when it
                # reports a named ministry's statement, which the item shows by
                # naming that ministry in its kicker.
                gov_ok = (kind == "government") or bool(str(item.get("kicker") or "").strip())
                right_kind = "government" if (is_gov and gov_ok) or \
                    (not is_gov and kind == "government") else "press"
                target = f"{region}_{right_kind}"
                if target == section:
                    kept.append(item)
                    continue
                dest = digest.setdefault(target, [])
                if isinstance(dest, list) and len(dest) < SECTION_CAPS[target][1]:
                    dest.append(item)
                    stats["moved"] += 1
                    log.append(f"    - {section}: moved '{name}' to {target} "
                               f"(article is {region}/{kind})")
                elif _to_wire(item, _REGION_CATEGORY.get(region, "Beijing")):
                    stats["moved"] += 1
                    log.append(f"    - {section}: moved '{name}' to also_today "
                               f"({target} is full)")
                else:
                    stats["misfiled_dropped"] += 1
                    log.append(f"    - {section}: dropped '{name}' (belongs in {target}, "
                               f"which is full)")
            digest[section] = kept

        # An editorial is a REGIONAL paper's own leader. A wire, a PRC outlet
        # or a ministry page cannot be one, whatever the item claims.
        eds = digest.get("editorials")
        if isinstance(eds, list):
            kept = []
            for item in eds:
                art = arts.get(_item_url(item)) if isinstance(item, dict) else None
                if art and (_region_of(art) not in ("taiwan", "india", "sea")
                            or _kind_of(art) != "press"):
                    stats["misfiled_dropped"] += 1
                    log.append(f"    - editorials: dropped '{_primary_title(item)[:45]}' "
                               f"(source is {_region_of(art)}/{_kind_of(art)}, not regional press)")
                    continue
                # The collector tags what came from a paper's editorial column.
                # An untagged article is a news story, whatever its headline.
                if art and not art.get("editorial"):
                    stats["misfiled_dropped"] += 1
                    log.append(f"    - editorials: dropped '{_primary_title(item)[:45]}' "
                               f"(the article is not tagged editorial)")
                    continue
                kept.append(item)
            digest["editorials"] = kept

    # Southeast Asia items say which country. Checked again after the moves,
    # so an item that has just arrived in a sea list is covered too.
    for section in ("sea_government", "sea_press"):
        for item in (digest.get(section) or []):
            art = arts.get(_item_url(item)) if isinstance(item, dict) else None
            if art and art.get("country") and not item.get("country"):
                item["country"] = art["country"]
                stats["country_filled"] += 1

    # The wire's category is one of four; take it from the article when the
    # model wrote something else.
    for item in (digest.get("also_today") or []):
        if not isinstance(item, dict) or item.get("category") in WIRE_CATEGORIES:
            continue
        art = arts.get(_item_url(item))
        cat = _REGION_CATEGORY.get(_region_of(art)) if (art and tagged) else None
        if cat:
            item["category"] = cat

    _PP_STATS["tag_enforcement"] = stats
    return log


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
            digest[section] = items[:max_ct]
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


def _trim_to_length(digest: dict, rank: dict | None = None) -> list[str]:
    """Cut tail items until the digest is inside the length target.

    The prompt asks for 2,000-3,000 words and the model reliably overshoots
    (run 116: 2,322 against a 1,900 target, after a regeneration that was
    itself meant to fix length). Trimming here is deterministic, free, and
    follows _TRIM_ORDER: editorial quotes, then the wire, then the press
    lists, then the government lists, never top_stories or official_line.
    """
    log = []
    start = _count_words(digest)
    if start <= WORD_TARGET_HIGH:
        return log

    rank = rank or {}

    def _weakest(items):
        """Index of the item to drop: lowest collector score, ties go to the tail."""
        best_i, best_score = len(items) - 1, None
        for i, it in enumerate(items):
            sc = rank.get((it.get("url") or "").strip(), 0) if isinstance(it, dict) else 0
            if best_score is None or sc < best_score or (sc == best_score and i > best_i):
                best_i, best_score = i, sc
        return best_i

    removed = 0
    for section, floor in _TRIM_ORDER:
        items = digest.get(section)
        if not isinstance(items, list):
            continue
        while len(items) > floor and _count_words(digest) > WORD_TARGET_HIGH:
            dropped = items.pop(_weakest(items))
            removed += 1
            log.append(f"    - length: dropped from {section}: "
                       f"'{_primary_title(dropped)[:50]}'")
        if _count_words(digest) <= WORD_TARGET_HIGH:
            break

    end = _count_words(digest)
    if removed:
        log.insert(0, f"    - length: {start} -> {end} words "
                      f"({removed} tail item(s) cut to reach {WORD_TARGET_HIGH})")
    elif end > WORD_CEILING:
        log.append(f"    - length: {end} words, over the ceiling but the tail "
                   f"sections are already at their floors")
    _PP_STATS["words_before_trim"] = start
    _PP_STATS["items_trimmed_for_length"] = removed
    return log




def _dedupe_within(digest: dict) -> list[str]:
    """One article = one entry; one event once per list.

    This brief is ABOUT several outlets and ministries covering the same PRC
    action, so the old "one topic, one entry across the whole digest" rule
    would delete the product: a Taipei paper and a Manila paper on the same
    drill are two items, by design. What is still a duplicate:

      * the same URL anywhere (kept in the earliest section of _DEDUPE_ORDER);
      * the same headline, exactly, anywhere (a syndicated copy);
      * a near-identical headline (60 percent of tokens) INSIDE one list;
      * a near-identical headline between the wire (also_today) and anything
        already placed, because the wire is the residual tier and must not
        repeat a story the reader has just read.

    Quote sections are deduplicated only against themselves, on the quotation.
    """
    log = []
    seen_urls: dict[str, str] = {}
    seen_sigs: list[tuple[str, set, str]] = []
    seen_quotes: dict[str, set] = {}
    removed = 0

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
                # An editorial is also an article: no URL twice.
                if (q and q in bucket) or (section == "editorials" and url
                                           and url in seen_urls):
                    removed += 1
                    log.append(f"    - {section}: removed '{title[:50]}' (already quoted)")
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
            if url and url in seen_urls:
                dup_reason = f"same URL as {seen_urls[url]}"
            else:
                for prev_sec, prev_toks, prev_title in seen_sigs:
                    if nt and nt == _norm_title(prev_title):
                        dup_reason = f"same headline as {prev_sec}"
                        break
                    if len(toks) < 4 or not prev_toks:
                        continue
                    if prev_sec != section and section != "also_today":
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
    for section in REGION_SECTIONS + ("also_today", "official_line"):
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
        kept.append(it)
    digest["calendar_watch"] = kept
    return log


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
    third item from one paper moves to the wire when there is room, and is
    dropped otherwise. Government lists are not capped: one ministry can
    properly make three statements in a day.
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
                also = digest.setdefault("also_today", [])
                if isinstance(also, list) and len(also) < SECTION_CAPS["also_today"][1]:
                    moved = {"headline": item.get("headline", ""),
                             "body_text": item.get("body_text", ""),
                             "source": item.get("source", ""), "url": item.get("url", ""),
                             "category": _REGION_CATEGORY[_SECTION_REGION[section]]}
                    for f in ("lang", "original_headline", "state_linked"):
                        if item.get(f):
                            moved[f] = item[f]
                    also.append(moved)
                    log.append(f"    - source cap: moved '{_primary_title(item)[:40]}' "
                               f"({item.get('source')}) from {section} to also_today")
                else:
                    log.append(f"    - source cap: dropped '{_primary_title(item)[:40]}' "
                               f"({item.get('source')}) from {section}")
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
                                "headline": t[:120]})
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


def _postprocess_digest(digest: dict, payload: dict, prev_urls: set, prev_titles: set,
                        today) -> tuple[dict, list[str]]:
    _PP_STATS.clear()
    log = []
    if payload.get("market_indicators") and not digest.get("market_indicators"):
        digest["market_indicators"] = payload["market_indicators"]
    log += _strip_style(digest)
    log += _repair_and_gate_urls(digest, payload)
    # Tags next: the gate has just made every article item's URL trustworthy,
    # and everything after this (dedup, caps, trim) should see each item in
    # the list it belongs to.
    log += _enforce_tags(digest, payload)
    log += _dedupe_cross_day(digest, prev_urls, prev_titles)
    log += _dedupe_within(digest)
    log += _drop_hollow_items(digest)
    log += _drop_stub_quotes(digest)
    log += _drop_stale_calendar(digest, today)
    log += _enforce_source_diversity(digest)
    # Caps first (a slice), then length (drops tail items). Both run after the
    # filters above so they measure what will actually ship.
    log += _enforce_section_caps(digest)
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
            if section in ("top_stories", "also_today") + PRESS_SECTIONS:
                key = _normalize_source(item.get("source", ""))
                if key:
                    source_counts[key] = source_counts.get(key, 0) + 1
    if bad_urls:
        w.append(f"BAD URLS: {bad_urls} placeholder or invalid URL(s)")
    if thin:
        w.append(f"THIN BODIES: {thin} article item(s) with under 20 characters")
    for src, n in source_counts.items():
        if n > 7:
            w.append(f"SOURCE DIVERSITY: '{src}' appears {n} times across top stories, "
                     f"the press lists and the wire")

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
    bad_cat = sum(1 for it in (digest.get("also_today") or [])
                  if isinstance(it, dict) and it.get("category") not in WIRE_CATEGORIES)
    if bad_cat:
        w.append(f"WIRE CATEGORY: {bad_cat} also_today item(s) outside "
                 f"{', '.join(WIRE_CATEGORIES)}")
    no_orig = sum(1 for sec in REGION_SECTIONS for it in (digest.get(sec) or [])
                  if isinstance(it, dict) and it.get("lang")
                  and not str(it.get("original_headline") or "").strip())
    if no_orig:
        w.append(f"VERNACULAR: {no_orig} item(s) with a lang tag and no original_headline")

    te = _PP_STATS.get("tag_enforcement") or {}
    if te.get("wire_in_press"):
        w.append(f"WIRES: {te['wire_in_press']} wire article(s) in a regional press list "
                 f"(allowed only when no regional outlet carried the story)")
    if te.get("misfiled_dropped"):
        w.append(f"MISFILED: {te['misfiled_dropped']} item(s) dropped for sitting in a list "
                 f"their article's region/kind tags do not name")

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
        used = set(seen_urls)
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

    print("\n📄 Fetching article text...")
    try:
        from fulltext import enrich_payload
        payload = enrich_payload(payload)
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ Full-text enrichment failed (non-fatal): {e}")
    metrics["fulltext"] = payload.get("fulltext_stats")

    # ─── Cross-day memory ────────────────────────────────────────────────
    prev_urls, prev_titles, prev_headlines = _ledger_recent(_load_ledger(), today)
    payload["recent_coverage"] = prev_headlines
    for a in corpus:
        if (a.get("url") in prev_urls) or (_norm_title(a.get("title", "")) in prev_titles):
            a["seen_before"] = True
    if prev_headlines:
        print(f"\n🧠 Cross-day memory: {len(prev_headlines)} headlines from the last "
              f"{_LEDGER_WINDOW_DAYS} days")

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
    from digest import generate_digest, regenerate_digest, TOKEN_LEDGER, run_cost
    digest = generate_digest(payload, db_context=db_context)
    digest, pp_log = _postprocess_digest(digest, payload, prev_urls, prev_titles, today)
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
            digest, pp_log = _postprocess_digest(digest, payload, prev_urls, prev_titles, today)
            for line in pp_log:
                print(line)
            DIGEST_JSON.write_text(json.dumps(digest, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        else:
            print("\n   ✖ CRITICAL findings after all retries. The brief will NOT be sent.")
            print("     HTML is still rendered for review (digest.html).")

    metrics.update({
        "validation_attempts": attempts,
        "validation_passed": validation_passed,
        "critical": [f for f in findings if "CRITICAL" in f],
        "advisory_count": len([f for f in findings if "CRITICAL" not in f]),
        "postprocess": dict(_PP_STATS),
        "word_count": _count_words(digest),
        "sections": {k: len(digest.get(k) or []) for k in SECTION_CAPS},
        "tokens": list(TOKEN_LEDGER),
        "cost_usd": run_cost(),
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
    print(f"  {status} in {elapsed:.0f}s — est. cost ${run_cost():.2f}")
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
