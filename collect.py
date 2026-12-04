"""
China Daily Brief: Collector

The brief asks one question: how do the media and governments of India,
Southeast Asia and Taiwan look at what China is doing. So the bulk of
collection is those three regions, in their own languages, each split into
government (a ministry's or agency's own site or its own words) and press.
PRC primary sources stay because "What Beijing Said" quotes them, and a small
set of international wires stays as context.

Every collected article carries: region, kind, country, lang, state_linked.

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
    "ur-IN": ("ur", "IN", "IN:ur"),        # unconfirmed edition
    "or-IN": ("or", "IN", "IN:or"),        # unconfirmed edition
    "as-IN": ("as", "IN", "IN:as"),        # unconfirmed edition
    "vi-VN": ("vi", "VN", "VN:vi"),
    "id-ID": ("id", "ID", "ID:id"),
    "ms-MY": ("ms", "MY", "MY:ms"),        # unconfirmed edition
    "th-TH": ("th", "TH", "TH:th"),
    "fil-PH": ("fil", "PH", "PH:fil"),     # unconfirmed edition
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
}

# Which edition a language is searched in. Khmer, Burmese and Lao have no
# Google News edition; their queries run in the US English edition, which
# still matches a vernacular term against a site: limit.
_LANG_EDITION = {
    "ZH-TW": "zh-TW", "ZH": "zh-CN", "HI": "hi-IN", "MR": "mr-IN", "TA": "ta-IN",
    "BN": "bn-IN", "TE": "te-IN", "ML": "ml-IN", "KN": "kn-IN", "GU": "gu-IN",
    "PA": "pa-IN", "UR": "ur-IN", "OR": "or-IN", "AS": "as-IN", "VI": "vi-VN",
    "ID": "id-ID", "MS": "ms-MY", "TH": "th-TH", "TL": "fil-PH",
    "KM": "en-US", "MY": "en-US", "LO": "en-US",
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


def _press(country: str, lang: str, domain: str, native: str | None = None, *,
           q: str | None = None, gate: str = "china", state_linked: bool = False,
           editorial: bool = False) -> dict:
    """A newspaper, broadcaster or agency.

    `domain` is the site: limit of the Google News fallback (a path is allowed).
    `native` is the outlet's own RSS, tried first. `q` replaces the language's
    default China query. `gate`: "china" filters a general feed down to
    China-related items in the feed's own language; "none" is for a feed that
    is about China by construction.
    """
    query = f"{q or _Q[lang]} site:{domain}"
    ed = _edition(country, lang)
    cands = _native(native, query, ed) if native else _windowed(query, 2, ed)
    return {"candidates": cands, "country": country, "lang": lang, "gate": gate,
            "state_linked": state_linked, "editorial": editorial}


def _gov(country: str, lang: str, domain: str | None, relay: str | None = None,
         native: str | None = None, *, gate: str = "china") -> dict:
    """A ministry, agency, legislature or head-of-government office.

    Candidates, in order: its own RSS (if one is known), a site: search of its
    own domain, then a search for how the press reports it by name (`relay`).
    Google News indexes government domains unevenly (the Korea brief got 15
    items a week from twenty .go.kr site: searches), so the relay search is
    what keeps a ministry covered on a day its own site is not indexed.
    """
    ed = _edition(country, lang)
    cands: list[str] = [native] if native else []
    if domain:
        site_q = f"site:{domain}" if gate == "none" else f"{_Q[lang]} site:{domain}"
        cands += _windowed(site_q, 3, ed)
    if relay:
        relay_urls = _windowed(relay, 2, ed)
        _RELAY_URLS.update(relay_urls)
        cands += relay_urls
    return {"candidates": cands, "country": country, "lang": lang, "gate": gate,
            "state_linked": False, "editorial": False}


def _prc(lang: str, candidates, *, state_media: bool = False) -> dict:
    """A PRC primary source. Never gated: the ministry or the party paper IS the subject."""
    cands = [candidates] if isinstance(candidates, str) else list(candidates)
    return {"candidates": cands, "country": "China", "lang": lang, "gate": "none",
            "state_linked": state_media, "editorial": False}


def _wire(candidates) -> dict:
    cands = [candidates] if isinstance(candidates, str) else list(candidates)
    return {"candidates": cands, "country": "China", "lang": "EN", "gate": "china",
            "state_linked": False, "editorial": False}


# ═════════════════════════════════════════════════════════════════════════════
# TAIWAN
# ═════════════════════════════════════════════════════════════════════════════

# The gov.tw site: searches are the one government block already proven: the
# old "Taiwan MND", "Taiwan MAC", "Taiwan MOFA" and "Taiwan Presidential" feeds
# returned 33 to 100 entries a run through 2026-12-03.
TAIWAN_GOV_FEEDS = {
    "陸委會 MAC":                  _gov("Taiwan", "ZH-TW", "mac.gov.tw", "陸委會 (中共 OR 中國 OR 大陸 OR 兩岸)", gate="none"),
    "Taiwan MAC":                  _gov("Taiwan", "EN", "mac.gov.tw", '"Mainland Affairs Council"', gate="none"),
    "外交部 Taiwan MOFA (ZH)":     _gov("Taiwan", "ZH-TW", "mofa.gov.tw", "外交部 (譴責 OR 回應 OR 抗議 OR 聲明) (中國 OR 中共 OR 北京)"),
    "Taiwan MOFA":                 _gov("Taiwan", "EN", "mofa.gov.tw", 'Taiwan "Ministry of Foreign Affairs" (China OR Chinese OR Beijing)'),
    "國防部 Taiwan MND (ZH)":      _gov("Taiwan", "ZH-TW", "mnd.gov.tw", "國防部 (共機 OR 共艦 OR 共軍 OR 解放軍)"),
    "Taiwan MND":                  _gov("Taiwan", "EN", "mnd.gov.tw", 'Taiwan "Ministry of National Defense" (PLA OR Chinese) (aircraft OR vessels OR drills)'),
    "總統府 Presidential Office":  _gov("Taiwan", "ZH-TW", "president.gov.tw", "總統府 (中國 OR 中共 OR 兩岸)"),
    "Taiwan Presidential":         _gov("Taiwan", "EN", "president.gov.tw", 'Taiwan "Presidential Office" (China OR Chinese OR Beijing)'),
    "海巡署 Coast Guard Administration": _gov("Taiwan", "ZH-TW", "cga.gov.tw", "海巡署 (中國海警 OR 海警船 OR 陸船 OR 中國漁船 OR 金門)"),
    "Taiwan Coast Guard":          _gov("Taiwan", "EN", None, 'Taiwan "Coast Guard Administration" (China OR Chinese)'),
    "行政院 Executive Yuan":       _gov("Taiwan", "ZH-TW", "ey.gov.tw", "行政院 (中國 OR 中共 OR 兩岸)"),
    "國安局 National Security Bureau": _gov("Taiwan", "ZH-TW", "nsb.gov.tw", "國安局 (中共 OR 中國)"),
    "海基會 SEF":                  _gov("Taiwan", "ZH-TW", "sef.org.tw", "海基會 (中國 OR 大陸 OR 兩岸)", gate="none"),
    "經濟部 MOEA":                 _gov("Taiwan", "ZH-TW", "moea.gov.tw", "經濟部 (中國 OR 陸資 OR 出口管制)"),
    "調查局 MJIB":                 _gov("Taiwan", "ZH-TW", "mjib.gov.tw", "調查局 (中共 OR 共諜 OR 中國)"),
    "立法院 Legislative Yuan":     _gov("Taiwan", "ZH-TW", "ly.gov.tw", "立法院 (中國 OR 兩岸) (質詢 OR 法案 OR 修法)"),
    "Taiwan Today (MOFA)":         _gov("Taiwan", "EN", "taiwantoday.tw"),
    # Kept from the old registry: one English search for how the wires report
    # Taipei's official voice.
    "Taiwan Officials (MAC/MOFA/MND)": _gov("Taiwan", "EN", None,
        'Taiwan ("Mainland Affairs Council" OR "Presidential Office" OR "Defense Ministry") (China OR PLA)'),
}

TAIWAN_PRESS_FEEDS = {
    # English
    "Taipei Times":                _press("Taiwan", "EN", "taipeitimes.com",
                                          "https://www.taipeitimes.com/xml/index.rss"),
    "Focus Taiwan":                _press("Taiwan", "EN", "focustaiwan.tw",
                                          "https://feeds.feedburner.com/rsscna/engnews/"),  # unverified
    "Taiwan News":                 _press("Taiwan", "EN", "taiwannews.com.tw"),
    "RTI English":                 _press("Taiwan", "EN", "en.rti.org.tw"),
    "TaiwanPlus":                  _press("Taiwan", "EN", "taiwanplus.com"),
    "Taipei Times Editorials":     _press("Taiwan", "EN", "taipeitimes.com/News/editorials", editorial=True),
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
    "中國時報 China Times":        _press("Taiwan", "ZH-TW", "chinatimes.com",
                                          "https://www.chinatimes.com/rss/realtimenews-chinese.xml",  # unverified
                                          state_linked=True),
    "經濟日報 Economic Daily News": _press("Taiwan", "ZH-TW", "money.udn.com"),
    "工商時報 Commercial Times":   _press("Taiwan", "ZH-TW", "ctee.com.tw", state_linked=True),
    "ETtoday 新聞雲":              _press("Taiwan", "ZH-TW", "ettoday.net",
                                          "https://feeds.feedburner.com/ettoday/china"),  # unverified
    "風傳媒 Storm Media":          _press("Taiwan", "ZH-TW", "storm.mg"),
    "上報 UP Media":               _press("Taiwan", "ZH-TW", "upmedia.mg"),
    "新頭殼 Newtalk":              _press("Taiwan", "ZH-TW", "newtalk.tw",
                                          "https://newtalk.tw/rss/news/all"),  # unverified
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
    # Editorials and leaders (feed the `editorials` list)
    "自由時報 社論":               _press("Taiwan", "ZH-TW", "talk.ltn.com.tw", q="(社論 OR 自由廣場) (中國 OR 中共 OR 兩岸)", editorial=True),
    "聯合報 社論":                 _press("Taiwan", "ZH-TW", "udn.com", q="(社論 OR 黑白集) (中國 OR 中共 OR 兩岸 OR 大陸)", editorial=True),
    "中國時報 社論":               _press("Taiwan", "ZH-TW", "chinatimes.com", q="(社論 OR 中時社論 OR 旺報社評) (兩岸 OR 大陸 OR 中共)", editorial=True, state_linked=True),
}


# ═════════════════════════════════════════════════════════════════════════════
# INDIA
# ═════════════════════════════════════════════════════════════════════════════

INDIA_GOV_FEEDS = {
    "India MEA":                   _gov("India", "EN", "mea.gov.in",
                                        '("Ministry of External Affairs" OR "MEA spokesperson" OR Jaishankar) (China OR Chinese OR Beijing)'),
    "India MEA Briefings":         _gov("India", "EN", None,
                                        '(MEA OR "external affairs") (briefing OR spokesperson OR statement) (China OR Chinese OR LAC OR Arunachal)'),
    "विदेश मंत्रालय MEA (Hindi)":  _gov("India", "HI", "mea.gov.in", "विदेश मंत्रालय (चीन OR चीनी OR बीजिंग)"),
    "India MoD":                   _gov("India", "EN", "mod.gov.in",
                                        '("Ministry of Defence" OR "Defence Minister" OR "Rajnath Singh") (China OR Chinese OR LAC OR PLA)'),
    "रक्षा मंत्रालय MoD (Hindi)":  _gov("India", "HI", None, "(रक्षा मंत्रालय OR रक्षा मंत्री) (चीन OR एलएसी OR चीनी सेना)"),
    "PIB":                         _gov("India", "EN", "pib.gov.in", None,
                                        "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3"),  # unverified
    "PIB हिंदी":                   _gov("India", "HI", "pib.gov.in", None,
                                        "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=2&Regid=3"),  # unverified
    "Indian Parliament (Lok Sabha / Rajya Sabha)": _gov("India", "EN", "sansad.in",
                                        '("Lok Sabha" OR "Rajya Sabha") (China OR Chinese) (reply OR question OR statement OR minister)'),
    "India Commerce Ministry / DGTR": _gov("India", "EN", None,
                                        '(DGTR OR "Commerce Ministry" OR "anti-dumping duty" OR "Press Note 3") (China OR Chinese)'),
    "Indian Army / Navy":          _gov("India", "EN", None,
                                        '("Indian Army" OR "Indian Navy" OR "Army chief" OR "Navy chief" OR "Chief of Defence Staff") (China OR Chinese OR PLA OR LAC)'),
    "India PMO":                   _gov("India", "EN", "pmindia.gov.in", '("PM Modi" OR "Prime Minister Modi") (China OR Xi OR Chinese)'),
    "Embassy of India, Beijing":   _gov("India", "EN", "eoibeijing.gov.in", gate="none"),
    "India border states":         _gov("India", "EN", None,
                                        '(Arunachal OR Ladakh OR Sikkim) ("Chief Minister" OR "Lieutenant Governor" OR government) (China OR Chinese OR LAC)'),
}

INDIA_PRESS_FEEDS = {
    # English
    "The Hindu":                   _press("India", "EN", "thehindu.com",
                                          "https://www.thehindu.com/news/international/feeder/default.rss"),  # unverified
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
    "DD News":                     _press("India", "EN", "ddnews.gov.in"),
    "StratNews Global":            _press("India", "EN", "stratnewsglobal.com",
                                          "https://stratnewsglobal.com/feed/"),  # unverified
    "Arunachal Times":             _press("India", "EN", "arunachaltimes.in",
                                          "https://arunachaltimes.in/index.php/feed/"),  # unverified
    "EastMojo":                    _press("India", "EN", "eastmojo.com",
                                          "https://www.eastmojo.com/feed/"),  # unverified
    "Assam Tribune":               _press("India", "EN", "assamtribune.com"),
    # Editorials
    "The Hindu Editorial":         _press("India", "EN", "thehindu.com/opinion/editorial",
                                          "https://www.thehindu.com/opinion/editorial/feeder/default.rss", editorial=True),  # unverified
    "Indian Express Editorials":   _press("India", "EN", "indianexpress.com/article/opinion/editorials",
                                          "https://indianexpress.com/section/opinion/editorials/feed/", editorial=True),  # unverified
    "Hindustan Times Editorials":  _press("India", "EN", "hindustantimes.com/editorials",
                                          "https://www.hindustantimes.com/feeds/rss/editorials/rssfeed.xml", editorial=True),  # unverified
    "Times of India Editorials":   _press("India", "EN", "timesofindia.indiatimes.com/blogs/toi-editorials", editorial=True),
    "Deccan Herald Editorial":     _press("India", "EN", "deccanherald.com/opinion/editorial", editorial=True),
    # Hindi
    "दैनिक जागरण Dainik Jagran":   _press("India", "HI", "jagran.com",
                                          "https://www.jagran.com/rss/news/world.xml"),  # unverified
    "दैनिक भास्कर Dainik Bhaskar": _press("India", "HI", "bhaskar.com"),
    "अमर उजाला Amar Ujala":        _press("India", "HI", "amarujala.com",
                                          "https://www.amarujala.com/rss/world-news.xml"),  # unverified
    "BBC हिंदी":                   _press("India", "HI", "bbc.com/hindi",
                                          "https://feeds.bbci.co.uk/hindi/rss.xml"),  # unverified
    "हिन्दुस्तान Hindustan":       _press("India", "HI", "livehindustan.com"),
    "नवभारत टाइम्स Navbharat Times": _press("India", "HI", "navbharattimes.indiatimes.com",
                                          "https://navbharattimes.indiatimes.com/rssfeedsdefault.cms"),  # unverified
    "आज तक Aaj Tak":               _press("India", "HI", "aajtak.in"),
    "NDTV इंडिया":                 _press("India", "HI", "ndtv.in",
                                          "https://feeds.feedburner.com/ndtvkhabar-latest"),  # unverified
    "जनसत्ता Jansatta":            _press("India", "HI", "jansatta.com",
                                          "https://www.jansatta.com/feed/"),  # unverified
    "पत्रिका Patrika":             _press("India", "HI", "patrika.com"),
    "DW हिन्दी":                   _press("India", "HI", "dw.com/hi",
                                          "https://rss.dw.com/rdf/rss-hin-all"),  # unverified
    "ज़ी न्यूज़ Zee News Hindi":   _press("India", "HI", "zeenews.india.com/hindi"),
    "ABP न्यूज़":                  _press("India", "HI", "abplive.com"),
    "पंजाब केसरी Punjab Kesari":   _press("India", "HI", "punjabkesari.in"),
    "प्रभात खबर Prabhat Khabar":   _press("India", "HI", "prabhatkhabar.com"),
    # Tamil
    "தினமலர் Dinamalar":           _press("India", "TA", "dinamalar.com"),
    "தினமணி Dinamani":             _press("India", "TA", "dinamani.com"),
    "இந்து தமிழ் திசை Hindu Tamil": _press("India", "TA", "hindutamil.in"),
    "தினத்தந்தி Daily Thanthi":    _press("India", "TA", "dailythanthi.com"),
    "விகடன் Vikatan":              _press("India", "TA", "vikatan.com"),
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
    "BBC मराठी":                   _press("India", "MR", "bbc.com/marathi",
                                          "https://feeds.bbci.co.uk/marathi/rss.xml"),  # unverified
    # Malayalam
    "മാതൃഭൂമി Mathrubhumi":        _press("India", "ML", "mathrubhumi.com"),
    "മലയാള മനോരമ Manorama":        _press("India", "ML", "manoramaonline.com"),
    # Kannada
    "ಪ್ರಜಾವಾಣಿ Prajavani":          _press("India", "KN", "prajavani.net"),
    "ವಿಜಯ ಕರ್ನಾಟಕ Vijay Karnataka": _press("India", "KN", "vijaykarnataka.com"),
    # Gujarati
    "દિવ્ય ભાસ્કર Divya Bhaskar":  _press("India", "GU", "divyabhaskar.co.in"),
    "ગુજરાત સમાચાર Gujarat Samachar": _press("India", "GU", "gujaratsamachar.com"),
    "BBC ગુજરાતી":                 _press("India", "GU", "bbc.com/gujarati",
                                          "https://feeds.bbci.co.uk/gujarati/rss.xml"),  # unverified
    # Punjabi
    "ਜਗ ਬਾਣੀ Jag Bani":            _press("India", "PA", "jagbani.punjabkesari.in"),
    "BBC ਪੰਜਾਬੀ":                  _press("India", "PA", "bbc.com/punjabi",
                                          "https://feeds.bbci.co.uk/punjabi/rss.xml"),  # unverified
    # Urdu, Odia, Assamese
    "سیاست Siasat (Urdu)":         _press("India", "UR", "urdu.siasat.com"),
    "انقلاب Inquilab (Urdu)":      _press("India", "UR", "inquilab.com"),
    "ସମ୍ବାଦ Sambad (Odia)":        _press("India", "OR", "sambad.in"),
    "অসমীয়া প্ৰতিদিন Asomiya Pratidin": _press("India", "AS", "asomiyapratidin.in"),
}


# ═════════════════════════════════════════════════════════════════════════════
# SOUTHEAST ASIA
# ═════════════════════════════════════════════════════════════════════════════

SEA_GOV_FEEDS = {
    # Philippines
    "PH DFA":                      _gov("Philippines", "EN", "dfa.gov.ph",
                                        '("Department of Foreign Affairs" OR DFA) (China OR Chinese OR "West Philippine Sea")'),
    "PH Coast Guard":              _gov("Philippines", "EN", "coastguard.gov.ph",
                                        '("Philippine Coast Guard" OR PCG OR Tarriela) (China OR Chinese OR "West Philippine Sea")'),
    "PH DND / AFP":                _gov("Philippines", "EN", "dnd.gov.ph",
                                        '("Department of National Defense" OR Teodoro OR "Armed Forces of the Philippines") (China OR Chinese OR "West Philippine Sea")'),
    "PH Presidential Communications Office": _gov("Philippines", "EN", "pco.gov.ph",
                                        '(Malacañang OR "Palace" OR Marcos) (China OR Chinese OR "West Philippine Sea")'),
    "PH National Maritime Council / NSC": _gov("Philippines", "EN", None,
                                        '("National Maritime Council" OR "National Security Council" OR "National Security Adviser") Philippines (China OR Chinese)'),
    "PH Senate / House":           _gov("Philippines", "EN", "senate.gov.ph",
                                        '(Senate OR senator OR "House of Representatives") Philippines (China OR Chinese OR "West Philippine Sea")'),
    "Pamahalaan ng Pilipinas (Tagalog)": _gov("Philippines", "TL", None,
                                        '(DFA OR PCG OR Malacañang OR AFP) (Tsina OR "West Philippine Sea")'),
    # Vietnam
    "Bộ Ngoại giao Việt Nam":      _gov("Vietnam", "VI", "mofa.gov.vn",
                                        '("Bộ Ngoại giao" OR "người phát ngôn") ("Trung Quốc" OR "Biển Đông" OR "Hoàng Sa" OR "Trường Sa")'),
    "Vietnam MOFA":                _gov("Vietnam", "EN", "mofa.gov.vn",
                                        'Vietnam ("foreign ministry" OR spokesperson OR "Ministry of Foreign Affairs") (China OR Chinese OR "East Sea")'),
    "Báo Chính phủ (VGP)":         _gov("Vietnam", "VI", "baochinhphu.vn"),
    "VGP News":                    _gov("Vietnam", "EN", "en.baochinhphu.vn"),
    "Bộ Quốc phòng Việt Nam":      _gov("Vietnam", "VI", "mod.gov.vn", '"Bộ Quốc phòng" ("Trung Quốc" OR "Biển Đông")'),
    # Indonesia
    "Kemlu RI":                    _gov("Indonesia", "ID", "kemlu.go.id",
                                        '(Kemlu OR "Kementerian Luar Negeri" OR Menlu) (Tiongkok OR China OR Cina)'),
    "Indonesia MFA":               _gov("Indonesia", "EN", "kemlu.go.id",
                                        'Indonesia ("foreign ministry" OR "foreign minister") (China OR Chinese OR Natuna OR "South China Sea")'),
    "Bakamla RI":                  _gov("Indonesia", "ID", "bakamla.go.id", "Bakamla (Natuna OR Tiongkok OR China)"),
    "Kemhan / TNI":                _gov("Indonesia", "ID", "kemhan.go.id", "(Kemhan OR Menhan OR TNI) (Tiongkok OR China OR Natuna)"),
    "Sekretariat Kabinet RI":      _gov("Indonesia", "ID", "setkab.go.id", "(Presiden OR Istana) (Tiongkok OR China OR Beijing)"),
    # Malaysia
    "Wisma Putra":                 _gov("Malaysia", "MS", "kln.gov.my",
                                        '("Wisma Putra" OR "Kementerian Luar Negeri") (China OR "Laut China Selatan")'),
    "Malaysia MFA":                _gov("Malaysia", "EN", "kln.gov.my",
                                        '("Wisma Putra" OR Malaysia "foreign ministry") (China OR Chinese OR "South China Sea")'),
    "Maritim Malaysia (MMEA)":     _gov("Malaysia", "MS", "mmea.gov.my",
                                        '("Maritim Malaysia" OR APMM) (China OR "Beting Patinggi Ali" OR "Laut China Selatan")'),
    "Malaysia PMO / MINDEF":       _gov("Malaysia", "EN", None,
                                        'Malaysia (Anwar OR "Defence Minister" OR MINDEF) (China OR Chinese OR "South China Sea")'),
    # Singapore
    "Singapore MFA":               _gov("Singapore", "EN", "mfa.gov.sg",
                                        'Singapore (MFA OR "Ministry of Foreign Affairs" OR "foreign minister") (China OR Chinese)'),
    "Singapore MINDEF":            _gov("Singapore", "EN", "mindef.gov.sg",
                                        'Singapore (MINDEF OR "defence minister") (China OR Chinese OR PLA)'),
    "Singapore PMO":               _gov("Singapore", "EN", "pmo.gov.sg",
                                        'Singapore ("Prime Minister" OR "Senior Minister") (China OR Chinese OR Beijing)'),
    # Thailand
    "กระทรวงการต่างประเทศ Thai MFA": _gov("Thailand", "TH", "mfa.go.th", "กระทรวงการต่างประเทศ (จีน OR ปักกิ่ง)"),
    "Thai MFA":                    _gov("Thailand", "EN", "mfa.go.th",
                                        'Thailand ("foreign ministry" OR "Ministry of Foreign Affairs") (China OR Chinese)'),
    "รัฐบาลไทย Thai Government":   _gov("Thailand", "TH", "thaigov.go.th", "(รัฐบาล OR นายกรัฐมนตรี) (จีน OR ปักกิ่ง)"),
    # Cambodia, Myanmar, Laos, Brunei, Timor-Leste
    "Cambodia MFAIC":              _gov("Cambodia", "EN", "mfaic.gov.kh",
                                        'Cambodia ("foreign ministry" OR "Ministry of Foreign Affairs" OR "Prime Minister") (China OR Chinese)'),
    "Agence Kampuchea Presse (AKP)": _gov("Cambodia", "EN", "akp.gov.kh"),
    "Myanmar MOFA / MOI":          _gov("Myanmar", "EN", "moi.gov.mm",
                                        'Myanmar ("foreign ministry" OR junta OR "military government") (China OR Chinese)'),
    "Lao MOFA / KPL":              _gov("Laos", "EN", "kpl.gov.la",
                                        'Laos (government OR "foreign ministry" OR "Prime Minister") (China OR Chinese)'),
    "Brunei MFA":                  _gov("Brunei", "EN", "mfa.gov.bn",
                                        'Brunei (government OR "foreign affairs" OR Sultan) (China OR Chinese)'),
    "Timor-Leste Government":      _gov("Timor-Leste", "EN", "timor-leste.gov.tl",
                                        '"Timor-Leste" (government OR "Prime Minister" OR President) (China OR Chinese)'),
    # ASEAN
    "ASEAN Secretariat":           _gov("ASEAN", "EN", "asean.org",
                                        'ASEAN (statement OR communique OR "Code of Conduct" OR "foreign ministers") (China OR "South China Sea")',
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
    "Philippine News Agency":      _press("Philippines", "EN", "pna.gov.ph"),
    "GMA News":                    _press("Philippines", "EN", "gmanetwork.com",
                                          "https://data.gmanetwork.com/gno/rss/news/feed.xml"),  # unverified
    "ABS-CBN News":                _press("Philippines", "EN", "abs-cbn.com"),
    "Manila Times":                _press("Philippines", "EN", "manilatimes.net",
                                          "https://www.manilatimes.net/news/feed/"),  # unverified
    "BusinessWorld":               _press("Philippines", "EN", "bworldonline.com",
                                          "https://www.bworldonline.com/feed/"),  # unverified
    "Manila Standard":             _press("Philippines", "EN", "manilastandard.net"),
    "Inquirer Editorial":          _press("Philippines", "EN", "opinion.inquirer.net",
                                          "https://opinion.inquirer.net/feed", editorial=True),  # unverified
    "Abante (Tagalog)":            _press("Philippines", "TL", "abante.com.ph",
                                          "https://www.abante.com.ph/feed/"),  # unverified
    "Pilipino Star Ngayon":        _press("Philippines", "TL", "philstar.com/pilipino-star-ngayon"),
    "Bandera (Tagalog)":           _press("Philippines", "TL", "bandera.inquirer.net",
                                          "https://bandera.inquirer.net/feed"),  # unverified
    "Balita (Tagalog)":            _press("Philippines", "TL", "balita.mb.com.ph"),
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
    "VietnamPlus (Tiếng Việt)":    _press("Vietnam", "VI", "vietnamplus.vn",
                                          "https://www.vietnamplus.vn/rss/thegioi.rss"),  # unverified
    "VietnamPlus":                 _press("Vietnam", "EN", "en.vietnamplus.vn"),
    "Nhân Dân":                    _press("Vietnam", "VI", "nhandan.vn"),
    "Nhan Dan (English)":          _press("Vietnam", "EN", "en.nhandan.vn"),
    "Dân Trí":                     _press("Vietnam", "VI", "dantri.com.vn",
                                          "https://dantri.com.vn/rss/the-gioi.rss"),  # unverified
    "VietNamNet (Tiếng Việt)":     _press("Vietnam", "VI", "vietnamnet.vn",
                                          "https://vietnamnet.vn/rss/the-gioi.rss"),  # unverified
    "VietNamNet":                  _press("Vietnam", "EN", "vietnamnet.vn/en"),
    "Quân đội Nhân dân":           _press("Vietnam", "VI", "qdnd.vn"),
    "Lao Động":                    _press("Vietnam", "VI", "laodong.vn"),
    "Tiền Phong":                  _press("Vietnam", "VI", "tienphong.vn"),
    "VOV":                         _press("Vietnam", "VI", "vov.vn"),
    "Việt Nam News":               _press("Vietnam", "EN", "vietnamnews.vn"),
    "BBC Tiếng Việt":              _press("Vietnam", "VI", "bbc.com/vietnamese",
                                          "https://feeds.bbci.co.uk/vietnamese/rss.xml"),  # unverified
    # ── Indonesia ──────────────────────────────────────────────────────────
    "Kompas":                      _press("Indonesia", "ID", "kompas.com"),
    "Kompas.id":                   _press("Indonesia", "ID", "kompas.id"),
    "Tempo":                       _press("Indonesia", "ID", "tempo.co",
                                          "https://rss.tempo.co/dunia"),  # unverified
    "Tempo English":               _press("Indonesia", "EN", "en.tempo.co"),
    "Antara":                      _press("Indonesia", "ID", "antaranews.com",
                                          "https://www.antaranews.com/rss/dunia.xml"),  # unverified
    "Antara English":              _press("Indonesia", "EN", "en.antaranews.com",
                                          "https://en.antaranews.com/rss/news.xml"),  # unverified
    "Jakarta Post":                _press("Indonesia", "EN", "thejakartapost.com"),
    "Jakarta Post Editorial":      _press("Indonesia", "EN", "thejakartapost.com/opinion", editorial=True),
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
    "The Star":                    _press("Malaysia", "EN", "thestar.com.my",
                                          "https://www.thestar.com.my/rss/News/Nation"),  # unverified
    "The Star AseanPlus":          _press("Malaysia", "EN", "thestar.com.my/aseanplus",
                                          "https://www.thestar.com.my/rss/aseanplus/aseanplus-news"),  # unverified
    "Malaysiakini":                _press("Malaysia", "EN", "malaysiakini.com",
                                          "https://www.malaysiakini.com/rss/en/news.rss"),  # unverified
    "Malaysiakini (BM)":           _press("Malaysia", "MS", "malaysiakini.com",
                                          "https://www.malaysiakini.com/rss/my/news.rss"),  # unverified
    "当今大马 Malaysiakini (中文)": _press("Malaysia", "ZH", "malaysiakini.com",
                                          "https://www.malaysiakini.com/rss/zh/news.rss"),  # unverified
    "Bernama":                     _press("Malaysia", "EN", "bernama.com/en",
                                          "https://www.bernama.com/en/rssfeed.php"),  # unverified
    "Bernama (BM)":                _press("Malaysia", "MS", "bernama.com/bm",
                                          "https://www.bernama.com/bm/rssfeed.php"),  # unverified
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
    "Straits Times Editorial":     _press("Singapore", "EN", "straitstimes.com/opinion",
                                          q='("The Straits Times says" OR "ST Editorial") (China OR Chinese OR Beijing)', editorial=True),
    # Verified: the old "CNA China" feed read this URL with 20 entries on 2026-12-03.
    "CNA":                         _press("Singapore", "EN", "channelnewsasia.com",
                                          "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml"),
    "聯合早報 Lianhe Zaobao":      _press("Singapore", "ZH", "zaobao.com.sg",
                                          "https://www.zaobao.com.sg/rss/realtime/china"),  # unverified
    "聯合早報 社论":               _press("Singapore", "ZH", "zaobao.com.sg/forum", q="(社论) (中国 OR 中美 OR 南海)", editorial=True),
    "8視界 8world":                _press("Singapore", "ZH", "8world.com"),
    "Business Times":              _press("Singapore", "EN", "businesstimes.com.sg"),
    "Mothership":                  _press("Singapore", "EN", "mothership.sg",
                                          "https://mothership.sg/feed/"),  # unverified
    "Berita Harian Singapura":     _press("Singapore", "MS", "beritaharian.sg"),
    "தமிழ் முரசு Tamil Murasu":    _press("Singapore", "TA", "tamilmurasu.com.sg"),
    # ── Thailand ───────────────────────────────────────────────────────────
    "Bangkok Post":                _press("Thailand", "EN", "bangkokpost.com",
                                          "https://www.bangkokpost.com/rss/data/topstories.xml"),  # unverified
    "Bangkok Post Editorial":      _press("Thailand", "EN", "bangkokpost.com/opinion", editorial=True),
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
    "星暹日報 Sing Sian Yer Pao":  _press("Thailand", "ZH", "singsianyerpao.com", state_linked=True),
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
    "រស្មីកម្ពុជា Rasmei Kampuchea": _press("Cambodia", "KM", "rasmeinews.com"),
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
    "Mizzima":                     _press("Myanmar", "EN", "eng.mizzima.com",
                                          "https://eng.mizzima.com/feed"),  # unverified
    "DVB English":                 _press("Myanmar", "EN", "english.dvb.no",
                                          "https://english.dvb.no/feed/"),  # unverified
    "Global New Light of Myanmar": _press("Myanmar", "EN", "gnlm.com.mm",
                                          "https://www.gnlm.com.mm/feed/"),  # unverified
    "ဧရာဝတီ Irrawaddy (Burmese)":  _press("Myanmar", "MY", "burma.irrawaddy.com",
                                          "https://burma.irrawaddy.com/feed"),  # unverified
    "BBC မြန်မာ":                  _press("Myanmar", "MY", "bbc.com/burmese",
                                          "https://feeds.bbci.co.uk/burmese/rss.xml"),  # unverified
    "Myanmar Now (Burmese)":       _press("Myanmar", "MY", "myanmar-now.org/mm"),
    # ── Laos ───────────────────────────────────────────────────────────────
    "Vientiane Times":             _press("Laos", "EN", "vientianetimes.org.la"),
    "Laotian Times":               _press("Laos", "EN", "laotiantimes.com",
                                          "https://laotiantimes.com/feed/"),  # unverified
    "ປະຊາຊົນ Pasaxon":             _press("Laos", "LO", "pasaxon.org.la"),
    # ── Brunei ─────────────────────────────────────────────────────────────
    "Borneo Bulletin":             _press("Brunei", "EN", "borneobulletin.com.bn",
                                          "https://borneobulletin.com.bn/feed/"),  # unverified
    "The Scoop (Brunei)":          _press("Brunei", "EN", "thescoop.co"),
    "Media Permata":               _press("Brunei", "MS", "mediapermata.com.bn"),
    # ── Timor-Leste and region-wide ────────────────────────────────────────
    "Tatoli (Timor-Leste)":        _press("Timor-Leste", "EN", "en.tatoli.tl",
                                          "https://en.tatoli.tl/feed/"),  # unverified
    "Asia News Network":           _press("ASEAN", "EN", "asianews.network",
                                          "https://asianews.network/feed/"),  # unverified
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
    "China Daily Opinion":         _prc("EN", ["https://www.chinadaily.com.cn/rss/opinion_rss.xml",
                                               _gnews("site:chinadaily.com.cn/opinion")], state_media=True),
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


# ─────────────────────────────────────────────────────────────────────────────
# REGISTRY
# ─────────────────────────────────────────────────────────────────────────────

# (region, kind, feeds, window in hours). Order is dedup priority: when the
# same story arrives twice, the earlier group keeps it, so a ministry's own
# release beats the paper that reported it and a regional paper beats a wire.
FEED_GROUPS = [
    ("taiwan", "government", TAIWAN_GOV_FEEDS,   48),
    ("india",  "government", INDIA_GOV_FEEDS,    48),
    ("sea",    "government", SEA_GOV_FEEDS,      48),
    ("taiwan", "press",      TAIWAN_PRESS_FEEDS, 24),
    ("india",  "press",      INDIA_PRESS_FEEDS,  24),
    ("sea",    "press",      SEA_PRESS_FEEDS,    24),
    ("prc",    "government", PRC_GOV_FEEDS,      48),
    ("prc",    "press",      PRC_PRESS_FEEDS,    48),
    ("wire",   "press",      WIRE_FEEDS,         24),
]
EDITORIAL_WINDOW_HOURS = 36

# name -> full spec, with region / kind / window folded in. This is the one
# registry everything else reads.
FEEDS: dict[str, dict] = {}
for _region, _kind, _group, _hours in FEED_GROUPS:
    for _name, _spec in _group.items():
        if _name in FEEDS:
            raise ValueError(f"feed name registered twice: {_name}")
        FEEDS[_name] = {**_spec, "region": _region, "kind": _kind,
                        "hours": EDITORIAL_WINDOW_HOURS if _spec.get("editorial") else _hours}

FEED_META = {n: {k: s[k] for k in ("region", "kind", "country", "lang", "state_linked", "editorial")}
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
# stay as empty stubs so an import elsewhere does not break.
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
    r"|\bcross[\s-]?strait\b|\bccp\b|\bpla\b|\bplan\b(?=\s+(?:navy|ship|vessel|warship))"
    r"|\bmainland\b|\bunited\s+front\b|\btaiwan\s+strait\b|\bmedian\s+line\b|\badiz\b"
    r"|\btaiwan\s+affairs\s+office\b|\bgr[ae]y[\s-]?zone\b"
    r"|\bsouth\s*china\s*sea\b|\bwest\s+philippine\s+sea\b|\beast\s+sea\b|\bnine[\s-]dash\b|\bten[\s-]dash\b"
    r"|\bscarborough\b|\bbajo\s+de\s+masinloc\b|\bsecond\s+thomas\b|\bayungin\b|\bsabina\b|\bescoda\b"
    r"|\bspratly|\bparacel|\bnatuna\b|\bluconia\b"
    r"|\bline\s+of\s+actual\s+control\b|(?-i:\bLAC\b)|\bgalwan\b|\bdoklam\b|\bdepsang\b|\bdemchok\b"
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
        r"|國台辦|陸委會|海基會|海協會|台海|臺海|對岸|陸方|中方|陸資|中資|統戰|共諜|海警|南海|反滲透|九二共識"),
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
DEAD_FEED_RUNS = 5          # consecutive empty runs before a feed is reported dead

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


def _http_get(url: str, ua: str, is_gn: bool):
    """One request. Google News goes through a narrow gate: a feed is now a
    list of candidates, so a single worker may hit a publisher and then Google,
    and the old two-pool split could no longer keep the Google side narrow."""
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
    global _throttled_gnews
    is_gn = _is_gn(url)
    for attempt in range(3):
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
                      government: bool = False) -> bool:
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
    if lang == "EN" and not regional:
        return bool(CHINA_KEYWORDS.search(text))
    if REGIONAL_CHINA_KEYWORDS.search(text):
        return True
    pattern = _LANG_CHINA_TERMS.get(lang)
    return bool(pattern and pattern.search(text))


def _is_lifestyle(entry) -> bool:
    text = f"{entry.get('title', '')} {entry.get('summary', entry.get('description', ''))}"
    return bool(_LIFESTYLE_FILTER.search(text))


def _keep(entry, spec: dict, url: str) -> bool:
    """The one place an entry is admitted or dropped.

    - outside the feed's window: dropped (editorials need a parseable date).
    - a feed that is about China by construction (CHINA_NATIVE_FEEDS): kept.
    - a vernacular Google News search: kept, because the query itself carried
      that language's word for China and the English gate must never delete a
      vernacular item.
    - anything else (a publisher's general RSS in any language, every English
      search): must pass the relevance test in the feed's own language.
    """
    if not _is_recent(entry, hours=spec["hours"], strict=spec["editorial"]):
        return False
    if spec["gate"] == "none":
        return True
    if _is_lifestyle(entry):
        return False
    if spec["lang"] != "EN" and _is_gn(url):
        return True
    return _is_china_related(entry, lang=spec["lang"],
                             regional=spec["region"] != "wire",
                             government=spec["kind"] == "government")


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
    seen_urls: set = set()
    seen_titles: set = set()
    out = []
    for a in articles:
        url = a.get("url") or ""
        tk = _title_key(a.get("title", ""))
        if not url or url in seen_urls:
            continue
        if tk and len(tk) > 25 and tk in seen_titles:
            continue
        seen_urls.add(url)
        if tk:
            seen_titles.add(tk)
        out.append(a)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# PARALLEL FEED FETCHER
# ─────────────────────────────────────────────────────────────────────────────

def _fetch_one(name: str, spec: dict) -> tuple:
    """Try a feed's candidates in order; the first that yields a kept item wins.

    "Returned entries" is not enough to stop on. A publisher's general RSS
    answers every day with thirty headlines and, most days, none about China;
    stopping there would hide the China story the search behind it would have
    found. Feed health still counts the feed as alive whenever any candidate
    answered, so a quiet day is never reported as a dead feed.
    """
    raw_best, raw_route = 0, None
    for idx, url in enumerate(spec["candidates"]):
        entries = _parse_feed(url)
        if not entries:
            continue
        if len(entries) > raw_best:
            raw_best, raw_route = len(entries), idx
        kept = [e for e in entries if _keep(e, spec, url)]
        if kept:
            return name, kept, {"raw": len(entries), "idx": idx, "url": url}
    return name, [], {"raw": raw_best, "idx": raw_route, "url": None}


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
        via_gn = bool(info.get("url") and _is_gn(info["url"]))
        relayed = info.get("url") in _RELAY_URLS
        for entry in kept:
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
            if spec["kind"] == "government":
                if relayed:
                    # A press report of what the ministry said, not its own page.
                    extra["relayed"] = True
                else:
                    extra["government_primary"] = True
            # Google News names the publisher of each result; for a relay or a
            # multi-site search that is the outlet that actually ran the story.
            if via_gn:
                publisher = (entry.get("source") or {}).get("title", "")
                if publisher:
                    extra["publisher"] = publisher.strip()
            article = _entry_to_article(entry, name, lang=lang, extra=extra)
            if spec["region"] == "wire":
                article = _flag_journalist(article)
            articles.append(article)
    return articles


def _feeds_where(pred) -> dict:
    return {n: s for n, s in FEEDS.items() if pred(s)}


def _collect_tier1() -> list:
    """Taiwan, India and Southeast Asia (government, then press), then the wires."""
    articles = _collect_feeds(_feeds_where(lambda s: s["region"] != "prc"))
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
        "usd_cny":       (5.5, 9.0),
        "usd_cnh":       (5.5, 9.0),
        "brent":         (40, 200),
    }

    def _format_value(key, price):
        if key in ("sse_composite", "hang_seng"):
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
        symbol = STOOQ_SYMBOLS[key]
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

def _update_feed_health(health: dict) -> dict:
    """Persist per-feed consecutive-empty counts and report dead feeds.

    A feed returning zero entries is non-fatal by design, which is also why
    nobody notices when it has been returning zero for a month. This ledger
    (feed_health.json, committed by the workflow) turns silent rot into a
    named list in the run log and the README.
    """
    ledger = {}
    try:
        with open(FEED_HEALTH_FILE, "r", encoding="utf-8") as f:
            ledger = json.load(f)
        if not isinstance(ledger, dict):
            ledger = {}
    except (OSError, json.JSONDecodeError):
        ledger = {}

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dead, fallback_used, major_empty = [], [], []
    for source, info in health.items():
        rec = ledger.get(source) or {"empty_runs": 0, "last_ok": None, "last_count": 0}
        if info.get("success"):
            rec["empty_runs"] = 0
            rec["last_ok"] = today
        else:
            rec["empty_runs"] = int(rec.get("empty_runs", 0)) + 1
        rec["last_count"] = int(info.get("articles", 0))
        rec["last_seen"] = today
        if info.get("used_fallback"):
            rec["fallback"] = today
            fallback_used.append(source)
        ledger[source] = rec
        if rec["empty_runs"] >= DEAD_FEED_RUNS:
            dead.append(f"{source} ({rec['empty_runs']} runs)")
        if source in MAJOR_FEEDS and not info.get("success"):
            major_empty.append(source)
    # A feed that was renamed or removed must not linger: only the feeds this
    # run actually attempted (i.e. the current registry) stay in the ledger.
    ledger = {k: v for k, v in ledger.items() if k in health}

    try:
        with open(FEED_HEALTH_FILE, "w", encoding="utf-8") as f:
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
        print(f"  ✖ Dead feeds (≥{DEAD_FEED_RUNS} consecutive empty runs): {', '.join(sorted(dead))}")

    return {
        "feeds_total": len(health),
        "feeds_ok": ok,
        "gnews_throttled": _throttled_gnews,
        "major_empty": sorted(major_empty),
        "fallback_used": sorted(fallback_used),
        "dead": sorted(dead),
    }


if __name__ == "__main__":
    out = collect_all()
    with open("collected.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    total = sum(len(v) for k, v in out.items() if isinstance(v, list))
    print(f"\n💾 Wrote collected.json ({total} articles total)")
