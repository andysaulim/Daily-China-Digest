"""
China Daily Brief: Collector

The brief asks one question: how do the media and governments of India,
Southeast Asia and Taiwan look at what China is doing. So the bulk of
collection is those three regions, in their own languages, each split into
government (a ministry's or agency's own site or its own words) and press.
PRC primary sources stay because "What Beijing Said" quotes them, and a small
set of international wires stays as context.

Every collected article carries: region, kind, country, lang, state_linked.
An article from an opinion page or a regional think tank also carries
editorial and analysis_kind; one from an official-travel search carries visit.

A feed is a list of candidate URLs tried in order: the publisher's own RSS
first, a Google News search last (pattern from the Korea brief). The first
candidate that yields at least one recent, China-related item wins.
"""

import feedparser
import requests
import json
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from urllib.parse import quote_plus


# ─────────────────────────────────────────────────────────────────────────────
# FEED CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

def _gnews(query: str) -> str:
    """Google News RSS search, US English edition. `query` is already URL-encoded."""
    return f"https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"


def _gnews_zh(query: str) -> str:
    """Google News RSS search, Simplified Chinese edition, for PRC-language
    primary sources. `query` is already URL-encoded."""
    return f"https://news.google.com/rss/search?q={query}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"


# Google News editions: (hl, gl, ceid). A vernacular search belongs in the
# edition of its language, which is where those papers are indexed.
# Editions marked "unconfirmed" could not be checked from the build container.
# Google answers an unknown edition from its default index rather than with an
# error, so a wrong guess degrades the search, it does not break the feed; the
# feed-health ledger will show it.
_EDITIONS = {
    "en-US": ("en-US", "US", "US:en"),
    "en-IN": ("en-IN", "IN", "IN:en"),
    "en-SG": ("en-SG", "SG", "SG:en"),
    "en-PH": ("en-PH", "PH", "PH:en"),
    "en-MY": ("en-MY", "MY", "MY:en"),
    "zh-TW": ("zh-TW", "TW", "TW:zh-Hant"),
    "zh-CN": ("zh-CN", "CN", "CN:zh-Hans"),
    "hi-IN": ("hi", "IN", "IN:hi"),
    "ta-IN": ("ta", "IN", "IN:ta"),
    "bn-IN": ("bn", "IN", "IN:bn"),
    "te-IN": ("te", "IN", "IN:te"),
    "mr-IN": ("mr", "IN", "IN:mr"),
    "ml-IN": ("ml", "IN", "IN:ml"),
    "kn-IN": ("kn", "IN", "IN:kn"),        # unconfirmed edition
    "gu-IN": ("gu", "IN", "IN:gu"),        # unconfirmed edition
    "pa-IN": ("pa", "IN", "IN:pa"),        # unconfirmed edition
    "vi-VN": ("vi", "VN", "VN:vi"),
    "id-ID": ("id", "ID", "ID:id"),
    "ms-MY": ("ms", "MY", "MY:ms"),        # unconfirmed edition
    "th-TH": ("th", "TH", "TH:th"),
    "fil-PH": ("fil", "PH", "PH:fil"),     # unconfirmed edition
    "pt-PT": ("pt-PT", "PT", "PT:pt-150"),
}


def _gn(query: str, edition: str = "en-US") -> str:
    """Google News RSS search from a PLAIN-TEXT query, in a named edition.

    Write a site: limit after a parenthesised OR group, `(中國 OR 兩岸) site:udn.com`.
    Written flat, `A OR B site:x` binds the site to B alone and results come
    back from anywhere (the Korea brief's "CRS Korea" delivered PM News Nigeria).
    """
    hl, gl, ceid = _EDITIONS[edition]
    return f"https://news.google.com/rss/search?q={quote_plus(query)}&hl={hl}&gl={gl}&ceid={ceid}"


def _windowed(query: str, days: int = 2, edition: str = "en-US") -> list:
    """A Google News search limited to the last `days`, then the same search unlimited.

    An unlimited search is ranked by relevance, not date, and returns at most a
    hundred items; for a phrase the press uses every week the hundred can be
    mostly last month's, and a 24-48h window then keeps none of them. `when:Nd`
    asks for the window itself. The plain search stays behind it in case the
    operator ever stops being honored.
    """
    return [_gn(f"{query} when:{days}d", edition), _gn(query, edition)]


def _native(native_url: str, gnews_query: str, edition: str = "en-US",
            also: tuple | list = ()) -> list:
    """A feed defined as: try the outlet's own RSS, fall back to Google News.

    The fallback is what makes this safe to write for a URL nobody could
    verify. If the native path is wrong or the outlet moves it, that candidate
    returns nothing and the search still answers. Never put a search ahead of
    a native feed.
    """
    return [native_url, *also, *_windowed(gnews_query, 2, edition)]


# Cap per non-English feed so 150 vernacular feeds cannot crowd each other or
# the English press out of the prompt window; relevance ordering in digest.py
# does the rest. The name predates the vernacular feeds and is kept because
# the smoke test and SOURCES.md refer to it.
ZH_PER_SOURCE_CAP = 12
VERNACULAR_PER_SOURCE_CAP = ZH_PER_SOURCE_CAP


# The word(s) for China used in each language's search query. Parenthesised so
# a site: limit binds to the whole group.
_Q = {
    "EN":    "(China OR Chinese OR Beijing)",
    "ZH-TW": "(中國 OR 中共 OR 兩岸 OR 大陸)",
    "ZH":    "(中国 OR 中國 OR 北京)",
    "HI":    "(चीन OR चीनी OR बीजिंग)",
    "MR":    "(चीन OR चिनी)",
    "TA":    "(சீனா OR சீன)",
    "BN":    "(চীন OR চিন)",
    "TE":    "(చైనా OR చైనీస్)",
    "ML":    "(ചൈന OR ചൈനീസ്)",
    "KN":    "(ಚೀನಾ OR ಚೀನಿ)",
    "GU":    "(ચીન OR ચીની)",
    "PA":    "(ਚੀਨ OR ਚੀਨੀ)",
    "UR":    "(چین OR بیجنگ)",
    "OR":    "(ଚୀନ OR ଚୀନ୍)",
    "AS":    "(চীন OR বেইজিং)",
    "VI":    '("Trung Quốc" OR "Bắc Kinh" OR "Biển Đông")',
    "ID":    "(Tiongkok OR China OR Cina)",
    "MS":    '(China OR Beijing OR "Laut China Selatan")',
    "TH":    "(จีน OR ปักกิ่ง)",
    "TL":    '(Tsina OR China OR "West Philippine Sea")',
    "KM":    "(ចិន OR ប៉េកាំង)",
    "MY":    "(တရုတ် OR ပေကျင်း)",
    "LO":    "(ຈີນ OR ປັກກິ່ງ)",
    "PT":    "(China OR chinês OR chinesa OR Pequim)",
    "TET":   "(Xina OR China OR Pekin)",
}

# Which edition a language is searched in. Khmer, Burmese, Lao and Tetum have
# no Google News edition; their queries run in the US English edition, which
# still matches a vernacular term against a site: limit. Urdu, Odia and
# Assamese have none for India either: all four feeds in those languages
# returned nothing through "ur-IN", "or-IN" and "as-IN" on six runs to
# Dec 4 2026, so they run in the India English edition.
_LANG_EDITION = {
    "ZH-TW": "zh-TW", "ZH": "zh-CN", "HI": "hi-IN", "MR": "mr-IN", "TA": "ta-IN",
    "BN": "bn-IN", "TE": "te-IN", "ML": "ml-IN", "KN": "kn-IN", "GU": "gu-IN",
    "PA": "pa-IN", "UR": "en-IN", "OR": "en-IN", "AS": "en-IN", "VI": "vi-VN",
    "ID": "id-ID", "MS": "ms-MY", "TH": "th-TH", "TL": "fil-PH",
    "KM": "en-US", "MY": "en-US", "LO": "en-US", "TET": "en-US", "PT": "pt-PT",
}
_EN_EDITION = {"India": "en-IN", "Philippines": "en-PH", "Singapore": "en-SG",
               "Malaysia": "en-MY"}


def _edition(country: str, lang: str) -> str:
    if lang == "EN":
        return _EN_EDITION.get(country, "en-US")
    return _LANG_EDITION[lang]


# Search URLs that find REPORTING about a government body rather than the
# body's own pages. An item that arrives through one is kind "government"
# (it carries the ministry's words) but is flagged relayed, never
# government_primary.
_RELAY_URLS: set[str] = set()

# Searches whose query is limited to the outlets of one country or region
# (relay searches and the host-side visit searches). An item that arrives
# through one is also checked against its publisher, see _publisher_ok.
_SITE_LIMITED_URLS: set[str] = set()

# A think-tank paper is not dated news: a commentary from Monday is still the
# institute's current view on Thursday. The published ledger keeps one from
# being quoted twice.
THINK_TANK_WINDOW_HOURS = 96
# A visit is announced days before it happens.
VISIT_WINDOW_HOURS = 72


def _press(country: str, lang: str, domain: str, native: str | None = None, *,
           q: str | None = None, gate: str = "china", state_linked: bool = False,
           editorial: bool = False, analysis_kind: str | None = None,
           alt: tuple | list = (), days: int = 2) -> dict:
    """A newspaper, broadcaster or agency.

    `domain` is the site: limit of the Google News fallback (a path is allowed).
    `native` is the outlet's own RSS, tried first. `q` replaces the language's
    default China query. `gate`: "china" filters a general feed down to
    China-related items in the feed's own language; "none" is for a feed that
    is about China by construction. `alt` lists other hosts the outlet is
    indexed under, searched after `domain`.

    A feed in a language other than English ends with the same search in the
    country's English edition. Google News has no Urdu, Odia or Assamese
    edition for India, and the Kannada one returned nothing for either Kannada
    paper on Dec 4 2026; an edition that does not exist answers with nothing
    rather than an error, so the second edition is what catches it.
    """
    china = q or _Q[lang]
    query = f"{china} site:{domain}"
    ed = _edition(country, lang)
    cands = ([native] if native else []) + _windowed(query, days, ed)
    for other in alt:
        cands.append(_gn(f"{china} site:{other} when:{days}d", ed))
    if lang != "EN":
        en_ed = _EN_EDITION.get(country, "en-US")
        if en_ed != ed:
            cands.append(_gn(f"{query} when:{days}d", en_ed))
    return {"candidates": cands, "country": country, "lang": lang, "gate": gate,
            "state_linked": state_linked, "editorial": editorial,
            "analysis_kind": analysis_kind, "visit": False, "domain": domain}


def _analysis(country: str, lang: str, domain: str, native: str | None = None, *,
              kind: str, **kw) -> dict:
    """A feed for the Local analysis section: `editorial` (the paper's own
    unsigned leader), `column` (signed opinion) or `think tank` (an institute
    based in the region). Always tagged editorial, so it never lands in a
    press list, and always gated to China in the feed's own language unless
    the outlet is about China by construction."""
    if kind not in ("editorial", "column", "think tank"):
        raise ValueError(f"unknown analysis kind: {kind}")
    return _press(country, lang, domain, native, editorial=True, analysis_kind=kind,
                  days=4 if kind == "think tank" else 2, **kw)


def _gov(country: str, lang: str, domain: str | tuple | None, relay: str | None = None,
         native: str | None = None, *, gate: str = "china", fulltext: bool = False,
         visit: bool = False, also: tuple | list = ()) -> dict:
    """A ministry, cabinet office, presidency, parliament or military, speaking.

    kind "government" means the body's OWN words: its own site, or a relay
    search held to its own statements. A state news agency or a newspaper that
    a ministry publishes is NOT one: it reports, it selects, and it runs wire
    copy, so it is registered with _press(..., state_linked=True). The Dec 4
    2026 test issue printed the Vietnamese foreign ministry's newspaper as
    "Government" and the Lao news agency as "Government of Laos".
    STATE_MEDIA_HOSTS is the list the registry refuses here.

    Two things are fetched and merged. First its own pages: its RSS (if one is
    known), else a site: search of its own domain(s). Then how the press of
    that country reports it by name (`relay`): the relay query is completed
    when the registry is built, with a site: limit drawn from the country's
    own press feeds, so an outlet from outside the region cannot be filed as
    that government.

    A relay query is written in a fixed order: the group that names the
    ministry or the minister FIRST, then the group that names China, then any
    qualifier. `(MEA OR Jaishankar) (China OR Chinese)`. A bare country name
    may stand anywhere. The registry refuses a relay with no China group, and
    a relayed headline is kept only when it carries a China term AND one of
    the first group's terms (see _gov_item_ok): Google matches a query against
    the whole page, so on Dec 4 2026 the Hindi MEA relay returned an airline
    story and the Thai MFA relay a digital-skills fund. `also` lists headline
    shorthand for the same body that is matched but not searched ("India
    rejects", "New Delhi").

    `fulltext` marks a ministry whose own headlines rarely name China
    ("Transcript of Weekly Media Briefing", "Joint Statement"). It no longer
    lets every result of the site search through: an own-page headline is
    kept when it names China, a briefing or a summit (see _gov_item_ok).
    """
    ed = _edition(country, lang)
    cands: list[str] = [native] if native else []
    site_urls: list[str] = []
    if domain:
        domains = (domain,) if isinstance(domain, str) else tuple(domain)
        limit = (f"site:{domains[0]}" if len(domains) == 1
                 else "(" + " OR ".join(f"site:{d}" for d in domains) + ")")
        site_q = limit if gate == "none" else f"{_Q[lang]} {limit}"
        site_urls = _windowed(site_q, 3, ed)
        cands += site_urls
        domain = domains[0]
    else:
        domains = ()
    return {"candidates": cands, "country": country, "lang": lang,
            "gate": "visit" if visit else gate,
            "state_linked": False, "editorial": False, "analysis_kind": None,
            "visit": visit, "domain": domain, "domains": domains, "relay": relay,
            "relay_also": tuple(also),
            "fulltext": fulltext, "site_urls": tuple(site_urls)}


def _topic(country: str, lang: str, *queries: str, sites: tuple | list | None = None) -> dict:
    """A press search by SUBJECT rather than by outlet, limited to the
    country's own papers (the same site: limit as a relay search). A paper's
    own feed asks Google for "China" and takes the hundred most relevant
    results, which on most days are world news about China; these ask for the
    things that country's press reports about China and itself (for India: the
    border, the Brahmaputra, the trade deficit, export curbs, visas). Kind
    "press"; a headline is kept only when it carries a China term."""
    return {"candidates": [], "country": country, "lang": lang, "gate": "china",
            "state_linked": False, "editorial": False, "analysis_kind": None,
            "visit": False, "domain": None, "topic": True,
            "site_queries": list(queries), "sites": list(sites) if sites else None}


def _visit(country: str, lang: str, *queries: str, sites: tuple | list | None = None) -> dict:
    """A host-side search for official travel between China and one country,
    in that country's own press. The queries are completed when the registry
    is built (site: limit from the country's press feeds). Gated to
    visit-related headlines so it cannot flood a press list."""
    return {"candidates": [], "country": country, "lang": lang, "gate": "visit",
            "state_linked": False, "editorial": False, "analysis_kind": None,
            "visit": True, "domain": None, "site_queries": list(queries),
            "sites": list(sites) if sites else None}


def _prc(lang: str, candidates, *, state_media: bool = False, visit: bool = False) -> dict:
    """A PRC primary source. Never gated: the ministry or the party paper IS the subject.
    A visit feed is the exception: it keeps only travel announcements."""
    cands = [candidates] if isinstance(candidates, str) else list(candidates)
    return {"candidates": cands, "country": "China", "lang": lang,
            "gate": "visit" if visit else "none",
            "state_linked": state_media, "editorial": False, "analysis_kind": None,
            "visit": visit, "domain": None}


def _wire(candidates) -> dict:
    cands = [candidates] if isinstance(candidates, str) else list(candidates)
    return {"candidates": cands, "country": "China", "lang": "EN", "gate": "china",
            "state_linked": False, "editorial": False, "analysis_kind": None,
            "visit": False, "domain": None}


# ═════════════════════════════════════════════════════════════════════════════
# TAIWAN
# ═════════════════════════════════════════════════════════════════════════════

# The gov.tw site: searches are the one government block already proven: the
# old "Taiwan MND", "Taiwan MAC", "Taiwan MOFA" and "Taiwan Presidential" feeds
# returned 33 to 100 entries a run through 2026-12-03.
TAIWAN_GOV_FEEDS = {
    "陸委會 MAC":                  _gov("Taiwan", "ZH-TW", "mac.gov.tw", "陸委會 (中共 OR 中國 OR 大陸 OR 兩岸)", gate="none"),
    "Taiwan MAC":                  _gov("Taiwan", "EN", "mac.gov.tw", '"Mainland Affairs Council"', gate="none"),
    "外交部 Taiwan MOFA (ZH)":     _gov("Taiwan", "ZH-TW", "mofa.gov.tw",
                                        "(外交部 OR 林佳龍 OR 外交部發言人 OR 外長) (中國 OR 中共 OR 北京 OR 中方)"),
    "Taiwan MOFA":                 _gov("Taiwan", "EN", "mofa.gov.tw",
                                        '(MOFA OR "foreign ministry" OR "Ministry of Foreign Affairs" OR "Lin Chia-lung") Taiwan (China OR Chinese OR Beijing)',
                                        fulltext=True),
    "國防部 Taiwan MND (ZH)":      _gov("Taiwan", "ZH-TW", "mnd.gov.tw",
                                        "(國防部 OR 顧立雄 OR 國軍 OR 防長) (共機 OR 共艦 OR 共軍 OR 解放軍 OR 中共 OR 中國)"),
    "Taiwan MND":                  _gov("Taiwan", "EN", "mnd.gov.tw",
                                        '("Ministry of National Defense" OR MND OR "defense ministry" OR "Wellington Koo") Taiwan (PLA OR Chinese OR China)',
                                        fulltext=True),
    "總統府 Presidential Office":  _gov("Taiwan", "ZH-TW", "president.gov.tw",
                                        "(總統府 OR 賴清德 OR 賴總統 OR 蕭美琴) (中國 OR 中共 OR 兩岸 OR 北京)"),
    "Taiwan Presidential":         _gov("Taiwan", "EN", "president.gov.tw",
                                        '("Presidential Office" OR "President Lai" OR "Lai Ching-te" OR "Hsiao Bi-khim") (China OR Chinese OR Beijing)'),
    "海巡署 Coast Guard Administration": _gov("Taiwan", "ZH-TW", "cga.gov.tw",
                                        "(海巡署 OR 海巡) (中國海警 OR 海警船 OR 陸船 OR 中國漁船 OR 中國籍 OR 中共)"),
    "Taiwan Coast Guard":          _gov("Taiwan", "EN", None,
                                        '("Coast Guard Administration" OR CGA OR "coast guard") Taiwan (China OR Chinese)'),
    "行政院 Executive Yuan":       _gov("Taiwan", "ZH-TW", "ey.gov.tw",
                                        "(行政院 OR 政院 OR 卓榮泰 OR 閣揆) (中國 OR 中共 OR 兩岸 OR 陸資)"),
    "國安局 National Security Bureau": _gov("Taiwan", "ZH-TW", "nsb.gov.tw",
                                        "(國安局 OR 國安局長 OR 國安會 OR 吳釗燮) (中共 OR 中國)"),
    "海基會 SEF":                  _gov("Taiwan", "ZH-TW", "sef.org.tw", "海基會 (中國 OR 大陸 OR 兩岸)", gate="none"),
    "經濟部 MOEA":                 _gov("Taiwan", "ZH-TW", "moea.gov.tw",
                                        "(經濟部 OR 經長 OR 投審司 OR 貿易署) (中國 OR 陸資 OR 中資 OR 中共)"),
    "調查局 MJIB":                 _gov("Taiwan", "ZH-TW", "mjib.gov.tw",
                                        "(調查局 OR 調查官 OR 檢調) (中共 OR 共諜 OR 中國)"),
    "立法院 Legislative Yuan":     _gov("Taiwan", "ZH-TW", "ly.gov.tw",
                                        "(立法院 OR 立院 OR 質詢 OR 修法) (中國 OR 中共 OR 兩岸)"),
    # "Taiwan Today (MOFA)" was here until round 3: it is a news site the
    # foreign ministry publishes, not the ministry speaking. See TAIWAN_PRESS_FEEDS.
    # One English search for Taipei's official voice across its ministries,
    # limited like every relay to Taiwan's own English press.
    "Taiwan Officials (MAC/MOFA/MND)": _gov("Taiwan", "EN", None,
        '("Mainland Affairs Council" OR MAC OR "Presidential Office" OR "National Security Bureau" OR Cabinet) Taiwan (China OR Chinese OR PLA OR Beijing)'),
    # Official travel: what the Mainland Affairs Council says about trips to
    # the mainland by parties, mayors and legislators (visit: True).
    "陸委會 赴陸交流":             _gov("Taiwan", "ZH-TW", "mac.gov.tw",
        "陸委會 (赴陸 OR 登陸 OR 訪中 OR 訪陸 OR 雙城論壇 OR 海峽論壇 OR 交流團 OR 參訪團)", visit=True),
}

TAIWAN_PRESS_FEEDS = {
    # English
    "Taipei Times":                _press("Taiwan", "EN", "taipeitimes.com",
                                          "https://www.taipeitimes.com/xml/index.rss"),
    "Focus Taiwan":                _press("Taiwan", "EN", "focustaiwan.tw",
                                          "https://feeds.feedburner.com/rsscna/engnews/"),  # unverified
    "Taiwan News":                 _press("Taiwan", "EN", "taiwannews.com.tw"),
    # RTI moved its English news from en.rti.org.tw/news/view to
    # rti.org.tw/en/news (seen by search, Dec 4 2026); the old host returned
    # nothing on six runs.
    "RTI English":                 _press("Taiwan", "EN", "rti.org.tw/en", alt=("en.rti.org.tw",)),
    "TaiwanPlus":                  _press("Taiwan", "EN", "taiwanplus.com"),
    # state_linked basis: a news site published by Taiwan's Ministry of Foreign
    # Affairs (the state here is Taiwan). Was kind "government" until round 3.
    "Taiwan Today":                _press("Taiwan", "EN", "taiwantoday.tw", state_linked=True),
    # Traditional Chinese
    "中央社 CNA":                  _press("Taiwan", "ZH-TW", "cna.com.tw",
                                          "https://feeds.feedburner.com/rsscna/mainland"),  # unverified
    "中央社 CNA 政治":             _press("Taiwan", "ZH-TW", "cna.com.tw/news/aipl",
                                          "https://feeds.feedburner.com/rsscna/politics"),  # unverified
    "自由時報 Liberty Times":      _press("Taiwan", "ZH-TW", "ltn.com.tw",
                                          "https://news.ltn.com.tw/rss/politics.xml"),  # unverified
    "自由時報 Liberty Times 國際": _press("Taiwan", "ZH-TW", "news.ltn.com.tw/news/world",
                                          "https://news.ltn.com.tw/rss/world.xml"),  # unverified
    "聯合報 United Daily News":    _press("Taiwan", "ZH-TW", "udn.com",
                                          "https://udn.com/rssfeed/news/2/6640?ch=news"),  # unverified
    # state_linked basis (China Times, Commercial Times, CTi): all three belong to
    # Want Want China Times Media Group. Want Want's annual reports record PRC
    # government subsidies, and the Financial Times reported in 2019 that China
    # Times and CTi editors took daily calls from the Taiwan Affairs Office. The
    # state in question is the PRC, not Taiwan. Tagged on Andy's decision, Dec 4 2026.
    "中國時報 China Times":        _press("Taiwan", "ZH-TW", "chinatimes.com",  # native RSS dropped: realtimenews-chinese.xml 404 on Dec 4 2026, no replacement found; Google News search only
                                          state_linked=True),
    "經濟日報 Economic Daily News": _press("Taiwan", "ZH-TW", "money.udn.com"),
    "工商時報 Commercial Times":   _press("Taiwan", "ZH-TW", "ctee.com.tw", state_linked=True),
    "ETtoday 新聞雲":              _press("Taiwan", "ZH-TW", "ettoday.net",
                                          "https://feeds.feedburner.com/ettoday/china"),  # unverified
    "風傳媒 Storm Media":          _press("Taiwan", "ZH-TW", "storm.mg"),
    "上報 UP Media":               _press("Taiwan", "ZH-TW", "upmedia.mg"),
    "新頭殼 Newtalk":              _press("Taiwan", "ZH-TW", "newtalk.tw"),  # native RSS dropped: /rss/news/all 404 on Dec 4 2026, no replacement found; Google News search only
    "鏡週刊 Mirror Media":         _press("Taiwan", "ZH-TW", "mirrormedia.mg"),
    "公視新聞 PTS":                _press("Taiwan", "ZH-TW", "news.pts.org.tw",
                                          "https://news.pts.org.tw/xml/newsfeed.xml"),  # unverified
    "中央廣播電臺 RTI":            _press("Taiwan", "ZH-TW", "rti.org.tw"),
    "TVBS 新聞":                   _press("Taiwan", "ZH-TW", "news.tvbs.com.tw"),
    "三立新聞 SETN":               _press("Taiwan", "ZH-TW", "setn.com"),
    "民視新聞 FTV":                _press("Taiwan", "ZH-TW", "ftvnews.com.tw"),
    "中天新聞 CTi":                _press("Taiwan", "ZH-TW", "ctinews.com", state_linked=True),
    "天下雜誌 CommonWealth":       _press("Taiwan", "ZH-TW", "cw.com.tw"),
    "關鍵評論網 The News Lens":    _press("Taiwan", "ZH-TW", "thenewslens.com"),
}


# ═════════════════════════════════════════════════════════════════════════════
# INDIA
# ═════════════════════════════════════════════════════════════════════════════

INDIA_GOV_FEEDS = {
    # mea.gov.in headlines seldom name China ("Transcript of Weekly Media
    # Briefing by the Official Spokesperson", "Joint Statement"), so a briefing
    # or summit headline from its own site passes without the word (fulltext).
    "India MEA":                   _gov("India", "EN", "mea.gov.in",
                                        '(MEA OR "Ministry of External Affairs" OR "external affairs ministry" OR Jaishankar OR Jaiswal OR Misri) (China OR Chinese OR Beijing)',
                                        fulltext=True,
                                        also=("India says", "India rejects", "India slams", "India protests",
                                              "India lodges", "India objects", "New Delhi", "EAM")),
    "India MEA Briefings":         _gov("India", "EN", None,
                                        '("MEA briefing" OR "MEA spokesperson" OR "weekly briefing" OR "official spokesperson" OR "foreign secretary") (China OR Chinese OR LAC OR Arunachal)'),
    "विदेश मंत्रालय MEA (Hindi)":  _gov("India", "HI", "mea.gov.in",
                                        '("विदेश मंत्रालय" OR "विदेश मंत्री" OR जयशंकर OR जायसवाल OR "विदेश सचिव") (चीन OR चीनी OR बीजिंग)',
                                        also=("भारत ने कहा", "भारत ने जताई", "भारत का जवाब", "भारत ने खारिज")),
    # A summit, a leaders' meeting or a visit, as the Indian press reports the
    # government's account of it. The day Xi Jinping was received at a BRICS
    # summit in India the brief carried one line.
    "India-China summits and talks": _gov("India", "EN", None,
                                        '(Modi OR Jaishankar OR Doval OR Misri OR "foreign secretary" OR "Rajnath Singh") (Xi OR "Wang Yi" OR "Chinese counterpart" OR China) (talks OR meeting OR summit OR BRICS OR SCO)'),
    "India-China border mechanisms": _gov("India", "EN", None,
                                        '("Special Representatives" OR WMCC OR "Corps Commander" OR disengagement OR "boundary question" OR "border talks") India (China OR LAC)'),
    "भारत-चीन वार्ता (Hindi)":     _gov("India", "HI", None,
                                        '(मोदी OR जयशंकर OR डोभाल OR राजनाथ OR "विदेश सचिव") (जिनपिंग OR "वांग यी" OR चीन) (वार्ता OR बैठक OR मुलाकात OR "शिखर सम्मेलन")'),
    "India MoD":                   _gov("India", "EN", "mod.gov.in",
                                        '("Ministry of Defence" OR "Defence Ministry" OR "Defence Minister" OR "Rajnath Singh" OR "Defence Secretary") (China OR Chinese OR LAC OR PLA)'),
    "रक्षा मंत्रालय MoD (Hindi)":  _gov("India", "HI", None,
                                        '("रक्षा मंत्रालय" OR "रक्षा मंत्री" OR राजनाथ OR "सेना प्रमुख" OR "थल सेना") (चीन OR चीनी OR एलएसी)'),
    # The Press Information Bureau carries every ministry's releases, so its
    # RSS is mostly not about China: a native item is kept only when its
    # title or summary names China (see _gov_item_ok).
    "PIB":                         _gov("India", "EN", "pib.gov.in",
                                        '(PIB OR "Press Information Bureau" OR "Union Minister" OR "Union Cabinet" OR "government statement") (China OR Chinese)',
                                        "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3"),  # unverified
    "PIB हिंदी":                   _gov("India", "HI", "pib.gov.in",
                                        '(पीआईबी OR "केंद्रीय मंत्री" OR "केंद्र सरकार" OR कैबिनेट OR मंत्रालय) (चीन OR चीनी)',
                                        "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=2&Regid=3"),  # unverified
    "Indian Parliament (Lok Sabha / Rajya Sabha)": _gov("India", "EN", "sansad.in",
                                        '("Lok Sabha" OR "Rajya Sabha" OR Parliament OR "parliamentary panel" OR "standing committee") (China OR Chinese OR LAC) (reply OR question OR statement OR minister OR report)'),
    "संसद: लोकसभा / राज्यसभा (Hindi)": _gov("India", "HI", None,
                                        '(लोकसभा OR राज्यसभा OR संसद OR "संसदीय समिति") (चीन OR चीनी OR एलएसी) (सवाल OR जवाब OR बयान OR मंत्री)'),
    "India Commerce Ministry / DGTR": _gov("India", "EN", ("dgtr.gov.in", "commerce.gov.in", "dgft.gov.in"),
                                        '(DGTR OR DGFT OR DPIIT OR "Commerce Ministry" OR "Commerce Minister" OR "anti-dumping duty" OR "Press Note 3") (China OR Chinese)',
                                        fulltext=True),
    "India trade measures on Chinese goods": _gov("India", "EN", None,
                                        '("anti-dumping" OR "safeguard duty" OR "countervailing duty" OR DGFT OR "import curbs" OR "quality control order" OR "FDI rules") (China OR Chinese)'),
    "India MHA / MeitY / NSA":     _gov("India", "EN", None,
                                        '("Home Ministry" OR MHA OR MeitY OR "IT Ministry" OR "National Security Adviser" OR Doval OR "Enforcement Directorate" OR "Finance Ministry") (China OR Chinese)'),
    "Indian Army / Navy":          _gov("India", "EN", None,
                                        '("Indian Army" OR "Indian Navy" OR "Army chief" OR "Navy chief" OR "IAF chief" OR "Chief of Defence Staff" OR CDS) (China OR Chinese OR PLA OR LAC)'),
    "India PMO":                   _gov("India", "EN", "pmindia.gov.in",
                                        '("PM Modi" OR "Prime Minister Modi" OR "Narendra Modi" OR PMO) (China OR Xi OR Chinese)',
                                        fulltext=True),
    "Embassy of India, Beijing":   _gov("India", "EN", "eoibeijing.gov.in",
                                        '("Indian Embassy" OR "Indian ambassador" OR "Embassy of India") (Beijing OR China)', gate="none"),
    "India border states":         _gov("India", "EN", None,
                                        '("Chief Minister" OR "Lieutenant Governor" OR Governor OR "state government") (Arunachal OR Ladakh OR Sikkim) (China OR Chinese OR LAC OR Tibet)'),
}

INDIA_PRESS_FEEDS = {
    # English
    "The Hindu":                   _press("India", "EN", "thehindu.com",
                                          "https://www.thehindu.com/news/international/feeder/default.rss"),  # unverified
    # Its RSS answers the GitHub runner with 403; the search behind it is what
    # collects (100 entries on Dec 4 2026). The RSS stays first in case the
    # block is lifted.
    "Indian Express":              _press("India", "EN", "indianexpress.com",
                                          "https://indianexpress.com/section/world/feed/"),  # unverified
    "Hindustan Times":             _press("India", "EN", "hindustantimes.com",
                                          "https://www.hindustantimes.com/feeds/rss/world-news/rssfeed.xml"),  # unverified
    "Times of India":              _press("India", "EN", "timesofindia.indiatimes.com",
                                          "https://timesofindia.indiatimes.com/rssfeeds/296589292.cms"),  # unverified
    "The Print":                   _press("India", "EN", "theprint.in",
                                          "https://theprint.in/feed/"),  # unverified
    "The Wire":                    _press("India", "EN", "thewire.in",
                                          "https://thewire.in/rss"),  # unverified
    "Mint":                        _press("India", "EN", "livemint.com",
                                          "https://www.livemint.com/rss/news"),  # unverified
    "Economic Times":              _press("India", "EN", "economictimes.indiatimes.com",
                                          "https://economictimes.indiatimes.com/rssfeedsdefault.cms"),  # unverified
    "PTI":                         _press("India", "EN", "ptinews.com"),
    "ANI":                         _press("India", "EN", "aninews.in"),
    "NDTV":                        _press("India", "EN", "ndtv.com",
                                          "https://feeds.feedburner.com/ndtvnews-world-news"),  # unverified
    "India Today":                 _press("India", "EN", "indiatoday.in",
                                          "https://www.indiatoday.in/rss/1206577"),  # unverified
    "Deccan Herald":               _press("India", "EN", "deccanherald.com"),
    "Business Standard":           _press("India", "EN", "business-standard.com",
                                          "https://www.business-standard.com/rss/latest.rss"),  # unverified
    "Hindu BusinessLine":          _press("India", "EN", "thehindubusinessline.com",
                                          "https://www.thehindubusinessline.com/news/world/feeder/default.rss"),  # unverified
    "Financial Express":           _press("India", "EN", "financialexpress.com",
                                          "https://www.financialexpress.com/feed/"),  # unverified
    "Scroll":                      _press("India", "EN", "scroll.in",
                                          "https://feeds.feedburner.com/ScrollinArticles.rss"),  # unverified
    "Firstpost":                   _press("India", "EN", "firstpost.com",
                                          "https://www.firstpost.com/commonfeeds/v1/mfp/rss/world.xml"),  # unverified
    "News18":                      _press("India", "EN", "news18.com",
                                          "https://www.news18.com/rss/world.xml"),  # unverified
    "WION":                        _press("India", "EN", "wionews.com"),
    "The Telegraph India":         _press("India", "EN", "telegraphindia.com"),
    "The Tribune":                 _press("India", "EN", "tribuneindia.com"),
    "The Week":                    _press("India", "EN", "theweek.in"),
    # state_linked basis: Doordarshan's news service, run by the public
    # broadcaster Prasar Bharati under the Ministry of Information and Broadcasting.
    "DD News":                     _press("India", "EN", "ddnews.gov.in", state_linked=True),
    "StratNews Global":            _press("India", "EN", "stratnewsglobal.com",
                                          "https://stratnewsglobal.com/feed/"),  # unverified
    "Arunachal Times":             _press("India", "EN", "arunachaltimes.in",
                                          "https://arunachaltimes.in/index.php/feed/"),  # unverified
    "EastMojo":                    _press("India", "EN", "eastmojo.com",
                                          "https://www.eastmojo.com/feed/"),  # unverified
    "Assam Tribune":               _press("India", "EN", "assamtribune.com"),
    "New Indian Express":          _press("India", "EN", "newindianexpress.com"),
    "Deccan Chronicle":            _press("India", "EN", "deccanchronicle.com"),
    "The Statesman":               _press("India", "EN", "thestatesman.com"),
    "The Sentinel (Assam)":        _press("India", "EN", "sentinelassam.com"),
    # Hindi
    "दैनिक जागरण Dainik Jagran":   _press("India", "HI", "jagran.com",
                                          "http://rss.jagran.com/rss/news/national.xml"),  # unverified: from IPTC metawatch listing for Dainik Jagran (old world.xml 404 on Dec 4 2026), Dec 4 2026
    "दैनिक भास्कर Dainik Bhaskar": _press("India", "HI", "bhaskar.com"),
    "अमर उजाला Amar Ujala":        _press("India", "HI", "amarujala.com",
                                          "https://www.amarujala.com/rss/world-news.xml"),  # unverified
    "BBC हिंदी":                   _press("India", "HI", "bbc.com/hindi",
                                          "https://feeds.bbci.co.uk/hindi/rss.xml"),  # unverified
    "हिन्दुस्तान Hindustan":       _press("India", "HI", "livehindustan.com"),
    # rssfeedsdefault.cms answered 404 on Dec 4 2026 and was removed; the
    # search is now the first candidate (100 entries the same day).
    "नवभारत टाइम्स Navbharat Times": _press("India", "HI", "navbharattimes.indiatimes.com"),
    "आज तक Aaj Tak":               _press("India", "HI", "aajtak.in"),
    "NDTV इंडिया":                 _press("India", "HI", "ndtv.in",
                                          "https://feeds.feedburner.com/ndtvkhabar-latest"),  # unverified
    "जनसत्ता Jansatta":            _press("India", "HI", "jansatta.com",
                                          "https://www.jansatta.com/feed/"),  # unverified
    "पत्रिका Patrika":             _press("India", "HI", "patrika.com"),
    "DW हिन्दी":                   _press("India", "HI", "dw.com/hi",
                                          "https://rss.dw.com/rdf/rss-hin-all"),  # unverified
    # The /hindi path limit returned nothing on six runs although the pages
    # exist; the host alone, in the Hindi edition, is the second try.
    "ज़ी न्यूज़ Zee News Hindi":   _press("India", "HI", "zeenews.india.com/hindi", alt=("zeenews.india.com",)),  # unverified: no entry on 8 runs to Dec 4 2026
    "ABP न्यूज़":                  _press("India", "HI", "abplive.com"),
    "पंजाब केसरी Punjab Kesari":   _press("India", "HI", "punjabkesari.in"),
    "प्रभात खबर Prabhat Khabar":   _press("India", "HI", "prabhatkhabar.com"),
    "News18 हिंदी":                _press("India", "HI", "hindi.news18.com"),
    # Tamil
    "தினமலர் Dinamalar":           _press("India", "TA", "dinamalar.com"),
    "தினமணி Dinamani":             _press("India", "TA", "dinamani.com"),
    "இந்து தமிழ் திசை Hindu Tamil": _press("India", "TA", "hindutamil.in"),
    "தினத்தந்தி Daily Thanthi":    _press("India", "TA", "dailythanthi.com"),
    "விகடன் Vikatan":              _press("India", "TA", "vikatan.com"),
    "தினகரன் Dinakaran":           _press("India", "TA", "dinakaran.com"),
    "BBC தமிழ்":                   _press("India", "TA", "bbc.com/tamil",
                                          "https://feeds.bbci.co.uk/tamil/rss.xml"),  # unverified
    # Bengali
    "আনন্দবাজার পত্রিকা Anandabazar": _press("India", "BN", "anandabazar.com"),
    "এই সময় Ei Samay":            _press("India", "BN", "eisamay.com"),
    "সংবাদ প্রতিদিন Sangbad Pratidin": _press("India", "BN", "sangbadpratidin.in"),
    "বর্তমান Bartaman":            _press("India", "BN", "bartamanpatrika.com"),
    "BBC বাংলা":                   _press("India", "BN", "bbc.com/bengali",
                                          "https://feeds.bbci.co.uk/bengali/rss.xml"),  # unverified
    # Telugu
    "ఈనాడు Eenadu":                _press("India", "TE", "eenadu.net"),
    "సాక్షి Sakshi":               _press("India", "TE", "sakshi.com"),
    "ఆంధ్రజ్యోతి Andhra Jyothy":   _press("India", "TE", "andhrajyothy.com"),
    "BBC తెలుగు":                  _press("India", "TE", "bbc.com/telugu",
                                          "https://feeds.bbci.co.uk/telugu/rss.xml"),  # unverified
    # Marathi
    "लोकसत्ता Loksatta":           _press("India", "MR", "loksatta.com",
                                          "https://www.loksatta.com/feed/"),  # unverified
    "महाराष्ट्र टाइम्स Maharashtra Times": _press("India", "MR", "maharashtratimes.com"),
    "सकाळ Sakal":                  _press("India", "MR", "esakal.com"),
    "लोकमत Lokmat":                _press("India", "MR", "lokmat.com"),
    "BBC मराठी":                   _press("India", "MR", "bbc.com/marathi",
                                          "https://feeds.bbci.co.uk/marathi/rss.xml"),  # unverified
    # Malayalam
    "മാതൃഭൂമി Mathrubhumi":        _press("India", "ML", "mathrubhumi.com"),
    "മലയാള മനോരമ Manorama":        _press("India", "ML", "manoramaonline.com"),
    # The CPI(M)'s daily.
    "ദേശാഭിമാനി Deshabhimani":     _press("India", "ML", "deshabhimani.com"),
    "കേരള കൗമുദി Kerala Kaumudi":  _press("India", "ML", "keralakaumudi.com"),
    # Kannada. Both papers returned nothing through the Kannada edition on six
    # runs to Dec 4 2026; _press now repeats the search in the India English
    # edition.
    "ಪ್ರಜಾವಾಣಿ Prajavani":          _press("India", "KN", "prajavani.net"),  # unverified: no entry on 8 runs to Dec 4 2026
    "ವಿಜಯ ಕರ್ನಾಟಕ Vijay Karnataka": _press("India", "KN", "vijaykarnataka.com"),  # unverified: no entry on 8 runs to Dec 4 2026
    "ಉದಯವಾಣಿ Udayavani":           _press("India", "KN", "udayavani.com"),
    # Gujarati
    "દિવ્ય ભાસ્કર Divya Bhaskar":  _press("India", "GU", "divyabhaskar.co.in"),
    "ગુજરાત સમાચાર Gujarat Samachar": _press("India", "GU", "gujaratsamachar.com"),
    "સંદેશ Sandesh":               _press("India", "GU", "sandesh.com"),
    "BBC ગુજરાતી":                 _press("India", "GU", "bbc.com/gujarati",
                                          "https://feeds.bbci.co.uk/gujarati/rss.xml"),  # unverified
    # Punjabi
    "ਜਗ ਬਾਣੀ Jag Bani":            _press("India", "PA", "jagbani.punjabkesari.in"),
    "BBC ਪੰਜਾਬੀ":                  _press("India", "PA", "bbc.com/punjabi",
                                          "https://feeds.bbci.co.uk/punjabi/rss.xml"),  # unverified
    # Urdu, Odia, Assamese. Searched in the India English edition (see _LANG_EDITION).
    "سیاست Siasat (Urdu)":         _press("India", "UR", "urdu.siasat.com"),
    "انقلاب Inquilab (Urdu)":      _press("India", "UR", "inquilab.com"),  # unverified: no entry on 8 runs to Dec 4 2026
    "ସମ୍ବାଦ Sambad (Odia)":        _press("India", "OR", "sambad.in"),  # unverified: no entry on 8 runs to Dec 4 2026
    "অসমীয়া প্ৰতিদিন Asomiya Pratidin": _press("India", "AS", "asomiyapratidin.in"),
}


# What the Indian press reports about China and India, searched by subject
# across India's own papers (see _topic). Round 3: the Dec 4 2026 test issue
# collected 713 Indian press articles and shipped one, because each paper's
# feed asks only for "China" and gets the day's world news about it. Listed
# after INDIA_PRESS_FEEDS in FEED_GROUPS, so a paper's own feed keeps a story
# both found. The vernacular term lists were written without a native reader
# and could not be tried against Google News from the build container.
_INDIA_BUSINESS_SITES = ("economictimes.indiatimes.com", "livemint.com", "business-standard.com",
                         "thehindubusinessline.com", "financialexpress.com", "thehindu.com",
                         "indianexpress.com")
_INDIA_STRATEGIC_SITES = ("thehindu.com", "indianexpress.com", "hindustantimes.com",
                          "timesofindia.indiatimes.com", "theprint.in", "ndtv.com", "tribuneindia.com")

INDIA_TOPIC_FEEDS = {
    "India-China border, rivers and Tibet": _topic("India", "EN",
        '(LAC OR "Line of Actual Control" OR Ladakh OR Arunachal OR Tawang OR Doklam OR Galwan OR patrolling) (China OR Chinese OR PLA)',
        '(Brahmaputra OR "Yarlung Tsangpo" OR Siang OR Medog OR "mega dam") (China OR Chinese)',
        '(Tibet OR Tibetan OR "Dalai Lama" OR Kailash OR Mansarovar) (China OR Chinese OR Beijing)',
        sites=_INDIA_STRATEGIC_SITES),
    "India-China trade, investment and technology": _topic("India", "EN",
        '("trade deficit" OR imports OR "Press Note 3" OR FDI OR PLI OR "anti-dumping" OR dumping) India (China OR Chinese)',
        '("rare earth" OR magnets OR fertiliser OR fertilizer OR "export curbs" OR "export restrictions" OR "tunnel boring") India (China OR Chinese)',
        '(visa OR visas OR "direct flights" OR apps OR telecom OR Huawei OR BYD OR Xiaomi OR Vivo) India (China OR Chinese)',
        sites=_INDIA_BUSINESS_SITES),
    "India: China in the neighborhood and at sea": _topic("India", "EN",
        '(Pakistan OR CPEC OR Gwadar OR "J-10" OR "J-35") India (China OR Chinese)',
        '("Indian Ocean" OR "PLA Navy" OR "research vessel" OR Hambantota OR Maldives OR "Sri Lanka" OR Bangladesh OR Nepal OR Bhutan) India (China OR Chinese)',
        '(Quad OR "Indo-Pacific" OR Malabar OR BRICS OR SCO) India (China OR Chinese OR Beijing)',
        sites=_INDIA_STRATEGIC_SITES),
    "भारत-चीन: सीमा, व्यापार, पड़ोस (Hindi)": _topic("India", "HI",
        '(एलएसी OR लद्दाख OR अरुणाचल OR तवांग OR गलवान OR ब्रह्मपुत्र OR तिब्बत OR "दलाई लामा") (चीन OR चीनी)',
        '("व्यापार घाटा" OR आयात OR निवेश OR "रेयर अर्थ" OR उर्वरक OR वीजा OR उड़ान OR ऐप) भारत (चीन OR चीनी)',
        '(पाकिस्तान OR "हिंद महासागर" OR क्वाड OR नौसेना OR नेपाल OR बांग्लादेश) भारत (चीन OR चीनी)'),
    "ভারত-চীন: সীমান্ত ও বাণিজ্য (Bengali)": _topic("India", "BN",
        "(সীমান্ত OR অরুণাচল OR লাদাখ OR বাণিজ্য OR ব্রহ্মপুত্র OR তিব্বত OR পাকিস্তান) ভারত (চীন OR চিন)"),
    "இந்தியா-சீனா: எல்லை, வர்த்தகம் (Tamil)": _topic("India", "TA",
        "(எல்லை OR அருணாச்சல OR லடாக் OR வர்த்தகம் OR பிரம்மபுத்திரா OR திபெத் OR பாகிஸ்தான்) இந்தியா (சீனா OR சீன)"),
    "భారత్-చైనా: సరిహద్దు, వాణిజ్యం (Telugu)": _topic("India", "TE",
        "(సరిహద్దు OR అరుణాచల్ OR లద్దాఖ్ OR వాణిజ్యం OR బ్రహ్మపుత్ర OR టిబెట్ OR పాకిస్థాన్) భారత్ (చైనా OR చైనీస్)"),
    "भारत-चीन: सीमा आणि व्यापार (Marathi)": _topic("India", "MR",
        "(सीमा OR अरुणाचल OR लडाख OR व्यापार OR ब्रह्मपुत्रा OR तिबेट OR पाकिस्तान) भारत (चीन OR चिनी)"),
}


# ═════════════════════════════════════════════════════════════════════════════
# SOUTHEAST ASIA
# ═════════════════════════════════════════════════════════════════════════════

SEA_GOV_FEEDS = {
    # Philippines
    "PH DFA":                      _gov("Philippines", "EN", "dfa.gov.ph",
                                        '(DFA OR "Department of Foreign Affairs" OR Lazaro OR "foreign affairs secretary") (China OR Chinese OR "West Philippine Sea")',
                                        fulltext=True,
                                        also=("Philippines protests", "PH protests", "Manila protests",
                                              "diplomatic protest", "note verbale")),
    "PH Coast Guard":              _gov("Philippines", "EN", "coastguard.gov.ph",
                                        '("Philippine Coast Guard" OR PCG OR Tarriela OR "coast guard") (China OR Chinese OR "West Philippine Sea")'),
    "PH DND / AFP":                _gov("Philippines", "EN", "dnd.gov.ph",
                                        '("Department of National Defense" OR DND OR Teodoro OR "defense chief" OR "defense secretary") (China OR Chinese OR "West Philippine Sea")'),
    "PH AFP / Navy":               _gov("Philippines", "EN", ("afp.mil.ph", "navy.mil.ph"),
                                        '("Armed Forces of the Philippines" OR AFP OR "Philippine Navy" OR Brawner OR Trinidad) (China OR Chinese OR "West Philippine Sea")'),
    "PH Presidential Communications Office": _gov("Philippines", "EN", "pco.gov.ph",
                                        '(Malacañang OR Palace OR Marcos OR "Presidential Communications Office") (China OR Chinese OR "West Philippine Sea")'),
    "PH National Maritime Council / NSC": _gov("Philippines", "EN", "nsc.gov.ph",
                                        '("National Maritime Council" OR "National Security Council" OR "National Security Adviser" OR NSC OR Oban) Philippines (China OR Chinese)'),
    "PH Senate / House":           _gov("Philippines", "EN", "senate.gov.ph",
                                        '(Senate OR senator OR "House of Representatives" OR congressman OR solon) (China OR Chinese OR "West Philippine Sea")'),
    "Pamahalaan ng Pilipinas (Tagalog)": _gov("Philippines", "TL", None,
                                        '(DFA OR PCG OR Malacañang OR Palasyo OR AFP OR Marcos) (Tsina OR China OR "West Philippine Sea")'),
    # Vietnam. The foreign ministry's newspaper (baoquocte.vn) and the
    # government's newspaper (baochinhphu.vn) were here until round 3; both are
    # newspapers and are now press, state-linked. See SEA_PRESS_FEEDS.
    "Bộ Ngoại giao Việt Nam":      _gov("Vietnam", "VI", "mofa.gov.vn",
                                        '("Bộ Ngoại giao" OR "người phát ngôn" OR "Phạm Thu Hằng" OR "Lê Hoài Trung") ("Trung Quốc" OR "Biển Đông" OR "Hoàng Sa" OR "Trường Sa")'),
    "Vietnam MOFA":                _gov("Vietnam", "EN", "mofa.gov.vn",
                                        '("foreign ministry" OR "Ministry of Foreign Affairs" OR spokesperson OR spokeswoman OR "Pham Thu Hang") Vietnam (China OR Chinese OR "East Sea")',
                                        fulltext=True),
    # The government's own portal (not its newspaper, which is a different host).
    "Chính phủ Việt Nam (Cổng TTĐT Chính phủ)": _gov("Vietnam", "VI", "chinhphu.vn",  # unverified
                                        '("Thủ tướng" OR "Phó Thủ tướng" OR "Tổng Bí thư" OR "Chủ tịch nước" OR "Văn phòng Chính phủ") ("Trung Quốc" OR "Bắc Kinh")'),
    "Bộ Quốc phòng Việt Nam":      _gov("Vietnam", "VI", "mod.gov.vn",
                                        '("Bộ Quốc phòng" OR "Bộ trưởng Quốc phòng" OR "Phan Văn Giang") ("Trung Quốc" OR "Biển Đông")'),
    # Indonesia
    "Kemlu RI":                    _gov("Indonesia", "ID", "kemlu.go.id",
                                        '(Kemlu OR "Kementerian Luar Negeri" OR Menlu OR "Menteri Luar Negeri") (Tiongkok OR China OR Cina)'),
    "Indonesia MFA":               _gov("Indonesia", "EN", "kemlu.go.id",
                                        '("foreign ministry" OR "foreign minister" OR "Arrmanatha Nasir" OR Kemlu) Indonesia (China OR Chinese OR Natuna OR "South China Sea")'),
    "Bakamla RI":                  _gov("Indonesia", "ID", "bakamla.go.id",
                                        '(Bakamla OR "Badan Keamanan Laut") (Natuna OR Tiongkok OR China)'),
    "Kemhan / TNI":                _gov("Indonesia", "ID", "kemhan.go.id",
                                        '(Kemhan OR Menhan OR TNI OR Sjafrie OR "Panglima TNI") (Tiongkok OR China OR Natuna)'),
    "Sekretariat Kabinet RI":      _gov("Indonesia", "ID", "setkab.go.id",
                                        '(Presiden OR Prabowo OR Istana OR Seskab OR "Sekretariat Kabinet") (Tiongkok OR China OR Beijing)'),
    # Malaysia
    "Wisma Putra":                 _gov("Malaysia", "MS", "kln.gov.my",
                                        '("Wisma Putra" OR "Kementerian Luar Negeri" OR "Menteri Luar" OR "Mohamad Hasan") (China OR Beijing OR "Laut China Selatan")'),
    "Malaysia MFA":                _gov("Malaysia", "EN", "kln.gov.my",
                                        '("Wisma Putra" OR "foreign ministry" OR "foreign minister" OR "Mohamad Hasan") Malaysia (China OR Chinese OR "South China Sea")'),
    "Maritim Malaysia (MMEA)":     _gov("Malaysia", "MS", "mmea.gov.my",
                                        '("Maritim Malaysia" OR APMM OR MMEA) (China OR "Beting Patinggi Ali" OR "Laut China Selatan")'),
    "Malaysia PMO / MINDEF":       _gov("Malaysia", "EN", None,
                                        '(Anwar OR "Prime Minister" OR "Defence Minister" OR MINDEF OR "Khaled Nordin") Malaysia (China OR Chinese OR "South China Sea")'),
    # Singapore
    "Singapore MFA":               _gov("Singapore", "EN", "mfa.gov.sg",
                                        '(MFA OR "Ministry of Foreign Affairs" OR "foreign minister" OR Balakrishnan) Singapore (China OR Chinese OR Beijing)'),
    "Singapore MINDEF":            _gov("Singapore", "EN", "mindef.gov.sg",
                                        '(MINDEF OR "defence minister" OR "Chan Chun Sing" OR SAF) Singapore (China OR Chinese OR PLA)'),
    "Singapore PMO":               _gov("Singapore", "EN", "pmo.gov.sg",
                                        '("Prime Minister" OR "PM Wong" OR "Lawrence Wong" OR "Senior Minister" OR "SM Lee") Singapore (China OR Chinese OR Beijing)'),
    # Thailand
    "กระทรวงการต่างประเทศ Thai MFA": _gov("Thailand", "TH", "mfa.go.th",
                                        "(กระทรวงการต่างประเทศ OR รัฐมนตรีต่างประเทศ OR สีหศักดิ์ OR บัวแก้ว) (จีน OR ปักกิ่ง)"),
    "Thai MFA":                    _gov("Thailand", "EN", "mfa.go.th",
                                        '("foreign ministry" OR "Ministry of Foreign Affairs" OR "foreign minister" OR Sihasak) Thailand (China OR Chinese)'),
    "รัฐบาลไทย Thai Government":   _gov("Thailand", "TH", "thaigov.go.th",
                                        "(รัฐบาล OR นายกรัฐมนตรี OR นายกฯ OR อนุทิน OR ทำเนียบ OR โฆษกรัฐบาล) (จีน OR ปักกิ่ง)"),
    # Cambodia, Myanmar, Laos, Brunei, Timor-Leste. Agence Kampuchea Presse,
    # the Lao news agency KPL and Pelita Brunei were here until round 3; they
    # are state news agencies and a government newspaper, now press,
    # state-linked. See SEA_PRESS_FEEDS.
    "Cambodia MFAIC":              _gov("Cambodia", "EN", "mfaic.gov.kh",
                                        '("foreign ministry" OR "Ministry of Foreign Affairs" OR "foreign minister" OR "Prak Sokhonn") Cambodia (China OR Chinese)'),
    "Cambodia PM / Defence":       _gov("Cambodia", "EN", None,
                                        '("Hun Manet" OR "Hun Sen" OR "Defence Ministry" OR "Tea Seiha" OR "Council of Ministers" OR "government spokesman") Cambodia (China OR Chinese)'),
    # mofa.gov.mm confirmed by search, Dec 4 2026. moi.gov.mm (the Ministry of
    # Information) was searched with it until round 3: that site republishes
    # the state papers' news, which is press.
    "Myanmar MOFA":                _gov("Myanmar", "EN", "mofa.gov.mm",
                                        '("foreign ministry" OR "Ministry of Foreign Affairs" OR "foreign minister" OR "Tin Maung Swe") Myanmar (China OR Chinese)'),
    "Myanmar President / Defence Services": _gov("Myanmar", "EN", None,
                                        '("Min Aung Hlaing" OR "Senior General" OR "Defence Minister" OR junta OR "military government") Myanmar (China OR Chinese)'),
    "Lao MOFA":                    _gov("Laos", "EN", "mofa.gov.la",  # unverified
                                        '("foreign ministry" OR "Ministry of Foreign Affairs" OR "foreign minister" OR Thongsavanh) Laos (China OR Chinese)'),
    "Lao Party and Government leaders": _gov("Laos", "EN", None,
                                        '(Thongloun OR Saleumxay OR Sonexay OR "Prime Minister" OR "National Assembly") Laos (China OR Chinese OR railway)'),
    "Brunei MFA":                  _gov("Brunei", "EN", "mfa.gov.bn",
                                        '("foreign affairs" OR "foreign minister" OR "Prince Mateen" OR Erywan) Brunei (China OR Chinese)'),
    "Brunei Sultan / MINDEF":      _gov("Brunei", "EN", None,
                                        '(Sultan OR "His Majesty" OR "Crown Prince" OR MINDEF OR "Legislative Council") Brunei (China OR Chinese)'),
    "Timor-Leste Government":      _gov("Timor-Leste", "EN", "timor-leste.gov.tl",
                                        '("Prime Minister" OR President OR government OR "Council of Ministers") "Timor-Leste" (China OR Chinese)'),
    "Timor-Leste President / MFA": _gov("Timor-Leste", "EN", None,
                                        '("Ramos-Horta" OR Xanana OR "foreign minister") "Timor-Leste" (China OR Chinese)'),
    # ASEAN. Its RSS is mostly not about China; a native item needs the word.
    "ASEAN Secretariat":           _gov("ASEAN", "EN", "asean.org",
                                        '(statement OR communique OR "Code of Conduct" OR "foreign ministers" OR "Secretary-General") ASEAN (China OR "South China Sea")',
                                        "https://asean.org/feed/"),  # unverified
}

SEA_PRESS_FEEDS = {
    # ── Philippines ────────────────────────────────────────────────────────
    "Inquirer":                    _press("Philippines", "EN", "inquirer.net",
                                          "https://globalnation.inquirer.net/feed"),  # unverified
    "Inquirer News":               _press("Philippines", "EN", "newsinfo.inquirer.net",
                                          "https://newsinfo.inquirer.net/feed"),  # unverified
    "Rappler":                     _press("Philippines", "EN", "rappler.com",
                                          "https://www.rappler.com/feed/"),  # unverified
    "PhilStar":                    _press("Philippines", "EN", "philstar.com",
                                          "https://www.philstar.com/rss/headlines"),  # unverified
    "Manila Bulletin":             _press("Philippines", "EN", "mb.com.ph"),
    # state_linked basis: the government's news agency, under the Presidential
    # Communications Office.
    "Philippine News Agency":      _press("Philippines", "EN", "pna.gov.ph", state_linked=True),
    "GMA News":                    _press("Philippines", "EN", "gmanetwork.com",
                                          "https://data.gmanetwork.com/gno/rss/news/feed.xml"),  # unverified
    "ABS-CBN News":                _press("Philippines", "EN", "abs-cbn.com"),
    "Manila Times":                _press("Philippines", "EN", "manilatimes.net",
                                          "https://www.manilatimes.net/news/feed/"),  # unverified
    "BusinessWorld":               _press("Philippines", "EN", "bworldonline.com",
                                          "https://www.bworldonline.com/feed/"),  # unverified
    "Manila Standard":             _press("Philippines", "EN", "manilastandard.net"),
    "Abante (Tagalog)":            _press("Philippines", "TL", "abante.com.ph",
                                          "https://www.abante.com.ph/feed/"),  # unverified
    "Pilipino Star Ngayon":        _press("Philippines", "TL", "philstar.com/pilipino-star-ngayon"),
    "Bandera (Tagalog)":           _press("Philippines", "TL", "bandera.inquirer.net",
                                          "https://bandera.inquirer.net/feed"),  # unverified
    # The domain is right (confirmed by search); Google News returned nothing
    # for it in the Filipino edition on six runs. _press now repeats the
    # search in the Philippine English edition.
    "Balita (Tagalog)":            _press("Philippines", "TL", "balita.mb.com.ph"),  # unverified: no entry on 8 runs to Dec 4 2026
    "Remate (Tagalog)":            _press("Philippines", "TL", "remate.ph"),
    # ── Vietnam ────────────────────────────────────────────────────────────
    "VnExpress":                   _press("Vietnam", "VI", "vnexpress.net",
                                          "https://vnexpress.net/rss/the-gioi.rss"),  # unverified
    "VnExpress International":     _press("Vietnam", "EN", "e.vnexpress.net",
                                          "https://e.vnexpress.net/rss/news.rss"),  # unverified
    "Tuổi Trẻ":                    _press("Vietnam", "VI", "tuoitre.vn",
                                          "https://tuoitre.vn/rss/the-gioi.rss"),  # unverified
    "Tuoi Tre News":               _press("Vietnam", "EN", "tuoitrenews.vn"),
    "Thanh Niên":                  _press("Vietnam", "VI", "thanhnien.vn",
                                          "https://thanhnien.vn/rss/the-gioi.rss"),  # unverified
    # state_linked basis for the Vietnamese titles tagged below: VietnamPlus
    # and Việt Nam News are published by the Vietnam News Agency, the state
    # news agency; Nhân Dân is the organ of the Communist Party's Central
    # Committee; Quân đội Nhân dân is the defense ministry's daily; VOV is the
    # state radio; Thế giới & Việt Nam is the foreign ministry's newspaper and
    # Báo Chính phủ the government's. (Every Vietnamese paper is licensed to a
    # party or state body; the tag marks the agencies and official organs.)
    "VietnamPlus (Tiếng Việt)":    _press("Vietnam", "VI", "vietnamplus.vn",
                                          "https://www.vietnamplus.vn/rss/thegioi.rss",  # unverified
                                          state_linked=True),
    "VietnamPlus":                 _press("Vietnam", "EN", "en.vietnamplus.vn", state_linked=True),
    "Nhân Dân":                    _press("Vietnam", "VI", "nhandan.vn", state_linked=True),
    "Nhan Dan (English)":          _press("Vietnam", "EN", "en.nhandan.vn", state_linked=True),
    "Dân Trí":                     _press("Vietnam", "VI", "dantri.com.vn",
                                          "https://dantri.com.vn/rss/the-gioi.rss"),  # unverified
    "VietNamNet (Tiếng Việt)":     _press("Vietnam", "VI", "vietnamnet.vn",
                                          "https://vietnamnet.vn/rss/the-gioi.rss"),  # unverified
    "VietNamNet":                  _press("Vietnam", "EN", "vietnamnet.vn/en"),
    "Quân đội Nhân dân":           _press("Vietnam", "VI", "qdnd.vn", state_linked=True),
    "Lao Động":                    _press("Vietnam", "VI", "laodong.vn"),
    "Tiền Phong":                  _press("Vietnam", "VI", "tienphong.vn"),
    "VOV":                         _press("Vietnam", "VI", "vov.vn", state_linked=True),
    "Việt Nam News":               _press("Vietnam", "EN", "vietnamnews.vn", state_linked=True),
    # Both were kind "government" until round 3 (the Dec 4 2026 test issue
    # printed the first as "Government"). The baoquocte.vn domain is from prior
    # knowledge; the search tool could not show it on Dec 4 2026.
    "Báo Thế giới & Việt Nam":     _press("Vietnam", "VI", "baoquocte.vn", state_linked=True),  # unverified
    "Báo Chính phủ (VGP)":         _press("Vietnam", "VI", "baochinhphu.vn", state_linked=True),
    "VGP News":                    _press("Vietnam", "EN", "en.baochinhphu.vn", state_linked=True),
    "BBC Tiếng Việt":              _press("Vietnam", "VI", "bbc.com/vietnamese",
                                          "https://feeds.bbci.co.uk/vietnamese/rss.xml"),  # unverified
    # ── Indonesia ──────────────────────────────────────────────────────────
    "Kompas":                      _press("Indonesia", "ID", "kompas.com"),
    "Kompas.id":                   _press("Indonesia", "ID", "kompas.id"),
    "Tempo":                       _press("Indonesia", "ID", "tempo.co",
                                          "https://rss.tempo.co/dunia"),  # unverified
    "Tempo English":               _press("Indonesia", "EN", "en.tempo.co"),
    # state_linked basis: Antara is Indonesia's state-owned news agency.
    "Antara":                      _press("Indonesia", "ID", "antaranews.com",
                                          "https://www.antaranews.com/rss/dunia.xml",  # unverified
                                          state_linked=True),
    "Antara English":              _press("Indonesia", "EN", "en.antaranews.com",
                                          "https://en.antaranews.com/rss/news.xml",  # unverified
                                          state_linked=True),
    "Jakarta Post":                _press("Indonesia", "EN", "thejakartapost.com"),
    "Jakarta Globe":               _press("Indonesia", "EN", "jakartaglobe.id"),
    "Detik":                       _press("Indonesia", "ID", "detik.com",
                                          "https://news.detik.com/berita/rss"),  # unverified
    "CNN Indonesia":               _press("Indonesia", "ID", "cnnindonesia.com",
                                          "https://www.cnnindonesia.com/internasional/rss"),  # unverified
    "CNBC Indonesia":              _press("Indonesia", "ID", "cnbcindonesia.com",
                                          "https://www.cnbcindonesia.com/news/rss"),  # unverified
    "Republika":                   _press("Indonesia", "ID", "republika.co.id",
                                          "https://www.republika.co.id/rss"),  # unverified
    "Media Indonesia":             _press("Indonesia", "ID", "mediaindonesia.com"),
    "Bisnis Indonesia":            _press("Indonesia", "ID", "bisnis.com"),
    "Sindonews":                   _press("Indonesia", "ID", "sindonews.com",
                                          "https://international.sindonews.com/rss"),  # unverified
    # ── Malaysia ───────────────────────────────────────────────────────────
    "The Star":                    _press("Malaysia", "EN", "thestar.com.my"),  # native RSS dropped: /rss/News/Nation 404 on Dec 4 2026, no replacement found; Google News search only
    "The Star AseanPlus":          _press("Malaysia", "EN", "thestar.com.my/aseanplus"),  # native RSS dropped: aseanplus-news 404 on Dec 4 2026, no replacement found; Google News search only
    "Malaysiakini":                _press("Malaysia", "EN", "malaysiakini.com",
                                          "https://www.malaysiakini.com/rss/en/news.rss"),  # unverified
    "Malaysiakini (BM)":           _press("Malaysia", "MS", "malaysiakini.com",
                                          "https://www.malaysiakini.com/rss/my/news.rss"),  # unverified
    "当今大马 Malaysiakini (中文)": _press("Malaysia", "ZH", "malaysiakini.com",
                                          "https://www.malaysiakini.com/rss/zh/news.rss"),  # unverified
    # state_linked basis: Bernama is Malaysia's national news agency, a
    # statutory body under the communications ministry.
    "Bernama":                     _press("Malaysia", "EN", "bernama.com/en",
                                          "https://www.bernama.com/en/rssfeed.php",  # unverified
                                          state_linked=True),
    # The BM feed URL answered 500 on Dec 4 2026; the search behind it collects.
    "Bernama (BM)":                _press("Malaysia", "MS", "bernama.com/bm",  # native RSS dropped: /bm/rssfeed.php 500 on Dec 4 2026; Google News search only
                                          state_linked=True),
    "Berita Harian":               _press("Malaysia", "MS", "bharian.com.my",
                                          "https://www.bharian.com.my/feed"),  # unverified
    "New Straits Times":           _press("Malaysia", "EN", "nst.com.my",
                                          "https://www.nst.com.my/feed"),  # unverified
    "Malay Mail":                  _press("Malaysia", "EN", "malaymail.com",
                                          "https://www.malaymail.com/feed/rss/malaysia"),  # unverified
    "Free Malaysia Today":         _press("Malaysia", "EN", "freemalaysiatoday.com",
                                          "https://www.freemalaysiatoday.com/feed/"),  # unverified
    "Utusan Malaysia":             _press("Malaysia", "MS", "utusan.com.my",
                                          "https://www.utusan.com.my/feed/"),  # unverified
    "Sinar Harian":                _press("Malaysia", "MS", "sinarharian.com.my"),
    "Harian Metro":                _press("Malaysia", "MS", "hmetro.com.my"),
    "星洲日報 Sin Chew Daily":     _press("Malaysia", "ZH", "sinchew.com.my",
                                          "https://www.sinchew.com.my/feed/"),  # unverified
    "中國報 China Press":          _press("Malaysia", "ZH", "chinapress.com.my",
                                          "https://www.chinapress.com.my/feed/"),  # unverified
    "東方日報 Oriental Daily":     _press("Malaysia", "ZH", "orientaldaily.com.my"),
    "南洋商報 Nanyang Siang Pau":  _press("Malaysia", "ZH", "enanyang.my"),
    "The Edge Malaysia":           _press("Malaysia", "EN", "theedgemalaysia.com"),
    "Borneo Post":                 _press("Malaysia", "EN", "theborneopost.com",
                                          "https://www.theborneopost.com/feed/"),  # unverified
    # ── Singapore ──────────────────────────────────────────────────────────
    "Straits Times":               _press("Singapore", "EN", "straitstimes.com",
                                          "https://www.straitstimes.com/news/asia/rss.xml"),  # unverified
    # Verified: the old "CNA China" feed read this URL with 20 entries on 2026-12-03.
    "CNA":                         _press("Singapore", "EN", "channelnewsasia.com",
                                          "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml"),
    "聯合早報 Lianhe Zaobao":      _press("Singapore", "ZH", "zaobao.com.sg"),  # native RSS dropped: /rss/realtime/china 404 on Dec 4 2026, only third-party RSSHub feeds found; Google News search only
    "8視界 8world":                _press("Singapore", "ZH", "8world.com"),
    "Business Times":              _press("Singapore", "EN", "businesstimes.com.sg"),
    "Mothership":                  _press("Singapore", "EN", "mothership.sg",
                                          "https://mothership.sg/feed/"),  # unverified
    "Berita Harian Singapura":     _press("Singapore", "MS", "beritaharian.sg"),
    "தமிழ் முரசு Tamil Murasu":    _press("Singapore", "TA", "tamilmurasu.com.sg"),
    # ── Thailand ───────────────────────────────────────────────────────────
    "Bangkok Post":                _press("Thailand", "EN", "bangkokpost.com",
                                          "https://www.bangkokpost.com/rss/data/topstories.xml"),  # unverified
    "The Nation":                  _press("Thailand", "EN", "nationthailand.com"),
    "Thai PBS World":              _press("Thailand", "EN", "thaipbsworld.com",
                                          "https://www.thaipbsworld.com/feed/"),  # unverified
    "Khaosod English":             _press("Thailand", "EN", "khaosodenglish.com",
                                          "https://www.khaosodenglish.com/feed/"),  # unverified
    "Prachatai English":           _press("Thailand", "EN", "prachataienglish.com",
                                          "https://prachataienglish.com/rss.xml"),  # unverified
    "มติชน Matichon":              _press("Thailand", "TH", "matichon.co.th",
                                          "https://www.matichon.co.th/feed"),  # unverified
    "ไทยรัฐ Thairath":             _press("Thailand", "TH", "thairath.co.th",
                                          "https://www.thairath.co.th/rss/news"),  # unverified
    "ข่าวสด Khaosod":              _press("Thailand", "TH", "khaosod.co.th",
                                          "https://www.khaosod.co.th/feed"),  # unverified
    "ไทยพีบีเอส Thai PBS":         _press("Thailand", "TH", "thaipbs.or.th"),
    "กรุงเทพธุรกิจ Krungthep Turakij": _press("Thailand", "TH", "bangkokbiznews.com"),
    "ผู้จัดการ MGR Online":        _press("Thailand", "TH", "mgronline.com"),
    "เดลินิวส์ Daily News":        _press("Thailand", "TH", "dailynews.co.th"),
    "โพสต์ทูเดย์ Post Today":      _press("Thailand", "TH", "posttoday.com"),
    "The Standard (TH)":           _press("Thailand", "TH", "thestandard.co"),
    "ประชาไท Prachatai":           _press("Thailand", "TH", "prachatai.com",
                                          "https://prachatai.com/rss.xml"),  # unverified
    "BBC ไทย":                     _press("Thailand", "TH", "bbc.com/thai",
                                          "https://feeds.bbci.co.uk/thai/rss.xml"),  # unverified
    # state_linked basis: Guangdong's party-run Nanfang Media Group took a stake
    # in and a co-publishing role at Sing Sian Yer Pao in 2013.
    # The domain is right and the site is live (confirmed by search); Google
    # News does not seem to index it, so this feed may stay empty.
    "星暹日報 Sing Sian Yer Pao":  _press("Thailand", "ZH", "singsianyerpao.com", state_linked=True),  # unverified: no entry on 8 runs to Dec 4 2026
    # ── Cambodia ───────────────────────────────────────────────────────────
    "Phnom Penh Post":             _press("Cambodia", "EN", "phnompenhpost.com"),
    # state_linked basis: Khmer Times is widely described as aligned with the
    # Cambodian government (the state here is Cambodia). Andy's decision, Dec 4 2026.
    "Khmer Times":                 _press("Cambodia", "EN", "khmertimeskh.com",
                                          "https://www.khmertimeskh.com/feed/",  # unverified
                                          state_linked=True),
    "CamboJA News":                _press("Cambodia", "EN", "cambojanews.com",
                                          "https://cambojanews.com/feed/"),  # unverified
    "Kiripost":                    _press("Cambodia", "EN", "kiripost.com"),
    "Fresh News":                  _press("Cambodia", "EN", "freshnewsasia.com"),
    "Cambodianess":                _press("Cambodia", "EN", "cambodianess.com"),
    # state_linked basis: Agence Kampuchea Presse is the state news agency,
    # under the Ministry of Information. Was kind "government" until round 3.
    "Agence Kampuchea Presse (AKP)": _press("Cambodia", "EN", "akp.gov.kh", state_linked=True),
    # Rasmei Kampuchea (rasmeinews.com) stopped publishing on Dec 1 2023 and
    # was removed on Dec 4 2026. Kampuchea Thmey is the Khmer daily in its place.
    # state_linked basis: owned by Hun Mana, daughter of Hun Sen, and regarded
    # as aligned with the ruling party (RSF Media Ownership Monitor; State
    # Media Monitor). The state here is Cambodia.
    "កម្ពុជាថ្មី Kampuchea Thmey": _press("Cambodia", "KM", "kampucheathmey.com", state_linked=True),
    "កោះសន្តិភាព Koh Santepheap":  _press("Cambodia", "KM", "kohsantepheapdaily.com.kh"),
    "ថ្មីៗ Thmey Thmey":           _press("Cambodia", "KM", "thmeythmey.com"),
    "VOA ខ្មែរ":                   _press("Cambodia", "KM", "khmer.voanews.com"),
    # ── Myanmar ────────────────────────────────────────────────────────────
    "The Irrawaddy":               _press("Myanmar", "EN", "irrawaddy.com",
                                          "https://www.irrawaddy.com/feed"),  # unverified
    "Frontier Myanmar":            _press("Myanmar", "EN", "frontiermyanmar.net",
                                          "https://www.frontiermyanmar.net/en/feed/"),  # unverified
    "Myanmar Now":                 _press("Myanmar", "EN", "myanmar-now.org/en",
                                          "https://myanmar-now.org/en/feed/"),  # unverified
    # eng.mizzima.com is right and live (confirmed by search) but neither its
    # feed nor a search of it answered on six runs; mizzima.com is the second try.
    "Mizzima":                     _press("Myanmar", "EN", "eng.mizzima.com",  # unverified: no entry on 8 runs to Dec 4 2026
                                          "https://eng.mizzima.com/feed", alt=("mizzima.com",)),  # unverified
    "DVB English":                 _press("Myanmar", "EN", "english.dvb.no",
                                          "https://english.dvb.no/feed/"),  # unverified
    # state_linked basis: the state daily, published under the Ministry of Information.
    "Global New Light of Myanmar": _press("Myanmar", "EN", "gnlm.com.mm",
                                          "https://www.gnlm.com.mm/feed/",  # unverified
                                          state_linked=True),
    "ဧရာဝတီ Irrawaddy (Burmese)":  _press("Myanmar", "MY", "burma.irrawaddy.com",
                                          "https://burma.irrawaddy.com/feed"),  # unverified
    "BBC မြန်မာ":                  _press("Myanmar", "MY", "bbc.com/burmese",
                                          "https://feeds.bbci.co.uk/burmese/rss.xml"),  # unverified
    # No Burmese-language search has ever answered (the other two Burmese
    # feeds collect by RSS), so this one gets the RSS that parallels the
    # English edition's.
    "Myanmar Now (Burmese)":       _press("Myanmar", "MY", "myanmar-now.org/mm",
                                          "https://myanmar-now.org/mm/feed/"),  # unverified
    # Confirmed by search, Dec 4 2026. Shan Herald and BNI report from the
    # China border states.
    "Eleven Media":                _press("Myanmar", "EN", "elevenmyanmar.com"),
    "Shan Herald (SHAN)":          _press("Myanmar", "EN", "english.shannews.org"),
    "BNI (Burma News International)": _press("Myanmar", "EN", "bnionline.net/en"),
    # ── Laos ───────────────────────────────────────────────────────────────
    # state_linked basis: Vientiane Times is published by the Lao Press in
    # Foreign Languages, an agency of the information ministry; KPL (Khaosan
    # Pathet Lao) is the state news agency; Pasaxon is the party's daily.
    "Vientiane Times":             _press("Laos", "EN", "vientianetimes.org.la", state_linked=True),
    # Was "Lao MOFA / KPL", kind "government", until round 3: the Dec 4 2026
    # test issue printed a KPL report as "Government of Laos".
    "KPL (Lao News Agency)":       _press("Laos", "EN", "kpl.gov.la", state_linked=True),
    "Laotian Times":               _press("Laos", "EN", "laotiantimes.com",
                                          "https://laotiantimes.com/feed/"),  # unverified
    # The party daily. The domain is right (confirmed by search); no Lao-language
    # search has answered. Laos has little else online.
    "ປະຊາຊົນ Pasaxon":             _press("Laos", "LO", "pasaxon.org.la", state_linked=True),  # unverified: no entry on 8 runs to Dec 4 2026
    # ── Brunei ─────────────────────────────────────────────────────────────
    "Borneo Bulletin":             _press("Brunei", "EN", "borneobulletin.com.bn",
                                          "https://borneobulletin.com.bn/feed/"),  # unverified
    "The Scoop (Brunei)":          _press("Brunei", "EN", "thescoop.co"),
    "Media Permata":               _press("Brunei", "MS", "mediapermata.com.bn"),
    # Both confirmed by search, Dec 4 2026.
    "The Bruneian":                _press("Brunei", "EN", "thebruneian.news"),
    "BruDirect":                   _press("Brunei", "EN", "brudirect.com"),
    # state_linked basis: the government's own newspaper, in Malay, published
    # by the Information Department (domain confirmed by search). Was kind
    # "government" until round 3.
    "Pelita Brunei":               _press("Brunei", "MS", "pelitabrunei.gov.bn", state_linked=True),
    # ── Timor-Leste and region-wide ────────────────────────────────────────
    # state_linked basis: Tatoli is Timor-Leste's state news agency.
    "Tatoli (Timor-Leste)":        _press("Timor-Leste", "EN", "en.tatoli.tl",
                                          "https://en.tatoli.tl/feed/",  # unverified
                                          state_linked=True),
    # The agency's Portuguese and Tetum editions (pt.tatoli.tl confirmed by
    # search). Timor-Leste has no other outlet that could be confirmed.
    "Tatoli (Português)":          _press("Timor-Leste", "PT", "pt.tatoli.tl",
                                          "https://pt.tatoli.tl/feed/",  # unverified
                                          state_linked=True),
    "Tatoli (Tetum)":              _press("Timor-Leste", "TET", "tatoli.tl",
                                          "https://tatoli.tl/feed/",  # unverified
                                          state_linked=True),
    "Asia News Network":           _press("ASEAN", "EN", "asianews.network",
                                          "https://asianews.network/feed/"),  # unverified
}


# ═════════════════════════════════════════════════════════════════════════════
# LOCAL ANALYSIS (feeds the `editorials` list, rendered "Local analysis")
# ═════════════════════════════════════════════════════════════════════════════
#
# The region's own analysis of China: a paper's unsigned editorial, a signed
# column, a paper from a think tank based in the region. Every feed here is
# tagged editorial with an analysis_kind, and the groups sit AHEAD of the press
# groups in FEED_GROUPS: until Dec 4 2026 the opinion feeds were listed after
# their own papers, so the paper's general feed won the dedup and the piece
# lost its editorial tag (14 feeds, two usable pieces).
#
# An editorial feed is listed before the same paper's column feed so an
# unsigned leader keeps the stronger tag. Where a paper mixes both on one
# page, the headline decides (see _analysis_kind).
#
# Think tanks: only institutes based in Taiwan, India or Southeast Asia.
# Western institutes (and their Asia programs), PRC institutes and the wires
# are out. Carnegie India is the New Delhi center of a US endowment and is in
# on the owner's list. Domains marked "confirmed" were checked by web search
# on Dec 4 2026; the rest are long-standing domains that the search tool
# could not show (the container cannot fetch them either).

TAIWAN_ANALYSIS_FEEDS = {
    # Papers. The Taipei Times page carries both; its leaders are headed "EDITORIAL:".
    "Taipei Times Editorials":     _analysis("Taiwan", "EN", "taipeitimes.com/News/editorials", kind="column"),
    "自由時報 社論":               _analysis("Taiwan", "ZH-TW", "talk.ltn.com.tw", kind="editorial",
                                             q="社論 (中國 OR 中共 OR 兩岸)"),
    "自由時報 自由廣場":           _analysis("Taiwan", "ZH-TW", "talk.ltn.com.tw", kind="column",
                                             q="(自由廣場 OR 自由開講 OR 星期專論 OR 自由共和國) (中國 OR 中共 OR 兩岸)"),
    "聯合報 社論":                 _analysis("Taiwan", "ZH-TW", "udn.com", kind="editorial",
                                             q="(社論 OR 黑白集) (中國 OR 中共 OR 兩岸 OR 大陸)"),
    "鳴人堂 UDN Opinion":          _analysis("Taiwan", "ZH-TW", "opinion.udn.com", kind="column"),
    # state_linked basis: Want Want China Times group, see the press feeds.
    "中國時報 社論":               _analysis("Taiwan", "ZH-TW", "chinatimes.com/opinion", kind="editorial",
                                             q="(社論 OR 中時社論 OR 旺報社評) (兩岸 OR 大陸 OR 中共)", state_linked=True),
    "中國時報 時論廣場":           _analysis("Taiwan", "ZH-TW", "chinatimes.com/opinion", kind="column",
                                             q="(兩岸 OR 大陸 OR 中共 OR 北京)", state_linked=True),
    "獨立評論@天下":               _analysis("Taiwan", "ZH-TW", "opinion.cw.com.tw", kind="column"),
    "思想坦克 Voicettank":         _analysis("Taiwan", "ZH-TW", "voicettank.org", kind="column"),     # confirmed
    # KMT-leaning commentary site.
    "奔騰思潮 Lepenseur":          _analysis("Taiwan", "ZH-TW", "lepenseur.com.tw", kind="column"),   # confirmed
    # Think tanks
    "國防安全研究院 INDSR":        _analysis("Taiwan", "ZH-TW", "indsr.org.tw", kind="think tank"),   # confirmed
    "遠景基金會 Prospect Foundation": _analysis("Taiwan", "ZH-TW", "pf.org.tw", kind="think tank"),   # confirmed
    "台灣智庫 Taiwan Thinktank":   _analysis("Taiwan", "ZH-TW", "taiwanthinktank.org", kind="think tank"),  # confirmed
    "國策研究院 INPR":             _analysis("Taiwan", "ZH-TW", "inpr.org.tw", kind="think tank"),    # confirmed
    # The KMT's own policy foundation.
    "國家政策研究基金會 NPF":      _analysis("Taiwan", "ZH-TW", "npf.org.tw", kind="think tank"),     # confirmed
}

INDIA_ANALYSIS_FEEDS = {
    # ── Unsigned leaders ───────────────────────────────────────────────────
    "The Hindu Editorial":         _analysis("India", "EN", "thehindu.com/opinion/editorial",
                                             "https://www.thehindu.com/opinion/editorial/feeder/default.rss", kind="editorial"),  # unverified
    "Indian Express Editorials":   _analysis("India", "EN", "indianexpress.com/article/opinion/editorials",
                                             "https://indianexpress.com/section/opinion/editorials/feed/", kind="editorial"),  # unverified
    "Hindustan Times Editorials":  _analysis("India", "EN", "hindustantimes.com/editorials",
                                             "https://www.hindustantimes.com/feeds/rss/editorials/rssfeed.xml", kind="editorial"),  # unverified
    "Times of India Editorials":   _analysis("India", "EN", "timesofindia.indiatimes.com/blogs/toi-editorials", kind="editorial"),
    "Deccan Herald Editorial":     _analysis("India", "EN", "deccanherald.com/opinion/editorial", kind="editorial"),
    "The Tribune Editorials":      _analysis("India", "EN", "tribuneindia.com/news/editorials", kind="editorial"),
    "New Indian Express Editorials": _analysis("India", "EN", "newindianexpress.com/opinions/editorials", kind="editorial"),
    # ── Signed opinion ─────────────────────────────────────────────────────
    "The Hindu Opinion":           _analysis("India", "EN", "thehindu.com/opinion",
                                             "https://www.thehindu.com/opinion/lead/feeder/default.rss", kind="column"),  # unverified
    "Indian Express Opinion Columns": _analysis("India", "EN", "indianexpress.com/article/opinion/columns",
                                             "https://indianexpress.com/section/opinion/columns/feed/", kind="column"),  # unverified
    "Hindustan Times Opinion":     _analysis("India", "EN", "hindustantimes.com/opinion",
                                             "https://www.hindustantimes.com/feeds/rss/opinion/rssfeed.xml", kind="column"),  # unverified
    "Times of India Edit Page":    _analysis("India", "EN", "timesofindia.indiatimes.com/blogs/toi-edit-page", kind="column"),
    "Deccan Herald Opinion":       _analysis("India", "EN", "deccanherald.com/opinion", kind="column"),
    "The Print Opinion":           _analysis("India", "EN", "theprint.in/opinion",
                                             "https://theprint.in/category/opinion/feed/", kind="column"),  # unverified
    "Mint Opinion":                _analysis("India", "EN", "livemint.com/opinion",
                                             "https://www.livemint.com/rss/opinion", kind="column"),  # unverified
    "Business Standard Opinion":   _analysis("India", "EN", "business-standard.com/opinion", kind="column"),
    "Economic Times Opinion":      _analysis("India", "EN", "economictimes.indiatimes.com/opinion", kind="column"),
    "Telegraph India Opinion":     _analysis("India", "EN", "telegraphindia.com/opinion", kind="column"),
    "The Tribune Comment":         _analysis("India", "EN", "tribuneindia.com/news/comment", kind="column"),
    "New Indian Express Opinion":  _analysis("India", "EN", "newindianexpress.com/opinions", kind="column"),
    "Financial Express Opinion":   _analysis("India", "EN", "financialexpress.com/opinion", kind="column"),
    "Hindu BusinessLine Opinion":  _analysis("India", "EN", "thehindubusinessline.com/opinion", kind="column"),
    "Firstpost Opinion":           _analysis("India", "EN", "firstpost.com/opinion", kind="column"),
    "NDTV Opinion":                _analysis("India", "EN", "ndtv.com/opinion", kind="column"),
    "News18 Opinion":              _analysis("India", "EN", "news18.com/opinion", kind="column"),
    "India Today Opinion":         _analysis("India", "EN", "indiatoday.in/opinion", kind="column"),
    # ── Vernacular opinion pages. The section paths are the papers' own
    # (unverified from here); a wrong path returns nothing and shows in
    # feed_health.json. A site-wide search for the word "editorial" is not
    # used: the word sits in every page's menu, so it would tag news as
    # opinion. The headline decides editorial against column.
    "दैनिक जागरण संपादकीय":        _analysis("India", "HI", "jagran.com/editorial", kind="column"),
    "अमर उजाला विचार":             _analysis("India", "HI", "amarujala.com/columns/opinion", kind="column"),
    "दैनिक भास्कर ओपिनियन":        _analysis("India", "HI", "bhaskar.com/opinion", kind="column"),
    "हिन्दुस्तान नजरिया":          _analysis("India", "HI", "livehindustan.com/blog", kind="column"),
    "जनसत्ता संपादकीय":            _analysis("India", "HI", "jansatta.com/sampadakiya", kind="editorial"),
    "नवभारत टाइम्स विचार":         _analysis("India", "HI", "navbharattimes.indiatimes.com/opinion", kind="column"),
    "আনন্দবাজার সম্পাদকীয়":       _analysis("India", "BN", "anandabazar.com/editorial", kind="column"),
    "लोकसत्ता अग्रलेख":            _analysis("India", "MR", "loksatta.com/sampadkiya", kind="column"),
    "தினமணி தலையங்கம்":            _analysis("India", "TA", "dinamani.com/editorial", kind="column"),
    "இந்து தமிழ் கருத்து":          _analysis("India", "TA", "hindutamil.in/news/opinion", kind="column"),
    "മനോരമ എഡിറ്റോറിയൽ":           _analysis("India", "ML", "manoramaonline.com/news/editorial", kind="editorial"),
    "ಪ್ರಜಾವಾಣಿ ಅಭಿಮತ":             _analysis("India", "KN", "prajavani.net/op-ed", kind="column"),
    # ── Think tanks based in India ─────────────────────────────────────────
    "ORF (Observer Research Foundation)": _analysis("India", "EN", "orfonline.org", kind="think tank"),      # confirmed
    "Takshashila Institution":     _analysis("India", "EN", "takshashila.org.in", kind="think tank"),        # confirmed
    # Its papers are published under carnegieendowment.org/research, not under /india.
    "Carnegie India":              _analysis("India", "EN", "carnegieendowment.org", kind="think tank",      # confirmed
                                             q='"Carnegie India" (China OR Chinese OR Beijing)'),
    "MP-IDSA":                     _analysis("India", "EN", "idsa.in", kind="think tank"),                   # confirmed
    "Gateway House":               _analysis("India", "EN", "gatewayhouse.in", kind="think tank"),           # confirmed
    # Two institutes whose whole subject is China: not gated.
    "Institute of Chinese Studies, Delhi": _analysis("India", "EN", "icsin.org", kind="think tank", gate="none"),  # confirmed
    "Chennai Centre for China Studies": _analysis("India", "EN", "c3sindia.org", kind="think tank", gate="none"),  # confirmed
    "Centre for Policy Research":  _analysis("India", "EN", "cprindia.org", kind="think tank"),
    "Vivekananda International Foundation": _analysis("India", "EN", "vifindia.org", kind="think tank"),     # confirmed
    "Indian Council of World Affairs": _analysis("India", "EN", "icwa.in", kind="think tank"),
    "National Maritime Foundation": _analysis("India", "EN", "maritimeindia.org", kind="think tank"),        # confirmed
    "Delhi Policy Group":          _analysis("India", "EN", "delhipolicygroup.org", kind="think tank"),      # confirmed
    "CLAWS (Centre for Land Warfare Studies)": _analysis("India", "EN", "claws.co.in", kind="think tank"),   # confirmed
    "United Service Institution of India": _analysis("India", "EN", "usiofindia.org", kind="think tank"),    # confirmed
    "CSEP":                        _analysis("India", "EN", "csep.org", kind="think tank"),                  # confirmed
}

SEA_ANALYSIS_FEEDS = {
    # ── Philippines ────────────────────────────────────────────────────────
    "Inquirer Editorial":          _analysis("Philippines", "EN", "opinion.inquirer.net",
                                             "https://opinion.inquirer.net/category/editorial/feed", kind="editorial",  # unverified
                                             q='"Editorial" (China OR Chinese OR Beijing OR "West Philippine Sea")'),
    "Inquirer Opinion":            _analysis("Philippines", "EN", "opinion.inquirer.net",
                                             "https://opinion.inquirer.net/feed", kind="column"),  # unverified
    "PhilStar Opinion":            _analysis("Philippines", "EN", "philstar.com/opinion",
                                             "https://www.philstar.com/rss/opinion", kind="column"),  # unverified
    "Rappler Voices":              _analysis("Philippines", "EN", "rappler.com/voices",
                                             "https://www.rappler.com/voices/feed/", kind="column"),  # unverified
    # Manila Times URLs start with the date, so a path limit cannot isolate its opinion pages.
    "Manila Times Opinion":        _analysis("Philippines", "EN", "manilatimes.net",
                                             "https://www.manilatimes.net/opinion/feed/", kind="column",  # unverified
                                             q='(China OR Chinese OR Beijing OR "West Philippine Sea") inurl:opinion'),
    "BusinessWorld Opinion":       _analysis("Philippines", "EN", "bworldonline.com/opinion",
                                             "https://www.bworldonline.com/opinion/feed/", kind="column"),  # unverified
    "Manila Standard Opinion":     _analysis("Philippines", "EN", "manilastandard.net/opinion", kind="column"),
    "Stratbase ADR Institute":     _analysis("Philippines", "EN", "adrinstitute.org", kind="think tank"),    # confirmed
    "Asia Pacific Pathways to Progress": _analysis("Philippines", "EN", "appfi.ph", kind="think tank"),      # confirmed
    # ── Vietnam ────────────────────────────────────────────────────────────
    "VnExpress Góc nhìn":          _analysis("Vietnam", "VI", "vnexpress.net/goc-nhin",
                                             "https://vnexpress.net/rss/goc-nhin.rss", kind="column"),  # unverified
    "VnExpress Perspectives":      _analysis("Vietnam", "EN", "e.vnexpress.net/news/perspectives", kind="column"),
    # The Diplomatic Academy of Vietnam's South China Sea institute. Confirmed.
    "Nghiên cứu Biển Đông (DAV)":  _analysis("Vietnam", "VI", "nghiencuubiendong.vn", kind="think tank"),
    "Diplomatic Academy of Vietnam": _analysis("Vietnam", "EN", "dav.edu.vn", kind="think tank"),            # confirmed
    # ── Indonesia ──────────────────────────────────────────────────────────
    # Jakarta Post leaders are signed "Editorial board".
    "Jakarta Post Editorial":      _analysis("Indonesia", "EN", "thejakartapost.com/opinion", kind="editorial",
                                             q='"Editorial board" (China OR Chinese OR Beijing)'),
    "Jakarta Post Opinion":        _analysis("Indonesia", "EN", "thejakartapost.com/opinion", kind="column"),
    "Jakarta Globe Opinion":       _analysis("Indonesia", "EN", "jakartaglobe.id/opinion", kind="column"),
    "Media Indonesia Editorial":   _analysis("Indonesia", "ID", "mediaindonesia.com/editorials", kind="editorial"),
    "Tempo Kolom":                 _analysis("Indonesia", "ID", "tempo.co/kolom", kind="column"),
    "CSIS Indonesia":              _analysis("Indonesia", "EN", "csis.or.id", kind="think tank"),
    "FPCI (Foreign Policy Community of Indonesia)": _analysis("Indonesia", "EN", "fpcindonesia.org", kind="think tank"),  # confirmed
    # Publishes a China-Indonesia monthly brief. Confirmed.
    "CELIOS":                      _analysis("Indonesia", "EN", "celios.co.id", kind="think tank"),
    # ── Malaysia ───────────────────────────────────────────────────────────
    "NST Leader":                  _analysis("Malaysia", "EN", "nst.com.my/opinion/leaders", kind="editorial"),
    "NST Columnists":              _analysis("Malaysia", "EN", "nst.com.my/opinion/columnists", kind="column"),
    "The Star Opinion":            _analysis("Malaysia", "EN", "thestar.com.my/opinion",
                                             kind="column"),  # native RSS dropped: /rss/Opinion/Columnists 404 on Dec 4 2026; Google News search only
    "Malay Mail Opinion":          _analysis("Malaysia", "EN", "malaymail.com/news/opinion", kind="column"),
    "Malaysiakini Columns":        _analysis("Malaysia", "EN", "malaysiakini.com/columns", kind="column"),
    "Free Malaysia Today Opinion": _analysis("Malaysia", "EN", "freemalaysiatoday.com/category/opinion", kind="column"),
    "Berita Harian Rencana":       _analysis("Malaysia", "MS", "bharian.com.my/rencana", kind="column"),
    "Utusan Malaysia Rencana":     _analysis("Malaysia", "MS", "utusan.com.my/rencana", kind="column"),
    "東方日報 名家":               _analysis("Malaysia", "ZH", "orientaldaily.com.my/news/mingjia", kind="column"),
    "ISIS Malaysia":               _analysis("Malaysia", "EN", "isis.org.my", kind="think tank"),
    # ── Singapore ──────────────────────────────────────────────────────────
    "Straits Times Editorial":     _analysis("Singapore", "EN", "straitstimes.com/opinion", kind="editorial",
                                             q='("The Straits Times says" OR "ST Editorial") (China OR Chinese OR Beijing)'),
    "Straits Times Opinion":       _analysis("Singapore", "EN", "straitstimes.com/opinion", kind="column"),
    "聯合早報 社论":               _analysis("Singapore", "ZH", "zaobao.com.sg/forum", kind="editorial",
                                             q="(社论) (中国 OR 中美 OR 南海)"),
    "聯合早報 言论":               _analysis("Singapore", "ZH", "zaobao.com.sg/forum/views", kind="column"),
    "CNA Commentary":              _analysis("Singapore", "EN", "channelnewsasia.com/commentary",
                                             "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6511",  # unverified
                                             kind="column"),
    "Business Times Opinion":      _analysis("Singapore", "EN", "businesstimes.com.sg/opinion-features", kind="column"),
    # Lianhe Zaobao's English-language magazine on China: not gated. The
    # search tool is blocked by this site, so the domain is not confirmed.
    "ThinkChina":                  _analysis("Singapore", "EN", "thinkchina.sg", kind="column", gate="none"),
    # ISEAS Yusof Ishak Institute and its commentary site.
    "Fulcrum (ISEAS)":             _analysis("Singapore", "EN", "fulcrum.sg",
                                             "https://fulcrum.sg/feed/", kind="think tank"),  # unverified feed, domain confirmed
    "ISEAS Yusof Ishak Institute": _analysis("Singapore", "EN", "iseas.edu.sg", kind="think tank"),          # confirmed
    "RSIS":                        _analysis("Singapore", "EN", "rsis.edu.sg", kind="think tank"),           # confirmed
    "Singapore Institute of International Affairs": _analysis("Singapore", "EN", "siiaonline.org", kind="think tank"),  # confirmed
    # ── Thailand ───────────────────────────────────────────────────────────
    # Every Bangkok Post leader ends "Bangkok Post editorial column".
    "Bangkok Post Editorial":      _analysis("Thailand", "EN", "bangkokpost.com/opinion", kind="editorial",
                                             q='"Bangkok Post editorial column" (China OR Chinese OR Beijing)'),
    "Bangkok Post Opinion":        _analysis("Thailand", "EN", "bangkokpost.com/opinion", kind="column"),
    "Khaosod English Opinion":     _analysis("Thailand", "EN", "khaosodenglish.com/opinion", kind="column"),
    "The Standard ความเห็น":       _analysis("Thailand", "TH", "thestandard.co/opinion", kind="column"),
    "The 101.World":               _analysis("Thailand", "TH", "the101.world", kind="column"),               # confirmed
    "มติชน คอลัมน์":               _analysis("Thailand", "TH", "matichon.co.th/columnists", kind="column"),
    # ── Cambodia ───────────────────────────────────────────────────────────
    "Phnom Penh Post Opinion":     _analysis("Cambodia", "EN", "phnompenhpost.com/opinion", kind="column"),
    # Its opinion pieces are headed "Opinion:". Confirmed.
    "Cambodianess Opinion":        _analysis("Cambodia", "EN", "cambodianess.com", kind="column",
                                             q="intitle:opinion (China OR Chinese OR Beijing)"),
    "Asian Vision Institute":      _analysis("Cambodia", "EN", "asianvision.org", kind="think tank"),        # confirmed
    "Cambodian Institute for Cooperation and Peace": _analysis("Cambodia", "EN", "cicp.org.kh", kind="think tank"),  # confirmed
    "Future Forum":                _analysis("Cambodia", "EN", "futureforum.asia", kind="think tank"),       # confirmed
    # ── Myanmar ────────────────────────────────────────────────────────────
    "The Irrawaddy Opinion":       _analysis("Myanmar", "EN", "irrawaddy.com/opinion", kind="column"),
    # Runs a China Desk; based in Thailand since the coup. Confirmed.
    "ISP-Myanmar":                 _analysis("Myanmar", "EN", "ispmyanmar.com", kind="think tank"),
}


# ═════════════════════════════════════════════════════════════════════════════
# PRC PRIMARY SOURCES ("What Beijing Said" quotes these)
# ═════════════════════════════════════════════════════════════════════════════

PRC_GOV_FEEDS = {
    # Chinese-language primary: what Beijing is saying, in its own words. The
    # model quotes verbatim with the original.
    "外交部 (MOFA ZH)":            _prc("ZH", _gnews_zh("site:fmprc.gov.cn")),
    "外交部发言人 (MOFA presser ZH)": _prc("ZH", _gnews_zh("%E5%A4%96%E4%BA%A4%E9%83%A8%E5%8F%91%E8%A8%80%E4%BA%BA+%E4%BE%8B%E8%A1%8C%E8%AE%B0%E8%80%85%E4%BC%9A")),
    "国防部 (MND ZH)":             _prc("ZH", _gnews_zh("site:mod.gov.cn+OR+%E5%9B%BD%E9%98%B2%E9%83%A8%E5%8F%91%E8%A8%80%E4%BA%BA")),
    "国台办 (TAO ZH)":             _prc("ZH", _gnews_zh("%E5%9B%BD%E5%8F%B0%E5%8A%9E+%E5%8F%91%E8%A8%80%E4%BA%BA")),
    "商务部 (MOFCOM ZH)":          _prc("ZH", _gnews_zh("site:mofcom.gov.cn+OR+%E5%95%86%E5%8A%A1%E9%83%A8%E5%8F%91%E8%A8%80%E4%BA%BA")),
    "中国海警 (China Coast Guard ZH)": _prc("ZH", _windowed("中国海警 (黄岩岛 OR 仁爱礁 OR 仙宾礁 OR 铁线礁 OR 金门 OR 台湾 OR 钓鱼岛)", 2, "zh-CN")),
    "东部战区 (Eastern Theater Command ZH)": _prc("ZH", _windowed("东部战区 (发言人 OR 演练 OR 台岛 OR 战备警巡)", 2, "zh-CN")),
    "南部战区 (Southern Theater Command ZH)": _prc("ZH", _windowed("南部战区 (发言人 OR 南海 OR 黄岩岛 OR 例行巡航)", 2, "zh-CN")),
    # Relayed by the wires in English
    "MOFA Spokesperson":           _prc("EN", _gnews("%22Mao+Ning%22+OR+%22Lin+Jian%22+OR+%22Guo+Jiakun%22+spokesperson")),
    "MND Spokesperson":            _prc("EN", _gnews("%22Ministry+of+National+Defense%22+China+spokesperson+OR+%22Zhang+Xiaogang%22+OR+%22Jiang+Bin%22")),
    "Taiwan Affairs Office":       _prc("EN", _gnews("%22Taiwan+Affairs+Office%22+OR+%22TAO%22+spokesperson+China")),
    "Xi statements":               _prc("EN", _gnews("%22Xi+Jinping%22+said+OR+statement+OR+remarks+OR+address")),
    "Wang Yi statements":          _prc("EN", _gnews("%22Wang+Yi%22+China+foreign+minister+OR+%22Politburo%22")),
    "PRC MFA on the region":       _prc("EN", _windowed('"Chinese foreign ministry" (Taiwan OR India OR Philippines OR Vietnam OR "South China Sea" OR ASEAN)', 2)),
    "PRC Embassy Manila":          _prc("EN", _windowed('"Chinese Embassy" (Philippines OR Manila) (spokesperson OR statement)', 2, "en-PH")),
    "PRC Embassy New Delhi":       _prc("EN", _windowed('("Chinese Embassy" OR "Chinese ambassador") (India OR "New Delhi") (spokesperson OR statement OR said)', 2, "en-IN")),
}

PRC_PRESS_FEEDS = {
    # All three direct URLs returned 20 to 50 entries on 2026-12-03.
    "Xinhua English":              _prc("EN", "http://www.xinhuanet.com/english/rss/worldrss.xml", state_media=True),
    "People's Daily EN":           _prc("EN", ["http://en.people.cn/rss/China.xml", _gnews("site:en.people.cn")], state_media=True),
    "Global Times":                _prc("EN", ["https://www.globaltimes.cn/rss/outbrain.xml", _gnews("site:globaltimes.cn")], state_media=True),
    "China Daily Opinion":         _prc("EN", [_gnews("site:chinadaily.com.cn/opinion")]  # native opinion_rss.xml 404 on Dec 4 2026, dropped; no official replacement found
                                               , state_media=True),
    "CGTN":                        _prc("EN", _gnews("site:cgtn.com"), state_media=True),
    "PD signed commentary":        _prc("EN", _gnews("%22Zhongsheng%22+OR+%22Renzhongping%22+OR+%22Guojiping%22+People%27s+Daily"), state_media=True),
    "人民日报 (People's Daily ZH)": _prc("ZH", ["http://www.people.com.cn/rss/politics.xml", _gnews_zh("site:people.com.cn")], state_media=True),
    "新华社 (Xinhua ZH)":          _prc("ZH", _gnews_zh("site:news.cn"), state_media=True),
    "环球时报 (Global Times ZH)":  _prc("ZH", _gnews_zh("site:huanqiu.com"), state_media=True),
    "解放军报 (PLA Daily ZH)":     _prc("ZH", _gnews_zh("site:81.cn"), state_media=True),
    "新华社时评 (Xinhua commentary ZH)": _prc("ZH", _gnews_zh("%E6%96%B0%E5%8D%8E%E6%97%B6%E8%AF%84+OR+%E9%92%9F%E5%A3%B0+OR+%E4%BB%BB%E4%BB%B2%E5%B9%B3"), state_media=True),
    # China Media Group's services in the regions' own languages: what Beijing
    # tells these audiences directly. state_linked basis: PRC state-owned.
    "CRI हिंदी (China Media Group)":   _prc("HI", _windowed("site:hindi.cri.cn", 3, "hi-IN"), state_media=True),
    "CRI தமிழ் (China Media Group)":   _prc("TA", _windowed("site:tamil.cri.cn", 3, "ta-IN"), state_media=True),
    "CRI বাংলা (China Media Group)":   _prc("BN", _windowed("site:bengali.cri.cn", 3, "bn-IN"), state_media=True),
    "CRI Tiếng Việt (China Media Group)": _prc("VI", _windowed("site:vietnamese.cri.cn", 3, "vi-VN"), state_media=True),
    "CRI Indonesia (China Media Group)": _prc("ID", _windowed("site:indonesian.cri.cn", 3, "id-ID"), state_media=True),
    "CRI ไทย (China Media Group)":     _prc("TH", _windowed("site:thai.cri.cn", 3, "th-TH"), state_media=True),
    "CRI Filipino (China Media Group)": _prc("TL", _windowed("site:filipino.cri.cn", 3, "fil-PH"), state_media=True),
}


# ═════════════════════════════════════════════════════════════════════════════
# INTERNATIONAL WIRES ON CHINA (context only)
# ═════════════════════════════════════════════════════════════════════════════

WIRE_FEEDS = {
    "Reuters China":               _wire(_gnews("China+site:reuters.com")),
    "AP China":                    _wire(_gnews("China+site:apnews.com")),
    "AFP China":                   _wire(_gnews("China+site:afp.com")),
    "Bloomberg China":             _wire(_gnews("China+site:bloomberg.com")),
    # The three direct URLs below each returned 50 entries on 2026-12-03.
    "Nikkei Asia China":           _wire(["https://asia.nikkei.com/rss/feed/nar", _gnews("China+site:asia.nikkei.com")]),
    "SCMP":                        _wire("https://www.scmp.com/rss/91/feed"),
    "SCMP China":                  _wire(["https://www.scmp.com/rss/4/feed", _gnews("site:scmp.com/news/china")]),
}


# ═════════════════════════════════════════════════════════════════════════════
# OFFICIAL TRAVEL (visit: True; the pipeline shows these to the model as a block)
# ═════════════════════════════════════════════════════════════════════════════
#
# Both directions. Chinese party, state, military and provincial officials,
# special envoys and PLA Navy ships going to India or Southeast Asia; and
# leaders, ministers and politicians of India, Southeast Asia and Taiwan going
# to China. Host-side searches run in the host country's own press (the same
# site: limit as a relay search) and in its own language. Every feed here is
# gated to visit headlines (_VISIT_TERMS), in whatever language, so a search
# that names Xi Jinping cannot pour general news into a press list. When a
# press feed already carried the article, the press copy is kept and gains
# the visit flag (see _dedup).
#
# Officeholders named in a query are OR terms beside the office itself, so a
# reshuffle costs recall on one term and nothing else. The names are the ones
# in digest._POLITICAL_LEADERS (verified Dec 4 2026): Wang Yi, Li Qiang, Xi
# Jinping and Dong Jun on the owner's instruction, Zhao Leji as head of the
# legislature, and Liu Haixing, who has led the CPC International Department
# since Sep 30 2025 (Liu Jianchao was removed). Host-country names come from
# the same baseline. When a baseline name changes, change it here too.
#
# Round 3: the 35 visit feeds produced two entries in the Dec 4 2026 test
# issue. The host-side searches asked for the bare word "visit" beside the
# country's name; they now ask for the verbs a paper uses ("arrives", "trip",
# "to visit China", "arrives in Beijing") in each language, name the host
# country's own leaders, and add vice-ministerial, party, provincial and navy
# travel. A feed with several queries gets ONE search of seven outlets per
# query, so every query is kept inside the 30-word budget (see _site_limited).

_V_EN_OFFICIALS = ('("Wang Yi" OR "Li Qiang" OR "Xi Jinping" OR "Dong Jun" OR "Zhao Leji" OR "Liu Haixing") '
                   '(visit OR visits OR arrives OR trip) {c}')
_V_EN_OFFICES = ('("Chinese foreign minister" OR "Chinese premier" OR "Chinese defence minister" '
                 'OR "Chinese vice foreign minister" OR "Chinese vice premier" OR "Chinese delegation" '
                 'OR "Chinese envoy") (visit OR visits OR arrives) {c}')
_V_EN_TO_CHINA = ('({who} OR "Prime Minister" OR President OR "foreign minister") {c} '
                  '("visit to China" OR "visits China" OR "to visit China" OR "arrives in Beijing" OR "in Beijing")')
_V_EN_NAVY = ('("PLA Navy" OR "Chinese navy" OR "Chinese warship" OR "Chinese naval" OR "Peace Ark") '
              '("port call" OR docks OR docked OR "goodwill visit" OR arrives) {c}')


def _visit_en(country: str, who: str, name: str | None = None) -> dict:
    """The four English host-side searches for one country. `who` is its own
    leaders as OR terms (from digest._POLITICAL_LEADERS)."""
    c = name or country
    return _visit(country, "EN", _V_EN_OFFICIALS.format(c=c), _V_EN_OFFICES.format(c=c),
                  _V_EN_TO_CHINA.format(c=c, who=who), _V_EN_NAVY.format(c=c))


TAIWAN_VISIT_FEEDS = {
    # Cross-strait travel by opposition leaders, mayors, magistrates and legislators.
    "兩岸往來 在野黨與縣市首長":   _visit("Taiwan", "ZH-TW",
        "(國民黨 OR 民眾黨 OR 立委 OR 議員 OR 市長 OR 縣長) (訪中 OR 登陸 OR 赴陸 OR 訪陸 OR 赴中 OR 訪問團 OR 參訪團)",
        "(雙城論壇 OR 海峽論壇 OR 國共論壇 OR 國台辦主任 OR 宋濤 OR 王滬寧) (會見 OR 出席 OR 率團 OR 登場)",
        "(國民黨主席 OR 國民黨副主席 OR 馬英九 OR 前總統) (訪問大陸 OR 赴陸 OR 訪陸 OR 訪中 OR 抵達北京 OR 抵達廈門)"),
    "Taiwan cross-strait travel":  _visit("Taiwan", "EN",
        '(KMT OR TPP OR mayor OR lawmakers OR legislators OR councilors) ("visit to China" OR "trip to China" OR "visits China" OR "to visit China" OR "Twin-City Forum" OR "Straits Forum")',
        '("Ma Ying-jeou" OR "KMT chair" OR "KMT vice chair" OR "KMT delegation") ("Taiwan Affairs Office" OR "Song Tao" OR "in Beijing" OR "in Xiamen" OR "in Shanghai" OR mainland)'),
}

INDIA_VISIT_FEEDS = {
    "India: official travel with China": _visit("India", "EN",
        _V_EN_OFFICIALS.format(c="India"), _V_EN_OFFICES.format(c="India"),
        '(Modi OR Jaishankar OR "Rajnath Singh" OR Doval OR Misri OR "foreign secretary") '
        '("visit to China" OR "visits China" OR "to visit China" OR "arrives in Beijing" OR "in Beijing" OR "in Tianjin")',
        '("Chinese vice foreign minister" OR "Chinese delegation" OR "Chinese ambassador" OR "CPC delegation") '
        '("New Delhi" OR Delhi) (visit OR visits OR talks OR arrives OR meets)'),
    "भारत: चीन के साथ आधिकारिक यात्राएं": _visit("India", "HI",
        '("वांग यी" OR "ली कियांग" OR "शी जिनपिंग" OR "चीनी विदेश मंत्री" OR "चीनी प्रधानमंत्री" OR "चीनी रक्षा मंत्री") '
        '(दौरा OR दौरे OR यात्रा OR "भारत आएंगे" OR "भारत पहुंचे")',
        '(मोदी OR जयशंकर OR राजनाथ OR डोभाल OR "विदेश सचिव") '
        '("चीन दौरा" OR "चीन दौरे" OR "चीन यात्रा" OR "चीन पहुंचे" OR "बीजिंग पहुंचे" OR "चीन जाएंगे")'),
}

SEA_VISIT_FEEDS = {
    "Philippines: official travel with China": _visit_en("Philippines", "Marcos OR Lazaro OR Teodoro"),
    "Vietnam: official travel with China":     _visit_en("Vietnam", '"To Lam" OR "Le Minh Hung"'),
    "Việt Nam: chuyến thăm cấp cao với Trung Quốc": _visit("Vietnam", "VI",
        '("Vương Nghị" OR "Lý Cường" OR "Tập Cận Bình" OR "Đổng Quân" OR "Triệu Lạc Tế") (thăm OR "chuyến thăm" OR "sang thăm")',
        '("Tô Lâm" OR "Thủ tướng" OR "Tổng Bí thư" OR "Chủ tịch nước" OR "Bộ trưởng") ("thăm Trung Quốc" OR "tới Bắc Kinh" OR "đến Bắc Kinh")',
        '("Ngoại trưởng Trung Quốc" OR "Thủ tướng Trung Quốc" OR "đoàn đại biểu Trung Quốc" OR "tàu Hải quân Trung Quốc") (thăm OR "chuyến thăm")'),
    "Indonesia: official travel with China":   _visit_en("Indonesia", 'Prabowo OR "Arrmanatha Nasir" OR Sjafrie'),
    "Indonesia: kunjungan pejabat dengan Tiongkok": _visit("Indonesia", "ID",
        '("Wang Yi" OR "Li Qiang" OR "Xi Jinping" OR "Dong Jun" OR "Zhao Leji" OR "Menlu China" OR "Menlu Tiongkok" OR "PM China") (kunjungan OR berkunjung OR tiba OR lawatan)',
        '(Prabowo OR Presiden OR Menlu OR Menhan OR Wapres) ("kunjungan ke China" OR "kunjungan ke Tiongkok" OR "berkunjung ke China" OR "ke Beijing" OR "tiba di Beijing")'),
    "Malaysia: official travel with China":    _visit_en("Malaysia", 'Anwar OR "Mohamad Hasan" OR Agong'),
    "Malaysia: lawatan rasmi dengan China":    _visit("Malaysia", "MS",
        '("Wang Yi" OR "Li Qiang" OR "Xi Jinping" OR "Dong Jun" OR "Zhao Leji" OR "Menteri Luar China" OR "Perdana Menteri China") (lawatan OR melawat OR tiba)',
        '(Anwar OR "Perdana Menteri" OR "Menteri Luar" OR "Menteri Pertahanan" OR Agong) ("lawatan ke China" OR "lawatan rasmi ke China" OR "melawat China" OR "ke Beijing" OR "tiba di Beijing")'),
    "马来西亚：与中国的官方往来":   _visit("Malaysia", "ZH",
        "(王毅 OR 李强 OR 习近平 OR 董军 OR 赵乐际 OR 安华 OR 首相 OR 外长) (访问 OR 到访 OR 访华 OR 抵达 OR 会见) 马来西亚"),
    "Singapore: official travel with China":   _visit_en("Singapore", '"Lawrence Wong" OR Balakrishnan OR Tharman'),
    "新加坡：与中国的官方往来":     _visit("Singapore", "ZH",
        "(王毅 OR 李强 OR 习近平 OR 董军 OR 赵乐际 OR 黄循财 OR 总理 OR 外长) (访问 OR 到访 OR 访华 OR 抵达 OR 会见) 新加坡"),
    "Thailand: official travel with China":    _visit_en("Thailand", "Anutin OR Sihasak"),
    "ไทย: การเยือนระดับสูงกับจีน": _visit("Thailand", "TH",
        '("หวัง อี้" OR "หลี่ เฉียง" OR "สี จิ้นผิง" OR "รัฐมนตรีต่างประเทศจีน" OR "นายกรัฐมนตรีจีน" OR "รัฐมนตรีกลาโหมจีน") (เยือน OR เยือนไทย OR เดินทางถึง)',
        '(นายกรัฐมนตรี OR อนุทิน OR รัฐมนตรีต่างประเทศ OR สีหศักดิ์ OR รัฐมนตรีกลาโหม) ("เยือนจีน" OR "เยือนปักกิ่ง" OR "เดินทางเยือนจีน" OR "ถึงปักกิ่ง")'),
    "Cambodia: official travel with China":    _visit_en("Cambodia", '"Hun Manet" OR "Prak Sokhonn"'),
    "កម្ពុជា៖ ទស្សនកិច្ចជាមួយចិន":  _visit("Cambodia", "KM", "ចិន (ទស្សនកិច្ច OR ដំណើរទស្សនកិច្ច OR ទទួលជួប)"),
    "Myanmar: official travel with China":     _visit_en("Myanmar", '"Min Aung Hlaing"'),
    "မြန်မာ၊ တရုတ် ခရီးစဉ်များ":     _visit("Myanmar", "MY", "တရုတ် (ခရီးစဉ် OR လာရောက်လည်ပတ် OR တွေ့ဆုံ)"),
    "Laos: official travel with China":        _visit_en("Laos", "Thongloun OR Saleumxay OR Thongsavanh"),
    "Brunei: official travel with China":      _visit_en("Brunei", 'Sultan OR "Prince Mateen"'),
    "Timor-Leste: official travel with China": _visit_en("Timor-Leste", '"Ramos-Horta" OR Xanana', '"Timor-Leste"'),
    # PLA Navy and China Coast Guard ships in Southeast Asian ports, from the
    # region's English papers.
    "PLA Navy port calls in Southeast Asia":   _visit("ASEAN", "EN",
        '("Chinese navy" OR "PLA Navy" OR "Chinese warship" OR "Chinese naval" OR "Chinese coast guard ship" OR "Peace Ark" OR "Qi Jiguang") '
        '("port call" OR docks OR docked OR "goodwill visit" OR "arrives in")'),
    # Travel below the level of the names above: provincial leaders (Yunnan and
    # Guangxi border the region), party-to-party delegations, vice ministers
    # and special envoys.
    "Chinese provincial, party and vice-ministerial delegations in Southeast Asia": _visit("ASEAN", "EN",
        '(Yunnan OR Guangxi OR Guangdong OR Hainan OR Fujian) ("party secretary" OR governor OR delegation) (visit OR visits OR meets OR arrives)',
        '("Communist Party of China" OR CPC OR "International Department" OR "Liu Haixing" OR "Zhao Leji" OR "National People\'s Congress") delegation (visit OR visits OR meets)',
        '("Chinese vice foreign minister" OR "Chinese vice premier" OR "Chinese special envoy" OR "Chinese assistant foreign minister") (visit OR visits OR meets OR arrives)'),
}

_V_ZH_MAINLAND = "(印度 OR 越南 OR 老挝 OR 柬埔寨 OR 缅甸 OR 泰国)"
_V_ZH_MARITIME = "(菲律宾 OR 印尼 OR 印度尼西亚 OR 马来西亚 OR 新加坡 OR 文莱 OR 东帝汶)"
_V_ZH_OFFICIALS = "(王毅 OR 李强 OR 习近平 OR 董军 OR 赵乐际 OR 丁薛祥 OR 副外长) (访问 OR 抵达 OR 出访)"
_V_ZH_TO_CHINA = ('(访华 OR 访问中国 OR 抵达北京 OR 抵京 OR "对中国进行") '
                  "(总理 OR 总统 OR 外长 OR 防长 OR 总书记 OR 主席 OR 国王 OR 苏丹)")
_V_ZH_HOSTS = "(习近平 OR 李强 OR 王毅 OR 赵乐际) (会见 OR 会谈 OR 举行会谈)"

PRC_VISIT_FEEDS = {
    # The foreign ministry's own notices: "应…邀请，…将于…访问" and the
    # spokesperson's announcements, for travel in both directions.
    "外交部 出访与来访公告 (MFA visit notices ZH)": _prc("ZH", [
        *_windowed("(将于 OR 应邀 OR 发言人宣布) (访问 OR 访华) (site:fmprc.gov.cn OR site:mfa.gov.cn)", 3, "zh-CN"),
        *_windowed("外交部发言人宣布 (访问 OR 访华)", 3, "zh-CN")], visit=True),
    "MFA visit announcements (EN)": _prc("EN", [
        *_windowed('"Foreign Ministry Spokesperson" (announcement OR announces) (visit OR "will pay") '
                   "(site:fmprc.gov.cn OR site:mfa.gov.cn)", 3),
        *_windowed('"at the invitation of" (China OR Chinese) ("official visit" OR "state visit")', 3)], visit=True),
    "中方出访 南亚与中南半岛 (PRC officials abroad ZH, mainland)": _prc("ZH",
        _windowed(f"{_V_ZH_OFFICIALS} {_V_ZH_MAINLAND}", 3, "zh-CN"), visit=True),
    "中方出访 海洋东南亚 (PRC officials abroad ZH, maritime)": _prc("ZH",
        _windowed(f"{_V_ZH_OFFICIALS} {_V_ZH_MARITIME}", 3, "zh-CN"), visit=True),
    "来华访问 南亚与中南半岛 (visits to China ZH, mainland)": _prc("ZH",
        _windowed(f"{_V_ZH_TO_CHINA} {_V_ZH_MAINLAND}", 3, "zh-CN"), visit=True),
    "来华访问 海洋东南亚 (visits to China ZH, maritime)": _prc("ZH",
        _windowed(f"{_V_ZH_TO_CHINA} {_V_ZH_MARITIME}", 3, "zh-CN"), visit=True),
    # Who Xi, Li, Wang and Zhao received: a visitor's arrival is seldom
    # announced under the word 访华, but the meeting always is.
    "北京会见 南亚与中南半岛 (Beijing meetings ZH, mainland)": _prc("ZH",
        _windowed(f"{_V_ZH_HOSTS} {_V_ZH_MAINLAND}", 3, "zh-CN"), visit=True),
    "北京会见 海洋东南亚 (Beijing meetings ZH, maritime)": _prc("ZH",
        _windowed(f"{_V_ZH_HOSTS} {_V_ZH_MARITIME}", 3, "zh-CN"), visit=True),
    "Beijing meetings with regional leaders (EN)": _prc("EN", _windowed(
        '("Xi Jinping" OR "Li Qiang" OR "Wang Yi" OR "Zhao Leji") (meets OR "holds talks with") '
        "(Indian OR Vietnamese OR Lao OR Cambodian OR Thai OR Malaysian OR Indonesian OR Philippine OR Singaporean OR Myanmar) "
        "(site:fmprc.gov.cn OR site:mfa.gov.cn OR site:news.cn)", 3), visit=True),
    # state_linked basis: PRC state-owned media.
    "Xinhua / CGTN visit reports":  _prc("EN", _windowed(
        '("to visit" OR "will visit" OR "arrives in" OR "official visit" OR "state visit") (China OR Chinese) '
        "(site:news.cn OR site:xinhuanet.com OR site:cgtn.com)", 3), state_media=True, visit=True),
    # The International Department's own site (Dec 8 2026 party research): the
    # minister's and vice-ministers' meetings, where its readouts with the region's
    # parties are posted (2025-26 readouts with Laos, Vietnam, Cambodia, DAP, Golkar,
    # Gerindra). Google News only; no feed was seen.
    "中联部 网站 (ILD site ZH)":    _prc("ZH", _gnews_zh("site:idcpc.org.cn")),
    "ILD site (EN)":               _prc("EN", _gnews("site:idcpc.org.cn/english2023")),
    # The CPC International Department, by office and by its head.
    "中联部 对外交往 (CPC International Department ZH)": _prc("ZH", _windowed(
        "(中联部 OR 中联部部长 OR 刘海星) (会见 OR 访问 OR 率中共代表团) (越南 OR 老挝 OR 柬埔寨 OR 印度 OR 马来西亚 OR 印尼 OR 泰国)", 3, "zh-CN"), visit=True),
    # Provincial leaders abroad; Yunnan and Guangxi lead most of the traffic.
    "省区市领导出访 (provincial leaders abroad ZH)": _prc("ZH", _windowed(
        "(省委书记 OR 省长 OR 自治区党委书记 OR 自治区主席 OR 云南省 OR 广西) (率团访问 OR 率代表团访问 OR 出访) "
        "(越南 OR 老挝 OR 柬埔寨 OR 缅甸 OR 泰国 OR 马来西亚 OR 印尼 OR 新加坡)", 3, "zh-CN"), visit=True),
    "海军出访与靠泊 (PLA Navy port calls ZH)": _prc("ZH", _windowed(
        "(海军舰艇 OR 舰艇编队 OR 戚继光舰 OR 和平方舟 OR 海警舰艇) (友好访问 OR 技术停靠 OR 靠泊 OR 抵达)", 3, "zh-CN"), visit=True),
    "国台办 会见台湾政党与县市长 (TAO meetings ZH)": _prc("ZH", _windowed(
        "(宋涛 OR 国台办 OR 王沪宁) 会见 (国民党 OR 民众党 OR 参访团 OR 双城论坛 OR 县市长 OR 马英九)", 3, "zh-CN"), visit=True),
}


# ─────────────────────────────────────────────────────────────────────────────
# REGISTRY
# ─────────────────────────────────────────────────────────────────────────────

# (region, kind, feeds, window in hours). Order is dedup priority: when the
# same story arrives twice, the earlier group keeps it, so a ministry's own
# release beats the paper that reported it, an opinion page keeps its analysis
# tag ahead of the paper's general feed, and a regional paper beats a wire.
# The analysis and visit groups are kind "press": the contract has two kinds,
# and the `editorial` and `visit` flags are what set those articles apart.
# Dec 8 2026: the brief covers the ASEAN states only, by country, from five
# perspectives (government, party, press, scholars, business). Taiwan and India feeds
# stay in the registry but are not collected; add a region here to bring it back.
ACTIVE_REGIONS = ("sea", "wire")
# Dec 8 2026, Andy: "just the 11 countries in ASEAN". Feeds tagged ASEAN (the
# Secretariat, Asia News Network) are not collected; the two ASEAN-wide visit
# searches still feed the Visits panel.
INACTIVE_COUNTRIES = ("ASEAN",)


def _business(country: str, lang: str, *queries: str) -> dict:
    """A search of the country's own press for its business community on
    China: chambers, federations, investment bodies, company groups. Feeds the
    Business perspective; a headline must still carry a China term."""
    spec = _topic(country, lang, *queries)
    spec["business"] = True
    return spec


def _party(country: str, lang: str, *queries: str) -> dict:
    """A search of the country's own press for its political parties on China:
    party statements, and exchanges with the Communist Party of China. Feeds
    the Party perspective; a headline must still carry a China term."""
    spec = _topic(country, lang, *queries)
    spec["party"] = True
    return spec


def _party_site(country: str, lang: str, domain: str, native: str | None = None, **kw) -> dict:
    """A party's own site or paper. Collected as press (it is not the
    government), tagged for the Party perspective."""
    spec = _press(country, lang, domain, native, **kw)
    spec["party"] = True
    return spec


def _business_site(country: str, lang: str, domain: str, native: str | None = None, **kw) -> dict:
    """A chamber, federation, business association or investment agency's own
    site. Collected as press, tagged for the Business perspective."""
    spec = _press(country, lang, domain, native, **kw)
    spec["business"] = True
    return spec


_BIZ_EN = ('("chamber of commerce" OR "business federation" OR "business council" OR '
           '"business groups" OR "business community" OR investors OR manufacturers OR exporters) '
           '(China OR Chinese OR Beijing)')
SEA_BUSINESS_FEEDS = {
    "Philippine business on China": _business("Philippines", "EN",
        '(FFCCCII OR PCCI OR "Makati Business Club" OR "Philippine Exporters" OR PEZA) (China OR Chinese)'),
    "Vietnamese business on China": _business("Vietnam", "VI",
        '(VCCI OR "hiệp hội doanh nghiệp" OR "doanh nghiệp") ("Trung Quốc")'),
    "Indonesian business on China": _business("Indonesia", "ID",
        '(KADIN OR Apindo OR HIPMI OR pengusaha OR investor) (China OR Tiongkok)'),
    "Malaysian business on China": _business("Malaysia", "EN",
        '(ACCCIM OR FMM OR MCCC OR "Malaysia-China Chamber" OR SMI OR investors) (China OR Chinese)'),
    "马来西亚华商与中国 (Malaysia, Chinese press)": _business("Malaysia", "ZH",
        '(中华总商会 OR 商联会 OR 厂商公会 OR 商会 OR 中资) 中国'),
    "Singapore business on China": _business("Singapore", "EN",
        '(SBF OR SCCCI OR "Singapore Business Federation" OR "Enterprise Singapore" OR investors) (China OR Chinese)'),
    "Thai business on China": _business("Thailand", "TH",
        '(สภาหอการค้า OR สภาอุตสาหกรรม OR หอการค้าไทย-จีน OR ผู้ประกอบการ OR นักลงทุน) จีน'),
    "Cambodian business on China": _business("Cambodia", "EN",
        '("Cambodia Chamber of Commerce" OR "Chinese Chamber" OR CDC OR investors OR "special economic zone") (China OR Chinese)'),
    "Myanmar business on China": _business("Myanmar", "EN",
        '(UMFCCI OR "Myanmar-China" OR investors OR "economic corridor" OR CMEC) (China OR Chinese)'),
    "Lao business on China": _business("Laos", "EN",
        '("Lao National Chamber" OR LNCCI OR investors OR "Laos-China Railway" OR "special economic zone") (China OR Chinese)'),
    "Brunei business on China": _business("Brunei", "EN",
        '("Hengyi" OR "Chinese Chamber" OR investors OR "Muara Besar" OR BEDB) (China OR Chinese)'),
}

# The Party perspective (Dec 8 2026, Andy: "make party orgs a fifth line"): each
# country's own press on its parties and China, above all party-to-party exchanges
# with the Communist Party of China. Party sites and papers are added below from the
# party research. Brunei has no political party of note and no search.
SEA_PARTY_FEEDS = {
    "Vietnamese party on China": _party("Vietnam", "VI",
        '("Đảng Cộng sản Trung Quốc" OR "Ban Đối ngoại Trung ương" OR "Ban Liên lạc Đối ngoại" OR "đoàn đại biểu Đảng") "Trung Quốc"'),
    "Lao party on China": _party("Laos", "EN",
        '("Lao People\'s Revolutionary Party" OR LPRP OR "Party Central Committee") (China OR Chinese OR CPC)'),
    "Cambodian party on China": _party("Cambodia", "EN",
        '("Cambodian People\'s Party" OR CPP OR "Candlelight Party" OR FUNCINPEC) (China OR Chinese OR CPC)'),
    "Malaysian parties on China": _party("Malaysia", "EN",
        '(UMNO OR MCA OR DAP OR PKR OR PAS OR Gerakan OR Bersatu) ("Communist Party of China" OR CPC OR China)'),
    "马来西亚政党与中国 (Malaysia, Chinese press)": _party("Malaysia", "ZH",
        '(马华 OR 巫统 OR 行动党 OR 公正党 OR 伊党 OR 民政党) (中共 OR 中联部 OR 中国共产党)'),
    "Singapore parties on China": _party("Singapore", "EN",
        '("People\'s Action Party" OR "Workers\' Party" OR "Progress Singapore Party") (China OR CPC)'),
    "Indonesian parties on China": _party("Indonesia", "ID",
        '("PDI Perjuangan" OR PDIP OR Golkar OR Gerindra OR PKB OR NasDem OR PKS OR Demokrat) ("Partai Komunis China" OR "Partai Komunis Tiongkok" OR PKC OR China OR Tiongkok)'),
    "Philippine parties on China": _party("Philippines", "EN",
        '(Lakas-CMD OR "Partido Federal" OR Nacionalista OR "Liberal Party" OR Akbayan OR Makabayan OR PDP-Laban) (China OR Chinese OR CPC)'),
    "Thai parties on China": _party("Thailand", "TH",
        '(พรรคเพื่อไทย OR พรรคภูมิใจไทย OR พรรคประชาชน OR พรรคประชาธิปัตย์ OR พรรครวมไทยสร้างชาติ OR พรรคคอมมิวนิสต์จีน) จีน'),
    "Myanmar parties on China": _party("Myanmar", "EN",
        '(USDP OR NLD OR "National Unity Government" OR "Union Solidarity and Development Party") (China OR Chinese OR CPC)'),
    "Timor-Leste parties on China": _party("Timor-Leste", "EN",
        '(CNRT OR Fretilin OR "Democratic Party" OR KHUNTO) (China OR Chinese)'),
}

# Party sites, party papers and party searches from the Dec 8 2026 party research.
# Every domain was confirmed by a dated 2025-2026 page found through web search (the
# evidence line above each); none was fetched from the build container and no native
# feed was seen. Low-confidence rows were left out: Pasaxon (already collected as
# press), Alounmai, the Ho Chi Minh Academy, the Fatherland Front, Gerakan, PKB, USDP,
# CNRT, FRETILIN and the Candlelight Party. Brunei has no party of consequence.
SEA_PARTY_SITES = {
    # evidence: https://tulieuvankien.dangcongsan.vn/he-thong-van-ban/van-ban-cua-dang/quyet-dinh-so-492-qd-tw-ngay-16-10-2026-cua-bo-chinh-tri-ve-viec-doi-ten-dang-uy-mat-tran-to-quoc-cac-doan-the-trung-uon.html?categoryId=102000092
    'Báo điện tử Đảng Cộng sản Việt Nam (CPV Online Newspaper)': _party_site('Vietnam', 'VI', 'dangcongsan.vn', state_linked=True),  # Vietnam: Communist Party of Vietnam is the sole legal party; organ of its Central Committee
    # evidence: https://en.dangcongsan.vn/about-us.html
    'Communist Party of Vietnam Online Newspaper (EN)': _party_site('Vietnam', 'EN', 'en.dangcongsan.vn', state_linked=True),  # Vietnam: Communist Party of Vietnam is the sole legal party; organ of its Central Committee
    # evidence: https://dangcongsan.org.vn/noidung/tintuc/lists/xaydungdang/view_detail.aspx?itemid=2699
    'Cổng TTĐT Đảng Cộng sản Việt Nam (CPV portal, dangcongsan.org.vn)': _party_site('Vietnam', 'VI', 'dangcongsan.org.vn', state_linked=True),  # Vietnam: Communist Party of Vietnam is the sole legal party; organ of its Central Committee
    # evidence: https://hssk.tapchicongsan.org.vn/an-pham/tap-chi-cong-san-1079-2-2026-52.html
    'Tạp chí Cộng sản (Communist Review)': _party_site('Vietnam', 'VI', 'tapchicongsan.org.vn', state_linked=True),  # Vietnam: Communist Party of Vietnam is the sole legal party; organ of its Central Committee
    # evidence: https://hdll.vn/vi/tin-tuc/dong-chi-nguyen-xuan-thang-tham-va-lam-viec-voi-hoc-vien-can-bo-dien-an-tinh-thiem-tay-trung-quoc.html
    'Hội đồng Lý luận Trung ương (Central Theoretical Council)': _party_site('Vietnam', 'VI', 'hdll.vn', state_linked=True),  # Vietnam: Communist Party of Vietnam is the sole legal party; organ of its Central Committee
    # evidence: https://nhandan.vn/dac-phai-vien-cua-tong-bi-thu-to-lam-hoi-dam-voi-truong-ban-lien-lac-doi-ngoai-trung-uong-trung-quoc-post941102.html
    'Ban Đối ngoại Trung ương / quan hệ Đảng - Đảng Việt Trung (query, VI)': _party('Vietnam', 'VI', '"Đảng Cộng sản Trung Quốc" (hội đàm OR tiếp OR "đoàn đại biểu" OR "Ban Liên lạc Đối ngoại")'),
    # evidence: https://www.idcpc.org.cn/english2023/bzhd/202601/t20260115_168607.html
    'ພັກ ປະຊາຊົນປະຕິວັດລາວ ກັບ ພັກກອມມູນິດຈີນ LPRP-CPC exchanges (query, LO)': _party('Laos', 'LO', 'ພັກກອມມູນິດຈີນ OR "ພັກກອມມູນິດ ຈີນ" OR "ຄະນະພົວພັນຕ່າງປະເທດສູນກາງພັກ"'),
    # evidence: https://kpl.gov.la/En/detail.aspx?id=96387
    'LPRP and Communist Party of China (query, EN)': _party('Laos', 'EN', '("Lao People\'s Revolutionary Party" OR LPRP) ("Communist Party of China" OR CPC)'),
    # evidence: https://www.cpp.org.kh/en/details/468948
    "គណបក្សប្រជាជនកម្ពុជា Cambodian People's Party (EN)": _party_site('Cambodia', 'EN', 'cpp.org.kh/en', state_linked=True),  # Cambodia: de facto one-party rule by the Cambodian People's Party, which controls government, Senate and National Assembly
    # evidence: https://www.cpp.org.kh/en/details/469060
    "គណបក្សប្រជាជនកម្ពុជា Cambodian People's Party (Khmer)": _party_site('Cambodia', 'KM', 'cpp.org.kh', state_linked=True),  # Cambodia: de facto one-party rule by the Cambodian People's Party, which controls government, Senate and National Assembly
    # evidence: https://www.cpp.org.kh/en/details/468948
    'គណបក្សប្រជាជនកម្ពុជា និង បក្សកុម្មុយនិស្តចិន CPP-CPC exchanges (query, KM)': _party('Cambodia', 'KM', '"បក្សកុម្មុយនិស្តចិន" OR "គណបក្សកុម្មុយនិស្តចិន"'),
    # evidence: https://www.cpp.org.kh/en/details/468935
    "Cambodian People's Party and CPC (query, EN)": _party('Cambodia', 'EN', '("Cambodian People\'s Party" OR CPP) ("Communist Party of China" OR CPC OR "International Department")'),
    # evidence: https://www.mca.org.my/1/Content/SinglePage?_param1=07-022026-105566-02-202607&_param2=TS
    '马来西亚华人公会 Malaysian Chinese Association (MCA)': _party_site('Malaysia', 'ZH', 'mca.org.my'),
    # evidence: https://umno-online.my/2026/10/02/ahmad-zahid-terima-kunjungan-hormat-perpisahan-duta-besar-china/
    'Pertubuhan Kebangsaan Melayu Bersatu UMNO Online': _party_site('Malaysia', 'MS', 'umno-online.my'),
    # evidence: https://dapmalaysia.org/cn/2026/02/13/%E5%90%84%E5%B7%9E%E9%A6%96%E5%BA%9C%E5%85%A8%E9%9D%A2%E6%8E%A8%E8%A1%8Cbas-my-%E9%99%86%E5%85%86%E7%A6%8F%EF%BC%9A%E4%BA%A4%E9%80%9A%E9%83%A8%E9%A6%96%E8%A6%81%E4%BB%BB%E5%8A%A1/
    'Democratic Action Party DAP (EN/BM/ZH)': _party_site('Malaysia', 'ZH', 'dapmalaysia.org'),
    # evidence: https://keadilanrakyat.org/general/ucapan-dasar-kongres-nasional-keadilan-2026-ke-19/
    'Parti Keadilan Rakyat (PKR)': _party_site('Malaysia', 'MS', 'keadilanrakyat.org'),
    # evidence: https://harakahdaily.net/2026/12/08/pas-bawa-ekonomi-yang-terbuka-kepada-semua-kaum/
    'Harakah Daily (PAS party paper)': _party_site('Malaysia', 'MS', 'harakahdaily.net'),
    # evidence: https://berita.pas.org.my/2026/06/14/semua-keputusan-pas-perkasa-agenda-penyatuan-ummah/
    'Berita PAS (Parti Islam Se-Malaysia)': _party_site('Malaysia', 'MS', 'berita.pas.org.my'),
    # evidence: https://www.idcpc.org.cn/bzhd/wshd/202603/t20260312_168800.html
    'Malaysian parties and the CPC (query, ZH)': _party('Malaysia', 'ZH', '(马华 OR 行动党 OR 民政党 OR 人联党 OR 巫统 OR 公正党) (中共 OR 中联部 OR 中国共产党)'),
    # evidence: https://umno-online.my/2026/10/02/ahmad-zahid-terima-kunjungan-hormat-perpisahan-duta-besar-china/
    'Parti politik Malaysia dan Parti Komunis China (query, MS)': _party('Malaysia', 'MS', '(UMNO OR PKR OR PAS OR Bersatu OR DAP OR MCA) ("Parti Komunis China" OR "CPC" OR "delegasi parti")'),
    # evidence: https://www.pap.org.sg/featured/pap-hosts-a-delegation-from-communist-party-of-china/
    "People's Action Party (PAP)": _party_site('Singapore', 'EN', 'pap.org.sg'),
    # evidence: https://petir.sg/2026/02/05/friendship-goodwill-and-understanding-different-leadership-approaches-the-importance-of-our-partys-study-visit-to-china/
    'Petir (PAP party magazine)': _party_site('Singapore', 'EN', 'petir.sg'),
    # evidence: https://www.wp.sg/news/workers-party-national-day-message-2026
    "The Workers' Party": _party_site('Singapore', 'EN', 'wp.sg'),
    # evidence: https://www.pap.org.sg/events/desmond-lee-leads-pap-delegation-on-a-study-trip-to-china/
    'Singapore parties on China (query, EN)': _party('Singapore', 'EN', '("People\'s Action Party" OR PAP OR "Workers\' Party") ("Communist Party of China" OR CPC OR "study trip to China")'),
    # evidence: https://www.pap.org.sg/featured/pap-hosts-a-delegation-from-communist-party-of-china/
    '新加坡政党与中共 (query, ZH)': _party('Singapore', 'ZH', '(人民行动党 OR 工人党) (中共 OR 中联部 OR 中国共产党)'),
    # evidence: https://gerindra.id/2026/09/22/bertemu-wang-huning-di-beijing-ahmad-muzani-tegaskan-dukungan-mpr-terhadap-one-china-policy/
    'Partai Gerindra': _party_site('Indonesia', 'ID', 'gerindra.id'),
    # evidence: https://www.partaigolkar.com/2024/08/01/menko-airlangga-bertemu-sun-haiyan-golkar-diundang-pkt-studi-makan-gizi-gratis-ke-cina/
    'Partai Golongan Karya (Golkar)': _party_site('Indonesia', 'ID', 'partaigolkar.com'),
    # evidence: https://www.pdiperjuangan.id/berita
    'PDI Perjuangan': _party_site('Indonesia', 'ID', 'pdiperjuangan.id'),
    # evidence: https://partainasdem.id/2026/06/02/perkuat-kerja-sama-internasional-untuk-mendukung-pembangunan-daerah/
    'Partai NasDem': _party_site('Indonesia', 'ID', 'partainasdem.id'),
    # evidence: https://fraksi.pks.id/2026/09/24/pengurus-dpp-partai-keadilan-sejahtera-pks-melakukan-kunjungan-silaturahmi-ke-kantor-dpp-partai-golkar/
    'Partai Keadilan Sejahtera (PKS)': _party_site('Indonesia', 'ID', 'pks.id'),
    # evidence: https://www.idcpc.org.cn/lldt/202604/t20260428_169232.html
    'Partai Indonesia dan Partai Komunis Tiongkok (query, ID)': _party('Indonesia', 'ID', '("Partai Komunis Tiongkok" OR "Partai Komunis China" OR PKT) (Gerindra OR Golkar OR PDIP OR "PDI Perjuangan" OR PKB OR NasDem OR PKS OR delegasi)'),
    # evidence: https://akbayan.org.ph/news/akbayan-to-govt-formulate-strategy-to-remove-illegal-chinese-structures-in-panatag-shoal
    'Akbayan Partylist': _party_site('Philippines', 'EN', 'akbayan.org.ph'),
    # evidence: https://liberal.ph/tag/west-philippine-sea/
    'Liberal Party of the Philippines': _party_site('Philippines', 'EN', 'liberal.ph'),
    # evidence: https://abs-cbn.com/news/nation/2026/1/21/lp-akbayan-ml-call-china-s-warning-vs-ph-officials-reckless-escalation-1740
    'Philippine parties on China (query, EN)': _party('Philippines', 'EN', '("Lakas-CMD" OR "Partido Federal" OR PFP OR Nacionalista OR "Liberal Party" OR Akbayan OR Makabayan OR "Mamamayang Liberal") (China OR "West Philippine Sea")'),
    # evidence: https://balita.mb.com.ph/2026/01/21/liberal-akbayan-ml-partylist-umalma-sa-umanoy-pagbabanta-ng-china/
    'Mga partido at Tsina (query, FIL)': _party('Philippines', 'TL', '(partido OR Akbayan OR Lakas OR "Liberal Party" OR Makabayan) (Tsina OR China) ("West Philippine Sea" OR embahada)'),
    # evidence: https://www.ptp.or.th/archives/51311
    'พรรคเพื่อไทย Pheu Thai Party': _party_site('Thailand', 'TH', 'ptp.or.th'),
    # evidence: https://bhumjaithai.com/
    'พรรคภูมิใจไทย Bhumjaithai Party': _party_site('Thailand', 'TH', 'bhumjaithai.com'),
    # evidence: https://peoplesparty.or.th/shadow-cabinet-tag/%E0%B8%AD%E0%B8%B2%E0%B8%8A%E0%B8%8D%E0%B8%B2%E0%B8%81%E0%B8%A3%E0%B8%A3%E0%B8%A1%E0%B8%88%E0%B8%B5%E0%B8%99/
    "พรรคประชาชน People's Party": _party_site('Thailand', 'TH', 'peoplesparty.or.th'),
    # evidence: https://www.democrat.or.th/071269-1/
    'พรรคประชาธิปัตย์ Democrat Party': _party_site('Thailand', 'TH', 'democrat.or.th'),
    # evidence: https://www.ptp.or.th/archives/51311
    'พรรคการเมืองไทย กับ พรรคคอมมิวนิสต์จีน (query, TH)': _party('Thailand', 'TH', '"พรรคคอมมิวนิสต์จีน" (เพื่อไทย OR ภูมิใจไทย OR พรรคประชาชน OR ประชาธิปัตย์ OR กล้าธรรม OR คณะผู้แทน)'),
    # evidence: https://www.idcpc.org.cn/bzhd/wshd/202609/t20260901_170060.html
    '泰国政党与中共 (query, ZH)': _party('Thailand', 'ZH', '(为泰党 OR 自豪泰党 OR 人民党 OR 民主党) (中共 OR 中联部 OR 中国共产党) 泰国'),
    # evidence: https://www.nugmyanmar.org/statement-on-engagements-with-the-military-junta-new-investments-and-economic-and-infrastructure-related-agreements-in-myanmar/
    'National Unity Government of Myanmar (NLD-led, in exile)': _party_site('Myanmar', 'EN', 'nugmyanmar.org'),
    # evidence: https://mofa.nugmyanmar.org/statements/
    'NUG Ministry of Foreign Affairs statements': _party_site('Myanmar', 'EN', 'mofa.nugmyanmar.org'),
    # evidence: https://www.irrawaddy.com/news/burma/beijing-boosts-ties-with-myanmar-militarys-proxy-party-amid-poll-plan.html
    'USDP / NLD / NUG နှင့် တရုတ်ကွန်မြူနစ်ပါတီ (query, MY)': _party('Myanmar', 'MY', '"တရုတ်ကွန်မြူနစ်ပါတီ" OR (ကြံ့ခိုင်ဖွံ့ဖြိုးရေးပါတီ တရုတ်)'),
    # evidence: https://www.irrawaddy.com/news/burma/myanmar-delegation-including-hardline-pro-junta-politicians-visits-china.html
    'Myanmar parties and the CPC (query, EN)': _party('Myanmar', 'EN', '(USDP OR NLD OR "National Unity Government" OR UWSA OR MNDAA OR TNLA OR "Arakan Army") ("Communist Party of China" OR CPC OR Beijing)'),
    # evidence: https://en.people.cn/n3/2024/0802/c90000-20201690.html
    'Partidu sira no Xina (query, TL/PT)': _party('Timor-Leste', 'PT', '(CNRT OR FRETILIN OR PLP OR KHUNTO) (China OR Xina OR "Partido Comunista da China" OR "Communist Party of China")'),
    # evidence: https://www.idcpc.org.cn/bzhd/wshd/202505/t20250526_167012.html
    'ASEAN parties and the CPC (query, EN)': _party('ASEAN', 'EN', '("Communist Party of China" OR CPC) ("political parties" OR "party delegation") (ASEAN OR "Southeast Asia" OR "Lancang-Mekong" OR ICAPP)'),
}

# Business bodies and searches from the Dec 8 2026 business research: chambers,
# ethnic Chinese associations, investment agencies (tagged business), and business
# papers (plain press, so general China economy news stays out of the Business line).
# Same evidence rule as above. PRC business bodies in the region (the China
# chambers in Indonesia, Malaysia, Singapore, Thailand, Cambodia and Laos) have no
# confirmed site; the searches name them.
SEA_BUSINESS_SITES = {
    # evidence: https://kadin.id/en/kabar/kadin-indonesia-komitmen-jaga-relasi-dengan-china/
    'Kamar Dagang dan Industri Indonesia (KADIN) Indonesian Chamber of Commerce and Industry': _business_site('Indonesia', 'ID', 'kadin.id'),
    # evidence: https://apindo.or.id/en/news/opening-new-investment-opportunities-beijing-yingtai-international-partners-with-apindo-and-psmti-central-sulawesi
    "Asosiasi Pengusaha Indonesia (APINDO) Employers' Association of Indonesia": _business_site('Indonesia', 'ID', 'apindo.or.id'),
    # evidence: https://bkpm.go.id/id/info/siaran-pers/35-kesepakatan-bisnis-indonesia-tiongkok-diteken-di-shenzhen-rencana-investasi-tembus-rp274-triliun
    'Kementerian Investasi dan Hilirisasi/BKPM Ministry of Investment and Downstreaming': _business_site('Indonesia', 'ID', 'bkpm.go.id/id/info/siaran-pers', state_linked=True),  # Indonesia: government ministry
    # evidence: https://nasional.kontan.co.id/news/investasi-china-di-indonesia-masih-kuat-fokus-pada-hilirisasi-dan-ekonomi-digital
    'Kontan': _press('Indonesia', 'ID', 'kontan.co.id'),
    # evidence: https://katadata.co.id/berita/industri/6ae1a8c93e084/ri-akan-digempur-investasi-cina-aspal-buton-industri-tekstil-hingga-otomotif
    'Katadata': _press('Indonesia', 'ID', 'katadata.co.id'),
    # evidence: https://investortrust.id/business/123232/indonesia-china-business-forum-2026-hasilkan-nilai-investasi-us-15-miliar-ketum-kadin-soroti-stabilitas-di-tengah-ketidakpastian-global
    'Investortrust': _press('Indonesia', 'ID', 'investortrust.id'),
    # evidence: https://wartaekonomi.co.id/read609234/kuartal-i-2026-investasi-china-di-indonesia-melonjak-22-persen-dan-mengalir-deras-ke-sektor-hilirisasi
    'Warta Ekonomi': _press('Indonesia', 'ID', 'wartaekonomi.co.id'),
    # evidence: none recorded
    'Indonesia: business associations on China (query)': _business('Indonesia', 'ID', '(Kadin OR Apindo OR "Kamar Dagang China" OR "pengusaha Tionghoa" OR INTI OR PSMTI) (Tiongkok OR China OR Cina)'),
    # evidence: https://acccim.org.my/en/events/asean-ai-business-summit-2025/
    '马来西亚中华总商会 Associated Chinese Chambers of Commerce and Industry of Malaysia (ACCCIM)': _business_site('Malaysia', 'EN', 'acccim.org.my'),
    # evidence: https://mccc.my/en/2025/12
    '马中总商会 Malaysia-China Chamber of Commerce (MCCC)': _business_site('Malaysia', 'ZH', 'mccc.my'),
    # evidence: https://www.fmm.org.my/Articles/Details/FMM-@-Courtesy_Visit_by_China_Enterprises_Chamber_of_Commerce_in_Malaysia_(CECCM)_on_May_8,_2026/3a707964-023b-4063-a899-a5d66ec3ade5
    'Federation of Malaysian Manufacturers (FMM)': _business_site('Malaysia', 'EN', 'fmm.org.my'),
    # evidence: https://www.mida.gov.my/wp-content/uploads/2026/11/MIDA-Media-Release-For-Immediate-Release-MALAYSIA-RECORDS-RM350.4-BILLION-IN-APPROVED-INVESTMENTS-IN-THE-FIRST-NINE-MONTHS-OF-2026-UP-20.7.pdf
    'Malaysian Investment Development Authority (MIDA)': _business_site('Malaysia', 'EN', 'mida.gov.my', state_linked=True),  # Malaysia: statutory agency under the trade ministry (MITI)
    # evidence: none recorded
    'Malaysia: business associations on China (query)': _business('Malaysia', 'ZH', '(中华总商会 OR 马中总商会 OR 中国企业商会 OR 隆雪中华总商会) 中国'),
    # evidence: none recorded
    'Malaysia: business associations on China (query) (2)': _business('Malaysia', 'EN', '(ACCCIM OR "Malaysia-China Chamber" OR CECCM OR FMM OR NCCIM OR MIDA) China'),
    # evidence: https://mb.com.ph/2025/12/16/philippine-chinese-business-group-unveils-plan-to-narrow-trade-deficit-with-china
    '菲华商联总会 Federation of Filipino-Chinese Chambers of Commerce and Industry (FFCCCII)': _business_site('Philippines', 'EN', 'ffcccii.org'),
    # evidence: https://tribune.net.ph/2026/10/19/ffcccii-taps-asean-networks-to-expand-philippine-business
    'Daily Tribune Business': _press('Philippines', 'EN', 'tribune.net.ph'),
    # evidence: none recorded
    'Philippines: business associations on China (query)': _business('Philippines', 'EN', '(FFCCCII OR "Filipino-Chinese chamber" OR PCCI OR "Makati Business Club" OR PEZA OR "Board of Investments") China'),
    # evidence: none recorded
    'Philippines: business associations on China (query) (2)': _business('Philippines', 'ZH', '(菲华商联总会 OR 中资企业协会 OR 菲律宾中国商会) 中国'),
    # evidence: https://www.sccci.org.sg/upload/files/SCCCIOMW09-Programme%20Itinerary_Eng%201.pdf
    '新加坡中华总商会 Singapore Chinese Chamber of Commerce and Industry (SCCCI)': _business_site('Singapore', 'EN', 'sccci.org.sg'),
    # evidence: https://www.sbf.org.sg/newsroom/media/press-releases/detail/three-mous-signed-at-singapore-china-economic-partnership-conference-to-foster-bilateral-economic-ties
    '新加坡工商联合总会 Singapore Business Federation (SBF)': _business_site('Singapore', 'EN', 'sbf.org.sg/newsroom/media/press-releases'),
    # evidence: https://businesschina.org.sg/business-china-deepens-collaboration-with-china-enterprises-association-singapore/
    '通商中国 Business China': _business_site('Singapore', 'EN', 'businesschina.org.sg'),
    # evidence: https://www.edb.gov.sg/en/corporate-news/edb-year-2025-in-review
    'Economic Development Board (EDB)': _business_site('Singapore', 'EN', 'edb.gov.sg', state_linked=True),  # Singapore: statutory board under MTI
    # evidence: https://www.enterprisesg.gov.sg/resources/media-centre/media-releases/2026/august/mr03726_singapore-and-guangdongs-bilateral-trade-reaches-us$15-09-billion-in-the-first-half-of-2026
    'Enterprise Singapore': _business_site('Singapore', 'EN', 'enterprisesg.gov.sg/resources/media-centre/media-releases', state_linked=True),  # Singapore: statutory board under MTI
    # evidence: none recorded
    'Singapore: business associations on China (query)': _business('Singapore', 'ZH', '(新加坡中华总商会 OR 工商联合总会 OR 通商中国 OR 中资企业协会) 中国'),
    # evidence: none recorded
    'Singapore: business associations on China (query) (2)': _business('Singapore', 'EN', '(SCCCI OR "Singapore Business Federation" OR "Business China" OR "China Enterprises Association") China'),
    # evidence: https://www.boi.go.th/upload/content/China%20Q425_697c57d90be06.pdf
    'สำนักงานคณะกรรมการส่งเสริมการลงทุน Board of Investment (BOI) Thailand': _business_site('Thailand', 'EN', 'boi.go.th', state_linked=True),  # Thailand: government agency under the Office of the Prime Minister
    # evidence: https://www.prachachat.net/economic/news-2041434
    'ประชาชาติธุรกิจ Prachachat Turakij': _press('Thailand', 'TH', 'prachachat.net'),
    # evidence: https://www.thansettakij.com/economy/662038
    'ฐานเศรษฐกิจ Thansettakij': _press('Thailand', 'TH', 'thansettakij.com'),
    # evidence: https://www.infoquest.co.th/?p=554891
    'อินโฟเควสท์ InfoQuest': _press('Thailand', 'TH', 'infoquest.co.th'),
    # evidence: none recorded
    'Thailand: business associations on China (query)': _business('Thailand', 'TH', '(หอการค้าไทย OR หอการค้าไทย-จีน OR สภาอุตสาหกรรม OR ส.อ.ท. OR สมาคมการค้าวิสาหกิจจีน) จีน'),
    # evidence: none recorded
    'Thailand: business associations on China (query) (2)': _business('Thailand', 'ZH', '(泰国中华总商会 OR 泰国中国企业总商会 OR 泰中合作博览会) 中国'),
    # evidence: https://vcci.com.vn/tin-tuc/3-dinh-huong-lon-trong-quan-he-hop-tac-doanh-nghiep-viet-nam-trung-quoc
    'Phòng Thương mại và Công nghiệp Việt Nam (VCCI) Vietnam Chamber of Commerce and Industry': _business_site('Vietnam', 'VI', 'vcci.com.vn', state_linked=True),  # Vietnam: national chamber under the Party-state's oversight (Fatherland Front member); not independent
    # evidence: https://diendandoanhnghiep.vn/dong-von-dau-tu-khong-lo-cua-trung-quoc-chay-ve-dau-10170389.html
    'Diễn đàn Doanh nghiệp Enterprise Forum (VCCI newspaper)': _press('Vietnam', 'VI', 'diendandoanhnghiep.vn', state_linked=True),  # Vietnam: organ of VCCI
    # evidence: https://trungtamwto.vn/tin-tuc/31665-dong-von-dau-tu-khong-lo-cua-trung-quoc-chay-ve-dau
    'Trung tâm WTO và Hội nhập (VCCI)': _press('Vietnam', 'VI', 'trungtamwto.vn', state_linked=True),  # Vietnam: unit of VCCI
    # evidence: https://vneconomy.vn/5-cau-hoi-lon-ve-kinh-te-trung-quoc-nam-2026.htm
    'VnEconomy (Thời báo Kinh tế Việt Nam)': _press('Vietnam', 'VI', 'vneconomy.vn', state_linked=True),  # Vietnam: published by the Vietnam Economic Association, a Party-state supervised body
    # evidence: https://cafef.vn/doanh-nghiep-trung-quoc.html
    'CafeF': _press('Vietnam', 'VI', 'cafef.vn'),
    # evidence: https://nhadautu.vn/tu-cong-xuong-sang-thi-truong-tieu-thu-thong-diep-moi-cua-trung-quoc-tai-davos-2026-d102518.html
    'Nhà Đầu tư': _press('Vietnam', 'VI', 'nhadautu.vn'),
    # evidence: https://www.tinnhanhchungkhoan.vn/fdi-trung-quoc-tag35298.html
    'Tinnhanhchungkhoan (Đầu tư Chứng khoán)': _press('Vietnam', 'VI', 'tinnhanhchungkhoan.vn'),
    # evidence: https://thesaigontimes.vn/tag/kinh-te-trung-quoc/
    'Thesaigontimes (Kinh tế Sài Gòn)': _press('Vietnam', 'VI', 'thesaigontimes.vn'),
    # evidence: none recorded
    'Vietnam: business associations on China (query)': _business('Vietnam', 'VI', '(VCCI OR "Hiệp hội doanh nghiệp" OR "doanh nghiệp Trung Quốc" OR "nhà đầu tư Trung Quốc") "Trung Quốc"'),
    # evidence: https://www.ccc.org.kh/en/home
    'សភាពាណិជ្ជកម្មកម្ពុជា Cambodia Chamber of Commerce (CCC)': _business_site('Cambodia', 'EN', 'ccc.org.kh'),
    # evidence: none recorded
    'Cambodia: business associations on China (query)': _business('Cambodia', 'KM', '(សភាពាណិជ្ជកម្ម OR ក្រុមប្រឹក្សាអភិវឌ្ឍន៍កម្ពុជា OR វិនិយោគិនចិន) ចិន'),
    # evidence: none recorded
    'Cambodia: business associations on China (query) (2)': _business('Cambodia', 'ZH', '(柬埔寨中华总商会 OR 柬华理事总会 OR 中资企业) 柬埔寨'),
    # evidence: https://investlaos.gov.la/ipmc-reviews-the-governments-investment-promotion-and-management-measures/
    'Investment Promotion Department (Ministry of Finance / formerly MPI) Invest Laos': _business_site('Laos', 'EN', 'investlaos.gov.la', state_linked=True),  # Laos: government department
    # evidence: none recorded
    'Laos: business associations on China (query)': _business('Laos', 'LO', '(ສະພາການຄ້າ OR ນັກລົງທຶນຈີນ OR ການລົງທຶນ) ຈີນ'),
    # evidence: https://www.dica.gov.mm/wp-content/uploads/2026/04/Eng-Translation-Ammend-Final-Yuan-Notification-20251216-1.pdf
    'Directorate of Investment and Company Administration (DICA)': _business_site('Myanmar', 'EN', 'dica.gov.mm', state_linked=True),  # Myanmar: military government agency
    # evidence: https://irrawaddy.com/news/myanmar-china-watch/chinese-investment-in-myanmar-to-pivot-to-cutting-edge-consumer-markets.html
    'The Irrawaddy: Myanmar-China Watch and China Briefing': _press('Myanmar', 'EN', 'irrawaddy.com/news/myanmar-china-watch'),
    # evidence: none recorded
    'Myanmar: business associations on China (query)': _business('Myanmar', 'MY', '(ကုန်သည်စက်မှုလုပ်ငန်းရှင် OR UMFCCI OR ရင်းနှီးမြှုပ်နှံ) တရုတ်'),
    # evidence: https://www.bedb.gov.bn/news
    'Brunei Economic Development Board (BEDB)': _business_site('Brunei', 'EN', 'bedb.gov.bn/news', state_linked=True),  # Brunei: government statutory board
    # evidence: https://www.mofe.gov.bn/wp-content/uploads/2026/04/Press-Release-24.04.2026-English-COMTIEC-6.pdf
    'Ministry of Finance and Economy (MOFE) Brunei: trade and investment releases': _business_site('Brunei', 'EN', 'mofe.gov.bn', state_linked=True),  # Brunei: government ministry
    # evidence: none recorded
    'Brunei: business associations on China (query)': _business('Brunei', 'MS', '("Dewan Perniagaan" OR "Chinese Chamber" OR BEDB OR Hengyi OR "pelaburan China") Brunei China'),
    # evidence: none recorded
    'Timor-Leste: business associations on China (query)': _business('Timor-Leste', 'PT', '(TradeInvest OR "Câmara de Comércio" OR CCI-TL OR "investidores chineses" OR "empresas chinesas") China Timor'),
    # evidence: none recorded
    'ASEAN: business associations on China (query)': _business('ASEAN', 'EN', '("ASEAN-BAC" OR "China-ASEAN Business Council" OR "ASEAN Chinese Business Leaders" OR "China-ASEAN Expo") China chamber'),
    # Added from the business re-check (Dec 8 2026). PCCI, PEZA, the Thai Chamber,
    # FTI and the CDC's own sites were not found on their own domains; searches cover them.
    # evidence: https://www.thestar.com.my/business/business-news/2026/07/28/nccim-appoints-norsyahrin-hamidon-as-new-president
    'National Chamber of Commerce and Industry of Malaysia (NCCIM)': _business_site('Malaysia', 'EN', 'nccim.org.my'),
    # evidence: https://vir.com.vn/chinese-investment-wave-opens-new-doors-157122-157122.html
    'Vietnam Investment Review (VIR)': _press('Vietnam', 'EN', 'vir.com.vn'),
    # evidence: https://en.vneconomy.vn/tag/chinese-investors
    'VnEconomy English': _press('Vietnam', 'EN', 'en.vneconomy.vn', state_linked=True),  # Vietnam: published by the Vietnam Economic Association, a Party-state supervised body
    # evidence: none recorded
    'Thailand chambers on China (TH query, refined)': _business('Thailand', 'TH', '("สภาหอการค้า" OR "หอการค้าไทย" OR "หอการค้าไทย-จีน" OR "ส.อ.ท." OR "สภาอุตสาหกรรม") (จีน OR สินค้าจีน OR ทุนจีน)'),
    # evidence: none recorded
    'Philippines PCCI/PEZA/BOI on China (EN query)': _business('Philippines', 'EN', '(PCCI OR PEZA OR "Board of Investments" OR FFCCCII) (China OR Chinese)'),
    # evidence: none recorded
    'Cambodia CDC on Chinese investment (EN query)': _business('Cambodia', 'EN', '("Council for the Development of Cambodia" OR CDC) (China OR Chinese) investment'),
}

# Scholars from the Dec 8 2026 scholars research: think tanks, university centres and
# signed columns based in the region. Evidence rule as for the party sites. Left out as
# low confidence: the Khmer Times, Kompas and Bangkok Post column paths (no author page),
# Brunei's CSPS (domain unconfirmed) and rows with undated evidence. The Lao Institute
# of Foreign Affairs, LASES and Myanmar ISIS have no site of their own.
SEA_SCHOLAR_FEEDS = {
    # evidence: https://ias.ubd.edu.bn/?p=10226
    'Institute of Asian Studies, Universiti Brunei Darussalam': _analysis('Brunei', 'EN', 'ias.ubd.edu.bn', kind='think tank'),
    # evidence: https://ubd.edu.bn/2026/09/02/universiti-brunei-darussalam-and-chinese-academy-of-social-sciences-convene-the-brunei-darussalam-china-forum-2026/
    'Universiti Brunei Darussalam newsroom': _analysis('Brunei', 'EN', 'ubd.edu.bn', kind='think tank'),
    # evidence: https://mdn.gov.mm/my/node/195318
    'မြန်မာနိုင်ငံ မဟာဗျူဟာနှင့် နိုင်ငံတကာလေ့လာရေးဌာန Myanmar Institute of Strategic and International Studies (Myanmar ISIS)': _analysis('Myanmar', 'MY', 'mdn.gov.mm', kind='think tank'),  # Myanmar: government think tank set up 1991, chaired by the (junta) foreign minister
    # evidence: https://mmpeacemonitor.org/?p=338213
    'Myanmar Peace Monitor (BNI)': _analysis('Myanmar', 'EN', 'mmpeacemonitor.org', kind='think tank'),
    # evidence: https://camtech.edu.kh/china-asean-studies-centre/
    'China-ASEAN Studies Centre (CASC), CamTech University': _analysis('Cambodia', 'EN', 'camtech.edu.kh', kind='think tank'),
    # evidence: https://elibrary.rac.gov.kh/download_pdf/publication/275/1756779145zEb2BK6Ctv.pdf
    'រាជបណ្ឌិត្យសភាកម្ពុជា Royal Academy of Cambodia (incl. International Relations Institute of Cambodia, Institute of China Studies)': _analysis('Cambodia', 'KM', 'rac.gov.kh', kind='think tank'),  # Cambodia: national academy under the government; IRIC director-general Kin Phea and Institute of China Studies DG Ky Sereyvath are state officials
    # evidence: https://old.rupp.edu.kh/iispp/cseas/southeast_asia_quarterly_update/2025/documents/SEA%20Quarterly%20Update%202025%20Q2.pdf
    'Center for Southeast Asian Studies, IISPP, Royal University of Phnom Penh': _analysis('Cambodia', 'EN', 'rupp.edu.kh/iispp/cseas', kind='think tank'),
    # evidence: https://cdri.org.kh/news/cdri-welcomed-a-delegation-from-the-central-foreign-affairs-commission-cfac
    'Cambodia Development Resource Institute (CDRI)': _analysis('Cambodia', 'EN', 'cdri.org.kh', kind='think tank'),
    # evidence: https://www.fundasaunmahein.org/category/maheinsblog/
    'Fundasaun Mahein': _analysis('Timor-Leste', 'EN', 'fundasaunmahein.org', kind='think tank'),
    # evidence: https://www.laohamutuk.org/misc/China/2309ChinaInTLen.pdf
    "La'o Hamutuk (Timor-Leste Institute for Development Monitoring and Analysis)": _analysis('Timor-Leste', 'EN', 'laohamutuk.org', kind='think tank'),
    # evidence: https://cids.up.edu.ph/wp-content/uploads/2025/09/The-Proposed-Spratly-Islands-Marine-Park_A-History.pdf
    'UP Center for Integrative and Development Studies (UP CIDS)': _analysis('Philippines', 'EN', 'cids.up.edu.ph', kind='think tank'),
    # evidence: https://fsi.gov.ph/revisiting-the-need-for-a-legally-binding-code-of-conduct-in-the-south-china-sea-chasing-a-moving-target/
    'Foreign Service Institute (FSI) Philippines': _analysis('Philippines', 'EN', 'fsi.gov.ph', kind='think tank'),  # Philippines: research and training arm of the Department of Foreign Affairs
    # evidence: https://www.ndcp.edu.ph/a-look-into-chinas-race-to-the-seabed-understanding-chinas-future-in-the-deep-sea-and-its-potential-threat-to-the-philippines/
    'National Defense College of the Philippines (NDCP)': _analysis('Philippines', 'EN', 'ndcp.edu.ph', kind='think tank'),  # Philippines: Department of National Defense college
    # evidence: https://www.ateneo.edu/news/2025/01/21/asog-conducts-roundtable-discussion-center-naval-analyses-us-security-cooperation
    'Ateneo School of Government (ASOG), Ateneo de Manila University': _analysis('Philippines', 'EN', 'ateneo.edu', kind='think tank'),
    # evidence: https://www.amadorresearchservices.com/
    'Amador Research Services': _analysis('Philippines', 'EN', 'amadorresearchservices.com', kind='think tank'),
    # evidence: https://opinion.inquirer.net/byline/richard-heydarian
    'Richard Heydarian, Inquirer Opinion column': _analysis('Philippines', 'EN', 'opinion.inquirer.net/byline/richard-heydarian', kind='column'),
    # evidence: https://iaps.vass.gov.vn/nghien-cuu-trung-quoc/tinh-hinh-kinh-te-xa-hoi-trung-quoc-nam-2025-567356
    'Viện Nghiên cứu Châu Á - Thái Bình Dương, mục Nghiên cứu Trung Quốc (VASS) Institute for Asia-Pacific Studies, China research': _analysis('Vietnam', 'VI', 'iaps.vass.gov.vn/nghien-cuu-trung-quoc', kind='think tank'),  # Vietnam: Vietnam Academy of Social Sciences is a government agency
    # evidence: https://vass.gov.vn/tin-tuc/tin-tuc/hoi-thao-quoc-te-quan-he-viet---trung-trong-boi-ca-d14-t9735.html
    'Viện Hàn lâm Khoa học xã hội Việt Nam (VASS) Vietnam Academy of Social Sciences': _analysis('Vietnam', 'VI', 'vass.gov.vn', kind='think tank'),  # Vietnam: government academy
    # evidence: https://nghiencuuquocte.org/2025/12/30/cuoc-chien-kinh-te-truong-ky-cua-trung-quoc/
    'Nghiên cứu Quốc tế': _analysis('Vietnam', 'VI', 'nghiencuuquocte.org', kind='think tank'),
    # evidence: https://tiasang.com.vn/trung-quoc-dan-dau-nghien-cuu-ve-cong-nghe-moi-5039297.html
    'Tạp chí Tia Sáng': _analysis('Vietnam', 'VI', 'tiasang.com.vn', kind='column'),  # Vietnam: magazine of the Ministry of Science and Technology
    # evidence: https://www.lab45.id/detail/330/ambivalensi-indonesia-dalam-hubungan-jakarta-beijing
    'Laboratorium Indonesia 2045 (LAB 45)': _analysis('Indonesia', 'ID', 'lab45.id', kind='think tank'),
    # evidence: https://habibiecenter.or.id/storage/publications/TA_December_2025.pdf
    'The Habibie Center': _analysis('Indonesia', 'EN', 'habibiecenter.or.id', kind='think tank'),
    # evidence: https://indef.or.id/wp-content/uploads/2025/04/Press-Brief-Perang-Dagang-dan-Guncangan-Pasar-Keuangan.pdf
    'Institute for Development of Economics and Finance (INDEF)': _analysis('Indonesia', 'ID', 'indef.or.id', kind='think tank'),
    # evidence: https://ir.fisip.ui.ac.id/en/2025/09/
    'Departemen Hubungan Internasional FISIP Universitas Indonesia': _analysis('Indonesia', 'ID', 'ir.fisip.ui.ac.id', kind='think tank'),
    # evidence: https://ics.um.edu.my/img/files/IJCS%20V16N2/IJCS_Vol16No2%20complete_12Dec2025%20v2%20-%20Full%20Issue.pdf
    'Institut Pengajian China, Universiti Malaya Institute of China Studies (ICS UM)': _analysis('Malaysia', 'EN', 'ics.um.edu.my', kind='think tank'),
    # evidence: https://penanginstitute.org/publications/issues/deconstructing-trumps-tariffs-the-impact-on-penangs-trade-and-economic-resilience/
    'Penang Institute': _analysis('Malaysia', 'EN', 'penanginstitute.org', kind='think tank'),  # Malaysia (sub-national): think tank of the Penang state government
    # evidence: https://www.ideas.org.my/for-media/malaysia-needs-asean-to-navigate-a-pathway-between-the-west-and-the-rest/
    'Institute for Democracy and Economic Affairs (IDEAS)': _analysis('Malaysia', 'EN', 'ideas.org.my', kind='think tank'),
    # evidence: http://www.emirresearch.com/how-malaysia-keeps-its-compass-steady-amid-tariff-shocks-and-builds-for-whats-next/
    'EMIR Research': _analysis('Malaysia', 'EN', 'emirresearch.com', kind='think tank'),
    # evidence: https://research.nus.edu.sg/eai/wp-content/uploads/2026/10/EAI-Commentary-No.-107-What-is-Wrong-with-Chinas-Fiscal-Policy.pdf
    'East Asian Institute (EAI), National University of Singapore 新加坡国立大学东亚研究所': _analysis('Singapore', 'EN', 'research.nus.edu.sg/eai', kind='think tank'),
    # evidence: https://lkyspp.nus.edu.sg/cag/publications/center-publications/publication-article/detail/made-in-china--make-in-india--bilateral-economic-relations-reimagined-through-industrial-policy
    'Centre on Asia and Globalisation (CAG), Lee Kuan Yew School of Public Policy, NUS': _analysis('Singapore', 'EN', 'lkyspp.nus.edu.sg/cag', kind='think tank'),
    # evidence: http://www.csc.ias.chula.ac.th/
    'ศูนย์จีนศึกษา สถาบันเอเชียศึกษา จุฬาฯ Chinese Studies Center, Institute of Asian Studies, Chulalongkorn University': _analysis('Thailand', 'TH', 'csc.ias.chula.ac.th', kind='think tank'),
    # evidence: https://tdri.or.th/2025/02/deepseek-siliconvalley-china-what-should-thailand-learn-article/
    'สถาบันวิจัยเพื่อการพัฒนาประเทศไทย Thailand Development Research Institute (TDRI)': _analysis('Thailand', 'TH', 'tdri.or.th', kind='think tank'),
    # evidence: https://eria.org/news-and-views/vetting-chinas-diplomacy-a-thai-view
    'Economic Research Institute for ASEAN and East Asia (ERIA), News and Views': _analysis('ASEAN', 'EN', 'eria.org/news-and-views', kind='think tank'),  # Intergovernmental: set up by East Asia Summit leaders and funded by member governments (Japan the largest)
    # Added from the scholars re-check (Dec 8 2026). Left out: Sin Chew's 言路 and
    # Nanyang's opinion pages (Sin Chew runs the PRC ambassador's column 大使笔迹 there
    # and Nanyang reprints PRC media, which the Local analysis gate cannot tell apart),
    # ISIS Chulalongkorn (domain only from a directory), Antonio Carpio (no column), and
    # every low-confidence row. Laos still has no scholar source with a site of its own.
    # evidence: https://image.mfa.go.th/mfa/0/4OJCTby7gE/ISC_Annual_2025.pdf
    'ศูนย์ศึกษาการต่างประเทศ International Studies Center (ISC), Thai Ministry of Foreign Affairs': _analysis('Thailand', 'TH', 'isc.mfa.go.th', kind='think tank'),  # Thailand: unit of the Devawongse Varopakarn Institute of Foreign Affairs, Ministry of Foreign Affairs
    # evidence: https://www.thansettakij.com/blogs/columnist/Chinese-dragon/658066
    "มังกรกระพือปีก (ดร.ไพจิตร วิบูลย์ธนสาร) ฐานเศรษฐกิจ 'Chinese dragon' column, Thansettakij": _analysis('Thailand', 'TH', 'thansettakij.com/blogs/columnist/chinese-dragon', kind='column'),
    # evidence: https://www.bangkokbiznews.com/opinion/1225009
    'Bangkokbiznews Opinion and Blogs (กรุงเทพธุรกิจ บทความ/คอลัมน์)': _analysis('Thailand', 'TH', 'bangkokbiznews.com/opinion', kind='column'),
    # evidence: https://www.ac.upd.edu.ph/index.php/news-announcements/3581-navigating-partnerships-lessons-from-50-years-of-philippines-china-relations-an-online-roundtable
    'UP Asian Center, University of the Philippines Diliman': _analysis('Philippines', 'EN', 'ac.upd.edu.ph', kind='think tank'),
    # evidence: https://law.upd.edu.ph/wp-content/uploads/2026/07/West-Philippine-Sea-Primer-2026-Revised-Edition.pdf
    'UP Institute for Maritime Affairs and Law of the Sea (UP IMLOS)': _analysis('Philippines', 'EN', 'law.upd.edu.ph/institute-for-maritime-affairs-and-law-of-the-sea', kind='think tank'),
    # evidence: https://fisipol.ugm.ac.id/en/75-years-of-indonesia-china-relations-fisipol-ugms-go-south-reflects-future-prospects/
    'Institute of International Studies (IIS), FISIPOL Universitas Gadjah Mada': _analysis('Indonesia', 'EN', 'iis.fisipol.ugm.ac.id', kind='think tank'),
    # evidence: https://ejournal.brin.go.id/jpp/article/view/10928
    'Pusat Riset Politik, Badan Riset dan Inovasi Nasional (BRIN) Research Centre for Politics (incl. Jurnal Penelitian Politik)': _analysis('Indonesia', 'ID', 'ejournal.brin.go.id/jpp', kind='think tank'),  # Indonesia: national research agency (government)
    # evidence: https://asli.com.my/insight/2025/01/strengthening-malaysia-china-ties-through-city-level-collaboration
    'Asian Strategy and Leadership Institute (ASLI)': _analysis('Malaysia', 'EN', 'asli.com.my/insight', kind='think tank'),
    # evidence: https://ari.nus.edu.sg/app-essay-joseph-chinyong-liow-yuen-foong-khong
    'Asia Research Institute (ARI), National University of Singapore': _analysis('Singapore', 'EN', 'ari.nus.edu.sg', kind='think tank'),
}

# Government and press gaps from the Dec 8 2026 research, aimed first at Brunei, Laos,
# Myanmar, Cambodia, Timor-Leste and ASEAN. The web-search budget ran out before the
# larger countries were checked; their unchecked rows were left out. Myanmar's National
# Unity Government is NOT the government of Myanmar and is collected as a party site.
SEA_GOV_EXTRA_FEEDS = {
    # evidence: https://www.pmo.gov.bn/his-majesty-presents-receives-letters-of-credence/
    "Jabatan Perdana Menteri Prime Minister's Office (Brunei)": _gov('Brunei', 'EN', 'pmo.gov.bn'),
    # evidence: https://www.mindef.gov.bn/Lists/News/print.aspx?ID=6490
    'Kementerian Pertahanan Ministry of Defence (Brunei)': _gov('Brunei', 'EN', 'mindef.gov.bn'),
    # evidence: https://na.gov.la/%E0%BA%9E%E0%BA%BB%E0%BA%9A%E0%BA%9B%E0%BA%B0%E0%BA%AA%E0%BA%AD%E0%BA%87%E0%BA%9D%E0%BB%88%E0%BA%B2%E0%BA%8D-%E0%BA%A5%E0%BA%B2%E0%BA%A7-%E0%BA%88%E0%BA%B5%E0%BA%99/
    'ສະພາແຫ່ງຊາດ National Assembly of the Lao PDR': _gov('Laos', 'LO', 'na.gov.la'),
    # evidence: https://pressocm.gov.kh/en/archives/124423
    'អង្គភាពអ្នកនាំពាក្យរាជរដ្ឋាភិបាល Press and Quick Reaction Unit, Office of the Council of Ministers': _gov('Cambodia', 'EN', 'pressocm.gov.kh'),
    # evidence: https://www.information.gov.kh/articles/198436
    'ក្រសួងព័ត៌មាន Ministry of Information (Cambodia)': _gov('Cambodia', 'EN', 'information.gov.kh'),
    # evidence: https://moc.gov.kh/en-US/news/4149
    'ក្រសួងពាណិជ្ជកម្ម Ministry of Commerce (Cambodia)': _gov('Cambodia', 'EN', 'moc.gov.kh'),
    # evidence: https://cdc.gov.kh/category/china-desk/
    'ក្រុមប្រឹក្សាអភិវឌ្ឍន៍កម្ពុជា Council for the Development of Cambodia, China Desk': _gov('Cambodia', 'EN', 'cdc.gov.kh/category/china-desk'),
    # evidence: https://senate.gov.kh/foreign-affairs-news/100853/
    'ព្រឹទ្ធសភា Senate of Cambodia, foreign affairs news': _gov('Cambodia', 'KM', 'senate.gov.kh/foreign-affairs-news'),
    # evidence: https://presidenciarepublica.tl/president-ramos-horta-welcomes-chinese-defense-minister-dong-jun-to-deepen-bilateral-defense-cooperation-and-strategic-partnership/
    'Presidência da República Presidency of Timor-Leste': _gov('Timor-Leste', 'EN', 'presidenciarepublica.tl'),
    # evidence: https://mnec.gov.tl/node/147
    'Ministério dos Negócios Estrangeiros e Cooperação Ministry of Foreign Affairs and Cooperation (Timor-Leste)': _gov('Timor-Leste', 'EN', 'mnec.gov.tl'),
    # evidence: https://aipasecretariat.org/portfolio-item/on-22-june-2026-h-e-dr-chem-widhya-secretary-general-of-aipa-attended-the-jakarta-forum-2026-in-commemoration-of-the-5th-anniversary-of-the-asean-china-comprehensive-strategic-partnership/
    'ASEAN Inter-Parliamentary Assembly (AIPA) Secretariat': _gov('ASEAN', 'EN', 'aipasecretariat.org'),
    # evidence: https://admm.asean.org/index.php/events/current-calendar-year.html
    "ASEAN Defence Ministers' Meeting (ADMM / ADMM-Plus)": _gov('ASEAN', 'EN', 'admm.asean.org'),
    # evidence: http://www.asean-china-center.org/english/2025-04/14930.html
    'ASEAN-China Centre 中国—东盟中心': _gov('ASEAN', 'EN', 'asean-china-center.org'),
    # evidence: https://beijingpe.dfa.gov.ph/embassy-news?start=30
    'Philippine Embassy in Beijing': _gov('Philippines', 'EN', 'beijingpe.dfa.gov.ph'),
    # evidence: https://dti.gov.ph/news/secretary-pascual-calls-strong-collaboration-between-ph-government
    'Department of Trade and Industry (Philippines)': _gov('Philippines', 'EN', 'dti.gov.ph'),
    # evidence: https://en.baochinhphu.vn/tran-thanh-man-re-elected-as-top-vietnamese-legislator-111260406
    'Quốc hội National Assembly of Vietnam': _gov('Vietnam', 'VI', 'quochoi.vn'),
    # evidence: https://www.bkpm.go.id/en/info/press-release/investment-realization-in-2025-exceeds-target
    'Kementerian Investasi dan Hilirisasi/BKPM Ministry of Investment (Indonesia)': _gov('Indonesia', 'ID', 'bkpm.go.id'),
    # evidence: https://berkas.dpr.go.id/akd/dokumen/komisi1-14-d0963006b9d5cd8b45f1f33f70ca44bd.pdf
    'DPR RI Komisi I House of Representatives, Commission I (foreign affairs and defence)': _gov('Indonesia', 'ID', 'dpr.go.id'),
    # evidence: https://www.mida.gov.my/mida-news/miti-facilitates-rm13-2-bln-in-potential-investments-fro
    'MITI Ministry of Investment, Trade and Industry (Malaysia)': _gov('Malaysia', 'EN', 'miti.gov.my'),
    # evidence: https://www.kln.gov.my/web/chn_beijing/travel_advisory
    'Kedutaan Besar Malaysia di Beijing Embassy of Malaysia in Beijing': _gov('Malaysia', 'EN', 'kln.gov.my/web/chn_beijing'),
    # evidence: https://beijing.mfa.gov.sg/about-the-embassy/
    'Embassy of the Republic of Singapore in Beijing': _gov('Singapore', 'EN', 'beijing.mfa.gov.sg'),
    # evidence: https://www.mti.gov.sg/Newsroom/Parliamentary-Replies/2024/02/Oral-reply-to-PQ-on-trade-op
    'Ministry of Trade and Industry (Singapore)': _gov('Singapore', 'EN', 'mti.gov.sg'),
    # evidence: https://www.mfa.go.th/en/content/beijing-081225-2
    'สถานเอกอัครราชทูตไทย ณ กรุงปักกิ่ง Royal Thai Embassy in Beijing': _gov('Thailand', 'TH', 'thaiembbeij.org'),
    # evidence: https://moit.gov.vn/tin-tuc/xuc-tien-thuong-mai/hon-120-doanh-nghiep-viet-nam-tham-du-caexpo-2026.html
    'Bộ Công Thương Ministry of Industry and Trade (Vietnam)': _gov('Vietnam', 'VI', 'moit.gov.vn'),
    # evidence: https://canhsatbien.vn/ket-thuc-tot-dep-chuyen-tuan-tra-lien-hop-canh-sat-bien-viet-nam-trung-quoc-lan-thu-nhat-nam-2026/15305/110
    'Cảnh sát biển Việt Nam Vietnam Coast Guard': _gov('Vietnam', 'VI', 'canhsatbien.vn'),
    # evidence: http://biengioilanhtho.gov.vn/vi/tin-tuc/hop-tac-phat-trien-khu-vuc-bien-gioi-trong-tinh-hinh-moi-1339835.html
    'Ủy ban Biên giới quốc gia National Boundary Commission (Vietnam)': _gov('Vietnam', 'VI', 'biengioilanhtho.gov.vn'),
    # evidence: https://presidenri.go.id/siaran-pers/presiden-prabowo-dan-presiden-xi-jinping-tegaskan-penguatan-kemitraan-strategis-indonesia-tiongkok/
    'Presiden Republik Indonesia': _gov('Indonesia', 'ID', 'presidenri.go.id'),
    # evidence: https://www.kemendag.go.id/berita/siaran-pers/dampingi-presiden-ri-bertemu-presiden-xi-jinping-mendag-busan-momentum-penguatan-hubungan-dagang-dan-investasi
    'Kementerian Perdagangan Ministry of Trade (Indonesia)': _gov('Indonesia', 'ID', 'kemendag.go.id'),
    # evidence: https://www.tnial.mil.id/berita/92081/KODAERAL-V-SAMBUT-KEDATANGAN-DUA-KAPAL-ANGKATAN-LAUT-TIONGKOK-DI-TANJUNG-PERAK-SURABAYA/
    'TNI Angkatan Laut Indonesian Navy': _gov('Indonesia', 'ID', 'tnial.mil.id'),
    # evidence: https://www.pmo.gov.my/en/speeches-en/verbatim-speech-text-by-yab-dato-seri-anwar-bin-ibrahim-prime-minister-of-malaysia-at-the-apec-ceo-summit-2026/
    "Pejabat Perdana Menteri Prime Minister's Office (Malaysia)": _gov('Malaysia', 'EN', 'pmo.gov.my'),
    # evidence: https://www.mod.gov.my/index.php/en/media3/news/the-minister-of-defence-conducts-a-courtesy-visit-on-the-minister-of-national-defence-of-the-peoples-republic-of-china
    'Kementerian Pertahanan Ministry of Defence (Malaysia)': _gov('Malaysia', 'EN', 'mod.gov.my'),
    # evidence: https://hansard.parlimen.gov.my/hansard/dewan-rakyat/2026-07-14
    'Parlimen Malaysia Parliament of Malaysia (Hansard)': _gov('Malaysia', 'MS', 'parlimen.gov.my'),
    # evidence: https://fleet.navy.mi.th/djovxwcwa7xl
    'กองทัพเรือ Royal Thai Navy': _gov('Thailand', 'TH', 'navy.mi.th'),
    # evidence: https://www.moc.go.th/th/gallery/article/detail/id/5/iid/1877
    'กระทรวงพาณิชย์ Ministry of Commerce (Thailand)': _gov('Thailand', 'TH', 'moc.go.th'),
    # evidence: https://web.parliament.go.th/view/613/%E0%B8%AB%E0%B8%99%E0%B9%89%E0%B8%B2%E0%B8%AB%E0%B8%A5%E0%B8%B1%E0%B8%81/TH-TH
    'คณะกรรมาธิการการต่างประเทศ สภาผู้แทนราษฎร House Foreign Affairs Committee (Thailand)': _gov('Thailand', 'TH', 'web.parliament.go.th'),
    # evidence: https://congress.gov.ph/media/press-releases/view/?content=9251
    'House of Representatives of the Philippines': _gov('Philippines', 'EN', 'congress.gov.ph'),
    # evidence: https://www.mpa.gov.sg/media-centre/details/singapore-and-china-sign-agreement-to-establish-green-and-digital-shipping-corridor
    'Maritime and Port Authority of Singapore': _gov('Singapore', 'EN', 'mpa.gov.sg'),
}

# The press half of the same research (state agencies, private and exile outlets).
SEA_PRESS_EXTRA_FEEDS = {
    # evidence: https://www.rtbnews.rtb.gov.bn/Lists/News%202018/NewDispForm.aspx?ID=53049
    'RTB News Radio Television Brunei': _press('Brunei', 'EN', 'rtbnews.rtb.gov.bn', state_linked=True),  # Brunei: Radio Television Brunei is a department of the Prime Minister's Office.
    # evidence: https://lnr.org.la/%E0%BA%8A%E0%BA%B5%E0%BB%89%E0%BB%81%E0%BA%88%E0%BA%87%E0%BB%80%E0%BA%AB%E0%BA%94%E0%BA%9C%E0%BA%B9%E0%BB%89%E0%BB%82%E0%BA%94%E0%BA%8D%E0%BA%AA%E0%BA%B2%E0%BA%99%E0%BA%95%E0%BB%88%E0%BA%B2%E0%BA%87/
    'ວິທະຍຸແຫ່ງຊາດລາວ Lao National Radio': _press('Laos', 'LO', 'lnr.org.la', state_linked=True),  # Laos: national broadcaster under the Ministry of Information, Culture and Tourism.
    # evidence: https://lntv.gov.la/content/521
    'ໂທລະພາບແຫ່ງຊາດລາວ Lao National Television (LNTV)': _press('Laos', 'LO', 'lntv.gov.la', state_linked=True),  # Laos: national television under the Ministry of Information, Culture and Tourism.
    # evidence: https://laoedaily.com.la/2024/07/09/134252/
    'ໜັງສືພິມເສດຖະກິດລາວ Lao Economic Daily': _press('Laos', 'LO', 'laoedaily.com.la'),
    # evidence: https://myawady.net.mm/vice-president-daw-nan-ni-ni-aye-receives-ambassador-peoples-republic-china-myanmar-he-ms-ma-jia
    'မြဝတီ Myawady (Tatmadaw news)': _press('Myanmar', 'EN', 'myawady.net.mm', state_linked=True),  # Myanmar: owned and run by the armed forces (Tatmadaw).
    # evidence: https://www.mrtv.gov.mm/en/news-276556
    'မြန်မာ့အသံနှင့်ရုပ်မြင်သံကြား MRTV': _press('Myanmar', 'MY', 'mrtv.gov.mm', state_linked=True),  # Myanmar: state broadcaster under the Ministry of Information.
    # evidence: https://www.tvk.gov.kh/%E1%9E%96%E1%9E%B7%E1%9E%96%E1%9F%90%E1%9E%9A%E1%9E%8E%E1%9F%8D%E1%9E%A2%E1%9E%B6%E1%9E%80%E1%9E%B6%E1%9E%9F%E1%9E%85%E1%9E%9A%E1%9E%8E%E1%9F%8D%E1%9E%85%E1%9E%B7%E1%9E%93-airshow-china-%E1%9E%94/
    'ទូរទស្សន៍ជាតិកម្ពុជា TVK National Television of Cambodia': _press('Cambodia', 'KM', 'tvk.gov.kh', state_linked=True),  # Cambodia: state broadcaster under the Ministry of Information.
    # evidence: https://id.tatoli.tl/2026/08/19/timor-leste-dan-china-jalin-perjanjian-kerja-sama-di-bidang-pertahanan/
    'Tatoli (Bahasa Indonesia)': _press('Timor-Leste', 'ID', 'id.tatoli.tl', state_linked=True),  # Timor-Leste: Tatoli is the state news agency.
    # evidence: https://timorpost.com/ekonomia/tp-17089/xineza-pozitivu-domina-negosius-iha-timor-leste/
    'Timor Post (Tetum)': _press('Timor-Leste', 'TET', 'timorpost.com'),
    # evidence: https://pt.timorpost.com/galeria-de-fotos/tp-28166/china-e-timor-leste-um-novo-capitulo-de-amizade-aplaudida-por-povos/
    'Timor Post Português': _press('Timor-Leste', 'PT', 'pt.timorpost.com'),
    # evidence: https://en.timorpost.com/international/tp-456/foreign-journalists-experience-chinas-new-quality-productive-forces-in-jiangsu/
    'Timor Post English': _press('Timor-Leste', 'EN', 'en.timorpost.com'),
    # evidence: https://www.independente.tl/nasionali/pr-horta-adezaun-ba-asean-2025-sei-aumenta-investimentu-xines-sira-iha-area-hotel
    'Jornal Independente': _press('Timor-Leste', 'TET', 'independente.tl'),
    # evidence: https://tempotimor.com/ekonomia/1805-emprezariu-xina-hakarak-ajuda-tl-hamenus-dezempregu
    'Tempo Timor': _press('Timor-Leste', 'TET', 'tempotimor.com'),
    # evidence: https://stlnews.co/nasional/xanana-too-iha-ministeriu-publiku-dader-deit/
    'STL News Suara Timor Lorosae': _press('Timor-Leste', 'TET', 'stlnews.co'),
    # evidence: https://english.vov.vn/en/politics/vietnam-china-deepen-people-to-people-friendship-cooper
    'VOV World / VOV English': _press('Vietnam', 'EN', 'english.vov.vn', state_linked=True),  # Vietnam: Voice of Vietnam is the state broadcaster.
    # evidence: https://en.qdnd.vn/foreign-affairs/bilateral-relations/vietnamese-chinese-front-organizati
    "People's Army Newspaper (English)": _press('Vietnam', 'EN', 'en.qdnd.vn', state_linked=True),  # Vietnam: organ of the Central Military Commission and the Ministry of National Defence.
    # evidence: https://rri.co.id/nasional/2356442/komisi-i-dpr-tekankan-kerja-sama-pertahanan-ri-as-berba
    'RRI Radio Republik Indonesia': _press('Indonesia', 'ID', 'rri.co.id', state_linked=True),  # Indonesia: public broadcaster (LPP) funded by the state.
    # evidence: https://www.bienphong.com.vn/thieu-tuong-nguyen-duc-manh-tiep-xa-giao-doan-dai-bieu-chien-khu-mien-nam-quan-giai-phong-nhan-dan-trung-quoc-post509855.html
    'Báo Biên phòng Border Guard Newspaper': _press('Vietnam', 'VI', 'bienphong.com.vn', state_linked=True),  # Vietnam: newspaper of the Border Guard Command, Ministry of National Defence.
    # evidence: https://cand.com.vn/su-kien-binh-luan-thoi-su/toan-van-tuyen-bo-chung-giua-hai-nuoc-viet-nam-va-trung-quoc-i802803/
    "Báo Công an Nhân dân People's Public Security Newspaper": _press('Vietnam', 'VI', 'cand.com.vn', state_linked=True),  # Vietnam: newspaper of the Ministry of Public Security.
    # evidence: https://infopublik.id/kategori/prioritas-nasional-2026/998329/pertemuan-prabowo-dan-xi-jinping-buka-harapan-baru-produk-ekspor-ri-jadi-perhatian
    'InfoPublik': _press('Indonesia', 'ID', 'infopublik.id', state_linked=True),  # Indonesia: news portal of the communications ministry (Komdigi).
    # evidence: https://berita.rtm.gov.my/nasional/senarai-berita-nasional/senarai-artikel/duta-besar-baharu-china-tekad-perkukuh-hubungan-dua-hala/
    'Berita RTM Radio Televisyen Malaysia': _press('Malaysia', 'MS', 'berita.rtm.gov.my', state_linked=True),  # Malaysia: department of the Ministry of Communications.
    # evidence: https://www.bernama.com/man/news.php?id=2596912
    '马新社 Bernama (Chinese)': _press('Malaysia', 'ZH', 'bernama.com/man', state_linked=True),  # Malaysia: national news agency under the Ministry of Communications.
    # evidence: https://thainews.prd.go.th/thainews/news/view/1801533/?bid=1
    'สำนักข่าวแห่งชาติ National News Bureau of Thailand (NBT Connext / PRD)': _press('Thailand', 'TH', 'thainews.prd.go.th', state_linked=True),  # Thailand: run by the Government Public Relations Department, Office of the Prime Minister.
    # evidence: https://rtvm.gov.ph/interview-with-h-e-jaime-a-florcruz-ambassador-of-the-philippines-to-beijing-china/
    'Radio Television Malacañang (RTVM)': _press('Philippines', 'EN', 'rtvm.gov.ph', state_linked=True),  # Philippines: the President's broadcast unit under the Presidential Communications Office.
    # evidence: https://pia.gov.ph/news/nsc-rebukes-chinas-undiplomatic-statements-on-west-philippine-sea/
    'Philippine Information Agency': _press('Philippines', 'EN', 'pia.gov.ph', state_linked=True),  # Philippines: government information agency under the PCO.
    # evidence: https://burmese.dvb.no/post/118851
    'DVB မြန်မာ Democratic Voice of Burma (Burmese)': _press('Myanmar', 'MY', 'burmese.dvb.no'),
    # evidence: https://bur.mizzima.com/2026/11/05/109878
    'မဇ္စျိမ Mizzima (Burmese)': _press('Myanmar', 'MY', 'bur.mizzima.com'),
    # evidence: https://yktnews.com/2026/07/254280/
    'ခေတ်သစ် Khit Thit Media': _press('Myanmar', 'MY', 'yktnews.com'),
    # evidence: https://news-eleven.com/article/311176
    'Eleven Media (Burmese)': _press('Myanmar', 'MY', 'news-eleven.com'),
    # evidence: https://dap-news.com/national/2026/12/05/652106/
    'DAP News': _press('Cambodia', 'KM', 'dap-news.com'),
    # evidence: https://www.diligenteonline.com/negociantes-nacionais-dizem-se-prejudicados-por-hegemonia-de-comercio-estrangeiro-e-culpam-governo/
    'Diligente': _press('Timor-Leste', 'PT', 'diligenteonline.com'),
}

# Chinese investment announced in the region (Dec 10 2026, for cn_investment):
# a search of each country's own press, in its language, for a Chinese firm
# investing, signing or building. Tagged business, so the articles reach the
# Southeast Asia request's business block, from which cn_investment draws first.
def _investment(country: str, lang: str, *queries: str) -> dict:
    spec = _topic(country, lang, *queries)
    spec["business"] = True
    spec["investment"] = True
    return spec


SEA_INVESTMENT_FEEDS = {
    "Chinese investment in the Philippines": _investment("Philippines", "EN",
        '(Chinese OR China) (investment OR invest OR plant OR factory OR "joint venture" OR MOU) (billion OR million OR pesos)'),
    "Đầu tư Trung Quốc tại Việt Nam": _investment("Vietnam", "VI",
        '("nhà đầu tư Trung Quốc" OR "doanh nghiệp Trung Quốc" OR "vốn Trung Quốc" OR "tập đoàn Trung Quốc") ("đầu tư" OR "nhà máy" OR "dự án")'),
    "Investasi China di Indonesia": _investment("Indonesia", "ID",
        '("investasi China" OR "investasi Tiongkok" OR "perusahaan China" OR "investor China") (pabrik OR smelter OR proyek OR triliun)'),
    "Chinese investment in Malaysia": _investment("Malaysia", "EN",
        '(Chinese OR China) (investment OR plant OR factory OR "data centre" OR "joint venture") (billion OR million OR RM)'),
    "中资在马来西亚 (Malaysia, Chinese press)": _investment("Malaysia", "ZH",
        '(中资 OR 中国企业 OR 中企) (投资 OR 设厂 OR 工厂 OR 签约) 马来西亚'),
    "Chinese investment in Singapore": _investment("Singapore", "EN",
        '("Chinese firm" OR "Chinese company" OR "Chinese companies") (invest OR investment OR headquarters OR plant) Singapore'),
    "ทุนจีนลงทุนในไทย": _investment("Thailand", "TH",
        '(ทุนจีน OR นักลงทุนจีน OR บริษัทจีน) (ลงทุน OR โรงงาน OR BOI)'),
    "Chinese investment in Cambodia": _investment("Cambodia", "EN",
        'Chinese (investment OR factory OR "special economic zone" OR CDC OR project) (million OR billion) Cambodia'),
    "Chinese investment in Myanmar": _investment("Myanmar", "EN",
        'Chinese (investment OR project OR "economic corridor" OR factory OR mine) Myanmar'),
    "Chinese investment in Laos": _investment("Laos", "EN",
        'Chinese (investment OR concession OR project OR factory OR "special economic zone") Laos'),
    "Chinese investment in Brunei": _investment("Brunei", "EN",
        '(Chinese OR China) (investment OR Hengyi OR project OR "joint venture") Brunei'),
    "Chinese investment in Timor-Leste": _investment("Timor-Leste", "EN",
        '(Chinese OR China) (investment OR project OR loan OR contract) Timor-Leste'),
}

# Native Chinese-language press across ASEAN (Dec 8 2026, Andy: "wherever there's
# chinese press in those countries that's native"). Each domain was confirmed only by
# indexed 2026 article pages found through web search; no feed was fetched from the
# build container, so every native feed below is unverified. Lingua Sinica's outlet
# dispatches are the basis for most state_linked calls. Left out for want of a working
# site: Overseas Chinese Daily News (Sabah), Harian Indonesia, Tong Hua Daily, Kia Hua
# Tong Nguan, Asia News Times, Sin Chew Cambodia, Commercial News (Cambodia), the
# Chinese Times (Laos, Facebook only). World Journal Thailand closed Jan 1 2025.
# Brunei and Timor-Leste have no native Chinese-language outlet.
SEA_CHINESE_PRESS_FEEDS = {
    "光明日報 Guang Ming Daily":   _press("Malaysia", "ZH", "guangming.com.my"),
    "光華日報 Kwong Wah Yit Poh":  _press("Malaysia", "ZH", "kwongwah.com.my",
                                          "https://www.kwongwah.com.my/feed/"),  # unverified
    "詩華日報 See Hua Daily News": _press("Malaysia", "ZH", "news.seehua.com"),
    "新明日報 Shin Min Daily News": _press("Singapore", "ZH", "shinmin.sg"),  # SPH Media, tagged as Zaobao is
    "印尼商報 Indonesia Shang Bao": _press("Indonesia", "ZH", "shangbaoindonesia.com"),
    "國際日報 Guoji Ribao":        _press("Indonesia", "ZH", "guojiribao.com",
                                          "https://guojiribao.com/feed/"),  # unverified; Jawa Pos Group, editorially pro-Beijing, no state ownership found
    "千島日報 Harian Nusantara":   _press("Indonesia", "ZH", "qiandaoribao.com",
                                          "https://qiandaoribao.com/feed/"),  # unverified
    "印華日報 Harian InHua":       _press("Indonesia", "ZH", "harianinhuaonline.com"),  # Lingua Sinica: Taiwan and Hong Kong coverage follows CCP lines; ownership not shown, so not tagged
    "商報 Chinese Commercial News": _press("Philippines", "ZH", "shangbao.com.ph", state_linked=True),  # PRC: China News Service is a key partner; the site republishes CNS copy
    "世界日報 World News (PH)":    _press("Philippines", "ZH", "worldnews.net.ph", state_linked=True),  # PRC: member of the CNS-run Global Chinese Media Cooperative Union; unverified, no indexed pages found
    "聯合日報 United Daily News (PH)": _press("Philippines", "ZH", "unitednews.net.ph"),
    "泰國頭條新聞 Thailand Headlines": _press("Thailand", "ZH", "thaiheadlines.com",
                                          "https://www.thaiheadlines.com/feed/",  # unverified
                                          state_linked=True),  # PRC: Thai Jiaranai Group, linked by Lingua Sinica to CITIC
    "泰國網 Taiguo.com":           _press("Thailand", "ZH", "taiguo.com",
                                          "https://www.taiguo.com/feed/"),  # unverified; Xin Tai Daily's site
    "柬華日報 Jian Hua Daily":     _press("Cambodia", "ZH", "jianhuadaily.com"),  # organ of the Federation of Khmer Chinese in Cambodia, close to the PRC embassy; a community body, not tagged
    "柬中時報 Cambodia China Times": _press("Cambodia", "ZH", "cc-times.com"),
    "金鳳凰 Golden Phoenix":       _press("Myanmar", "ZH", "mmgpmedia.com"),  # licensed by Myanmar's Ministry of Information; no PRC ownership shown
    "西貢解放日報 SGGP Chinese":   _press("Vietnam", "ZH", "cn.sggp.org.vn", state_linked=True),  # Vietnam: Ho Chi Minh City party committee paper
    "越通社 VietnamPlus Chinese":  _press("Vietnam", "ZH", "zh.vietnamplus.vn", state_linked=True),  # Vietnam: Vietnam News Agency
    "人民報 Nhan Dan Chinese":     _press("Vietnam", "ZH", "cn.nhandan.vn", state_linked=True),  # Vietnam: Communist Party organ
}

FEED_GROUPS = [
    ("taiwan", "government", TAIWAN_GOV_FEEDS,      48),
    ("india",  "government", INDIA_GOV_FEEDS,       48),
    ("sea",    "government", SEA_GOV_FEEDS,         48),
    ("taiwan", "press",      TAIWAN_ANALYSIS_FEEDS, 36),
    ("india",  "press",      INDIA_ANALYSIS_FEEDS,  36),
    ("sea",    "press",      SEA_ANALYSIS_FEEDS,    36),
    ("taiwan", "press",      TAIWAN_PRESS_FEEDS,    24),
    ("india",  "press",      INDIA_PRESS_FEEDS,     24),
    ("india",  "press",      INDIA_TOPIC_FEEDS,     24),
    ("sea",    "press",      SEA_PRESS_FEEDS,       24),
    ("sea",    "press",      SEA_BUSINESS_FEEDS,    48),
    ("sea",    "press",      SEA_CHINESE_PRESS_FEEDS, 24),
    ("sea",    "press",      SEA_INVESTMENT_FEEDS,  48),
    ("sea",    "press",      SEA_PARTY_FEEDS,       48),
    ("sea",    "press",      SEA_PARTY_SITES,       48),
    ("sea",    "press",      SEA_BUSINESS_SITES,    48),
    ("sea",    "press",      SEA_SCHOLAR_FEEDS,     36),
    ("sea",    "government", SEA_GOV_EXTRA_FEEDS,   48),
    ("sea",    "press",      SEA_PRESS_EXTRA_FEEDS, 24),
    ("taiwan", "press",      TAIWAN_VISIT_FEEDS,    72),
    ("india",  "press",      INDIA_VISIT_FEEDS,     72),
    ("sea",    "press",      SEA_VISIT_FEEDS,       72),
    ("prc",    "government", PRC_GOV_FEEDS,         48),
    ("prc",    "government", PRC_VISIT_FEEDS,       72),
    ("prc",    "press",      PRC_PRESS_FEEDS,       48),
    ("wire",   "press",      WIRE_FEEDS,            24),
]
EDITORIAL_WINDOW_HOURS = 36

# The broadcasters of other states that run a language service for the region.
# They are collected as press, but they are not outlets OF the region: they
# are left out of a relay search and are never a match for a government list.
_FOREIGN_HOSTS = ("bbc.com", "bbc.co.uk", "dw.com", "voanews.com", "rfa.org")

_SEA_COUNTRIES = ("Philippines", "Vietnam", "Indonesia", "Malaysia", "Singapore", "Thailand",
                  "Cambodia", "Myanmar", "Laos", "Brunei", "Timor-Leste", "ASEAN")
_REGION_OF_COUNTRY = {"Taiwan": "taiwan", "India": "india", "China": "prc",
                      **{c: "sea" for c in _SEA_COUNTRIES}}
_PRESS_GROUPS = {"taiwan": TAIWAN_PRESS_FEEDS, "india": INDIA_PRESS_FEEDS, "sea": SEA_PRESS_FEEDS}

# English-language papers read across Southeast Asia. They complete the site
# list of a country with few outlets of its own, and they are the list for
# ASEAN, which has no national press.
_SEA_MAJORS_EN = ["straitstimes.com", "channelnewsasia.com", "bangkokpost.com", "thestar.com.my",
                  "inquirer.net", "thejakartapost.com", "e.vnexpress.net", "asianews.network"]

# Google documents a 32-word limit on a query and ignores what follows.
# Operators are not counted as words, so the budget counts the query's terms
# and one per site. If a tail site: term were ever dropped the search would
# only widen, and _publisher_ok would still refuse an outside outlet.
_QUERY_WORD_BUDGET = 30
RELAY_SITES_PER_QUERY = 7
RELAY_MAX_QUERIES = 2


def _is_foreign_host(domain: str) -> bool:
    host = domain.split("/")[0].lower()
    return any(host == f or host.endswith("." + f) for f in _FOREIGN_HOSTS)


def _outlet_sites(country: str, lang: str) -> list:
    """The press domains a relay or visit search for `country` is limited to:
    that country's outlets in the search's own language, in registry order
    (the main papers are listed first); the country's other outlets when it
    has fewer than four in that language; the regional English papers when
    it still has fewer than four, and always for ASEAN."""
    region = _REGION_OF_COUNTRY[country]

    def pick(pred) -> list:
        out: list[str] = []
        for s in _PRESS_GROUPS[region].values():
            d = s["domain"]
            if not pred(s) or _is_foreign_host(d):
                continue
            host = d.split("/")[0]
            # udn.com already covers money.udn.com and udn.com/news.
            if any(host == o.split("/")[0] or host.endswith("." + o) for o in out):
                continue
            out.append(d)
        return out

    sites = pick(lambda s: s["country"] == country and s["lang"] == lang)
    if len(sites) < 4:
        sites += [d for d in pick(lambda s: s["country"] == country) if d not in sites]
    if region == "sea" and (country == "ASEAN" or len(sites) < 4):
        sites += [d for d in _SEA_MAJORS_EN if d not in sites]
    return sites


def _site_limited(query: str, sites: list, days: int, edition: str,
                  max_queries: int = RELAY_MAX_QUERIES) -> tuple:
    """`query` limited to `sites`, split into as many searches as the word
    budget needs. Returns (windowed searches, the first one again unwindowed)."""
    words = sum(1 for w in query.split() if w != "OR")
    per = max(3, min(RELAY_SITES_PER_QUERY, _QUERY_WORD_BUDGET - words))
    chunks = [sites[i:i + per] for i in range(0, len(sites), per)][:max_queries]
    windowed, plain = [], []
    for chunk in chunks:
        limit = (f"site:{chunk[0]}" if len(chunk) == 1
                 else "(" + " OR ".join(f"site:{d}" for d in chunk) + ")")
        windowed.append(_gn(f"{query} {limit} when:{days}d", edition))
        plain.append(_gn(f"{query} {limit}", edition))
    return windowed, plain[:1]


# State news agencies, state broadcasters and newspapers published by a
# ministry, a government or a ruling party. Each REPORTS; none is a government
# speaking, so none may be registered with _gov (kind "government"): the
# registry below raises if one is, and smoke_test.test_round3_feeds checks it
# again. They are press, and those in the feed list carry state_linked with
# the basis beside the feed. Taiwan's Central News Agency, Radio Taiwan
# International and Focus Taiwan are state-funded and listed here so they can
# never be filed as the government; whether they should also print
# "(state-linked)" is the owner's call and they are not tagged.
# Party lean of Taiwan's main outlets, printed beside the source because
# whether a China story comes from the green or the blue press is part of how
# Taiwan reads China. Only the outlets whose lean is standard usage in Taiwan
# and in foreign coverage of its media are listed; the rest carry no tag.
# Basis: the Liberty Times group (Liberty Times, Taipei Times) and FTV, founded
# by DPP politicians, are pan-green; the United Daily News group and the Want
# Want China Times group (China Times, Commercial Times, CTi) are pan-blue, as
# is TVBS. Added Dec 4 2026 at the owner's request; for review by the Freeman
# Chair.
TAIWAN_LEAN_HOSTS = {
    "ltn.com.tw": "pan-green", "taipeitimes.com": "pan-green", "ftvnews.com.tw": "pan-green",
    "udn.com": "pan-blue", "chinatimes.com": "pan-blue", "ctee.com.tw": "pan-blue",
    "ctinews.com": "pan-blue", "ctitv.com.tw": "pan-blue", "tvbs.com.tw": "pan-blue",
}


def taiwan_lean(url: str) -> str:
    """"pan-green", "pan-blue" or "" for an article URL."""
    m = re.match(r"https?://([^/?#]+)", str(url or "").strip().lower())
    host = m.group(1) if m else ""
    for dom, lean in TAIWAN_LEAN_HOSTS.items():
        if host == dom or host.endswith("." + dom):
            return lean
    return ""


STATE_MEDIA_HOSTS = (
    # Taiwan
    "cna.com.tw", "focustaiwan.tw", "rti.org.tw", "taiwantoday.tw",
    # India
    "ddnews.gov.in", "newsonair.gov.in", "prasarbharati.gov.in",
    # Philippines
    "pna.gov.ph", "ptvnews.ph",
    # Vietnam
    "baoquocte.vn", "baochinhphu.vn", "vietnamplus.vn", "vnanet.vn", "vietnamnews.vn",
    "nhandan.vn", "qdnd.vn", "vov.vn", "vtv.vn",
    # Indonesia, Malaysia, Singapore is none, Thailand
    "antaranews.com", "bernama.com", "nbt.prd.go.th", "thainews.prd.go.th",
    # Cambodia, Myanmar, Laos, Brunei, Timor-Leste
    "akp.gov.kh", "gnlm.com.mm", "moi.gov.mm", "kpl.gov.la", "vientianetimes.org.la",
    "pasaxon.org.la", "pelitabrunei.gov.bn", "tatoli.tl",
)


def is_state_media_host(domain: str) -> bool:
    host = (domain or "").lower().split("/")[0]
    host = host[4:] if host.startswith("www.") else host
    return any(host == h or host.endswith("." + h) for h in STATE_MEDIA_HOSTS)


# name -> full spec, with region / kind / window folded in. This is the one
# registry everything else reads.
FEEDS: dict[str, dict] = {}
for _region, _kind, _group, _hours in FEED_GROUPS:
    for _name, _spec in _group.items():
        if _name in FEEDS:
            raise ValueError(f"feed name registered twice: {_name}")
        if _spec.get("analysis_kind") == "think tank":
            _hours_for = THINK_TANK_WINDOW_HOURS
        elif _spec.get("editorial"):
            _hours_for = EDITORIAL_WINDOW_HOURS
        else:
            _hours_for = _hours
        _spec = {**_spec, "region": _region, "kind": _kind, "hours": _hours_for}
        if _kind == "government" and _region != "prc":
            _bad = [d for d in _spec.get("domains", ()) if is_state_media_host(d)]
            if _bad:
                raise ValueError(f"{_name}: {_bad[0]} is a state news outlet, not a government "
                                 f"speaking; register it with _press(..., state_linked=True)")
        # Complete the searches that are limited to the country's own outlets.
        _queries = [_spec["relay"]] if _spec.get("relay") else list(_spec.get("site_queries") or [])
        _spec["primary"] = list(_spec["candidates"])
        _spec["merge_sets"] = []
        if _queries:
            _sites = _spec.get("sites") or _outlet_sites(_spec["country"], _spec["lang"])
            _ed = _edition(_spec["country"], _spec["lang"])
            _win, _plain = [], []
            for _q in _queries:
                _w, _p = _site_limited(_q, _sites, 3 if _spec["visit"] else 2, _ed,
                                       RELAY_MAX_QUERIES if len(_queries) == 1 else 1)
                _win += _w
                _plain += _p
            _spec["merge_sets"] = [_win, _plain]
            _spec["candidates"] = _spec["primary"] + _win + _plain
            _SITE_LIMITED_URLS.update(_win + _plain)
            if _spec.get("relay"):
                _RELAY_URLS.update(_win + _plain)
        FEEDS[_name] = _spec

FEED_META = {n: {k: s[k] for k in ("region", "kind", "country", "lang", "state_linked",
                                    "editorial", "analysis_kind", "visit")}
             for n, s in FEEDS.items()}


def feed_candidates(name: str) -> list:
    """The candidate URLs of a feed, in the order they are tried."""
    return list(FEEDS[name]["candidates"])


def _is_gn(url: str) -> bool:
    return "news.google.com" in url


# Compatibility views. digest.py, run.py, resolve.py, fulltext.py and the smoke
# test read the payload as tier1..tier4 and the registry as TIERn_FEEDS, so the
# names stay: tier1 is the regional press and governments plus the wires,
# tier4 is the PRC primary set. Each view maps name -> first candidate URL.
# The think-tank tier (2), the academic-journal tier (3) and the Xi tracker,
# Hidden Reach and Gray Zone groups were retired with the old US-China aim and
# stay as empty stubs so an import elsewhere does not break. (Regional think
# tanks came back on Dec 4 2026 as analysis feeds inside tier1.)
TIER1_FEEDS = {n: s["candidates"][0] for n, s in FEEDS.items() if s["region"] != "prc"}
TIER4_FEEDS = {n: s["candidates"][0] for n, s in FEEDS.items() if s["region"] == "prc"}
TIER2_FEEDS: dict = {}
TIER3_FEEDS: dict = {}
XI_TRACKER_FEEDS: dict = {}
HIDDEN_REACH_FEEDS: dict = {}
GRAY_ZONE_FEEDS: dict = {}

# Feeds whose first candidate is a publisher's own RSS and whose last is a
# Google News search: name -> that search.
_FALLBACK: dict[str, str] = {
    n: s["candidates"][-1] for n, s in FEEDS.items()
    if not _is_gn(s["candidates"][0]) and _is_gn(s["candidates"][-1])
}

NON_ENGLISH_SOURCES: set[str] = {n for n, s in FEEDS.items() if s["lang"] != "EN"}
_CHINESE_LANG_SOURCES: set[str] = {n for n, s in FEEDS.items() if s["lang"].startswith("ZH")}
STATE_LINKED_SOURCES: set[str] = {n for n, s in FEEDS.items() if s["state_linked"]}
ANALYSIS_SOURCES: set[str] = {n for n, s in FEEDS.items() if s["editorial"]}
VISIT_SOURCES: set[str] = {n for n, s in FEEDS.items() if s["visit"]}


# ── WHICH REGION AN OUTLET BELONGS TO ─────────────────────────────────────────
# publisher_region() answers for an outlet name as Google News prints it in a
# result's source title, or for a URL. run.py uses it to refuse an outlet from
# outside the region in a government list; the collector uses it on every
# site-limited search (_publisher_ok).

# Outlets and institutions outside the registry, by host. "wire" here means
# international: not of Taiwan, India, Southeast Asia or the PRC.
_EXTRA_HOSTS = {
    "prc": ["xinhuanet.com", "news.cn", "people.cn", "people.com.cn", "globaltimes.cn",
            "chinadaily.com.cn", "cgtn.com", "huanqiu.com", "81.cn", "cri.cn", "cctv.com",
            "china.org.cn", "ecns.cn", "chinanews.com.cn", "thepaper.cn", "caixin.com",
            "caixinglobal.com", "sixthtone.com", "guancha.cn", "takungpao.com", "wenweipo.com",
            "fmprc.gov.cn", "mfa.gov.cn", "mod.gov.cn", "mofcom.gov.cn", "gwytb.gov.cn"],
    "wire": ["reuters.com", "apnews.com", "afp.com", "bloomberg.com", "asia.nikkei.com",
             "nikkei.com", "scmp.com", "bbc.com", "bbc.co.uk", "dw.com", "voanews.com", "rfa.org",
             "nytimes.com", "wsj.com", "washingtonpost.com", "ft.com", "economist.com",
             "theguardian.com", "cnn.com", "cnbc.com", "aljazeera.com", "aljazeera.net",
             "france24.com", "rfi.fr", "japantimes.co.jp", "kyodonews.net", "nhk.or.jp",
             "yna.co.kr", "koreaherald.com", "abc.net.au", "smh.com.au", "thediplomat.com",
             "foreignpolicy.com", "politico.com", "axios.com", "newsweek.com", "time.com",
             "forbes.com", "businessinsider.com", "yahoo.com", "msn.com", "hongkongfp.com",
             "thestandard.com.hk", "rthk.hk", "arabnews.com", "alarabiya.net", "trtworld.com",
             "dawn.com", "tribune.com.pk", "thedailystar.net", "kathmandupost.com"],
}

# Government and country-code suffixes, used only when no registered outlet
# matches. Bare .id, .la, .tl, .my, .sg and .co are left out: they are sold as
# vanity domains to anyone.
_SUFFIX_REGION = [
    (".gov.tw", "taiwan"), (".org.tw", "taiwan"), (".com.tw", "taiwan"), (".edu.tw", "taiwan"),
    (".net.tw", "taiwan"), (".tw", "taiwan"),
    (".gov.in", "india"), (".nic.in", "india"), (".co.in", "india"), (".org.in", "india"),
    (".net.in", "india"), (".ac.in", "india"), (".in", "india"),
    (".gov.ph", "sea"), (".mil.ph", "sea"), (".com.ph", "sea"), (".ph", "sea"),
    (".gov.vn", "sea"), (".com.vn", "sea"), (".vn", "sea"),
    (".go.id", "sea"), (".co.id", "sea"), (".or.id", "sea"), (".ac.id", "sea"),
    (".gov.my", "sea"), (".com.my", "sea"), (".org.my", "sea"), (".edu.my", "sea"),
    (".gov.sg", "sea"), (".com.sg", "sea"), (".edu.sg", "sea"), (".org.sg", "sea"),
    (".go.th", "sea"), (".co.th", "sea"), (".or.th", "sea"), (".ac.th", "sea"), (".th", "sea"),
    (".gov.kh", "sea"), (".com.kh", "sea"), (".org.kh", "sea"), (".kh", "sea"),
    (".gov.mm", "sea"), (".com.mm", "sea"), (".mm", "sea"),
    (".gov.la", "sea"), (".org.la", "sea"), (".com.la", "sea"),
    (".gov.bn", "sea"), (".com.bn", "sea"), (".bn", "sea"),
    (".gov.tl", "sea"),
    (".gov.cn", "prc"), (".com.cn", "prc"), (".org.cn", "prc"), (".cn", "prc"),
]

# Publisher names as Google News spells them, where the feed name differs.
_PUBLISHER_ALIASES = {
    "taiwan": [
        "Taipei Times", "台北時報", "Focus Taiwan", "Focus Taiwan - CNA English News", "CNA English News",
        "Taiwan News", "台灣英文新聞", "Radio Taiwan International", "RTI Radio Taiwan International",
        "Rti 中央廣播電臺", "中央廣播電臺", "央廣", "TaiwanPlus News", "TaiwanPlus", "Taiwan Today",
        "中央社", "中央社 CNA", "中央通訊社", "CNA.com.tw", "自由時報", "自由時報電子報", "自由財經",
        "自由評論網", "Liberty Times Net", "聯合新聞網", "聯合報", "udn 聯合新聞網", "UDN", "經濟日報",
        "中時新聞網", "中國時報", "China Times", "Chinatimes.com", "工商時報", "ETtoday新聞雲",
        "ETtoday", "風傳媒", "Storm.mg", "上報", "上報Up Media", "Newtalk新聞", "新頭殼", "鏡週刊",
        "鏡週刊 Mirror Media", "鏡新聞", "公視新聞網", "公視新聞網 PNN", "TVBS新聞網", "TVBS",
        "三立新聞網", "三立新聞網 Setn.com", "SETN.com", "民視新聞網", "民視新聞", "中天新聞網",
        "CTINEWS", "天下雜誌", "CommonWealth Magazine", "關鍵評論網", "The News Lens 關鍵評論網",
        "Yahoo奇摩新聞", "LINE TODAY", "太報", "報導者", "The Reporter", "今周刊", "遠見雜誌",
        "NOWnews今日新聞", "中華民國國防部", "大陸委員會", "中華民國外交部", "總統府",
    ],
    "india": [
        "The Hindu", "The Indian Express", "Indian Express", "Hindustan Times", "The Times of India",
        "Times of India", "ThePrint", "The Print", "The Wire", "The Wire India", "mint", "Mint",
        "Livemint", "The Economic Times", "Economic Times", "ET Now", "Press Trust of India",
        "PTI News", "ANI News", "NDTV", "NDTV.com", "NDTV Profit", "India Today", "Deccan Herald",
        "Business Standard", "The Hindu BusinessLine", "BusinessLine", "The Financial Express",
        "Financial Express", "Scroll.in", "Firstpost", "News18", "CNBC TV18", "WION", "WION News",
        "Telegraph India", "The Telegraph India", "The Tribune", "Tribune India", "The Week",
        "DD News", "StratNews Global", "The Arunachal Times", "EastMojo", "The Assam Tribune",
        "The New Indian Express", "New Indian Express", "Deccan Chronicle", "The Statesman",
        "Outlook India", "Moneycontrol", "Times Now", "Republic World",
        "The Federal", "Swarajya", "Zee News", "DNA India", "India TV News", "ABP Live",
        "Dainik Jagran", "दैनिक जागरण", "Jagran", "Dainik Bhaskar", "दैनिक भास्कर", "Amar Ujala",
        "अमर उजाला", "Live Hindustan", "Hindustan", "हिन्दुस्तान", "Navbharat Times", "नवभारत टाइम्स",
        "Aaj Tak", "AajTak", "आज तक", "NDTV India", "NDTV.in", "Jansatta", "जनसत्ता", "Patrika News",
        "Zee News Hindi", "Zee News हिन्दी", "ABP News", "Punjab Kesari", "पंजाब केसरी",
        "Prabhat Khabar", "प्रभात खबर", "News18 Hindi", "News18 हिंदी", "TV9 Bharatvarsh",
        "Dinamalar", "Dinamani", "Hindu Tamil Thisai", "Daily Thanthi", "Vikatan", "Dinakaran",
        "Anandabazar Patrika", "Anandabazar", "Ei Samay", "Sangbad Pratidin", "Bartaman Patrika",
        "Eenadu", "Sakshi", "Andhra Jyothy", "Loksatta", "Maharashtra Times", "Sakal", "Lokmat",
        "Mathrubhumi", "Manorama Online", "Onmanorama", "Deshabhimani", "Kerala Kaumudi",
        "Prajavani", "Vijay Karnataka", "Udayavani", "Divya Bhaskar", "Gujarat Samachar", "Sandesh",
        "Jagbani", "The Siasat Daily", "Siasat.com", "Inquilab", "Sambad", "Sambad English",
        "Asomiya Pratidin", "Pratidin Time", "Press Information Bureau", "PIB",
        "Ministry of External Affairs", "Observer Research Foundation", "ORF Online",
    ],
    "sea": [
        "Inquirer.net", "INQUIRER.net", "Philippine Daily Inquirer", "Inquirer", "Inquirer Opinion",
        "Global Nation", "Rappler", "Philstar.com", "The Philippine Star", "Philstar Global",
        "Manila Bulletin", "MB.com.ph", "Philippine News Agency", "PNA", "GMA Network",
        "GMA News Online", "GMA Integrated News", "ABS-CBN", "ABS-CBN News", "The Manila Times",
        "Manila Times", "BusinessWorld Online", "BusinessWorld", "Manila Standard", "BusinessMirror",
        "SunStar", "PTV News", "Abante", "Abante Tonite", "Bandera",
        "Balita", "Remate", "Pilipino Star Ngayon",
        "VnExpress", "VnExpress International", "Báo VnExpress", "Tuổi Trẻ Online", "Tuoi Tre News",
        "Báo Thanh Niên", "Thanh Niên", "VietnamPlus", "Vietnam+ (VietnamPlus)", "Báo Nhân Dân",
        "Nhan Dan Online", "Dân trí", "Báo điện tử Dân Trí", "VietNamNet", "Vietnamnet.vn",
        "VietNamNet News", "Báo Quân đội nhân dân", "Báo Lao Động", "Báo Tiền Phong", "VOV",
        "VOV.VN", "Vietnam News", "Việt Nam News", "Vietnam.vn", "Báo Chính phủ",
        "Báo Thế giới và Việt Nam", "Thế giới & Việt Nam", "Vietnam Investment Review",
        "Kompas.com", "Kompas.id", "Kompas", "Tempo.co", "Tempo.co English", "TEMPO.CO",
        "ANTARA News", "Antara News", "ANTARA", "The Jakarta Post", "Jakarta Post", "Jakarta Globe",
        "detikNews", "Detik.com", "detikcom", "CNN Indonesia", "CNBC Indonesia", "Republika Online",
        "Republika", "Media Indonesia", "Bisnis.com", "SINDOnews", "Liputan6.com", "Tribunnews.com",
        "The Star", "The Star | Malaysia", "The Star Online", "Malaysiakini", "Bernama", "BERNAMA",
        "Berita Harian", "New Straits Times", "NST Online", "Malay Mail", "Free Malaysia Today",
        "FMT", "Utusan Malaysia", "Sinar Harian", "Harian Metro", "星洲网", "星洲日报",
        "Sin Chew Daily", "中國報", "中国报", "China Press", "東方日報", "东方日报", "Oriental Daily News",
        "南洋商报", "The Edge Malaysia", "theedgemalaysia.com", "The Borneo Post", "Borneo Post Online",
        "Astro Awani", "The Vibes", 
        "The Straits Times", "Straits Times", "CNA", "Channel NewsAsia", "Channel News Asia",
        "联合早报", "聯合早報", "Lianhe Zaobao", "8world", "8视界", "The Business Times",
        "Business Times", "Mothership", "Mothership.SG", "TODAYonline", "Berita Harian Singapura",
        "Tamil Murasu", "ThinkChina", "Fulcrum", "FULCRUM",
        "Bangkok Post", "Nation Thailand", "The Nation Thailand", "Thai PBS World", "Khaosod English",
        "Prachatai English", "Matichon", "มติชน", "มติชนออนไลน์", "Thairath", "ไทยรัฐ", "ไทยรัฐออนไลน์",
        "ข่าวสด", "Thai PBS", "กรุงเทพธุรกิจ", "MGR Online", "ผู้จัดการออนไลน์", "เดลินิวส์",
        "โพสต์ทูเดย์", "THE STANDARD", "ประชาไท", "The 101 World", "星暹日报", "Thai Enquirer",
        "The Phnom Penh Post", "Phnom Penh Post", "Khmer Times", "CamboJA News", "Kiripost",
        "Fresh News", "Cambodianess", "Kampuchea Thmey", "Agence Kampuchea Presse",
        "The Irrawaddy", "Frontier Myanmar", "Myanmar Now", "Mizzima", "ENG.MIZZIMA.COM",
        "Mizzima News", "DVB", "Democratic Voice of Burma", "Global New Light Of Myanmar",
        "Eleven Media Group", "Eleven Myanmar", "Shan Herald Agency for News",
        "Burma News International",
        "Vientiane Times", "The Laotian Times", "Laotian Times", "Lao News Agency", "KPL",
        "Borneo Bulletin", "Borneo Bulletin Online", "The Scoop", "Media Permata", "The Bruneian",
        "BruDirect", "Pelita Brunei", "TATOLI", "Tatoli", "TATOLI Agência Noticiosa de Timor-Leste",
        "Asia News Network", "ASEAN", "ASEAN Main Portal",
    ],
    "prc": [
        "Xinhua", "Xinhuanet", "新华网", "新华社", "People's Daily", "People's Daily Online", "人民网",
        "人民日报", "Global Times", "环球时报", "环球网", "China Daily", "China Daily - Global Edition",
        "CGTN", "CCTV", "央视网", "央视新闻", "China.org.cn", "Ecns.cn", "中国新闻网", "中新网", "澎湃新闻",
        "The Paper", "解放军报", "中国军网", "PLA Daily", "China Military", "Caixin Global", "财新网",
        "Sixth Tone", "观察者网", "Ta Kung Pao", "大公報", "Wen Wei Po", "文匯報",
        "Ministry of Foreign Affairs of the People's Republic of China", "中华人民共和国外交部",
        "国务院台湾事务办公室",
    ],
    "wire": [
        "Reuters", "AP News", "Associated Press", "The Associated Press", "AFP", "Agence France-Presse",
        "Bloomberg", "Bloomberg.com", "Nikkei Asia", "South China Morning Post", "SCMP", "BBC",
        "BBC News", "DW", "Deutsche Welle", "VOA", "Voice of America", "Radio Free Asia",
        "The New York Times", "The Wall Street Journal", "WSJ", "The Washington Post",
        "Financial Times", "The Economist", "The Guardian", "CNN", "CNBC", "Al Jazeera",
        "Al Jazeera English", "الجزيرة نت", "الجزيرة", "France 24", "The Japan Times", "Kyodo News",
        "NHK WORLD-JAPAN", "Yonhap News Agency", "ABC News", "The Diplomat", "Foreign Policy",
        "Newsweek", "Yahoo", "Yahoo News", "MSN", "Hong Kong Free Press", "Hong Kong Free Press HKFP",
        "Arab News", "Al Arabiya", "العربية", "TRT World", "Dawn",
    ],
}

# Titles that papers on other continents share (Hong Kong's Standard,
# Pakistan's Nation, the American Week). A name here is never a match; the URL
# still is.
_AMBIGUOUS_NAMES = {"thestandard", "standard", "thenation", "nation", "theweek", "week",
                    "thesentinel", "sentinel", "scroll", "wire", "print", "star", "edge"}

_FEED_NAME_SUFFIX = re.compile(
    r"\s+(?:editorials?|opinion(?:\s+columns)?|columns?|commentary|leader|edit\s+page|voices"
    r"|perspectives|kolom|rencana|社論|社论|言论|自由廣場|時論廣場|名家|संपादकीय|ความเห็น)\s*$",
    re.IGNORECASE)


def _norm_publisher(name: str) -> str:
    """Case, spacing and punctuation folded away; scripts kept."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", name or "").casefold())


def _url_parts(value: str):
    """(host, path) when `value` is a URL or a bare domain, else None."""
    v = (value or "").strip()
    if not v or " " in v:
        return None
    if "://" in v:
        v = v.split("://", 1)[1]
    elif not re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/\S*)?", v):
        return None
    host, _, path = v.partition("/")
    host = host.split("@")[-1].split(":")[0].lower()
    return (host[4:] if host.startswith("www.") else host), "/" + path.split("?")[0].split("#")[0]


def _build_publisher_index() -> tuple:
    hosts: dict[str, str] = {}             # host -> region
    paths: dict[str, list] = {}            # host -> [(path prefix, region)]
    names: dict[str, str] = {}
    state_hosts: set[str] = set()

    def add_domain(domain: str, region: str) -> None:
        host, _, path = domain.lower().partition("/")
        host = host[4:] if host.startswith("www.") else host
        if _is_foreign_host(host):
            # bbc.com/hindi is collected as Indian press; bbc.com is not Indian.
            if path:
                paths.setdefault(host, []).append(("/" + path, region))
            return
        hosts.setdefault(host, region)

    for region, extra in _EXTRA_HOSTS.items():
        for host in extra:
            hosts[host] = region
    partial: dict[str, set] = {}
    for name, spec in FEEDS.items():
        region = spec["region"]
        if spec.get("domain"):
            add_domain(spec["domain"], region)
            if spec["state_linked"]:
                state_hosts.add(spec["domain"].split("/")[0].lower())
        for url in spec["candidates"]:
            if not _is_gn(url):
                parts = _url_parts(url)
                if parts and "feedburner" not in parts[0] and not _is_foreign_host(parts[0]):
                    hosts.setdefault(parts[0], region)
        # Names: press outlets only. A ministry is recognised by its domain.
        if (spec["kind"] != "press" or spec["visit"] or spec.get("topic")
                or region in ("prc", "wire")):
            continue
        if spec.get("domain") and _is_foreign_host(spec["domain"]):
            continue
        base = _FEED_NAME_SUFFIX.sub("", re.sub(r"\s*\([^)]*\)", "", name)).strip()
        names.setdefault(_norm_publisher(name), region)
        names.setdefault(_norm_publisher(base), region)
        latin = " ".join(re.findall(r"[A-Za-z0-9][A-Za-z0-9.&'\-]*", base))
        other = re.sub(r"[A-Za-z0-9.&'\-]+", " ", base).strip()
        if latin and other:
            for part in (latin, other):
                key = _norm_publisher(part)
                if len(key) >= 3:
                    partial.setdefault(key, set()).add(region)
    for key, regions in partial.items():
        if len(regions) == 1:
            names.setdefault(key, next(iter(regions)))
    for region, aliases in _PUBLISHER_ALIASES.items():
        for alias in aliases:
            names[_norm_publisher(alias)] = region
    for key in ("", *_AMBIGUOUS_NAMES):
        names.pop(key, None)
    return hosts, paths, names, state_hosts


_PUB_HOSTS, _PUB_PATHS, _PUB_NAMES, _PUB_STATE_HOSTS = _build_publisher_index()


def _region_of_url(host: str, path: str) -> str | None:
    probe = host
    while probe:
        for prefix, region in _PUB_PATHS.get(probe, ()):
            if path.startswith(prefix):
                return region
        if probe in _PUB_HOSTS:
            return _PUB_HOSTS[probe]
        if "." not in probe:
            break
        probe = probe.split(".", 1)[1]
    for suffix, region in _SUFFIX_REGION:
        if host.endswith(suffix):
            return region
    return None


def publisher_region(name_or_url: str) -> str | None:
    """"taiwan", "india", "sea", "prc", "wire" or None for an outlet.

    Accepts a URL, a bare domain ("Inquirer.net") or a publisher name as
    Google News gives it ("The Straits Times", "自由時報", "Focus Taiwan - CNA
    English News"). "wire" covers the registered wires and the international
    press in general; None means the outlet is not recognised, which a caller
    guarding a government list should treat as not of the region. A Google
    News redirect URL says nothing about the publisher and returns None.
    """
    value = (name_or_url or "").strip()
    if not value:
        return None
    parts = _url_parts(value)
    if parts:
        if parts[0].endswith("news.google.com"):
            return None
        region = _region_of_url(*parts)
        if region or "://" in value:
            return region
    value = re.sub(r"\s*\((?:state-linked|relayed)\)\s*$", "", value, flags=re.IGNORECASE)
    key = _norm_publisher(value)
    if key in _PUB_NAMES:
        return _PUB_NAMES[key]
    for piece in re.split(r"\s+[-|\u2013\u2014:]\s+|\s*[｜|]\s*", value):
        key = _norm_publisher(piece)
        if key and key in _PUB_NAMES:
            return _PUB_NAMES[key]
    return None


def publisher_state_linked(name_or_url: str) -> bool:
    """True when a URL or domain belongs to an outlet tagged state-linked."""
    parts = _url_parts(name_or_url or "")
    if not parts:
        return False
    host = parts[0]
    return any(host == h or host.endswith("." + h) for h in _PUB_STATE_HOSTS)


# An opinion piece is never a government item. At collection time a Google
# News result is still a redirect link, so the headline is all there is to go
# on; run.py can call looks_like_opinion again with the resolved URL.
_OPINION_TITLE = re.compile(
    r"^\W{0,3}(?:opinion|editorial|commentary|comment|column|op-?ed|letters?(?:\s+to\s+the\s+editor)?"
    r"|view(?:point)?|perspective|guest\s+(?:column|essay)|express\s+view|nst\s+leader"
    r"|the\s+straits\s+times\s+says|toi\s+edit)\b\s*[:|\]\-\u2013\u2014]"
    r"|[|:\u2013\u2014-]\s*(?:opinion|editorial|commentary|columns?|op-?ed)\s*$"
    r"|社論|社论|社評|社评|專論|专论|專欄|专栏|投書|时评|時評|自由開講|自由廣場|名家論壇|觀點投書"
    r"|संपादकीय|अग्रलेख|தலையங்கம்|সম্পাদকীয়|บทบรรณาธิการ|tajuk\s+rencana|\bopini\s*:|\bbình\s+luận\s*:",
    re.IGNORECASE)
_OPINION_URL = re.compile(
    r"^(?:opinion|talk|blogs?|voices|forum)\.|/(?:opinions?|editorials?|commentary|commentaries"
    r"|columns?|columnists?|op-?eds?|blogs?|voices|letters|rencana|opini|kolom|goc-nhin)(?:/|$)",
    re.IGNORECASE)


def looks_like_opinion(title: str = "", url: str = "") -> bool:
    """True when a headline or a resolved URL marks an opinion piece."""
    if title and _OPINION_TITLE.search(title):
        return True
    parts = _url_parts(url) if url else None
    if not parts or parts[0].endswith("news.google.com"):
        return False
    return bool(_OPINION_URL.search(parts[0]) or _OPINION_URL.search(parts[1]))


# ── KEYWORD FILTERS ───────────────────────────────────────────────────────────
# The broad gate, used for the international wires. It counts a bare "Taiwan"
# or "Hong Kong" as China-related, which is right for Reuters and wrong for the
# Taipei Times, where every headline names Taiwan.
CHINA_KEYWORDS = re.compile(
    r"\bchina\b|\bprc\b|\bchinese\b|\bbeijing\b|\bxi\s*jinping\b|\btaiwan\b"
    r"|\bcross[\s-]?strait\b|\bccp\b|\bpla\b|\bpla[an]\b|\bsouth\s*china\s*sea\b"
    r"|\bsenkaku\b|\bdiaoyu\b|\bhong\s*kong\b|\btibet\b|\bxinjiang\b|\buyghur\b"
    r"|\bhuawei\b|\bsmic\b|\bbyd\b|\bcatl\b|\balibaba\b|\btencent\b|\bbytedance\b"
    r"|\bsemiconductor\b.*\b(china|chinese|prc)\b|\bentity\s*list\b|\bcfius\b"
    r"|\b1260h\b|\bsection\s*301\b|\bfentanyl\b.*\b(china|chinese)\b"
    r"|中国|台湾|北京|习近平|共产党|解放军|南海|台海",
    re.IGNORECASE,
)

# The regional gate, for English-language press and government feeds in Taiwan,
# India and Southeast Asia: the item must be about CHINA, not merely about the
# country the paper is published in. Company names that carry the word
# ("China Airlines", "China Steel", "China Times") are excluded.
REGIONAL_CHINA_KEYWORDS = re.compile(
    r"\bchina\b(?!\s+(?:airlines|steel|times|post|motor|development\s+financial|life|trust))"
    r"|\bprc\b|\bchinese\b(?!\s+(?:taipei|new\s+year|cuisine|food))|\bbeijing\b|\bxi\s*jinping\b"
    # "Modi, Xi hold talks": a headline names the leader, not the country. The
    # match is case-sensitive so a cricket "playing XI" is not Xi Jinping.
    r"|(?-i:\bXi\b)|\bwang\s+yi\b|\bli\s+qiang\b|\bsino-\w+|\baksai\s+chin\b|\bshaksgam\b"
    r"|\bcross[\s-]?strait\b|\bccp\b|\bpla\b|\bplan\b(?=\s+(?:navy|ship|vessel|warship))"
    r"|\bmainland\b|\bunited\s+front\b|\btaiwan\s+strait\b|\bmedian\s+line\b|\badiz\b"
    r"|\btaiwan\s+affairs\s+office\b|\bgr[ae]y[\s-]?zone\b"
    r"|\bsouth\s*china\s*sea\b|\bwest\s+philippine\s+sea\b|\beast\s+sea\b|\bnine[\s-]dash\b|\bten[\s-]dash\b"
    r"|\bscarborough\b|\bbajo\s+de\s+masinloc\b|\bsecond\s+thomas\b|\bayungin\b|\bsabina\b|\bescoda\b"
    r"|\bspratly|\bparacel|\bnatuna\b|\bluconia\b"
    r"|\bline\s+of\s+actual\s+control\b|(?-i:\bLAC\b)|\bgalwan\b|\bdoklam\b|\bdepsang\b|\bdemchok\b"
    r"|\btawang\b|\bpangong\b|\beastern\s+ladakh\b|\bpress\s+note\s+3\b|\bmedog\b|\bmotuo\b"
    r"|\bgwadar\b|\bkarakoram\b"
    r"|\bmcmahon\s+line\b|\btibet|\bdalai\s+lama\b|\bbrahmaputra\b|\byarlung\b|\bcpec\b"
    r"|\bbelt\s+and\s+road\b|(?-i:\bBRI\b)|\bhambantota\b|\bream\b(?=\s+naval)|\bkyaukphyu\b"
    r"|\bhong\s*kong\b|\bxinjiang\b|\buyghur|\bhuawei\b|\bbyd\b|\bbytedance\b"
    r"|\bxinhua\b|\bglobal\s+times\b|\brare\s+earth",
    re.IGNORECASE,
)

# A ministry's briefing transcript does not name China in its headline even on
# the day it is all about China, so a government feed keeps these regardless.
_GOV_ALWAYS = re.compile(
    r"\b(media|press|weekly|regular)\s+(briefing|conference)\b|\bspokesperson\b|\btranscript\b"
    r"|例行記者會|記者會|發言人|họp\s+báo|người\s+phát\s+ngôn|juru\s+bicara|jurubicara"
    r"|แถลงข่าว|โฆษก|प्रेस\s+वार्ता|प्रवक्ता",
    re.IGNORECASE,
)


# A ministry's release on a summit or a border meeting names the forum, not
# China ("Prime Minister's remarks at the BRICS Summit", "34th meeting of the
# WMCC"). Used only for a government body's OWN pages (never a relay), where
# the search that found the page already matched China in its text.
_GOV_TOPIC = re.compile(
    r"\bBRICS\b|\bSCO\b|\bshanghai\s+cooperation\b|\bspecial\s+representatives?\b|\bWMCC\b"
    r"|\bboundary\s+question\b|\bborder\s+(?:affairs|talks|personnel\s+meeting)\b"
    r"|\bkailash\b|\bmansarovar\b|\beast\s+asia\s+summit\b|\bcode\s+of\s+conduct\b"
    r"|\blancang\b|\bmekong\b|\bstate\s+visit\b|\bjoint\s+(?:statement|communiqu[eé]|press)\b"
    r"|ब्रिक्स|एससीओ|विशेष\s+प्रतिनिधि",
    re.IGNORECASE,
)

# Official travel, in the languages the visit feeds search in. A visit feed
# keeps a headline only when it matches: the search names Xi Jinping or Wang
# Yi, and without this every story about them would arrive tagged as a visit.
_VISIT_TERMS = re.compile(
    r"\bvisit(?:s|ed|ing)?\b|\btrip\b|\btour(?:s|ed)?\b|\barriv(?:e|es|ed|al)\b|\blands?\s+in\b"
    r"|\bport\s+calls?\b|\bdock(?:s|ed)?\b|\bdelegation\b|\benvoy\b|\binvitation\b"
    r"|\bmeets?\b|\bmet\b|\btalks\b|\bhosts?\b|\breceiv(?:e|es|ed)\b|\bwelcom(?:e|es|ed)\b"
    r"|\bsummit\b|\btwin[-\s]city\b|\bforum\b|\bwill\s+pay\b"
    r"|訪問|访问|來訪|来访|到訪|到访|訪華|访华|訪中|访中|訪陸|出訪|出访|抵達|抵达|會見|会见|會晤|会晤"
    r"|登陸|赴陸|赴中|參訪|参访|訪問團|参访团|交流團|率團|率团|雙城論壇|双城论坛|海峽論壇|海峡论坛"
    r"|靠泊|停靠|應邀|应邀|邀请|將於|将于"
    r"|दौरा|दौरे|यात्रा|पहुंचे|पहुँचे|मुलाकात|वार्ता|बैठक|शिखर"
    r"|\bthăm\b|\bcông\s+du\b|\bhội\s+đàm\b|\bhội\s+kiến\b|\btiếp\b|\bđón\b"
    r"|\bkunjungan\b|\bberkunjung\b|\blawatan\b|\bmelawat\b|\btiba\b|\bbertemu\b|\bpertemuan\b"
    r"|เยือน|หารือ|ต้อนรับ|\bbumisita\b|\bbibisita\b|\bpagbisita\b"
    r"|ទស្សនកិច្ច|ជួប|ခရီးစဉ်|လာရောက်|တွေ့ဆုံ|ຢ້ຽມຢາມ|ພົບປະ",
    re.IGNORECASE,
)

# What marks a paper's own unsigned leader in a headline. A feed that mixes
# leaders and signed columns is registered as "column"; a headline that
# carries one of these is promoted to "editorial".
_EDITORIAL_MARK = re.compile(
    r"^\W{0,3}(?:editorial|nst\s+leader|the\s+straits\s+times\s+says|st\s+editorial|express\s+view"
    r"|toi\s+edit|our\s+view)\b|[|:\u2013\u2014-]\s*editorial\s*$"
    r"|社論|社论|社評|社评|黑白集|संपादकीय|अग्रलेख|தலையங்கம்|সম্পাদকীয়|సంపాదకీయం|മുഖപ്രസംഗം|ಸಂಪಾದಕೀಯ"
    r"|บทบรรณาธิการ|tajuk\s+rencana|\beditoryal\b",
    re.IGNORECASE,
)


def _analysis_kind(title: str, spec: dict) -> str | None:
    """"editorial", "column" or "think tank" for an article from an analysis
    feed, else None. The feed sets it; a leader's headline can raise a
    "column" to "editorial", nothing lowers it."""
    kind = spec.get("analysis_kind")
    if kind == "column" and _EDITORIAL_MARK.search(title or ""):
        return "editorial"
    return kind


def _script(lo: str, hi: str, words: str, tail: str = "") -> str:
    """A term group that must START a word in a script where Python's \\b is
    unreliable (combining vowel signs are not word characters). Without the
    look-behind, Hindi प्राचीन ("ancient") matches चीन and Bengali প্রাচীন matches চীন."""
    return f"(?<![{lo}-{hi}])(?:{words}){tail}"


# The word(s) for China in each language, for filtering a general-news feed in
# that language down to its China items. Each entry also accepts the Latin
# "China" forms, because vernacular sites carry English names and headlines.
_LANG_CHINA_TERMS: dict[str, re.Pattern] = {
    # 中國時報, 中國信託, 中國石油 (CPC), 中國醫藥大學 and 中國鋼鐵 are Taiwanese
    # institutions; 新大陸 and 歐洲大陸 are not the mainland.
    "ZH-TW": re.compile(
        r"中[國国](?!時報|信託|信托|石油|醫藥|鋼鐵|航空|人壽|文化大學|國民黨|電視公司|廣播公司)"
        r"|中共|(?<![新洲亞歐非美])大陸(?!性|棚|架)|[兩两]岸|北京|習近平|共軍|共機|共艦|解放軍"
        r"|國台辦|陸委會|海基會|海協會|台海|臺海|對岸|陸方|中方|陸資|中資|統戰|共諜|海警|南海|反滲透|九二共識"
        r"|陸船|陸籍|陸客|陸生|陸配|中配|赴陸|訪陸|親中|抗中"),
    "ZH": re.compile(
        r"中[国國]|中共|北京|习近平|習近平|解放军|解放軍|[两兩]岸|大陆|中方|中资|南海|台海|海警|一带一路|中美|华为"),
    # चीनी is also "sugar"; the sugar-trade collocations are excluded.
    "HI": re.compile(_script(r"\u0900", r"\u097F",
        "चीन(?!ी\\s*(?:मिल|के\\s+दाम|की\\s+कीमत|का\\s+उत्पादन|उद्योग))"
        "|बीजिंग|बीज़िंग|शी\\s*जिनपिंग|जिनपिंग|ड्रैगन|एलएसी|गलवान|तिब्बत|ताइवान|अरुणाचल")),
    "MR": re.compile(_script(r"\u0900", r"\u097F", "चीन|चिनी|चिनच्या|बीजिंग|जिनपिंग|तैवान|तिबेट")),
    # சீனி is "sugar".
    "TA": re.compile(_script(r"\u0B80", r"\u0BFF", "சீன(?!ி)|பெய்ஜிங்|ஜின்பிங்|தைவான்|திபெத்")),
    # চিনি is "sugar", চিন্তা "thought", চিনতে "to recognize": the West Bengal
    # spelling চিন is accepted only with a case ending or at a word end.
    "BN": re.compile(_script(r"\u0980", r"\u09FF", "চীন|চিন(?:ের|কে|া)?(?![\u0980-\u09FF])|বেইজিং|বেজিং|জিনপিং|তাইওয়ান|তিব্বত")),
    "AS": re.compile(_script(r"\u0980", r"\u09FF", "চীন|বেইজিং|জিনপিং|তাইৱান|তিব্বত")),
    "TE": re.compile(_script(r"\u0C00", r"\u0C7F", "చైనా|చైనీస్|డ్రాగన్|బీజింగ్|జిన్‌పింగ్|జిన్పింగ్|తైవాన్|టిబెట్")),
    "ML": re.compile(_script(r"\u0D00", r"\u0D7F", "ചൈന|ചൈനീസ്|ബെയ്ജിങ്|ബെയ്ജിംഗ്|ഷി\\s*ജിൻപിങ്|തായ്‌വാൻ|തായ്വാൻ|ടിബറ്റ്")),
    "KN": re.compile(_script(r"\u0C80", r"\u0CFF", "ಚೀನಾ|ಚೀನಿ|ಚೀನ|ಬೀಜಿಂಗ್|ಜಿನ್‌ಪಿಂಗ್|ತೈವಾನ್|ಟಿಬೆಟ್")),
    "GU": re.compile(_script(r"\u0A80", r"\u0AFF", "ચીન|ચીની|બેઇજિંગ|બેઈજિંગ|જિનપિંગ|તાઇવાન|તિબેટ")),
    "PA": re.compile(_script(r"\u0A00", r"\u0A7F", "ਚੀਨ|ਚੀਨੀ|ਬੀਜਿੰਗ|ਜਿਨਪਿੰਗ|ਤਾਈਵਾਨ|ਤਿੱਬਤ")),
    "OR": re.compile(_script(r"\u0B00", r"\u0B7F", "ଚୀନ|ଚୀନ୍|ବେଜିଂ|ଜିନପିଙ୍ଗ|ତାଇୱାନ|ତିବ୍ବତ")),
    "UR": re.compile(r"(?<![\u0600-\u06FF])(?:چین|چینی|بیجنگ|شی\s*جن\s*پنگ|تائیوان|تبت)(?![\u0600-\u06FF])"),
    "VI": re.compile(r"\bTrung\s+Quốc\b|\bBắc\s+Kinh\b|\bTập\s+Cận\s+Bình\b|\bBiển\s+Đông\b|\bHoàng\s+Sa\b"
                     r"|\bTrường\s+Sa\b|\bĐài\s+Loan\b|\bTân\s+Hoa\s+[Xx]ã\b|\bHồng\s+K[ôo]ng\b", re.IGNORECASE),
    "ID": re.compile(r"\bTiongkok\b|\bTionghoa\b|\bCina\b|\bChina\b|\bRRT\b|\bBeijing\b|\bXi\s+Jinping\b"
                     r"|\bLaut\s+China\s+Selatan\b|\bLaut\s+Natuna\b|\bNatuna\b|\bTaiwan\b|\bHong\s*Kong\b", re.IGNORECASE),
    "MS": re.compile(r"\bChina\b|\bCina\b|\bTiongkok\b|\bBeijing\b|\bXi\s+Jinping\b|\bLaut\s+China\s+Selatan\b"
                     r"|\bBeting\s+Patinggi\s+Ali\b|\bTaiwan\b|\bHong\s*Kong\b", re.IGNORECASE),
    "TL": re.compile(r"\bTsina\b|\bChina\b|\bTsino\b|\bIntsik\b|\bChinese\b|\bBeijing\b|\bXi\s+Jinping\b"
                     r"|\bWest\s+Philippine\s+Sea\b|\bWPS\b|\bScarborough\b|\bBajo\s+de\s+Masinloc\b|\bPanatag\b"
                     r"|\bAyungin\b|\bEscoda\b|\bPag-?asa\b|\bTaiwan\b", re.IGNORECASE),
    "TH": re.compile(r"จีน|ปักกิ่ง|สี\s*จิ้นผิง|ไต้หวัน|ฮ่องกง|ทะเลจีนใต้|แม่น้ำโขง"),
    "KM": re.compile(r"ចិន|ប៉េកាំង|តៃវ៉ាន់|ស៊ី\s*ជីនពីង"),
    "MY": re.compile(r"တရုတ်|ပေကျင်း|ထိုင်ဝမ်|ရှီကျင့်ဖျင်"),
    "LO": re.compile(r"ຈີນ|ປັກກິ່ງ|ໄຕ້ຫວັນ"),
}

# THE per-language list of terms that make a headline "about China". One
# constant, used by the collector's government filter below and importable by
# run.py:
#
#     CHINA_TERMS: dict[str, re.Pattern]   # key = the article's `lang` tag
#     has_china_term(text, lang="EN") -> bool
#
# Keys: "EN" plus every language a feed is registered in (ZH-TW, ZH, HI, MR,
# TA, BN, AS, TE, ML, KN, GU, PA, OR, UR, VI, ID, MS, TL, TH, KM, MY, LO, PT,
# TET). "EN" is the regional gate (REGIONAL_CHINA_KEYWORDS), which already
# refuses "China Airlines" and "Chinese Taipei". has_china_term tests the
# language's own pattern AND the English one, because a vernacular site
# carries Latin names and its search can return its English page.
CHINA_TERMS: dict[str, re.Pattern] = {
    "EN": REGIONAL_CHINA_KEYWORDS,
    **_LANG_CHINA_TERMS,
    "PT": re.compile(r"\bChina\b|\bchin[eê]s(?:a|es|as)?\b|\bPequim\b|\bXi\s+Jinping\b|\bTaiwan\b"
                     r"|\bMar\s+do\s+Sul\s+da\s+China\b", re.IGNORECASE),
    "TET": re.compile(r"\bXina\b|\bChina\b|\bPekin\b|\bBeijing\b|\bXi\s+Jinping\b", re.IGNORECASE),
}


def has_china_term(text: str, lang: str = "EN") -> bool:
    """Does `text` (a headline, or a headline and summary) name China, judged
    by CHINA_TERMS for `lang` and for English. An unknown `lang` is judged by
    the English list alone."""
    text = unicodedata.normalize("NFC", text or "")
    if CHINA_TERMS["EN"].search(text):
        return True
    pattern = CHINA_TERMS.get(lang)
    return bool(pattern and pattern.search(text))


# ── RELAY QUERIES: WHO SPOKE, AND ABOUT CHINA ─────────────────────────────────
# A relay query names the ministry or minister in its FIRST group and China
# in a later one (see _gov). The first group's terms are kept as a pattern:
# a relayed headline must carry one of them as well as a China term.

_RELAY_COUNTRY_WORDS = {c.lower() for c in _REGION_OF_COUNTRY} | {"asean"}


def _query_groups(query: str) -> list:
    """The top-level groups of a search query, each a list of its terms: a
    parenthesised OR group, a quoted phrase, or a bare word."""
    groups = []
    for paren, phrase, word in re.findall(r'\(([^()]*)\)|"([^"]+)"|([^\s()"]+)', query):
        if paren:
            terms = [a or b for a, b in re.findall(r'"([^"]+)"|([^\s"]+)', paren)]
            terms = [t for t in terms if t != "OR"]
            if terms:
                groups.append(terms)
        elif phrase:
            groups.append([phrase])
        elif word != "OR":
            groups.append([word])
    return groups


def relay_query_parts(query: str, lang: str) -> tuple:
    """(who, china) for a relay query: the terms of its first group that is
    not a bare country name, and the terms of the first LATER group that
    carries a China term. Either is [] when the query has no such group."""
    who: list = []
    china: list = []
    for terms in _query_groups(query):
        if len(terms) == 1 and terms[0].lower() in _RELAY_COUNTRY_WORDS:
            continue
        if not who:
            who = terms
            continue
        if any(has_china_term(t, lang) for t in terms):
            china = terms
            break
    return who, china


def _is_latin(ch: str) -> bool:
    return ch.isascii() or unicodedata.name(ch, "").startswith("LATIN")


def _terms_pattern(terms) -> re.Pattern | None:
    """One pattern for a list of headline terms. A Latin-script term must
    stand as a whole word, and a short all-capitals one (DFA, MEA, TNI) must
    keep its case; a term in a script without word spacing is a substring."""
    parts = []
    for term in terms:
        term = unicodedata.normalize("NFC", term.strip())
        if not term:
            continue
        body = re.escape(term).replace(r"\ ", r"\s+")
        if _is_latin(term[0]) and _is_latin(term[-1]):
            body = rf"(?<!\w){body}(?!\w)"
            if term.isupper() and len(term) <= 6:
                body = f"(?-i:{body})"
        parts.append(body)
    return re.compile("|".join(parts), re.IGNORECASE) if parts else None


# name -> pattern of the ministry / minister terms a relayed headline must carry.
RELAY_WHO: dict[str, re.Pattern] = {}
for _name, _spec in FEEDS.items():
    if not _spec.get("relay") or _spec["kind"] != "government" or _spec["region"] == "prc":
        continue
    if _spec["gate"] != "china":
        # A body whose whole remit is China (the Mainland Affairs Council),
        # or a visit search gated on travel words: no China group is asked of it.
        continue
    _who, _china = relay_query_parts(_spec["relay"], _spec["lang"])
    if not _who or not _china:
        raise ValueError(f"{_name}: a relay query must name the ministry or minister in its "
                         f"first group and China in a later one: {_spec['relay']}")
    RELAY_WHO[_name] = _spec["relay_who"] = _terms_pattern([*_who, *_spec.get("relay_also", ())])


# Filter out lifestyle/celebrity content (parallel to Korea's K-pop block)
_LIFESTYLE_FILTER = re.compile(
    r"\b(celebrity|gossip|lifestyle|fashion\s*week|movie\s*review|album\s*review"
    r"|red\s*carpet|paparazzi|reality\s*tv|netflix\s*series"
    # Sport: the first relaunch run collected five WaPo basketball stories
    # because "China" was in the headline. Political sport (Olympics boycotts,
    # athlete sanctions) still gets through on the policy keywords.
    r"|world\s*cup|nba|wnba|basketball|soccer|football\s*match|tennis|golf"
    r"|marathon|swimming|gymnastics|badminton|table\s*tennis|esports|premier\s*league"
    r"|combat\s*sport|mma|ufc|boxing|box\s*office|k-?pop|concert|cricket|kabaddi|sepak\s*takraw)\b",
    re.IGNORECASE,
)

# ── PRESTIGE JOURNALIST FLAGGING ──────────────────────────────────────────────
# China / Taiwan / Hong Kong correspondents and beat reporters whose bylines
# raise an item's priority. Matched against the fetched article text (where a
# "By <name>" line usually survives), so a wrong or rotated name simply never
# fires; it cannot introduce an error. Review twice a year.
PRESTIGE_JOURNALISTS = {
    # WSJ
    "Lingling Wei", "Stella Yifan Xie", "Rebecca Feng", "Brian Spegele", "Liza Lin",
    "Jing Yang", "Raffaele Huang", "Clarence Leong", "Yoko Kubota", "Josh Chin",
    "Chun Han Wong", "Wenxin Fan", "Jonathan Cheng", "Liyan Qi", "Jason Douglas",
    "Joyu Wang", "Austin Ramzy", "Elaine Yu", "Dan Strumpf",
    # NYT
    "Keith Bradsher", "Vivian Wang", "David Pierson", "Chris Buckley", "Amy Chang Chien",
    "Alexandra Stevenson", "Daisuke Wakabayashi", "Meaghan Tobin", "Claire Fu",
    "Berry Wang", "Li Yuan", "Ana Swanson", "Edward Wong", "Tiffany May", "Olivia Wang",
    "Zixu Wang", "Joy Dong", "Siyi Zhao", "John Liu", "Amy Qin", "Tripp Mickle",
    # Washington Post
    "Lily Kuo", "Christian Shepherd", "Katrina Northrop", "Vic Chiang", "Eva Dou",
    "Ellen Nakashima", "Cate Cadell", "Pei-Lin Wu", "Shibani Mahtani",
    # Financial Times
    "Joe Leahy", "Cheng Leng", "Ryan McMorrow", "Edward White", "Wenjie Ding", "Sun Yu",
    "Demetri Sevastopulo", "Kathrin Hille", "Thomas Hale", "Eleanor Olcott",
    "William Langley", "Nian Liu", "Zijing Wu", "Arjun Neil Alim", "Chan Ho-him",
    "Gloria Li", "James Kynge", "Kana Inagaki", "Tim Bradshaw", "Andy Lin",
    # Reuters
    "Brenda Goh", "Laurie Chen", "Ryan Woo", "Casey Hall", "Yew Lun Tian", "Ethan Wang",
    "Joe Cash", "Kevin Yao", "Ellen Zhang", "Liz Lee", "Antoni Slodkowski", "Greg Torode",
    "James Pomfret", "Farah Master", "Ben Blanchard", "Yimou Lee", "Michael Martina",
    "David Brunnstrom", "Trevor Hunnicutt", "Karen Freifeld", "Alexandra Alper",
    "Fanny Potkin", "Che Pan", "Eduardo Baptista", "Xiuhao Chen", "Jessie Pang",
    "Clare Jim", "Summer Zhen", "Kane Wu", "Selena Li", "Andrew Hayley",
    # Bloomberg
    "Tom Hancock", "Lucille Liu", "Cindy Wang", "Jenni Marsh", "Sarah Zheng",
    "Philip Glamann", "Jing Li", "Rebecca Choong Wilkins", "Jenny Leonard", "Josh Xiao",
    "Colum Murphy", "Yuan Gao", "Debby Wu", "Mackenzie Hawkins", "Ian Marlow",
    "Peter Martin", "James Mayger", "Josh Wingrove", "Alan Wong", "Katia Dmitrieva",
    "Fran Wang", "Annie Lee", "Chris Anstey", "Shawn Donnan",
    # AP / AFP
    "Ken Moritsugu", "Huizhong Wu", "Simina Mistreanu", "Didi Tang", "Dake Kang",
    "Emily Wang Fujiyama", "Christopher Bodeen", "Johnson Lai", "Kanis Leung",
    "Jim Gomez", "Mari Yamaguchi", "Sam McNeil", "Peter Catterall", "Matthew Walsh",
    # BBC / Guardian / Economist / CNN / CNBC / NPR / Politico / Axios
    "Stephen McDonell", "Laura Bicker", "Tessa Wong", "Kelly Ng", "Fan Wang",
    "Rupert Wingfield-Hayes", "Helen Davidson", "Amy Hawkins", "Chi Hui Lin",
    "Gady Epstein", "Alice Su", "David Rennie", "Nectar Gan", "Simone McCarthy",
    "Steven Jiang", "Joyce Jiang", "Will Ripley", "Ivan Watson", "Evelyn Cheng",
    "Emily Feng", "John Ruwitch", "Phelim Kine", "Bethany Allen",
    # Nikkei / Japan Times / Kyodo / SCMP / Caixin / Straits Times
    "Cissy Zhou", "Tsukasa Hadano", "Katsuji Nakazawa", "Finbarr Bermingham",
    "Dewey Sim", "Amber Wang", "Kinling Lo", "Laura Zhou", "Shi Jiangtao", "Kandy Wong",
    "Minnie Chan", "Lawrence Chung", "Danson Cheong", "Aw Cheng Wei", "Tan Dawn Wei",
    # Specialists / newsletters
    "Bill Bishop", "Kaiser Kuo", "Jordan Schneider", "Zichen Wang",
    "Thomas des Garets Geddes", "Andrew Polk", "Trey McArver", "David Barboza",
    "Dexter Roberts", "Isaac Stone Fish", "Cindy Yu", "Sophia Yan",
    # Taiwan-focused
    "Chris Horton", "Fabian Hamacher", "Ann Wang", "Thompson Chau", "Ralph Jennings",
}


# ── PRESTIGE OUTLETS (item-level flag; the prompt's mandatory-inclusion rule
# keys on this flag, and the post-send report names any flagged story that was
# collected but never used). Only the context wires carry it now: the regional
# press is the body of the brief and is placed by section, not by this rule.
PRESTIGE_OUTLET_SOURCES = {
    "Reuters China", "AP China", "AFP China", "Bloomberg China",
}


# ── INFRASTRUCTURE ────────────────────────────────────────────────────────────
REQUEST_TIMEOUT = 8
HEADERS = {"User-Agent": "CSISChinaDigest/1.0"}
MAX_WORKERS = 25
FEED_HEALTH_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "feed_health.json")
# A feed is reported dead when it has been empty on this many distinct DAYS.
# It was counted in consecutive runs (DEAD_FEED_RUNS) until round 3, and five
# test dispatches in one afternoon then printed "dead" for feeds that had
# been quiet for a few hours. pipeline_health.DEAD_FEED_DAYS is this number.
DEAD_FEED_DAYS = 5

_source_health: dict[str, dict] = {}
# One or two anchors per region: if these are empty the issue is thin.
MAJOR_FEEDS = {"Taipei Times", "中央社 CNA", "陸委會 MAC", "The Hindu", "Indian Express",
               "India MEA", "Straits Times", "Inquirer", "VnExpress", "PH DFA",
               "Reuters China", "SCMP", "Xinhua English", "外交部 (MOFA ZH)"}


# Google News occasionally returns the outlet's homepage meta description as the
# summary ("The latest news and analysis from ...") instead of the story blurb.
# Passed through, that text misleads the model about what the article says.
_BOILERPLATE_RE = re.compile(
    r"^(the latest|breaking news|get the latest|read the latest|news, analysis|"
    r"stay informed|subscribe|sign up|your (daily|trusted) source|all the latest|"
    r"comprehensive up-to-date|we use cookies|find out more)",
    re.IGNORECASE,
)


def _clean_summary(summary: str, title: str = "") -> str:
    s = (summary or "").strip()
    if not s:
        return ""
    if _BOILERPLATE_RE.search(s):
        return ""
    # A summary that merely repeats the title carries no information.
    if title and s.lower().rstrip(".") == title.lower().rstrip("."):
        return ""
    return s


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────

_GNEWS_WORKERS = 6            # Google News requests in flight at once, across all feeds
_GNEWS_PAUSE = 0.25           # seconds a Google News slot is held after its request
_GNEWS_SLOTS = threading.BoundedSemaphore(_GNEWS_WORKERS)
_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
_throttled_gnews = 0


# Wall-clock cap on feed collection. On Dec 21 2026 Google News read-timed-out
# on request after request; with three tries a feed, collection ran past the
# job's 60-minute limit, GitHub cancelled the run, and the 7 AM issue went out
# at 3:10 PM from a later slot. Past the deadline every further feed request
# is skipped, so the run goes on with what it has and the validation gates
# decide whether that is enough to send.
COLLECT_TIME_BUDGET_S = float(os.environ.get("COLLECT_TIME_BUDGET", "1500"))
_collect_deadline: float | None = None
_budget_skipped = 0


class CollectionBudgetExceeded(Exception):
    """Raised instead of a request once the collection deadline has passed."""


def _start_collection_clock() -> None:
    global _collect_deadline, _budget_skipped
    _collect_deadline = time.monotonic() + COLLECT_TIME_BUDGET_S
    _budget_skipped = 0


def _past_deadline() -> bool:
    return _collect_deadline is not None and time.monotonic() > _collect_deadline


def _http_get(url: str, ua: str, is_gn: bool):
    """One request. Google News goes through a narrow gate: a feed is now a
    list of candidates, so a single worker may hit a publisher and then Google,
    and the old two-pool split could no longer keep the Google side narrow."""
    if _past_deadline():
        raise CollectionBudgetExceeded(url)
    if not is_gn:
        return requests.get(url, timeout=REQUEST_TIMEOUT, headers={**HEADERS, "User-Agent": ua})
    with _GNEWS_SLOTS:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers={**HEADERS, "User-Agent": ua})
        time.sleep(_GNEWS_PAUSE)
        return resp


def _parse_feed(url: str) -> list:
    """Fetch and parse one feed. Google News gets a throttle-aware retry.

    On the first relaunch run 83 of 154 English Google News queries came back
    empty (HTTP 200, no entries) while 28 of 29 direct feeds worked: Google
    throttles a burst of 200+ queries from one runner and answers with an
    empty channel or an "unusual traffic" page rather than a 429. So: a narrow
    gate, a pause between requests, and one retry with a browser User-Agent
    after a back-off, but only when the empty answer LOOKS like throttling. A
    well-formed empty channel is a search with no results (a vernacular paper
    with no China story in two days), and retrying it only burns the quota.
    """
    global _throttled_gnews, _budget_skipped
    is_gn = _is_gn(url)
    for attempt in range(3):
        if _past_deadline():
            _budget_skipped += 1
            return []
        try:
            ua = _BROWSER_UA if (is_gn and attempt > 0) else HEADERS["User-Agent"]
            resp = _http_get(url, ua, is_gn)
            if resp.status_code == 429 or (is_gn and resp.status_code in (503,)):
                _throttled_gnews += 1
                if attempt < 2:
                    time.sleep(4 * (attempt + 1))
                    continue
                print(f"  ⚠ Feed throttled ({resp.status_code}): {url[:80]}")
                return []
            if resp.status_code in (401, 403):
                print(f"  ⚠ Feed blocked ({resp.status_code}): {url[:80]}")
                return []
            resp.raise_for_status()
            entries = feedparser.parse(resp.content).entries
            if is_gn and not entries and attempt < 1:
                body = resp.text[:2000].lower()
                if "unusual traffic" in body or "<rss" not in body:
                    _throttled_gnews += 1
                    time.sleep(3)
                    continue
            return entries
        except (requests.ConnectionError, requests.Timeout) as e:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            print(f"  ⚠ Feed error (after 3 tries): {e}")
            return []
        except CollectionBudgetExceeded:
            _budget_skipped += 1
            return []
        except Exception as e:
            print(f"  ⚠ Feed error: {e}")
            return []
    return []


def _real_url_from_gnews_entry(entry, gnews_link: str, raw_summary: str) -> str:
    """Extract the real article URL from a Google News RSS entry.

    Tries three methods in order:
    1. feedparser's parsed links list (rel=alternate with non-Google href)
    2. First non-Google href in summary HTML (handles both quote styles + &amp;)
    3. Falls back to the original Google News redirect URL
    """
    for lk in (getattr(entry, "links", None) or []):
        href = lk.get("href", "")
        if href and href.startswith("http") and "news.google.com" not in href:
            return href

    if raw_summary:
        m = re.search(r"""href=["'](https?://(?!news\.google\.com)[^"'<>\s]+)""", raw_summary)
        if m:
            return m.group(1).replace("&amp;", "&").replace("&#38;", "&")

    return gnews_link  # fallback: the Google News URL (better than empty)


def _entry_to_article(entry, source: str, lang: str = "EN",
                      extra: dict | None = None) -> dict:
    title = entry.get("title", "").strip()
    raw_link = entry.get("link", "").strip()
    raw_summary = entry.get("summary", entry.get("description", ""))

    # For Google News redirect URLs, try to extract the real article URL
    link = (_real_url_from_gnews_entry(entry, raw_link, raw_summary)
            if "news.google.com" in raw_link else raw_link)

    summary = re.sub(r"<[^>]+>", " ", raw_summary)
    summary = re.sub(r"\s+", " ", summary).strip()
    # Google News search entries put "<title> - <source>" in the title and the
    # same string again in the summary; strip the outlet suffix from the title.
    if "news.google.com" in raw_link:
        title = re.sub(r"\s+-\s+[^-]{2,60}$", "", title).strip() or title
    summary = _clean_summary(summary, title)

    pub_date = None
    for attr in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, attr, None)
        if parsed:
            pub_date = datetime(*parsed[:6], tzinfo=timezone.utc).isoformat()
            break

    tags = []
    for tag in getattr(entry, "tags", []) or []:
        term = tag.get("term", "").strip()
        if term:
            tags.append(term)

    article = {
        "title": title,
        "url": link,
        "summary": summary[:800],
        "source": source,
        "lang": lang,
        "pub_date": pub_date,
    }
    if source in PRESTIGE_OUTLET_SOURCES:
        article["prestige_outlet"] = True
    if tags:
        article["tags"] = tags
    if extra:
        article.update(extra)
    return article


def _is_recent(entry, hours: int = 48, strict: bool = False) -> bool:
    """True if the entry was published inside the window.

    strict=True rejects entries with no parseable date. Used for editorials,
    where an undated opinion page from last year would otherwise surface as
    today's leader: a missing date fools a date filter but not a reader.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    for attr in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, attr, None)
        if parsed:
            return datetime(*parsed[:6], tzinfo=timezone.utc) >= cutoff
    return not strict


# Feeds that are China-related by construction and so must NOT be put through
# a keyword gate: the PRC primary set, Taiwan's Mainland Affairs Council, the
# Straits Exchange Foundation, India's embassy in Beijing. A gate exists to
# strip unrelated news out of a general feed; applied to a ministry whose whole
# remit is China it deletes real items, because the publisher has no reason to
# name China in its own headline. Every one of these was once discarded before
# the model saw it:
#
#   "Ministry of Commerce Announces Final Ruling on EU Pork Anti-Dumping
#    Investigation", "Foreign Ministry Spokesperson Regular Press Conference"
#
# Derived from the registry (gate="none"), so it cannot drift from the feeds.
CHINA_NATIVE_FEEDS: set[str] = {n for n, s in FEEDS.items() if s["gate"] == "none"}


def _entry_text(entry) -> str:
    text = f"{entry.get('title', '')} {entry.get('summary', entry.get('description', ''))}"
    # Vietnamese arrives in both composed and decomposed forms; the term
    # patterns are written composed.
    return unicodedata.normalize("NFC", re.sub(r"<[^>]+>", " ", text))


def _is_china_related(entry, lang: str = "EN", regional: bool = False,
                      government: bool = False, own_page: bool = False) -> bool:
    """Is this entry about China, judged in the feed's own language.

    lang="EN", regional=False is the broad wire gate (CHINA_KEYWORDS).
    regional=True is the stricter gate for Taiwanese, Indian and Southeast
    Asian sources. A non-English feed is tested against its language's own
    words for China AND the English regional terms, so a Hindi headline is
    never judged by English keywords alone.
    """
    text = _entry_text(entry)
    if government and _GOV_ALWAYS.search(text):
        return True
    if government and own_page and _GOV_TOPIC.search(text):
        return True
    if lang == "EN" and not regional:
        return bool(CHINA_KEYWORDS.search(text))
    if REGIONAL_CHINA_KEYWORDS.search(text):
        return True
    pattern = _LANG_CHINA_TERMS.get(lang)
    return bool(pattern and pattern.search(text))


def _is_lifestyle(entry) -> bool:
    text = f"{entry.get('title', '')} {entry.get('summary', entry.get('description', ''))}"
    return bool(_LIFESTYLE_FILTER.search(text))


def _publisher_ok(entry, spec: dict) -> bool:
    """For a search limited to one country's outlets: is the publisher Google
    News names an outlet of the feed's region? The site: limit should already
    guarantee it; this is the check that does not depend on Google honoring
    the operator. On Dec 4 2026 an SCMP feature was filed as "Cambodian
    government" and an Arabic-language network as the Indian Navy chief.
    A result with no recognisable publisher is dropped."""
    source = entry.get("source") or {}
    if not hasattr(source, "get"):
        return False
    region = publisher_region(source.get("href", "")) or publisher_region(source.get("title", ""))
    return region == spec["region"]


def _gn_headline(entry) -> str:
    """A Google News title without its " - Publisher" suffix."""
    title = entry.get("title", "") or ""
    return title.rsplit(" - ", 1)[0] if " - " in title else title


def _gov_item_ok(entry, spec: dict, url: str) -> bool:
    """The China-term filter for an item from a kind "government" feed (round 3).

    Until Dec 4 2026 a vernacular search result was kept unread ("the query
    carried the word") and a `fulltext` site search likewise. Google matches a
    query against the whole page, so 52 government items reached the model
    that no list could use: an airline profile under the Hindi MEA relay, a
    digital-skills fund under the Thai MFA, a science-park land decision
    under Taiwan's Executive Yuan. Now, by where the item came from:

    - a relay search: the headline must carry a China term AND one of the
      relay's ministry or minister terms (RELAY_WHO). A story that names
      neither the body nor its minister is press, and the press feeds have it.
    - the body's own RSS: title or summary must carry a China term. A foreign
      ministry's feed is mostly about everything else.
    - a site: search of the body's own pages: a China term, or a briefing,
      spokesperson, summit or border-mechanism headline (_GOV_ALWAYS,
      _GOV_TOPIC), since the search matched China in the page's text.

    A Google News result is judged on its headline alone: its summary is the
    headline again plus the publisher's name, and 中國時報 or China Press
    would pass every item that paper ran.
    """
    if _is_gn(url):
        text = unicodedata.normalize("NFC", _gn_headline(entry))
    else:
        text = _entry_text(entry)
    china = has_china_term(text, spec["lang"])
    if url in _RELAY_URLS:
        who = spec.get("relay_who")
        return china and (who is None or bool(who.search(text)))
    if not _is_gn(url):
        return china
    return china or bool(_GOV_ALWAYS.search(text) or _GOV_TOPIC.search(text))


def _keep(entry, spec: dict, url: str) -> bool:
    """The one place an entry is admitted or dropped.

    - outside the feed's window: dropped (editorials need a parseable date).
    - from a search limited to a country's outlets (a government relay, a
      host-side visit search): the publisher must be an outlet of the region,
      and a relay must not be an opinion piece.
    - a feed that is about China by construction (CHINA_NATIVE_FEEDS): kept.
    - a visit feed: the headline must be about official travel.
    - a government feed: _gov_item_ok (a China term, in the feed's language).
    - a subject search across a country's papers (_topic): the headline must
      carry a China term.
    - a vernacular Google News search of one PRESS outlet: kept, because the
      query itself carried that language's word for China and the English
      gate must never delete a vernacular item.
    - anything else (a publisher's general RSS in any language, every English
      search): must pass the relevance test in the feed's own language.
    """
    if not _is_recent(entry, hours=spec["hours"], strict=spec["editorial"]):
        return False
    if url in _SITE_LIMITED_URLS and not _publisher_ok(entry, spec):
        return False
    if url in _RELAY_URLS and looks_like_opinion(_gn_headline(entry)):
        return False
    if spec["gate"] == "none":
        return True
    if _is_lifestyle(entry):
        return False
    if spec["gate"] == "visit":
        return bool(_VISIT_TERMS.search(_entry_text(entry)))
    if spec["kind"] == "government":
        return _gov_item_ok(entry, spec, url)
    if spec.get("topic"):
        return has_china_term(_gn_headline(entry), spec["lang"])
    if spec["lang"] != "EN" and _is_gn(url):
        return True
    return _is_china_related(entry, lang=spec["lang"], regional=spec["region"] != "wire")


# A feed's language is what the outlet publishes in, but a site: search can
# return the outlet's other edition (mac.gov.tw in Chinese through the English
# search, a Hindi paper's English page). The article's own tag follows its
# headline's script, so `lang` is never wrong about what the reader would open.
_SCRIPT_LANG = [
    ("\u0900", "\u097F", "HI"), ("\u0980", "\u09FF", "BN"), ("\u0A00", "\u0A7F", "PA"), ("\u0A80", "\u0AFF", "GU"),
    ("\u0B00", "\u0B7F", "OR"), ("\u0B80", "\u0BFF", "TA"), ("\u0C00", "\u0C7F", "TE"), ("\u0C80", "\u0CFF", "KN"),
    ("\u0D00", "\u0D7F", "ML"), ("\u0E00", "\u0E7F", "TH"), ("\u0E80", "\u0EFF", "LO"), ("\u1000", "\u109F", "MY"),
    ("\u1780", "\u17FF", "KM"), ("\u0600", "\u06FF", "UR"), ("\u4E00", "\u9FFF", "ZH"),
]
_NON_LATIN_LANGS = {"HI", "MR", "BN", "AS", "PA", "GU", "OR", "TA", "TE", "KN", "ML",
                    "TH", "LO", "MY", "KM", "UR", "ZH", "ZH-TW"}


def _title_lang(title: str, feed_lang: str, country: str) -> str:
    found = None
    for lo, hi, tag in _SCRIPT_LANG:
        if any(lo <= ch <= hi for ch in title):
            found = tag
            break
    if found is None:
        # A pure-Latin headline from a non-Latin-script feed is its English page.
        return "EN" if feed_lang in _NON_LATIN_LANGS else feed_lang
    if found == "ZH":
        if feed_lang.startswith("ZH"):
            return feed_lang
        return "ZH-TW" if country == "Taiwan" else "ZH"
    # Devanagari is Hindi or Marathi, Bengali script is Bengali or Assamese:
    # trust the feed when it is one of the pair.
    if (found, feed_lang) in (("HI", "MR"), ("BN", "AS")):
        return feed_lang
    return found


def _flag_journalist(article: dict) -> dict:
    text = f"{article['title']} {article['summary']}".lower()
    for name in PRESTIGE_JOURNALISTS:
        if name.lower() in text:
            article["flagged_journalist"] = name
            break
    return article


def _title_key(title: str) -> str:
    """Normalized headline for cross-feed dedup (the same wire story arrives via
    several Google News queries under different source labels). Unicode-aware:
    the old Latin-and-CJK-only version reduced every Hindi or Thai headline to
    an empty key."""
    t = re.sub(r"[^\w ]+|_", " ", (title or "").lower())
    return re.sub(r"\s+", " ", t).strip()[:120]


def _dedup(articles: list) -> list:
    """First copy wins (registry order). A later copy that came from a visit
    feed passes its `visit` flag to the copy that is kept, so an article a
    press feed already carried is still shown to the model as official travel."""
    by_url: dict = {}
    by_title: dict = {}
    out = []
    for a in articles:
        url = a.get("url") or ""
        tk = _title_key(a.get("title", ""))
        if not url:
            continue
        first = by_url.get(url)
        if first is None and tk and len(tk) > 25:
            first = by_title.get(tk)
        if first is not None:
            if a.get("visit"):
                first["visit"] = True
            continue
        by_url[url] = a
        if tk:
            by_title.setdefault(tk, a)
        out.append(a)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# PARALLEL FEED FETCHER
# ─────────────────────────────────────────────────────────────────────────────

def _fetch_one(name: str, spec: dict) -> tuple:
    """Fetch one feed. Returns (name, kept entries, info).

    The feed's own candidates are tried in order and the first that yields a
    kept item wins. "Returned entries" is not enough to stop on: a publisher's
    general RSS answers every day with thirty headlines and, most days, none
    about China; stopping there would hide the China story the search behind
    it would have found. Feed health still counts the feed as alive whenever
    any candidate answered, so a quiet day is never reported as a dead feed.

    A feed with site-limited searches (a government relay, a visit search)
    then runs ALL of them and merges the results with its own: the ministry's
    release and the papers that reported it are both wanted, and the outlets
    are split over several searches only because of the query-length limit.
    Each kept entry records the URL that found it in `_via`.
    """
    raw_best, raw_route = 0, None
    kept_all: list = []
    won = None

    def attempt(url: str) -> list:
        nonlocal raw_best, raw_route
        entries = _parse_feed(url)
        if not entries:
            return []
        if len(entries) > raw_best:
            raw_best, raw_route = len(entries), spec["candidates"].index(url)
        kept = [e for e in entries if _keep(e, spec, url)]
        for e in kept:
            e["_via"] = url
        return kept

    for url in spec.get("primary", spec["candidates"]):
        kept = attempt(url)
        if kept:
            kept_all += kept
            won = url
            break
    for group in spec.get("merge_sets", ()):
        got: list = []
        for url in group:
            got += attempt(url)
        if got:
            kept_all += got
            won = won or got[0]["_via"]
            break
    # One story once per feed: the feed's own page beats a paper's report of it.
    seen: set = set()
    unique = []
    for e in kept_all:
        key = _title_key(_gn_headline(e)) or e.get("link", "")
        if key in seen:
            continue
        seen.add(key)
        unique.append(e)
    idx = spec["candidates"].index(won) if won else raw_route
    return name, unique, {"raw": raw_best, "idx": idx, "url": won}


def _fetch_feeds_parallel(feeds: dict) -> dict:
    """Fetch every feed in `feeds` (name -> spec). Returns {name: (kept entries, info)}.
    Records per-source health in module-level _source_health."""
    results = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(_fetch_one, name, spec): name for name, spec in feeds.items()}
        for future in as_completed(futures):
            src = futures[future]
            try:
                name, kept, info = future.result()
            except Exception as e:
                print(f"  ⚠ Thread error: {e}")
                _source_health[src] = {"articles": 0, "kept": 0, "success": False,
                                       "used_fallback": False, "error_msg": str(e)}
                continue
            results[name] = (kept, info)
            cands = feeds[name]["candidates"]
            idx = info["idx"]
            _source_health[name] = {
                "articles": info["raw"],
                "kept": len(kept),
                "success": info["raw"] > 0,
                # True when a publisher's own RSS was passed over for a search.
                "used_fallback": bool(idx and not _is_gn(cands[0]) and _is_gn(cands[idx])),
                "route": (None if idx is None else "gnews" if _is_gn(cands[idx]) else "native"),
                "error_msg": None,
            }
    return results


# ─────────────────────────────────────────────────────────────────────────────
# COLLECTORS
# ─────────────────────────────────────────────────────────────────────────────

def _cap_zh(articles: list) -> list:
    """Keep at most ZH_PER_SOURCE_CAP newest items per non-English feed.

    Written for the Chinese-language feeds and named for them; it now applies
    to every language but English, which is what keeps one prolific Hindi or
    Vietnamese site from filling the prompt.
    """
    counts: dict[str, int] = {}
    out = []
    for a in sorted(articles, key=lambda x: x.get("pub_date") or "", reverse=True):
        if (a.get("lang") or "EN") != "EN":
            src = a.get("source", "")
            counts[src] = counts.get(src, 0) + 1
            if counts[src] > VERNACULAR_PER_SOURCE_CAP:
                continue
        out.append(a)
    return out


_cap_vernacular = _cap_zh


def _collect_feeds(feeds: dict) -> list:
    """Fetch a set of feeds and turn the kept entries into tagged articles."""
    articles = []
    results = _fetch_feeds_parallel(feeds)
    # Registry order, not completion order, so dedup priority is deterministic.
    for name, spec in feeds.items():
        kept, info = results.get(name, ([], {}))
        for entry in kept:
            via = entry.get("_via") or info.get("url") or ""
            via_gn = _is_gn(via)
            relayed = via in _RELAY_URLS
            # Google News appends " - Publisher" to a title. A Chinese or Arabic
            # outlet name there made an English headline read as vernacular, and
            # the brief then printed the English title twice (Dec 4 2026).
            _t = entry.get("title", "")
            if via_gn and " - " in _t:
                _t = _t.rsplit(" - ", 1)[0]
            lang = _title_lang(_t, spec["lang"], spec["country"])
            extra = {
                "region": spec["region"],
                "kind": spec["kind"],
                "country": spec["country"],
                "state_linked": spec["state_linked"],
            }
            if spec["editorial"]:
                extra["editorial"] = True
                extra["analysis_kind"] = _analysis_kind(_t, spec)
            if spec["visit"]:
                extra["visit"] = True
            if spec.get("business"):
                extra["business"] = True
            if spec.get("party"):
                extra["party"] = True
            if spec["kind"] == "government":
                if relayed:
                    # A press report of what the ministry said, not its own page.
                    extra["relayed"] = True
                else:
                    extra["government_primary"] = True
            # Google News names the publisher of each result; for a relay or a
            # multi-site search that is the outlet that actually ran the story.
            if via_gn:
                source = entry.get("source") or {}
                publisher = source.get("title", "")
                if publisher:
                    extra["publisher"] = publisher.strip()
                # A relay or visit result is the publisher's article, so it
                # carries the publisher's state-linked tag, not the feed's.
                if via in _SITE_LIMITED_URLS and publisher_state_linked(source.get("href", "")):
                    extra["state_linked"] = True
            article = _entry_to_article(entry, name, lang=lang, extra=extra)
            if spec["region"] == "wire":
                article = _flag_journalist(article)
            articles.append(article)
    return articles


def _feeds_where(pred) -> dict:
    return {n: s for n, s in FEEDS.items() if pred(s)}


def _is_tier1(s: dict) -> bool:
    """Collected as a regional source today: an active region, and not a paused
    country unless it feeds the Visits panel."""
    return (s["region"] != "prc" and s["region"] in ACTIVE_REGIONS
            and not (s["country"] in INACTIVE_COUNTRIES and not s["visit"]))


def _collect_tier1() -> list:
    """Taiwan, India and Southeast Asia (government, then press), then the wires."""
    articles = _collect_feeds(_feeds_where(
_is_tier1))
    return _cap_zh(_dedup(articles))


def _collect_tier4() -> list:
    """PRC primary: ministries, spokespersons, party and state media."""
    articles = _collect_feeds(_feeds_where(lambda s: s["region"] == "prc"))
    return _cap_zh(_dedup(articles))


def _region_counts(articles: list) -> dict:
    out: dict = {}
    for a in articles:
        cell = out.setdefault(a.get("region", "?"), {}).setdefault(a.get("kind", "?"), {})
        lang = a.get("lang", "EN")
        cell[lang] = cell.get(lang, 0) + 1
    return out


# ─────────────────────────────────────────────────────────────────────────────
# PROPAGANDA SUMMARY (Xinhua / People's Daily)
# ─────────────────────────────────────────────────────────────────────────────

_DIRECT_PROP_SOURCES = {"Xinhua English", "People's Daily EN", "Global Times",
                        "China Daily Opinion", "CGTN"}

_PROP_TITLE_PATTERNS = re.compile(
    r"Xinhua|People's Daily|Global Times|Foreign Ministry spokesperson|"
    r"Mao Ning|Lin Jian|Wang Wenbin|Xi Jinping said|Wang Yi said|"
    r"Beijing\s+(said|says|reported|reports|announced|claims)",
    re.IGNORECASE,
)


def _build_xinhua_summary(tier4_articles: list) -> dict:
    """Structured summary of today's PRC propaganda output for the digest prompt."""
    all_titles = set()
    categories = {}
    sources = {}
    direct_count = 0
    indirect_count = 0

    for art in tier4_articles:
        title = art.get("title", "").strip()
        if title:
            all_titles.add(title.lower())
        src = art.get("source", "Unknown")
        sources[src] = sources.get(src, 0) + 1
        if src in _DIRECT_PROP_SOURCES:
            direct_count += 1
        else:
            indirect_count += 1
        for tag in art.get("tags", []):
            categories[tag] = categories.get(tag, 0) + 1
        if src not in _DIRECT_PROP_SOURCES:
            text = f"{title} {art.get('summary', '')}".lower()
            if _PROP_TITLE_PATTERNS.search(text):
                categories["PRC-cited"] = categories.get("PRC-cited", 0) + 1

    headlines = []
    for art in tier4_articles[:50]:
        title = art.get("title", "")
        if title:
            src = art.get("source", "")
            if src not in _DIRECT_PROP_SOURCES and src:
                tag_str = f"via {src}"
            else:
                tag_str = src
            headlines.append(f"[{tag_str}] {title}")

    return {
        "total_articles": len(all_titles),
        "direct_count": direct_count,
        "indirect_count": indirect_count,
        "categories": dict(sorted(categories.items(), key=lambda x: -x[1])),
        "sources": sources,
        "headlines": headlines[:50],
    }


# ─────────────────────────────────────────────────────────────────────────────
# MARKET DATA
# ─────────────────────────────────────────────────────────────────────────────

# Currencies the brief converts to US dollars (fx.add_usd), with a sane band
# for units per dollar. Brunei's dollar is pegged to Singapore's.
FX_CURRENCIES = {
    "CNY": (5.5, 9.0), "HKD": (7.6, 8.0), "TWD": (25, 40), "SGD": (1.0, 2.0),
    "MYR": (3.0, 6.0), "IDR": (12000, 20000), "THB": (25, 45), "PHP": (45, 70),
    "VND": (20000, 32000), "KHR": (3500, 4600), "LAK": (15000, 30000),
    "MMK": (1800, 5000), "BND": (1.0, 2.0),
}


def _collect_markets() -> dict:
    """Fetch China market strip with Yahoo primary + Stooq fallback.

    Symbols:
      - SSE Composite (Shanghai)
      - Hang Seng (Hong Kong)
      - USD/CNY onshore
      - USD/CNH offshore
      - 10Y CGB yield
      - Brent crude
      - PBOC LPR (1Y and 5Y)
      - China 5Y CDS
      - GDP estimate
      - Macro indicators (CPI, PPI, PMI, retail)
    """
    YAHOO_SYMBOLS = {
        "sse_composite": "000001.SS",
        "hang_seng":     "^HSI",
        "usd_cny":       "CNY=X",
        "usd_cnh":       "CNH=X",
        "brent":         "BZ=F",
        # The number bar (Dec 10 2026): Singapore, Taipei and Kuala Lumpur
        # beside Shanghai and Hong Kong.
        "sti":           "^STI",
        "taiex":         "^TWII",
        "klci":          "^KLSE",
        # Exchange rates for fx.add_usd, units of each currency per US dollar.
        **{f"usd_{c.lower()}": f"{c}=X" for c in FX_CURRENCIES if c != "CNY"},
    }
    STOOQ_SYMBOLS = {
        "sse_composite": "^shc",
        "hang_seng":     "^hsi",
        "usd_cny":       "usdcny",
        "usd_cnh":       "usdcnh",
        "brent":         "cb.f",
    }
    _SANITY_RANGES = {
        "sse_composite": (1500, 6500),
        "hang_seng":     (10000, 35000),
        "sti":           (2000, 7000),
        "taiex":         (8000, 45000),
        "klci":          (1000, 2500),
        **{f"usd_{c.lower()}": r for c, r in FX_CURRENCIES.items()},
        "usd_cny":       (5.5, 9.0),
        "usd_cnh":       (5.5, 9.0),
        "brent":         (40, 200),
    }

    def _format_value(key, price):
        if key in ("sse_composite", "hang_seng", "sti", "taiex", "klci"):
            return f"{price:,.2f}"
        return f"{price:.4f}" if "usd_" in key else f"{price:.2f}"

    def _validate(key, price, mkt_time):
        lo, hi = _SANITY_RANGES.get(key, (0, float("inf")))
        if not price or price < lo or price > hi:
            return False, f"price {price} outside sanity range ({lo}-{hi})"
        if mkt_time:
            age_days = (datetime.now(timezone.utc) - mkt_time).days
            if age_days > 5:
                return False, f"data is {age_days} days old"
        return True, ""

    def _fetch_yahoo(key):
        symbol = YAHOO_SYMBOLS[key]
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0.0.0 Safari/537.36"
        }
        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
            try:
                url = f"https://{host}/v8/finance/chart/{symbol}?range=5d&interval=1d"
                resp = requests.get(url, timeout=10, headers=headers)
                resp.raise_for_status()
                data = resp.json()
                meta = data["chart"]["result"][0]["meta"]
                price = meta.get("regularMarketPrice", 0)
                prev_close = meta.get("chartPreviousClose",
                                      meta.get("previousClose", price))
                mkt_ts = meta.get("regularMarketTime", 0)
                mkt_time = (datetime.fromtimestamp(mkt_ts, tz=timezone.utc)
                            if mkt_ts else None)
                ok, reason = _validate(key, price, mkt_time)
                if not ok:
                    print(f"  ⚠ {key}: Yahoo {host} {reason}")
                    continue
                change_pct = (((price - prev_close) / prev_close * 100)
                              if prev_close else 0)
                return {
                    "value": _format_value(key, price),
                    "change_pct": round(change_pct, 2),
                    "as_of": mkt_time.strftime("%b %d") if mkt_time else "",
                }
            except (requests.RequestException, KeyError, ValueError, TypeError) as e:
                print(f"  ⚠ {key}: Yahoo {host} error: {e}")
                continue
        return None

    def _fetch_stooq(key):
        import csv as _csv
        import io as _io
        symbol = STOOQ_SYMBOLS.get(key)
        if not symbol:
            return None
        try:
            url = f"https://stooq.com/q/d/l/?s={symbol}&i=d"
            resp = requests.get(url, timeout=10,
                                headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            text = resp.text.strip()
            if not text or "no data" in text.lower():
                return None
            reader = _csv.DictReader(_io.StringIO(text))
            rows = [r for r in reader if r.get("Close")]
            if len(rows) < 2:
                return None
            latest = rows[-1]
            prev = rows[-2]
            price = float(latest["Close"])
            prev_close = float(prev["Close"])
            try:
                latest_dt = datetime.strptime(
                    latest["Date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except (ValueError, KeyError):
                latest_dt = None
            ok, reason = _validate(key, price, latest_dt)
            if not ok:
                print(f"  ⚠ {key}: Stooq {reason}")
                return None
            change_pct = (((price - prev_close) / prev_close * 100)
                          if prev_close else 0)
            return {
                "value": _format_value(key, price),
                "change_pct": round(change_pct, 2),
                "as_of": latest_dt.strftime("%b %d") if latest_dt else "",
            }
        except (requests.RequestException, KeyError, ValueError, TypeError) as e:
            print(f"  ⚠ {key}: Stooq error: {e}")
            return None

    def _fetch_symbol(key):
        result = _fetch_yahoo(key)
        if result:
            return key, result
        print(f"  ↻ {key}: Yahoo failed — falling back to Stooq")
        result = _fetch_stooq(key)
        if result:
            return key, result
        return key, {"value": "—", "change_pct": 0, "as_of": ""}

    result = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        symbol_futures = {pool.submit(_fetch_symbol, k): k
                          for k in YAHOO_SYMBOLS.keys()}
        cgb_f = pool.submit(_fetch_10y_cgb)
        lpr_f = pool.submit(_fetch_pboc_lpr)
        cds_f = pool.submit(_fetch_china_cds)
        gdp_f = pool.submit(_fetch_china_gdp)
        macro_f = pool.submit(_fetch_china_macro)

        for future in as_completed(symbol_futures):
            k, v = future.result()
            result[k] = v

        result["cgb_10y"]      = cgb_f.result()
        result["pboc_lpr"]     = lpr_f.result()
        result["china_cds"]    = cds_f.result()
        result["gdp_yoy"] = gdp_f.result()

        macro = macro_f.result()
        if macro:
            result["china_macro"] = macro

    return result


# Market figures that could not be fetched are reported as unavailable. The
# previous fallbacks (10Y CGB 1.75%, LPR 3.0/3.5, CDS 70 bps, GDP 4.5% Q1 2026)
# were hard-coded numbers injected into the prompt as "pre-collected data" and
# rendered in the market strip without an as-of date. On the August 17 run all
# three used the fallback, so the strip would have shown invented figures. The
# Australia brief's rule applies: a blank beats a fabricated number.
_UNAVAILABLE = {"value": "—", "change_pct": 0, "as_of": "", "unavailable": True}


# Forecasts, previews and analyst views carry numbers that never happened.
_FORECAST_RX = re.compile(
    r"analysts?\s+(?:see|expect|predict|forecast)|expected\s+to|"
    r"forecast\w*|poll\s+shows|preview|project\w*\s+to|likely\s+to",
    re.IGNORECASE)


def _fetch_10y_cgb() -> dict:
    """Fetch China 10-year government bond yield."""
    try:
        url = "https://www.worldgovernmentbonds.com/country/china/"
        resp = requests.get(url, timeout=10, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })
        if resp.ok:
            match = re.search(
                r'10\s*[Yy]ears?.*?(\d+\.\d{2,3})\s*%',
                resp.text,
                re.DOTALL
            )
            if match:
                return {"value": f"{float(match.group(1)):.2f}%",
                        "as_of": datetime.now(timezone.utc).strftime("%b %d")}
    except Exception as e:
        print(f"  ⚠ 10Y CGB fetch error: {e}")
    print("  ⚠ 10Y CGB: not collected (shown as unavailable, never a stale number)")
    return _UNAVAILABLE.copy()


def _fetch_pboc_lpr() -> dict:
    """Fetch PBOC Loan Prime Rate (1Y and 5Y). Fixed monthly on the 20th."""
    # Each tenor must be named next to its own figure. The previous version took
    # the first two decimals in the text, so "LPR held at 3.00% as growth slowed
    # to 4.8%" published a 5-year LPR of 4.80% as fact.
    pat_1y = re.compile(r"(?:one[-\s]?year|1[-\s]?year|1Y)\s*(?:LPR|loan\s+prime\s+rate)?"
                        r"[^.%\d]{0,40}?(\d\.\d{1,2})\s*(?:%|percent)", re.IGNORECASE)
    pat_5y = re.compile(r"(?:five[-\s]?year|5[-\s]?year|5Y)\s*(?:LPR|loan\s+prime\s+rate)?"
                        r"[^.%\d]{0,40}?(\d\.\d{1,2})\s*(?:%|percent)", re.IGNORECASE)
    try:
        url = _gnews("%22loan+prime+rate%22+China+PBOC")
        entries = _parse_feed(url)
        for entry in entries[:6]:
            text = f"{entry.get('title', '')} {entry.get('summary', '')}"
            if _FORECAST_RX.search(text):
                continue
            m1, m5 = pat_1y.search(text), pat_5y.search(text)
            if not (m1 and m5):
                continue
            v1, v5 = float(m1.group(1)), float(m5.group(1))
            # LPR has sat in a narrow band for years and 5Y is always above 1Y.
            if not (2.0 <= v1 <= 5.0 and 2.0 <= v5 <= 6.0 and v5 > v1):
                continue
            return {"lpr_1y": f"{v1:.2f}%", "lpr_5y": f"{v5:.2f}%",
                    "as_of": datetime.now(timezone.utc).strftime("%b %d")}
    except Exception as e:
        print(f"  ⚠ PBOC LPR fetch error: {e}")
    print("  ⚠ PBOC LPR: not collected (shown as unavailable, never a stale number)")
    return {"lpr_1y": "—", "lpr_5y": "—", "as_of": "", "unavailable": True}


def _fetch_china_cds() -> dict:
    """Fetch China 5-year sovereign CDS spread (bps)."""
    try:
        url = "https://www.worldgovernmentbonds.com/cds-historical-data/china/5-years/"
        resp = requests.get(url, timeout=12, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })
        if resp.ok:
            matches = re.findall(
                r'<td[^>]*>\s*(\d{1,2}\s+\w+\s+\d{4})\s*</td>\s*<td[^>]*>\s*([\d.]+)\s*</td>',
                resp.text
            )
            if len(matches) >= 2:
                latest_date, latest_val = matches[0]
                _, prev_val = matches[1]
                spread = float(latest_val)
                prev_spread = float(prev_val)
                change = spread - prev_spread
                as_of = ""
                try:
                    as_of = datetime.strptime(latest_date.strip(), "%d %B %Y").strftime("%b %d")
                except ValueError:
                    pass
                return {"value": f"{spread:.0f}", "change_bps": round(change, 1), "as_of": as_of}
    except Exception as e:
        print(f"  ⚠ China CDS fetch error: {e}")
    print("  ⚠ China 5Y CDS: not collected (shown as unavailable, never a stale number)")
    return {"value": "—", "change_bps": 0, "as_of": "", "unavailable": True}


def _fetch_china_gdp() -> dict:
    """Fetch latest China GDP growth (quarterly year-on-year)."""
    # "GDP" must appear within a short window of the figure. The old pattern
    # matched any "N.N% year-on-year" in the text, which on a CPI or trade story
    # returned that number as China's GDP growth.
    # GDP must lead the figure ("GDP grew 4.8%", "GDP growth of 4.8%"), or the
    # figure must sit immediately against it ("4.8% GDP growth"). A loose reverse
    # window read "exports up 6.2% year-on-year, adding to GDP" as 6.2% GDP.
    pat = re.compile(r"GDP\s+(?:growth\s+)?(?:of\s+|at\s+|was\s+|came\s+in\s+at\s+)?"
                     r"(?:grew|rose|expanded|increased|slowed\s+to|climbed)?\s*"
                     r"(?:by\s+|to\s+|of\s+)?(\d\.\d)\s*(?:%|percent)"
                     r"|(\d\.\d)\s*(?:%|percent)\s+GDP\b", re.IGNORECASE)
    qtr = re.compile(r"\b(Q[1-4])\b|\b(first|second|third|fourth)\s+quarter", re.IGNORECASE)
    try:
        url = _gnews("China+GDP+growth+%22year-on-year%22+quarter")
        entries = _parse_feed(url)
        for entry in entries[:6]:
            text = f"{entry.get('title', '')} {entry.get('summary', '')}"
            if _FORECAST_RX.search(text):
                continue
            if not re.search(r"year[-\s]on[-\s]year|YoY", text, re.IGNORECASE):
                continue
            m = pat.search(text)
            if not m:
                continue
            val = float(m.group(1) or m.group(2))
            if not 0.0 <= val <= 15.0:
                continue
            qm = qtr.search(text)
            period = (qm.group(0).upper() if qm and qm.group(1)
                      else qm.group(0).title() if qm else "latest quarter")
            return {"value": f"{val:.1f}%", "period": period, "source": "NBS via wires"}
    except Exception:
        pass
    print("  ⚠ China GDP: not collected (shown as unavailable, never a stale number)")
    return {"value": "—", "period": "", "source": "", "unavailable": True}


def _fetch_china_macro() -> dict | None:
    """CPI, PPI, manufacturing PMI and retail sales — best-effort, high precision.

    These four have been collected on every run since the pipeline was built and
    were never rendered anywhere; they now fill the market strip, so the parsing
    has to be worth trusting. Each figure is accepted only when the indicator is
    NAMED next to it and the value is inside a plausible band. Matching a bare
    "N.N%" anywhere in a headline is how you publish the retail-sales number as
    CPI on a story that mentions both.
    """
    # (google-news query, patterns that must match around the figure, sane range)
    specs = {
        "cpi_yoy": (
            "China+CPI+%22consumer+prices%22+%22year-on-year%22",
            r"(?:CPI|consumer\s+pric\w+)[^.%;]{0,40}?(-?\d\.\d)\s*(?:%|percent)",
            (-10.0, 25.0)),
        "ppi_yoy": (
            "China+PPI+%22producer+prices%22+%22year-on-year%22",
            r"(?:PPI|producer\s+pric\w+|factory[-\s]gate)[^.%;]{0,40}?(-?\d\.\d)\s*(?:%|percent)",
            (-20.0, 25.0)),
        "retail": (
            "China+%22retail+sales%22+%22year-on-year%22",
            r"retail\s+sales[^.%;]{0,40}?(-?\d\.\d)\s*(?:%|percent)",
            (-30.0, 40.0)),
        "pmi_mfg": (
            "China+%22manufacturing+PMI%22+OR+%22Caixin+manufacturing%22",
            r"(?:manufacturing\s+PMI|PMI[^.]{0,20}manufacturing|Caixin[^.]{0,25}manufacturing)"
            r"[^.\d;]{0,30}?(\d{2}\.\d)",
            (30.0, 70.0)),
    }
    indicators = {}
    for key, (q, pattern, (lo, hi)) in specs.items():
        rx = re.compile(pattern, re.IGNORECASE)
        try:
            entries = _parse_feed(_gnews(q))
        except Exception:
            continue
        for entry in entries[:4]:
            text = f"{entry.get('title', '')} {entry.get('summary', '')}"
            # A forecast is not a print. "Analysts expect CPI at 0.4%" is a view.
            if _FORECAST_RX.search(text):
                continue
            if key != "pmi_mfg" and not re.search(r"year[-\s]on[-\s]year|YoY", text, re.IGNORECASE):
                continue
            m = rx.search(text)
            if not m:
                continue
            raw = next((g for g in m.groups() if g), None)
            if raw is None:
                continue
            try:
                v = float(raw)
            except ValueError:
                continue
            if not lo <= v <= hi:
                continue
            if key == "pmi_mfg":
                indicators[key] = f"{v:.1f}"
            else:
                indicators[key] = f"{'+' if v >= 0 else '-'}{abs(v):.1f}%"
            break
    return indicators if indicators else None



# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────

def collect_all() -> dict:
    """Run the full collection. Returns the payload dict for digest.py."""
    print("\n📡 China Daily Brief: Collector")
    print("=" * 60)

    t0 = time.time()
    _start_collection_clock()

    print("\n🔍 Taiwan, India, Southeast Asia and the wires (press 24h, government 48h)...")
    tier1 = _collect_tier1()
    print(f"  ✔ {len(tier1)} articles from {len({a['source'] for a in tier1})} sources")
    counts = _region_counts(tier1)
    for region in ("taiwan", "india", "sea", "wire"):
        for kind, langs in sorted((counts.get(region) or {}).items()):
            by_lang = ", ".join(f"{k} {v}" for k, v in sorted(langs.items(), key=lambda kv: -kv[1]))
            print(f"    {region:<7}{kind:<11}{sum(langs.values()):>4}  ({by_lang})")

    print("\n🔍 PRC primary (48h window)...")
    tier4 = _collect_tier4()
    print(f"  ✔ {len(tier4)} articles from {len({a['source'] for a in tier4})} sources")
    counts.update(_region_counts(tier4))

    print("\n💹 Market data...")
    markets = _collect_markets()
    print(f"  ✔ {sum(1 for v in markets.values() if v)} indicators")

    print("\n📊 Propaganda summary...")
    prop_summary = _build_xinhua_summary(tier4)
    print(f"  ✔ {prop_summary['total_articles']} unique propaganda articles "
          f"({prop_summary['direct_count']} direct, {prop_summary['indirect_count']} indirect)")

    elapsed = time.time() - t0
    print(f"\n⏱ Collection completed in {elapsed:.1f}s")
    if _budget_skipped:
        print(f"  ⚠ Collection time budget ({COLLECT_TIME_BUDGET_S:.0f}s) reached: "
              f"{_budget_skipped} feed request(s) skipped")

    feed_report = _update_feed_health(_source_health)

    payload = {
        # tier1: every regional article (region taiwan / india / sea, kind
        # government / press) plus the context wires (region wire).
        # tier4: PRC primary (region prc). Read `region` and `kind` on each
        # article rather than the tier it sits in.
        "tier1": tier1,
        "tier4": tier4,
        # Retired with the US-China aim; kept as empty lists because resolve.py,
        # fulltext.py and run.py iterate these keys.
        "tier2": [],
        "tier3": [],
        "xi_tracker_articles": [],
        "hidden_reach_articles": [],
        "gray_zone_articles": [],
        "region_counts": counts,
        "market_indicators": markets,
        "xinhua_summary": prop_summary,
        "source_health": _source_health,
        "feed_report": feed_report,
        "collected_at": datetime.now(timezone.utc).isoformat(),
    }
    return payload


# ─────────────────────────────────────────────────────────────────────────────
# FEED HEALTH LEDGER
# ─────────────────────────────────────────────────────────────────────────────

def _ledger_day(text):
    try:
        return datetime.strptime(str(text)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def empty_days(rec: dict):
    """Distinct days a feed has been empty, from its feed_health.json record,
    or None when the record cannot say.

    `first_empty` is the day the current empty streak began. A record written
    before that field existed has only `last_ok`, and its streak began the
    day after. A feed that has never returned an entry and predates
    `first_empty` has neither: its days are unknown, and it is reported as
    never having worked rather than as dead for N days.
    pipeline_health.empty_days is this function.
    """
    if not isinstance(rec, dict) or not int(rec.get("empty_runs") or 0):
        return 0
    seen = _ledger_day(rec.get("last_seen"))
    if seen is None:
        return None
    start = _ledger_day(rec.get("first_empty"))
    if start is not None:
        return (seen - start).days + 1
    ok = _ledger_day(rec.get("last_ok"))
    if ok is not None:
        return (seen - ok).days
    return None


def _update_feed_health(health: dict, ledger_file: str | None = None) -> dict:
    """Persist per-feed empty streaks and report dead feeds, counted in DAYS.

    A feed returning zero entries is non-fatal by design, which is also why
    nobody notices when it has been returning zero for a month. This ledger
    (feed_health.json, committed by the workflow) turns silent rot into a
    named list in the run log and the README.

    Each record keeps `empty_runs` (still written, merge_state.py reads it)
    and `first_empty`, the day the streak began; the report is made from the
    dates, so several runs on one day count once.
    """
    ledger_file = ledger_file or FEED_HEALTH_FILE
    ledger = {}
    try:
        with open(ledger_file, "r", encoding="utf-8") as f:
            ledger = json.load(f)
        if not isinstance(ledger, dict):
            ledger = {}
    except (OSError, json.JSONDecodeError):
        ledger = {}

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dead, never_ok, fallback_used, major_empty = [], [], [], []
    for source, info in health.items():
        known = source in ledger
        rec = ledger.get(source) or {"empty_runs": 0, "last_ok": None, "last_count": 0}
        if info.get("success"):
            rec["empty_runs"] = 0
            rec["last_ok"] = today
            rec.pop("first_empty", None)
        else:
            # The streak starts today for a feed seen for the first time or
            # one that answered on its last run. A streak already under way
            # in an older record keeps its own start (last_ok, if it has one).
            if not known or not int(rec.get("empty_runs") or 0):
                rec["first_empty"] = today
            elif not rec.get("first_empty") and not rec.get("last_ok"):
                # A never-answered feed in a record written before first_empty
                # existed: count from the earliest day on record, so it gets
                # a day count ("empty since at least") instead of none forever.
                rec["first_empty"] = rec.get("last_seen") or today
            rec["empty_runs"] = int(rec.get("empty_runs") or 0) + 1
        rec["last_count"] = int(info.get("articles", 0))
        rec["last_seen"] = today
        if info.get("used_fallback"):
            rec["fallback"] = today
            fallback_used.append(source)
        ledger[source] = rec
        days = empty_days(rec)
        if days is None:
            never_ok.append(source)
        elif days >= DEAD_FEED_DAYS:
            dead.append(f"{source} ({days} days)")
        if source in MAJOR_FEEDS and not info.get("success"):
            major_empty.append(source)
    # A feed that was renamed or removed must not linger: only the feeds this
    # run actually attempted (i.e. the current registry) stay in the ledger.
    ledger = {k: v for k, v in ledger.items() if k in health}

    try:
        with open(ledger_file, "w", encoding="utf-8") as f:
            json.dump(ledger, f, ensure_ascii=False, indent=1, sort_keys=True)
    except OSError as e:
        print(f"  ⚠ feed_health.json not written: {e}")

    ok = sum(1 for v in health.values() if v.get("success"))
    print(f"\n📶 Feed health: {ok}/{len(health)} feeds returned entries"
          + (f" ({_throttled_gnews} Google News throttle responses seen)" if _throttled_gnews else ""))
    if major_empty:
        print(f"  ⚠ MAJOR feeds empty this run: {', '.join(sorted(major_empty))}")
    if fallback_used:
        print(f"  ↻ Direct feed empty, Google News fallback used: {', '.join(sorted(fallback_used))}")
    if dead:
        print(f"  ✖ Dead feeds (empty on {DEAD_FEED_DAYS} or more days): {', '.join(sorted(dead))}")
    if never_ok:
        print(f"  ✖ Feeds that have never returned an entry (no day count on record): "
              f"{', '.join(sorted(never_ok))}")

    return {
        "feeds_total": len(health),
        "feeds_ok": ok,
        "gnews_throttled": _throttled_gnews,
        "major_empty": sorted(major_empty),
        "fallback_used": sorted(fallback_used),
        # "Feed name (N days)", only feeds empty on DEAD_FEED_DAYS or more days.
        "dead": sorted(dead),
        "never_ok": sorted(never_ok),
    }


if __name__ == "__main__":
    out = collect_all()
    with open("collected.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    total = sum(len(v) for k, v in out.items() if isinstance(v, list))
    print(f"\n💾 Wrote collected.json ({total} articles total)")
