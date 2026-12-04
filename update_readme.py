"""
China Daily Brief — README Auto-Updater
Updates the 'Latest Run' table in README.md with metrics from the most recent digest.
Idempotent: replaces the table cleanly without duplicating sections.
"""
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).parent
README = ROOT / "README.md"
DIGEST_JSON = ROOT / "digest.json"


def _count_words(digest: dict) -> int:
    """The one word counter (wordcount.py). This module kept its own until
    Sep 5 2026 and published ~1,456 words in the README for a 2,469-word issue."""
    import wordcount
    return wordcount.count_words(digest)


def _sections() -> tuple[str, ...]:
    """The section list, from the one place that defines it. A hand-copied list
    here drifted: it kept naming a section removed months earlier and never
    gained the ones added since, so "sources cited" counted a fraction of the
    issue. Same failure as the four word counters."""
    import wordcount
    return wordcount.ITEM_SECTIONS


def _unique_sources(digest: dict) -> int:
    sources = set()
    for key in _sections():
        for item in (digest.get(key) or []):
            src = (item.get("source") if isinstance(item, dict) else "") or ""
            if src.strip():
                sources.add(src.strip())
    return len(sources)


def update_readme(metrics: dict | None = None) -> bool:
    """Update the 'Latest Run' table in README.md. Returns True on success."""
    if not README.exists():
        print("⚠ README.md not found — skipping update")
        return False
    if not DIGEST_JSON.exists():
        print("⚠ digest.json not found — skipping README update")
        return False

    try:
        digest = json.loads(DIGEST_JSON.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"⚠ digest.json malformed: {e}")
        return False

    now = datetime.now(ZoneInfo("America/New_York"))
    last_generated = now.strftime("%b %-d, %Y at %-I:%M %p ET")
    digest_date = digest.get("digest_date", now.strftime("%A, %B %-d, %Y"))

    # Article count: prefer story_count from digest, else sum sections
    article_count = digest.get("story_count")
    if not article_count:
        article_count = sum(len(digest.get(k) or []) for k in _sections())

    unique_sources = _unique_sources(digest)
    top_count = len(digest.get("top_stories") or [])
    import wordcount
    regional = {r: sum(len(digest.get(sec) or []) for sec in wordcount.REGION_SECTIONS
                       if wordcount.SECTION_REGION[sec] == r) for r in ("taiwan", "india", "sea")}
    vernacular = sum(1 for sec in wordcount.REGION_SECTIONS for it in (digest.get(sec) or [])
                     if isinstance(it, dict) and it.get("lang"))
    # Prefer the count the validator gated on and the archive recorded. Reading
    # digest.json back and recounting is a second path to the same number, and a
    # second path is how they diverge: the Sep 7 2026 issue was gated and
    # archived at 2,420 words and published in this table as ~1,312.
    word_count = (metrics or {}).get("word_count") or _count_words(digest)

    m = metrics or {}
    collected = m.get("articles") or article_count
    collected_sources = m.get("sources") or digest.get("source_count") or "—"
    rs = m.get("resolve") or {}
    if rs.get("gnews_total"):
        resolved = f"{rs.get('resolved', 0) + rs.get('cached', 0)}/{rs['gnews_total']}"
    else:
        resolved = "—"
    fulltext = (m.get("fulltext") or {}).get("enriched", "—")
    cost = f"${m['cost_usd']:.2f}" if m.get("cost_usd") is not None else "—"
    attempts = m.get("validation_attempts", "—")
    health = m.get("health") or {}
    alerts = len(health.get("alerts") or [])
    official = len(digest.get("official_line") or [])
    coverage = sum(len(t.get("coverage") or []) for t in (digest.get("top_stories") or [])
                   if isinstance(t, dict))

    new_table = (
        "| Metric | Value |\n"
        "| --- | --- |\n"
        f"| Last generated | {last_generated} |\n"
        f"| Digest date | {digest_date} |\n"
        f"| Articles collected | {collected} from {collected_sources} sources |\n"
        f"| Sources cited in digest | {unique_sources} |\n"
        f"| Google News URLs canonicalised | {resolved} |\n"
        f"| Items enriched with article text | {fulltext} |\n"
        f"| Top stories / official line / local analysis | {top_count} / {official} / {len(digest.get('editorials') or [])} |\n"
        f"| Coverage lines on top stories / official travel | {coverage} / {len(digest.get('prc_visits') or [])} |\n"
        f"| Taiwan / India / Southeast Asia items | {regional['taiwan']} / {regional['india']} / {regional['sea']} |\n"
        f"| Vernacular-source items | {vernacular} |\n"
        f"| Word count | ~{word_count:,} |\n"
        f"| Validation attempts | {attempts} |\n"
        f"| Health alerts | {alerts} |\n"
        f"| Estimated model cost | {cost} |\n"
    )

    content = README.read_text(encoding="utf-8")

    # Replace the existing 'Latest Run' table
    pattern = re.compile(
        r"(## Latest Run\n+)"
        r"\| Metric \| Value \|\n"
        r"\| --- \| --- \|\n"
        r"(?:\|[^\n]*\|\n)+",
        re.MULTILINE,
    )
    if not pattern.search(content):
        print("⚠ Could not locate 'Latest Run' table in README — skipping")
        return False

    new_content = pattern.sub(r"\1" + new_table, content)
    README.write_text(new_content, encoding="utf-8")
    print(f"📝 README updated — {article_count} articles, {top_count} top stories, ~{word_count:,} words")
    return True


if __name__ == "__main__":
    update_readme()
