"""
build_test_fixture.py: builds test_digest.json from REAL cached articles ONLY.

No model call. It files the collector's tagged articles (region, kind, country,
lang) into the brief's schema so the renderer and the post-processing can be
exercised against a real corpus without spending an API call.

It invents nothing. Every headline is the outlet's own, every body is the
collected summary (or empty when the feed carried none), and every URL is a
collected URL. Fields that only the model can write (a translated headline, a
verbatim editorial quote, a ministry statement, the calendar) are left empty or
skipped: a vernacular item carries its headline in `original_headline` and
repeats it in `headline`, because no translation exists to put there. The
market strip is the collector's output, passed through untouched; a figure
that was not fetched stays unavailable.

Usage:  python build_test_fixture.py        (reads collected.json)
"""

import json
import re

import wordcount
from wordcount import SECTION_CAPS, SECTION_REGION, REGION_SECTIONS

REGION_LABEL = {"taiwan": "Taiwan", "india": "India", "sea": "Southeast Asia",
                "prc": "Beijing", "wire": "Beijing"}

_SPAM = ("sponsored", "lottery", "horoscope", "k-pop", "kpop", "celebrity",
         "fashion week", "fact check", "fact-check")


def _corpus(payload: dict) -> list:
    """Every article in the payload, whatever key the collector filed it under."""
    out, seen = [], set()
    for value in (payload or {}).values():
        if not isinstance(value, list):
            continue
        for a in value:
            if not (isinstance(a, dict) and a.get("url") and a.get("title")):
                continue
            if a["url"] in seen:
                continue
            seen.add(a["url"])
            out.append(a)
    return out


def _vernacular(a: dict) -> bool:
    return (a.get("lang") or "EN").upper() not in ("EN", "")


def _clean_title(a: dict) -> str:
    """The outlet's headline, minus the ' - Outlet' suffix Google News appends."""
    t = (a.get("title") or "").strip()
    for name in (a.get("publisher"), a.get("source")):
        if name and t.endswith(" - " + name):
            return t[: -(len(name) + 3)].strip()
    return t


def _summary(a: dict) -> str:
    """The collected summary, only when it says more than the headline."""
    s = re.sub(r"\s+", " ", (a.get("summary") or "").replace("&nbsp;", " ")).strip()
    t = re.sub(r"\s+", " ", (a.get("title") or "")).strip()
    if not s or s.lower().rstrip(" .") == t.lower().rstrip(" .") or s.lower().startswith(t.lower()):
        return ""
    return s[:400]


def _outlet(a: dict) -> str:
    """A relayed government item is attributed to the outlet that reported it."""
    if a.get("relayed") and a.get("publisher"):
        return a["publisher"]
    return a.get("source") or a.get("publisher") or ""


def _dedup_key(title: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", title.lower()).split()[:8])


def _region_item(a: dict, section: str) -> dict:
    kind_gov = section.endswith("_government")
    item = {
        "headline": _clean_title(a),
        "body_text": _summary(a),
        "source": _outlet(a),
        "url": a["url"],
        # The ministry for a government list. A press topic is the model's to
        # write, so it stays empty here.
        "kicker": (a.get("source") or "") if kind_gov else "",
    }
    if a.get("country") and (section.startswith("sea_") or a.get("country")):
        item["country"] = a["country"]
    if _vernacular(a):
        item["lang"] = a["lang"]
        item["original_headline"] = _clean_title(a)
    return item


def build_digest(payload: dict, date_str: str = "") -> dict:
    """A schema-valid digest built from `payload` alone. Deterministic."""
    used, titles = set(), set()

    def take(a) -> bool:
        t = a.get("title") or ""
        if a["url"] in used or _dedup_key(t) in titles:
            return False
        if any(k in t.lower() for k in _SPAM):
            return False
        used.add(a["url"])
        titles.add(_dedup_key(t))
        return True

    corpus = _corpus(payload)
    by = {}
    for a in corpus:
        by.setdefault((a.get("region") or "wire", a.get("kind") or "press"), []).append(a)

    digest = {
        "digest_date": date_str or payload.get("date") or "",
        "market_indicators": payload.get("market_indicators") or {},
        "key_stat": {},
    }

    # Top stories: one regional report per region first, so the fixture shows
    # all three, then whatever else fills the cap.
    top = []
    for region in ("taiwan", "india", "sea"):
        for a in by.get((region, "press"), []) + by.get((region, "government"), []):
            if _summary(a) and take(a):
                top.append({
                    "headline": _clean_title(a),
                    "body": _summary(a),
                    "category_tag": a.get("country") or REGION_LABEL[region],
                    "source": _outlet(a),
                    "src_line": " · ".join(x for x in (_outlet(a), (a.get("pub_date") or "")[:10]) if x),
                    "url": a["url"],
                    "so_what": "",
                })
                break
    digest["top_stories"] = top[: SECTION_CAPS["top_stories"][1]]

    # The six regional lists, one item per source before a second.
    for section in REGION_SECTIONS:
        region = SECTION_REGION[section]
        kind = "government" if section.endswith("_government") else "press"
        cap = SECTION_CAPS[section][1]
        pool = [a for a in by.get((region, kind), []) if not a.get("editorial")]
        rows, seen_src = [], set()
        for second_pass in (False, True):
            for a in pool:
                if len(rows) >= cap:
                    break
                src = _outlet(a)
                if not second_pass and src in seen_src:
                    continue
                if take(a):
                    seen_src.add(src)
                    rows.append(_region_item(a, section))
        digest[section] = rows

    # Editorials need a verbatim line the model lifts from the article. Without
    # a model there is no honest quote to print, so the list stays empty.
    digest["editorials"] = []

    # What Beijing said: the PRC government's own pages. The statement is the
    # collected summary, verbatim, kept as the original when it is Chinese.
    official = []
    for a in by.get(("prc", "government"), []):
        if len(official) >= SECTION_CAPS["official_line"][1]:
            break
        s = _summary(a)
        if not s or not take(a):
            continue
        row = {"speaker": a.get("source") or "", "role": "", "topic": _clean_title(a),
               "statement": s, "addressed_to": "", "context": "",
               "source": a.get("source") or "", "url": a["url"]}
        if _vernacular(a):
            row["original_zh"] = s
        official.append(row)
    digest["official_line"] = official

    # The wire: what is left, regional first.
    wire = []
    for region in ("taiwan", "india", "sea", "prc", "wire"):
        for kind in ("government", "press"):
            for a in by.get((region, kind), []):
                if len(wire) >= SECTION_CAPS["also_today"][1]:
                    break
                if a.get("editorial") or not take(a):
                    continue
                wire.append({"headline": _clean_title(a), "body_text": _summary(a)[:160],
                             "source": _outlet(a), "url": a["url"],
                             "category": REGION_LABEL.get(region, "Beijing")})
    digest["also_today"] = wire

    digest["calendar_watch"] = []

    # The memo and the subject line are the lead headlines, attributed. Nothing
    # is summarized or joined that an outlet did not write.
    leads = [f'{s["headline"]} ({s["source"]})' for s in digest["top_stories"]]
    for section in REGION_SECTIONS:
        for it in digest[section]:
            if len(leads) < 3:
                leads.append(f'{it["headline"]} ({it["source"]})')
    digest["morning_memo"] = leads[:3]
    digest["re_line"] = digest["top_stories"][0]["headline"][:90] if digest["top_stories"] else ""
    digest["story_count"] = sum(len(digest.get(s) or []) for s in wordcount.ITEM_SECTIONS)
    return digest


def build(src: str = "collected.json", dst: str = "test_digest.json") -> dict:
    with open(src, encoding="utf-8") as f:
        payload = json.load(f)
    digest = build_digest(payload)
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(digest, f, ensure_ascii=False, indent=2)
    print(f"Wrote {dst}: " + ", ".join(
        f"{s} {len(digest.get(s) or [])}" for s in wordcount.ITEM_SECTIONS)
        + f"; {wordcount.count_words(digest)} words")
    return digest


if __name__ == "__main__":
    build()
