"""
The one word counter, and the one definition of the digest schema.

There were three counters: digest.py counted 11 sections to decide whether to
ask the model for more, run.py counted 13 to decide whether to block the send,
and render.py counted a third set to print "N words, M min read" in the header.
On run 114 the first said 1,787 and the second said 2,253 for the same digest,
so the model was told to write 1,500-1,900, believed it had, and was then
flagged for breaching a 2,100 ceiling it could not see. The reader would have
been shown yet another number.

A length target is only meaningful if the thing setting it and the thing
enforcing it are counting the same words. This module is that definition:
every text field a reader actually sees.

It also holds the section list, the section caps and the word band, for the
same reason. The prompt (digest.py), the gate (run.py), the README table
(update_readme.py) and the weekly (weekly.py) all read them from here, so a
section cannot exist in one and be missing from another.

SCHEMA (the regional brief, December 2026): "how do the media and governments
of Taiwan, India and Southeast Asia look at what China is doing".

The three strands, all local (restated Dec 4 2026): REPORTING (the press
lists), ANALYSIS (`editorials`, rendered as "Local analysis") and GOVERNMENT
WORDS (the government lists). A top story also carries `coverage`: up to four
one-line entries showing how a government or outlet in the region reported it.
"""

# The six regional lists. Every item in them has the same shape:
# {headline, body_text, source, url, kicker, country, lang, original_headline}.
GOVERNMENT_SECTIONS = ("taiwan_government", "india_government", "sea_government")
PRESS_SECTIONS = ("taiwan_press", "india_press", "sea_press", "sea_party", "sea_business")
# `sea_business` (Dec 8 2026): the Business perspective, a press article about a
# country's chambers, federations, investors or company groups on China. Same
# item shape as the other regional lists; the renderer files it by country.
# `sea_party` (Dec 8 2026): the Party perspective, a press article about a
# country's political parties on China or their exchanges with the CPC.
REGION_SECTIONS = (
    "taiwan_government", "taiwan_press",
    "india_government", "india_press",
    "sea_government", "sea_party", "sea_press", "sea_business",
)

# section -> the collector's `region` tag for the articles that belong in it.
SECTION_REGION = {
    "taiwan_government": "taiwan", "taiwan_press": "taiwan",
    "india_government": "india", "india_press": "india",
    "sea_government": "sea", "sea_press": "sea", "sea_party": "sea", "sea_business": "sea",
}

# Every section rendered as a list of items, in reading order.
ITEM_SECTIONS = (
    "top_stories",
    "taiwan_government", "taiwan_press",
    "india_government", "india_press",
    "sea_government", "sea_party", "sea_press", "sea_business",
    "cn_investment",
    "editorials", "official_line", "prc_visits", "calendar_watch",
)

# (minimum, maximum) items. The minimums are the only thing that forces a
# regeneration, so they are low on purpose: a quiet day in New Delhi must not
# cost a second model call or block the send. The maximums are sliced in code.
SECTION_CAPS = {
    # Minimum 2 since Dec 10 2026: with repeat leads cut, a quiet day can have
    # two new actions, and a third forced by the minimum cost a $0.70 rewrite
    # in the Dec 10 test send.
    "top_stories":       (2, 5),
    "morning_memo":      (3, 3),
    # Dec 8 2026: ASEAN only. Taiwan and India stay in the schema, with no
    # minimum, but collect.ACTIVE_REGIONS stops their feeds and digest.py sends
    # no request for them, so their lists stay empty.
    "taiwan_government": (0, 4),
    # Taiwan and India press were 6 until the byte budget was worked out (Dec 4
    # 2026): about 21 KB of fixed chrome, 1.1 KB a regional item, 0.75 KB a
    # coverage row. At 5 and 5 a normal full issue lands near 85 KB of Gmail's
    # 102 KB; an issue at every cap does not fit and run._trim_to_bytes cuts it.
    "taiwan_press":      (0, 5),
    "india_government":  (0, 4),
    "india_press":       (0, 5),
    # Southeast Asia is ten-plus countries, so its lists are the longest.
    "sea_government":    (0, 10),
    "sea_press":         (2, 16),
    "sea_party":         (0, 6),
    "sea_business":      (0, 6),
    # Chinese investment announced in the region (Dec 10 2026): investor,
    # project, amount, sector, status. Its own card, after Visits.
    "cn_investment":     (0, 6),
    # `editorials` is the Local Analysis section: a paper's editorial, a signed
    # column or a regional think tank's paper. The key name did not change.
    "editorials":        (0, 8),
    "official_line":     (1, 5),
    # Official travel in both directions: PRC officials in India or Southeast
    # Asia ("to_region") and regional leaders, and Taiwan's opposition and
    # local politicians, in China ("to_china"). A tracker, carried forward by
    # run.py from visits_tracker.json until the visit ends. Only `detail` is
    # counted as words. There is no wire section (`also_today` was dropped on
    # Dec 4 2026).
    "prc_visits":        (0, 8),
    "calendar_watch":    (0, 5),
}

# top_stories[i].coverage: (minimum, maximum) entries per story. Not a section
# of its own, so it is not in SECTION_CAPS (nothing may regenerate over it).
COVERAGE_CAP = (0, 4)
COVERAGE_PLACES_SEA = ("Philippines", "Vietnam", "Indonesia", "Malaysia", "Singapore",
                       "Thailand", "Cambodia", "Myanmar", "Laos", "Brunei", "Timor-Leste",
                       "ASEAN")
COVERAGE_KINDS = ("government", "press", "editorial")
ANALYSIS_KINDS = ("editorial", "column", "think tank")

# The word band. 2,200 to 3,400 is the target the prompt states (raised from
# 2,000 to 3,000 on Dec 4 2026 when the Southeast Asia lists grew to 8 and 14). The blocking
# floor is 1,200, down from 1,600, until the new regional feeds have a week of
# history: nobody yet knows what a normal day of Taiwanese, Indian and
# Southeast Asian coverage of China yields, and a floor set from the old
# US-China corpus would block sends for a thin feed day rather than a bad
# brief. Raise it once a week of metrics.jsonl shows the real distribution.
WORD_FLOOR_CRITICAL = 1200
WORD_TARGET_LOW = 2200
WORD_PROMPT_HIGH = 3400

# Item-level fields that carry English prose the reader reads.
#
# NOT counted, deliberately: original_headline, original_quote and original_zh.
# They hold the source's own words in its own script (Chinese, Hindi, Thai,
# Vietnamese and so on). The 2,000-3,000 band is a measure of English reading
# time; a Chinese sentence is one whitespace-delimited "word" and a Thai one
# has no spaces at all, so counting them would add noise, not length. Their
# cost is real in BYTES (three per CJK character), and that is what
# run.check_email_size measures.
TEXT_FIELDS = (
    "headline", "body", "body_text", "so_what", "src_line", "kicker",
    "quote", "statement", "context", "topic", "speaker", "role", "detail",
)

# A coverage entry's one prose field. Its original_headline is not counted,
# for the reason given above.
COVERAGE_TEXT_FIELDS = ("line",)

# Top-level prose.
SCALAR_FIELDS = ("re_line",)


def _w(value) -> int:
    return len(str(value).split()) if value else 0


def count_words(digest: dict) -> int:
    """Words the reader sees. The single definition used by the prompt target,
    the validator gate and the rendered header."""
    if not isinstance(digest, dict):
        return 0
    words = 0

    for field in SCALAR_FIELDS:
        words += _w(digest.get(field))

    for item in (digest.get("morning_memo") or []):
        if isinstance(item, str):
            words += _w(item)
        elif isinstance(item, dict):
            words += sum(_w(v) for v in item.values() if isinstance(v, str))

    for section in ITEM_SECTIONS:
        for item in (digest.get(section) or []):
            if not isinstance(item, dict):
                words += _w(item)
                continue
            for field in TEXT_FIELDS:
                val = item.get(field)
                if isinstance(val, list):
                    words += sum(_w(v) for v in val)
                else:
                    words += _w(val)
            if section == "top_stories":
                for entry in (item.get("coverage") or []):
                    if isinstance(entry, dict):
                        for field in COVERAGE_TEXT_FIELDS:
                            words += _w(entry.get(field))

    ks = digest.get("key_stat")
    if isinstance(ks, dict):
        for field in ("label", "context"):
            words += _w(ks.get(field))

    return words


if __name__ == "__main__":
    d = {
        "re_line": "one two three",                                   # 3
        "morning_memo": ["a b", "c d", "e f"],                        # 6
        "top_stories": [{"headline": "g h", "body": "i j k"}],        # 5
        "official_line": [{"statement": "l m", "context": "n",
                           "original_zh": "不 计 入"}],                # 3
        "key_stat": {"label": "q", "context": "r"},                   # 2
        "sea_press": [{"headline": "s t", "body_text": "u",
                       "original_headline": "không tính"}],           # 3
    }
    assert count_words(d) == 22, count_words(d)
    assert count_words({}) == 0
    assert count_words(None) == 0
    # A list-valued field must be counted item by item, not stringified.
    assert count_words({"editorials": [{"headline": ["a b", "c"], "quote": "d"}]}) == 4
    # A coverage line counts; its original headline and its source do not.
    assert count_words({"top_stories": [{"headline": "a", "coverage": [
        {"line": "b c d", "original_headline": "không tính", "source": "x y"}]}]}) == 4
    # coverage is counted on top stories only.
    assert count_words({"sea_press": [{"headline": "a", "coverage": [{"line": "b c"}]}]}) == 1
    assert set(REGION_SECTIONS) == set(GOVERNMENT_SECTIONS) | set(PRESS_SECTIONS)
    assert all(s in SECTION_CAPS for s in ITEM_SECTIONS)
    print("wordcount.py self-test passed")
