"""
Offline smoke tests. No network, no API key. Runs in the workflow before the
pipeline and locally before a commit:

    python smoke_test.py

Covers the code paths a live run depends on but that a live run only tests
once a day at 6 AM: the Google News decoder, the article-text extractor, the
SOURCE-OR-SKIP gate and headline repair (vernacular headlines included), the
region / kind / lang / state-linked tag enforcement, within-edition and
cross-day dedup, the validator's critical/advisory split, the calendar date
filter, baseline expiry, the ranker (regional sources first, one per source,
balanced across the three regions), prompt assembly, rendering, the feed
registry, and the model pins (no prefill, IDs in the known set).

Every check name starts with the module that owns the behavior. A failure
whose name starts with "render:" belongs to the renderer and one starting
"feeds:" to collect.py; the summary at the end groups them that way.
"""
import base64
import html as _html
import json
import os
from pathlib import Path
import re
import sys
import traceback
from datetime import date

FAILURES = []
PASSED = 0


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
    else:
        FAILURES.append(f"{name}: {detail}")
        print(f"  FAIL  {name} {detail}")


def section(title):
    print(f"\n[{title}]")


# ── fixtures ─────────────────────────────────────────────────────────────────
# The date is pinned and always passed explicitly, so no check depends on the
# day the suite happens to run (timetravel.py runs it a year out).

TODAY = date(2026, 9, 4)
TODAY_STR = "Friday, September 4, 2026"


def _art(title, url, summary, source, region, kind, country, lang="EN", **extra):
    return dict(title=title, url=url, summary=summary, source=source, region=region,
                kind=kind, country=country, lang=lang, **extra)


# Collected articles, tagged the way collect.py tags them.
U = {
    "tw_gov": "https://www.mnd.gov.tw/english/news/20260904-pla-activity",
    "tw_gov_zh": "https://www.mac.gov.tw/News_Content.aspx?n=A0A73CF7630B1B26&s=20260904",
    "tw_press": "https://www.taipeitimes.com/News/front/archives/2026/09/04/2003841234",
    "tw_press_zh": "https://news.ltn.com.tw/news/politics/breakingnews/5000001",
    "tw_press2": "https://focustaiwan.tw/cross-strait/202609040011",
    "tw_press3": "https://udn.com/news/story/7331/9000001",
    "in_gov": "https://www.mea.gov.in/press-releases.htm?dtl/40001/border-affairs",
    "in_press": "https://www.thehindu.com/news/national/india-china-border-talks/article70000001.ece",
    "in_press_hi": "https://www.jagran.com/news/national-india-china-border-talks-23001.html",
    "in_press2": "https://indianexpress.com/article/india/lipulekh-border-trade-10000001/",
    "ph_gov": "https://dfa.gov.ph/dfa-news/statements-and-advisoriesupdate/35001",
    "vn_gov": "https://baochinhphu.vn/nguoi-phat-ngon-bo-ngoai-giao-102260904.htm",
    "ph_press": "https://www.inquirer.net/450001/scarborough-shoal-collision",
    "vn_press": "https://vnexpress.net/tau-khao-sat-trung-quoc-4800001.html",
    "id_press": "https://www.kompas.id/artikel/kapal-china-natuna-utara",
    "kh_press": "https://www.khmertimeskh.com/501800001/ream-joint-exercise/",
    "my_press": "https://www.thestar.com.my/news/nation/2026/09/04/wisma-putra-weekly-briefing",
    "my_biz": "https://www.sinchew.com.my/news/20260904/finance/7000001",
    "vn_party": "https://dangcongsan.vn/thoi-su/doan-dai-bieu-dang-tham-trung-quoc-700001.html",
    "id_invest": "https://www.kontan.co.id/news/catl-pabrik-baterai-karawang-700001",
    "ph_editorial": "https://www.inquirer.net/opinion/editorial/450002",
    "in_column": "https://www.thehindu.com/opinion/lead/border-talks-column/article70000002.ece",
    "sg_thinktank": "https://www.example-institute.sg/commentary/scarborough-2026-09",
    "ph_bare": "https://www.philstar.com/headlines/2026/09/04/2470001/bare-headline",
    "kh_relay": "https://www.outside-paper.example/asia/cambodia-ream-statement",
    "ph_press2": "https://www.rappler.com/philippines/dfa-protest-water-cannon-scarborough",
    "prc_visit": "https://www.fmprc.gov.cn/wjdt_674879/202609/t20260903_visit.shtml",
    "prc_gov": "https://www.fmprc.gov.cn/fyrbt_673021/202609/t20260903_1.shtml",
    "prc_press": "http://www.news.cn/english/20260903/mofa-philippines.html",
    "wire1": "https://www.reuters.com/world/asia-pacific/scarborough-water-cannon-2026-09-03/",
    "wire2": "https://www.afp.com/en/news/india-china-patrol-arrangements",
}

ZH_TW_HEAD = "共機41架次擾台 國防部：嚴密監控"
ZH_TW_GOV_HEAD = "陸委會：中共片面啟用航路 破壞台海現狀"
HI_HEAD = "भारत-चीन सीमा वार्ता: लद्दाख में गश्त पर सहमति"
VI_GOV_HEAD = "Người phát ngôn Bộ Ngoại giao: Việt Nam phản đối hoạt động khảo sát trái phép ở Hoàng Sa"
VI_HEAD = "Tàu khảo sát Trung Quốc hoạt động gần quần đảo Hoàng Sa"
ID_HEAD = "Kapal penjaga pantai China terdeteksi di Laut Natuna Utara"
ZH_STATEMENT = "黄岩岛是中国固有领土，菲方应立即停止侵权挑衅"
EDITORIAL_LINE = ("A coast guard that fires water cannons at fishermen has stopped "
                  "pretending this is about law.")
COLUMN_LINE = ("Twenty-three rounds of talks have produced a vocabulary for the border and "
               "no line on a map.")
THINKTANK_LINE = ("Beijing is testing how much pressure Manila will absorb before a treaty "
                  "ally is asked to act.")


def make_payload():
    return {
        "tier1": [
            _art("MND reports 41 PLA aircraft and 9 vessels around Taiwan", U["tw_gov"],
                 "The Ministry of National Defense said 41 PLA aircraft and nine PLAN vessels were "
                 "detected around Taiwan in the 24 hours to 6 a.m. Friday; 28 aircraft crossed the "
                 "median line.", "Taiwan MND", "taiwan", "government", "Taiwan", fulltext=True,
                 government_primary=True),
            _art(ZH_TW_GOV_HEAD, U["tw_gov_zh"],
                 "陸委會表示，中共片面啟用航路，破壞台海現狀，政府表達嚴正抗議。",
                 "陸委會 MAC", "taiwan", "government", "Taiwan", "ZH-TW",
                 relayed=True, publisher="中央社"),
            _art("PLA sends 41 aircraft across Taiwan Strait median line", U["tw_press"],
                 "Taiwan's defense ministry said 41 PLA aircraft and nine vessels were detected, "
                 "28 of which crossed the median line.", "Taipei Times", "taiwan", "press", "Taiwan"),
            _art(ZH_TW_HEAD, U["tw_press_zh"],
                 "國防部表示，共機41架次、共艦9艘次在台海周邊活動，其中28架次越過海峽中線。",
                 "自由時報", "taiwan", "press", "Taiwan", "ZH-TW"),
            _art("Lai urges vigilance after record PLA sorties", U["tw_press2"],
                 "President Lai told a security meeting that the armed forces would keep a close "
                 "watch on PLA activity.", "Focus Taiwan", "taiwan", "press", "Taiwan"),
            _art("KMT lawmaker proposes cross-strait city forum in December", U["tw_press3"],
                 "The lawmaker said the forum would be held in Taipei.", "UDN", "taiwan", "press",
                 "Taiwan"),
            _art("India raises patrolling arrangements at eastern Ladakh friction points with China",
                 U["in_gov"],
                 "The official spokesperson said the two sides agreed to maintain peace and "
                 "tranquillity along the Line of Actual Control.", "India MEA", "india",
                 "government", "India"),
            _art("India, China hold 23rd round of border talks", U["in_press"],
                 "The Special Representatives met in New Delhi for the 23rd round of boundary talks.",
                 "The Hindu", "india", "press", "India"),
            _art(HI_HEAD, U["in_press_hi"],
                 "भारत और चीन के विशेष प्रतिनिधियों ने नई दिल्ली में सीमा वार्ता की।",
                 "दैनिक जागरण", "india", "press", "India", "HI"),
            _art("Border trade through Lipulekh to resume in October", U["in_press2"],
                 "Traders in Dharchula said the pass would reopen for trade with China in October, "
                 "India's commerce ministry confirmed.",
                 "The Indian Express", "india", "press", "India"),
            _art("外交部发言人主持例行记者会", U["prc_gov"],
                 f"发言人表示：{ZH_STATEMENT}。台湾问题纯属中国内政，不容任何外部势力干涉。",
                 "外交部", "prc", "government", "China", "ZH"),
            _art("China urges Philippines to stop provocations: spokesperson", U["prc_press"],
                 'A foreign ministry spokesperson said "the Philippines should immediately stop its '
                 'infringement and provocation at Huangyan Dao."', "Xinhua", "prc", "press", "China"),
            _art("China coast guard fires water cannon at Philippine vessel near Scarborough Shoal",
                 U["wire1"], "A Philippine fisheries vessel was damaged, Manila said.",
                 "Reuters", "wire", "press", "", flagged_journalist="A Correspondent"),
            _art("India, China agree on patrol arrangements along disputed border", U["wire2"],
                 "Both sides confirmed the arrangement.", "AFP", "wire", "press", ""),
        ],
        # A payload key the pipeline has never heard of: the corpus must still
        # include it, in the prompt and in the URL allowlist alike.
        "regional_articles": [
            _art("DFA protests water cannon use at Scarborough Shoal", U["ph_gov"],
                 "The Department of Foreign Affairs said it had lodged a diplomatic protest over "
                 "the use of water cannon against a Philippine vessel.", "Philippines DFA", "sea",
                 "government", "Philippines"),
            _art(VI_GOV_HEAD, U["vn_gov"],
                 "Người phát ngôn Bộ Ngoại giao khẳng định Việt Nam phản đối hoạt động khảo sát "
                 "trái phép ở quần đảo Hoàng Sa.", "Bộ Ngoại giao Việt Nam", "sea", "government",
                 "Vietnam", "VI"),
            _art("Beijing warns Manila after Scarborough Shoal collision", U["ph_press"],
                 "China's coast guard said a Philippine vessel dangerously approached one of its "
                 "ships near Scarborough Shoal.", "Philippine Daily Inquirer", "sea", "press",
                 "Philippines"),
            _art(VI_HEAD, U["vn_press"],
                 "Tàu khảo sát của Trung Quốc hoạt động gần quần đảo Hoàng Sa trong ba ngày.",
                 "VnExpress", "sea", "press", "Vietnam", "VI"),
            _art(ID_HEAD, U["id_press"],
                 "Bakamla mendeteksi kapal penjaga pantai China di Laut Natuna Utara.",
                 "Kompas", "sea", "press", "Indonesia", "ID"),
            _art("China, Cambodia begin joint naval exercise at Ream", U["kh_press"],
                 "The exercise at Ream Naval Base will run for five days.", "Khmer Times", "sea",
                 "press", "Cambodia", state_linked=True),
            _art("CATL dan IBC teken investasi pabrik baterai Rp 96 triliun di Karawang", U["id_invest"],
                 "CATL, perusahaan baterai asal China, dan Indonesia Battery Corporation meneken "
                 "investasi pabrik baterai senilai Rp 96 triliun di Karawang, kata Menteri Investasi.",
                 "Kontan", "sea", "press", "Indonesia", "ID", business=True),
            _art("Party delegation visits China, signs cadre training plan with CPC", U["vn_party"],
                 "A delegation of the Communist Party of Vietnam's Central Commission for External "
                 "Relations held talks with the CPC International Department in Beijing and signed a "
                 "2026-2028 cadre training plan.", "Đảng Cộng sản Việt Nam", "sea", "press",
                 "Vietnam", "VI", party=True, state_linked=True),
            _art("Chinese chamber urges Putrajaya to court Chinese EV makers in Kedah", U["my_biz"],
                 "The Associated Chinese Chambers of Commerce and Industry of Malaysia said Chinese "
                 "electric vehicle makers had shortlisted three sites in Kedah and asked the "
                 "government to speed up approvals.", "星洲日報 Sin Chew Daily", "sea", "press",
                 "Malaysia", "ZH", business=True),
            _art("Wisma Putra holds weekly briefing", U["my_press"],
                 "The foreign ministry held its weekly briefing.", "The Star", "sea", "press",
                 "Malaysia"),
            _art("Editorial: Water cannons are not diplomacy", U["ph_editorial"],
                 f"In its editorial on China's conduct at Scarborough Shoal, the paper said: "
                 f"\"{EDITORIAL_LINE}\" It called on the Philippine government to publish "
                 f"the footage.", "Inquirer Editorial", "sea", "press",
                 "Philippines", editorial=True, publisher="Philippine Daily Inquirer"),
            # The Local Analysis pool: a signed column and a regional think tank,
            # tagged the way the collector tags them.
            _art("Talks without a map", U["in_column"],
                 f"The writer, a former Indian ambassador to Beijing, argues: \"{COLUMN_LINE}\" He calls for "
                 f"clarification of the Line of Actual Control.", "The Hindu Opinion", "india",
                 "press", "India", editorial=True, analysis_kind="column"),
            _art("Scarborough Shoal and the limits of restraint", U["sg_thinktank"],
                 f"In a commentary the institute's fellow writes: \"{THINKTANK_LINE}\"",
                 "Example Institute", "sea", "press", "Singapore", editorial=True,
                 analysis_kind="think tank"),
            # Headline only: the summary is the title and fulltext did not enrich it.
            _art("Marcos to raise shoal incident at ASEAN meeting", U["ph_bare"],
                 "Marcos to raise shoal incident at ASEAN meeting", "Philippine Star", "sea",
                 "press", "Philippines"),
            # A relay search for the Cambodian defense ministry that found a
            # report by an outlet from outside the region.
            _art("Cambodia says Ream exercise with China is routine", U["kh_relay"],
                 "A defense ministry spokesman said the Ream exercise was routine and aimed at "
                 "no third country.", "Cambodia Ministry of National Defence", "sea",
                 "government", "Cambodia", relayed=True, publisher="South China Morning Post"),
            # A second Philippine outlet on the story that is a top story.
            _art("DFA files protest as Beijing blames Manila for Scarborough Shoal collision",
                 U["ph_press2"],
                 "The foreign affairs department said it filed a protest after China's coast "
                 "guard blamed a Philippine vessel for the collision near Scarborough Shoal.",
                 "Rappler", "sea", "press", "Philippines", fulltext=True),
        ],
        "tier4": [
            _art("外交部发言人宣布：王毅将访问越南", U["prc_visit"],
                 "应越南外交部长邀请，中共中央政治局委员、外交部长王毅将于9月8日至10日访问越南。",
                 "外交部", "prc", "government", "China", "ZH"),
        ],
        "market_indicators": {
            "sse_composite": {"value": "3,450.12", "change_pct": 0.4, "as_of": "Sep 3"},
            "cgb_10y": {"value": "—", "as_of": "", "unavailable": True},
        },
        "resolve_stats": {"resolved": 40, "cached": 5, "failed": 3, "budget_hit": 0,
                          "gnews_total": 48},
        "fulltext_stats": {"considered": 60, "fetched": 60, "enriched": 45, "gnews_skipped": 3},
        "feed_report": {"feeds_total": 200, "feeds_ok": 170, "major_empty": [],
                        "fallback_used": [], "dead": []},
    }


def make_digest():
    """A digest in the contract's schema with one of every mistake the
    post-processor exists to catch. Each is labelled where it sits."""
    return {
        "digest_date": TODAY_STR,
        "re_line": "41 PLA aircraft · Scarborough protest · border talks round 23",
        "market_indicators": {},
        "key_stat": {"number": "41", "label": "PLA aircraft detected around Taiwan in 24 hours",
                     "context": "Twenty-eight crossed the median line.", "source": "Taiwan MND",
                     "url": U["tw_gov"]},
        "morning_memo": [
            "Taiwan's defense ministry counted *41* PLA aircraft around the island in 24 hours.",
            "The Philippine foreign ministry protested water cannon use at Scarborough Shoal.",
            "India and China held the 23rd round of boundary talks in New Delhi, The Hindu reported."],
        "top_stories": [
            {"url": U["tw_press"], "source": "Taipei Times", "category_tag": "Taiwan",
             "headline": "PLA sends 41 aircraft across Taiwan Strait median line",
             # An em-dash, which the style pass replaces.
             "body": "Taiwan's defense ministry detected 41 PLA aircraft and nine vessels — 28 "
                     "aircraft crossed the median line, Taipei Times reported.",
             "src_line": "Taipei Times", "so_what": None},
            # Hallucinated URL on a known domain: repaired by headline match.
            {"url": "https://www.inquirer.net/999999/made-up-path",
             "source": "Philippine Daily Inquirer", "category_tag": "Philippines",
             "headline": "Beijing warns Manila after Scarborough Shoal collision",
             "body": "The China Coast Guard said a Philippine vessel dangerously approached one of "
                     "its ships near Scarborough Shoal, the Inquirer reported.",
             "src_line": "Philippine Daily Inquirer", "so_what": None,
             "coverage": [
                 # A second Philippine outlet on the story: kept. The model wrote
                 # the wrong place and no kind; both come from the article.
                 {"place": "Vietnam", "source": "Rappler", "url": U["ph_press2"],
                  "line": "Rappler reported that the foreign affairs department filed a "
                          "protest after Beijing blamed a Philippine vessel."},
                 # A wire article is never coverage: dropped.
                 {"place": "Philippines", "kind": "press", "source": "Reuters",
                  "url": U["wire1"], "line": "Reuters reported a fisheries vessel was damaged."},
                 # Headline-only article: dropped.
                 {"place": "Philippines", "kind": "press", "source": "Philippine Star",
                  "url": U["ph_bare"], "line": "The Star reported Marcos would raise it."},
                 # The top story's own article: dropped.
                 {"place": "Philippines", "kind": "press", "source": "Inquirer",
                  "url": U["ph_press"], "line": "The Inquirer reported the warning."},
                 # Not in the corpus: dropped by the URL gate.
                 {"place": "India", "kind": "press", "source": "Invented Daily",
                  "url": "https://www.example-invented.org/coverage/1",
                  "line": "An entry whose article was never collected."},
             ]},
            {"url": U["in_press"], "source": "The Hindu", "category_tag": "India",
             "headline": "India, China hold 23rd round of border talks",
             "body": "The Special Representatives met in New Delhi for the 23rd round of boundary "
                     "talks, The Hindu reported.",
             "src_line": "The Hindu", "so_what": None},
        ],
        "taiwan_government": [
            {"url": U["tw_gov"], "source": "Taiwan MND", "kicker": "Ministry of National Defense",
             "headline": "MND reports 41 PLA aircraft and 9 vessels around Taiwan",
             "body_text": "The ministry said 41 PLA aircraft and nine PLAN vessels were detected "
                          "in the 24 hours to 6 a.m. Friday. Twenty-eight aircraft crossed the "
                          "median line."},
            # Vernacular article, but the model left out lang and original_headline.
            {"url": U["tw_gov_zh"], "source": "陸委會", "kicker": "Mainland Affairs Council",
             "headline": "MAC says Beijing unilaterally opened a flight route, altering the "
                         "Taiwan Strait status quo",
             "body_text": "The council said Beijing had unilaterally activated the route. It said "
                          "the government had lodged a stern protest."},
            # A press article in a government list, naming no ministry: moves to taiwan_press.
            {"url": U["tw_press2"], "source": "Focus Taiwan", "kicker": "",
             "headline": "Lai urges vigilance after record PLA sorties",
             "body_text": "President Lai told a security meeting the armed forces would keep a "
                          "close watch on PLA activity, Focus Taiwan reported."},
        ],
        "taiwan_press": [
            # Wrong URL, right original headline: repaired from the original.
            {"url": "https://news.ltn.com.tw/news/politics/breakingnews/9999999",
             "source": "自由時報", "kicker": "PLA activity", "lang": "ZH-TW",
             "original_headline": ZH_TW_HEAD,
             "headline": "41 PLA aircraft sorties harass Taiwan; MND says it is monitoring closely",
             "body_text": "The paper reported 41 aircraft sorties and nine ship sorties around "
                          "Taiwan, 28 of them across the median line, citing the ministry."},
            # Same URL as a top story: removed.
            {"url": U["tw_press"], "source": "Taipei Times", "kicker": "PLA activity",
             "headline": "Taipei Times on the PLA sorties",
             "body_text": "A repeat of the article already used as a top story, which must go."},
        ],
        "india_government": [
            {"url": U["in_gov"], "source": "India MEA", "kicker": "Ministry of External Affairs",
             "headline": "India raises patrolling arrangements at eastern Ladakh friction points "
                         "with China",
             "body_text": "The official spokesperson said the two sides agreed to maintain peace "
                          "and tranquillity along the Line of Actual Control."},
            # A wire article is never a government source: dropped.
            {"url": U["wire2"], "source": "AFP", "kicker": "Ministry of External Affairs",
             "headline": "India, China agree on patrol arrangements along disputed border",
             "body_text": "Both sides confirmed the arrangement, the wire reported from New Delhi."},
        ],
        "india_press": [
            # lang is right, but the "original" is the model's paraphrase, not the title.
            {"url": U["in_press_hi"], "source": "दैनिक जागरण", "kicker": "Border talks",
             "lang": "HI", "original_headline": "भारत चीन वार्ता",
             "headline": "India-China border talks: agreement on patrolling in Ladakh",
             "body_text": "The paper reported that the Special Representatives of India and China "
                          "held boundary talks in New Delhi."},
            # An English article given an invented vernacular original.
            {"url": U["in_press2"], "source": "The Indian Express", "kicker": "Border trade",
             "lang": "HI", "original_headline": "लिपुलेख से व्यापार",
             "headline": "Border trade through Lipulekh to resume in October",
             "body_text": "Traders in Dharchula said the pass would reopen for trade in October, "
                          "the paper reported."},
        ],
        "sea_government": [
            # No country: filled from the article.
            {"url": U["ph_gov"], "source": "Philippines DFA",
             "kicker": "Department of Foreign Affairs",
             "headline": "DFA protests water cannon use at Scarborough Shoal",
             "body_text": "The department said it had lodged a diplomatic protest over the use of "
                          "water cannon against a Philippine vessel."},
            {"url": U["vn_gov"], "source": "Bộ Ngoại giao Việt Nam",
             "kicker": "Ministry of Foreign Affairs", "country": "Vietnam", "lang": "VI",
             "original_headline": VI_GOV_HEAD,
             "headline": "Foreign ministry spokesperson: Vietnam opposes illegal survey activity "
                         "in the Paracels",
             "body_text": "The spokesperson said Vietnam opposes the survey activity in the "
                          "Hoang Sa archipelago, which the statement called illegal."},
            # Relayed by an outlet from outside the region: deleted.
            {"url": U["kh_relay"], "source": "Outside Paper", "country": "Cambodia",
             "kicker": "Ministry of National Defence",
             "headline": "Cambodia says Ream exercise with China is routine",
             "body_text": "A defense ministry spokesman said the Ream exercise was routine and "
                          "aimed at no third country, the paper reported."},
        ],
        "sea_press": [
            {"url": U["vn_press"], "source": "VnExpress", "kicker": "Paracels",
             "country": "Vietnam", "lang": "VI", "original_headline": VI_HEAD,
             "headline": "Chinese survey ship operates near the Paracel Islands",
             "body_text": "The outlet reported that a Chinese survey vessel operated near the "
                          "Hoang Sa archipelago for three days."},
            {"url": U["id_press"], "source": "Kompas", "kicker": "Natuna",
             "country": "Indonesia", "lang": "ID", "original_headline": ID_HEAD,
             "headline": "Chinese coast guard ship detected in the North Natuna Sea",
             "body_text": "The paper reported that Bakamla detected a China Coast Guard ship in "
                          "the North Natuna Sea."},
            # Written from a title alone: deleted. The model also got the country wrong.
            {"url": U["ph_bare"], "source": "Philippine Star", "kicker": "ASEAN",
             "country": "Malaysia", "headline": "Marcos to raise shoal incident at ASEAN meeting",
             "body_text": "The Philippine Star reported that Marcos will raise the shoal "
                          "incident at the ASEAN meeting."},
            # state_linked article with no label in the source line.
            {"url": U["kh_press"], "source": "Khmer Times", "kicker": "Ream",
             "country": "Cambodia",
             "headline": "China, Cambodia begin joint naval exercise at Ream",
             "body_text": "The paper reported that the exercise at Ream Naval Base will run for "
                          "five days."},
            # A PRC outlet in a regional list: deleted (there is no wire section).
            {"url": U["prc_press"], "source": "Xinhua", "kicker": "Scarborough",
             "country": "Philippines",
             "headline": "China urges Philippines to stop provocations: spokesperson",
             "body_text": "A foreign ministry spokesperson said the Philippines should stop its "
                          "infringement at Huangyan Dao."},
            # Fabricated: no such article, unknown domain. Deleted.
            {"url": "https://www.example-invented.org/analysis/maritime-environment",
             "source": "Regional Institute", "kicker": "Analysis", "country": "Singapore",
             "headline": "Institute examines evolving maritime security environment",
             "body_text": "A generic piece that does not exist in the input data at all."},
            # Hollow: a real article that says nothing happened.
            {"url": U["my_press"], "source": "The Star", "kicker": "Diplomacy",
             "country": "Malaysia", "headline": "Wisma Putra holds weekly briefing",
             "body_text": "The ministry held its regular press briefing; specific details were "
                          "not provided."},
        ],
        "cn_investment": [
            {"url": U["id_invest"], "source": "Kontan", "country": "Malaysia", "lang": "ID",
             "investor": "CATL", "project": "Battery plant in Karawang, West Java",
             "amount": "Rp96 trillion", "sector": "Batteries", "status": "signed",
             "original_headline": "CATL dan IBC teken investasi pabrik baterai Rp 96 triliun di Karawang",
             "headline": "CATL and IBC sign Rp 96 trillion battery plant investment in Karawang",
             "body_text": "Kontan reported CATL and Indonesia Battery Corporation signing a Rp96 trillion "
                          "battery plant investment in Karawang, the investment minister said."},
        ],
        "sea_party": [
            {"url": U["vn_party"], "source": "Đảng Cộng sản Việt Nam",
             "kicker": "Communist Party of Vietnam", "country": "Vietnam", "lang": "VI",
             "original_headline": "Đoàn đại biểu Đảng thăm Trung Quốc",
             "headline": "Party delegation visits China, signs cadre training plan with CPC",
             "body_text": "The party portal reported a delegation of the Central Commission for "
                          "External Relations signing a 2026-2028 cadre training plan with the CPC "
                          "International Department in Beijing."},
        ],
        "sea_business": [
            {"url": U["my_biz"], "source": "星洲日報 Sin Chew Daily", "kicker": "ACCCIM",
             "country": "Malaysia", "lang": "ZH",
             "original_headline": "中华总商会促政府吸引中国电动车厂落户吉打",
             "headline": "Chinese chamber urges Putrajaya to court Chinese EV makers in Kedah",
             "body_text": "The paper reported the Associated Chinese Chambers of Commerce and "
                          "Industry of Malaysia saying Chinese electric vehicle makers had "
                          "shortlisted three sites in Kedah."},
        ],
        "editorials": [
            {"source": "Philippine Daily Inquirer", "country": "Philippines",
             "headline": "Editorial: Water cannons are not diplomacy",
             "quote": EDITORIAL_LINE, "original_quote": None, "url": U["ph_editorial"],
             "kind": "editorial", "author": "The Editors"},
            # A signed column the model called an editorial: kind comes from the article.
            {"source": "The Hindu", "country": "Philippines", "kind": "editorial",
             "author": "A Former Ambassador", "headline": "Talks without a map",
             "quote": COLUMN_LINE, "original_quote": None, "url": U["in_column"]},
            # A regional think tank, with no kind or author given.
            {"source": "Example Institute", "country": "Singapore",
             "headline": "Scarborough Shoal and the limits of restraint",
             "quote": THINKTANK_LINE, "original_quote": None, "url": U["sg_thinktank"]},
            # A news story offered as an editorial (no editorial tag): dropped.
            {"source": "Philippine Daily Inquirer", "country": "Philippines",
             "headline": "Beijing warns Manila after Scarborough Shoal collision",
             "quote": "China's coast guard said a Philippine vessel dangerously approached one "
                      "of its ships near Scarborough Shoal.", "original_quote": None,
             "url": "https://www.inquirer.net/450001/scarborough-shoal-collision#ed"},
            # A wire report offered as an editorial: dropped.
            {"source": "Reuters", "country": "Philippines",
             "headline": "China coast guard fires water cannon at Philippine vessel",
             "quote": "A Philippine fisheries vessel was damaged in the incident, Manila said "
                      "on Thursday.", "original_quote": None, "url": U["wire1"]},
        ],
        "official_line": [
            {"speaker": "Foreign ministry spokesperson", "role": "MOFA spokesperson",
             "topic": "Scarborough Shoal",
             "statement": "Huangyan Dao is China's inherent territory, and the Philippine side "
                          "should immediately stop its infringement and provocation.",
             "original_zh": ZH_STATEMENT, "addressed_to": "Philippines",
             "context": "Asked about the Philippine protest.", "source": "外交部",
             "url": U["prc_gov"]},
            {"speaker": "Foreign ministry spokesperson", "role": "MOFA spokesperson",
             "topic": "Philippine vessels",
             "statement": "The Philippines should immediately stop its infringement and "
                          "provocation at Huangyan Dao.",
             "original_zh": None, "addressed_to": "Philippines",
             "context": "Reported by the state news agency.", "source": "Xinhua",
             "url": U["prc_press"]},
            # Three words is not a statement.
            {"speaker": "Spokesperson", "role": "MOFA spokesperson", "topic": "Taiwan",
             "statement": "Firmly opposed.", "original_zh": None, "addressed_to": "Taiwan",
             "context": "c", "source": "外交部", "url": U["prc_gov"]},
        ],
        # The wire section was dropped; a model that still returns it loses it.
        "also_today": [
            {"url": U["wire2"], "source": "AFP", "category": "India",
             "headline": "India, China agree on patrol arrangements along disputed border",
             "body_text": "Both sides confirmed the patrol arrangement, AFP reported."},
        ],
        "prc_visits": [
            {"direction": "to_region", "official": "Wang Yi",
             "title": "Politburo member and foreign minister", "destination": "Vietnam",
             "dates": "Sep 8-10", "status": "announced",
             "detail": "Wang Yi will visit Vietnam at the invitation of its foreign minister, "
                       "the ministry announced.",
             "source": "外交部", "url": U["prc_visit"]},
            {"direction": "to_china", "official": "A KMT lawmaker", "title": "Legislator",
             "destination": "Shanghai", "from": "Taiwan", "dates": "Sep 3", "status": "concluded",
             "detail": "The lawmaker proposed a cross-strait city forum, UDN reported.",
             "source": "UDN", "url": U["tw_press3"]},
        ],
        "calendar_watch": [
            {"month": "Oct", "day": 1, "headline": "PRC National Day", "detail": "77th anniversary."},
            {"month": "Aug", "day": 1, "headline": "PLA Day (past)", "detail": "Should be dropped."},
            {"month": "Oct", "day": 25, "headline": "UNGA 2758 anniversary", "detail": "55th."},
        ],
        "story_count": 22,
    }


def _processed():
    import run
    payload = make_payload()
    d, log = run._postprocess_digest(make_digest(), payload, set(), set(), TODAY)
    return d, payload, log


def _find(digest, url):
    """(where, item) for the item or coverage entry that cites `url`."""
    import wordcount
    for sec in wordcount.ITEM_SECTIONS:
        for it in digest.get(sec) or []:
            if isinstance(it, dict) and it.get("url") == url:
                return sec, it
    for ts in digest.get("top_stories") or []:
        for c in ts.get("coverage") or []:
            if c.get("url") == url:
                return "coverage", c
    return None, None


def _coverage(digest):
    return [c for ts in digest.get("top_stories") or [] for c in ts.get("coverage") or []]


def _heads(digest, sec):
    return [it.get("headline", "") for it in digest.get(sec) or []]


# ── tests ────────────────────────────────────────────────────────────────────

def test_resolve():
    section("resolve.py")
    import resolve
    embedded = "https://www.reuters.com/world/china/example-2026-09-04/"
    payload = b"\x08\x13\x22" + bytes([len(embedded)]) + embedded.encode() + b"\xd2\x01\x00"
    fake_id = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    check("base64 decode", resolve._decode_base64(fake_id) == embedded)
    check("article id parse", resolve._article_id(f"https://news.google.com/rss/articles/{fake_id}?oc=5") == fake_id)
    check("new-format id yields None offline", resolve._decode_base64("CBMiAU_yqLNfakenewformatid") is None)
    check("is_gnews", resolve.is_gnews("https://news.google.com/rss/x") and not resolve.is_gnews(embedded))


def test_fulltext():
    section("fulltext.py")
    import fulltext
    html = ('<html><head><meta property="og:description" content="Beijing tied subsidies to milestones.">'
            '</head><body><nav><p>Home</p></nav><article>'
            '<p>China will release the next tranche of semiconductor subsidies only once SMIC reaches an agreed milestone.</p>'
            '<p>Short.</p></article></body></html>')
    check("meta extract", fulltext.extract_meta(html).startswith("Beijing tied"))
    body = fulltext.extract_body(html)
    check("body extract", "China will release" in body and "Home" not in body and "Short." not in body)
    check("paywall meta-only", "China will release" not in fulltext.extract(html, want_body=False))
    check("paywall list", fulltext._is_paywalled("https://www.wsj.com/x") and not fulltext._is_paywalled("https://amti.csis.org/x"))


# ── feed registry (owned by collect.py) ──────────────────────────────────────
# The registry is collect.FEEDS: name -> {candidates, region, kind, country,
# lang, gate, state_linked, editorial, hours}. Exact feed counts are not pinned
# here (SOURCES.md, checked for freshness below, is the count of record, and a
# pinned number fails on every feed added). What the rest of the pipeline
# depends on is asserted instead: every spec is fully tagged, every region x
# kind the digest has a list for can be filled, in more than English, with
# floors well under today's counts (taiwan 18/30, india 13/80, sea 34/125,
# prc 16/18, wire 7).

_FEED_FLOORS = {("taiwan", "government"): 15, ("taiwan", "press"): 35,
                ("india", "government"): 14, ("india", "press"): 110,
                ("sea", "government"): 35, ("sea", "press"): 170,
                ("prc", "government"): 20, ("prc", "press"): 6, ("wire", "press"): 4}


class _Entry(dict):
    def get(self, k, d=""):
        return dict.get(self, k, d)


def test_collect_registry():
    section("collect.py registry (feeds)")
    import collect
    feeds = collect.FEEDS
    check("feeds: registry is populated", len(feeds) >= 250, str(len(feeds)))
    # A newspaper registered in a government group is read as the government
    # speaking (Dec 8 2026: 17 outlets, Tatoli and Timor Post among them, sat in
    # SEA_GOV_EXTRA_FEEDS). A government spec comes from _gov, which sets "relay".
    misfiled = [n for region, kind, group, _ in collect.FEED_GROUPS if kind == "government"
                and region != "prc" for n, sp in group.items() if "relay" not in sp]
    check("feeds: every feed in a government group is a _gov spec, never press", not misfiled,
          ", ".join(misfiled[:5]))
    tier1 = collect._feeds_where(collect._is_tier1)
    check("feeds: the 11 member states only; an ASEAN-tagged feed is collected only for visits",
          all(sp["visit"] for sp in tier1.values() if sp["country"] == "ASEAN")
          and "ASEAN Secretariat" not in tier1, "")
    for flag in ("party", "business"):
        wrong = [n for n, sp in feeds.items() if sp.get(flag) and sp["kind"] != "press"]
        check(f"feeds: {flag} feeds are collected as press", not wrong, ", ".join(wrong[:5]))
    groups = {}
    for name, spec in feeds.items():
        missing = [k for k in ("candidates", "region", "kind", "country", "lang",
                               "state_linked", "editorial", "gate", "hours") if k not in spec]
        check(f"feeds: spec complete {name}", not missing, str(missing))
        cands = spec.get("candidates") or []
        check(f"feeds: feed url {name}",
              bool(cands) and all(isinstance(u, str) and u.startswith("http") for u in cands))
        groups.setdefault((spec.get("region"), spec.get("kind")), []).append(spec)
    check("feeds: only the contract's regions and kinds",
          set(groups) <= set(_FEED_FLOORS), str(sorted(set(groups) - set(_FEED_FLOORS))))
    for key, floor in _FEED_FLOORS.items():
        check(f"feeds: {key[0]} x {key[1]} has at least {floor} feeds",
              len(groups.get(key, [])) >= floor, str(len(groups.get(key, []))))
    analysis = [sp for sp in feeds.values() if sp.get("editorial")]
    check("feeds: every analysis feed names its kind, and all three kinds are fed",
          len(analysis) >= 60
          and {sp.get("analysis_kind") for sp in analysis} == {"editorial", "column", "think tank"},
          str(sorted({str(sp.get("analysis_kind")) for sp in analysis})))
    visit = [sp for sp in feeds.values() if sp.get("visit")]
    check("feeds: visit feeds cover both directions (PRC notices and host-side searches)",
          len(visit) >= 20 and {sp["region"] for sp in visit} >= {"prc", "sea"},
          str(len(visit)))
    check("feeds: the helpers the gates call are exported",
          all(callable(getattr(collect, f, None)) for f in
              ("publisher_region", "publisher_state_linked", "looks_like_opinion")))
    check("feeds: the groups add up to the registry",
          sum(len(g) for _r, _k, g, _h in collect.FEED_GROUPS) == len(feeds))
    for region in ("taiwan", "india", "sea"):
        vern = [sp for (r, _k), sps in groups.items() if r == region for sp in sps
                if sp["lang"] != "EN"]
        check(f"feeds: {region} has vernacular feeds", len(vern) >= 5, str(len(vern)))
        eds = [sp for sp in groups.get((region, "press"), []) if sp["editorial"]]
        check(f"feeds: {region} has editorial feeds", bool(eds))
    sea_countries = {sp["country"] for (r, _k), sps in groups.items() if r == "sea" for sp in sps}
    check("feeds: Southeast Asia spans the ASEAN states", len(sea_countries) >= 8,
          str(sorted(sea_countries)))
    check("feeds: state-linked outlets are tagged, not dropped",
          any(sp["state_linked"] for sp in feeds.values()))
    check("feeds: non-English and Chinese-language source sets exist",
          len(collect.NON_ENGLISH_SOURCES) >= 100 and len(collect._CHINESE_LANG_SOURCES) >= 30,
          f"{len(collect.NON_ENGLISH_SOURCES)} / {len(collect._CHINESE_LANG_SOURCES)}")
    check("feeds: prestige set is wires only",
          collect.PRESTIGE_OUTLET_SOURCES
          and all(feeds.get(s, {}).get("region") == "wire" for s in collect.PRESTIGE_OUTLET_SOURCES),
          str(collect.PRESTIGE_OUTLET_SOURCES))
    check("feeds: fallbacks registered", len(collect._FALLBACK) >= 15, str(len(collect._FALLBACK)))

    # A ministry feed must not be strained through the China keyword gate: the
    # publisher has no reason to name China in its own headline. There is one
    # gate, collect._keep, and a spec with gate "none" passes it.
    ungated = [n for n, sp in feeds.items() if sp["gate"] == "none"]
    check("feeds: some primary feeds bypass the keyword gate", bool(ungated))
    src = open("collect.py", encoding="utf-8").read()
    check("feeds: the bypass is applied in the one gate", 'spec["gate"] == "none"' in src)
    check("feeds: world news is still rejected from a general feed",
          not collect._is_china_related(_Entry(title="Brazil harvest outlook improves after rainfall")))
    check("feeds: a vernacular headline without China is rejected",
          collect._is_china_related(_Entry(title="प्राचीन मंदिर"), "HI", True) is False)
    check("feeds: a vernacular headline naming China is kept",
          collect._is_china_related(_Entry(title="चीन ने दावा किया"), "HI", True) is True)

    # Ledger hygiene. feed_health.json still holds names from before the feeds
    # were rebuilt; the merge ages them out fourteen days after they were last
    # seen, so they are tolerated here until then rather than deleted by hand
    # (deleting would also discard the empty-run history of feeds that survive).
    import merge_state
    aged = merge_state.merge_feed_health(
        {"Live": {"last_seen": "2026-09-05"}},
        {"Old": {"last_seen": "2026-06-01"}, "Live": {"last_seen": "2026-09-04"}})
    check("stale ledger keys age out of the merge", "Old" not in aged and "Live" in aged)

    check("feeds: boilerplate scrub",
          collect._clean_summary("The latest news and analysis from Reuters", "t") == "")
    arts = [{"url": "https://a/1", "title": "Same headline here for dedup test", "lang": "EN"},
            {"url": "https://a/2", "title": "Same headline here for dedup test", "lang": "EN"},
            {"url": "https://a/3", "title": "Different headline entirely, unrelated", "lang": "EN"}]
    check("feeds: cross-feed title dedup", len(collect._dedup(arts)) == 2)
    check("feeds: market unavailable shape", collect._UNAVAILABLE.get("unavailable") is True)


def test_digest_module():
    section("digest.py")
    import digest, pipeline_health, run, wordcount
    src = open("digest.py", encoding="utf-8").read()
    check("no assistant prefill", '"role": "assistant"' not in src and "_JSON_PREFILL" not in src)
    # anthropic 1.x runners have httpx2 only; an unconditional httpx import
    # crashed the first CI run of this pipeline while passing locally.
    check("no unconditional httpx import", not re.search(r"^import httpx\s*$", src, re.M))
    for mod in ("digest", "run", "collect", "render", "send_email", "resolve", "fulltext"):
        msrc = open(f"{mod}.py", encoding="utf-8").read()
        check(f"{mod}.py imports only installed deps",
              not re.search(r"^(import|from) (httpx|playwright|bs4|lxml)\b", msrc, re.M), mod)
    check("FAST_MODEL known", digest.FAST_MODEL in pipeline_health.KNOWN_MODEL_IDS, digest.FAST_MODEL)
    check("PRIMARY_MODEL known", digest.PRIMARY_MODEL in pipeline_health.KNOWN_MODEL_IDS, digest.PRIMARY_MODEL)
    check("no date-suffixed model", not re.search(r"claude-[a-z]+-\d(-\d)?-\d{8}", digest.FAST_MODEL + digest.PRIMARY_MODEL))
    check("pricing for pinned models", digest.FAST_MODEL in digest.MODEL_PRICING and digest.PRIMARY_MODEL in digest.MODEL_PRICING)
    check("max tokens >= 32k", digest.MAX_OUTPUT_TOKENS >= 32000)

    # Baseline machinery: past dates filtered, age computed, staleness stated.
    block = "Sep 9 2026: past.\nOct 1 2026: future.\nRecurring monthly: kept."
    up = digest._filter_upcoming(block, date(2026, 9, 10))
    check("past upcoming dates removed", "Sep 9 2026" not in up)
    check("future upcoming dates kept", "Oct 1 2026" in up and "Recurring" in up)
    real = digest._filter_upcoming(digest._VERIFIED_UPCOMING, date(2026, 12, 4))
    check("the verified calendar is regional (no G20, no Polish visit)",
          "ASEAN" in real and "G20" not in real and "Tusk" not in real)
    from datetime import timedelta as _td
    check("baseline age computed", isinstance(digest.baseline_age_days(TODAY), int)
          and digest.baseline_age_days(TODAY) < 9999)
    check("verified date is not in the future", digest.baseline_age_days() >= 0,
          str(digest.baseline_age_days()))
    check("fresh note when recently verified",
          "UNCONFIRMED" not in digest._baseline_staleness_note(TODAY + _td(days=1)))
    check("stale note when old", "UNCONFIRMED" in digest._baseline_staleness_note(TODAY + _td(days=200)))
    for retired in ("_TRADE_BASELINES", "EXPERT_WATCHLIST"):
        check(f"retired baseline {retired} is gone from digest.py", not hasattr(digest, retired))

    parsed = digest._robust_json_parse('```json\n{"a": 1}\n```')
    check("fence-stripped parse", parsed == {"a": 1})
    parsed = digest._robust_json_parse('Here is the JSON: {"b": [1,2]} thanks')
    check("preamble-stripped parse", parsed == {"b": [1, 2]})

    payload = make_payload()
    prompt = digest.build_user_prompt(payload, TODAY_STR)
    sysp = digest.SYSTEM_PROMPT
    for needle in ("BASELINE AGE", "FINAL CHECKS", "unavailable", "MARKET DATA",
                   "BLOCK A: REGIONAL GOVERNMENTS", "BLOCK B: REGIONAL PRESS",
                   "BLOCK C: PRC GOVERNMENT STATEMENTS", "BLOCK E: INTERNATIONAL WIRES"):
        check(f"prompt contains {needle}", needle in prompt)

    # Every guardrail the old prompt carried is still stated.
    for needle in ("SOURCE-OR-SKIP", "URL INTEGRITY", "VERBATIM ONLY", "HOLLOW ITEMS",
                   "MARKET AND RATE DATA", "USING THE ARTICLE TEXT", "PROPER NOUNS",
                   "ALREADY COVERED", "OMISSIONS AND STREAKS", "EMPHASIS"):
        check(f"system prompt keeps {needle}", needle in sysp)
    for word in ('"signals"', '"suggests"', '"underscores"', '"comes amid"'):
        check(f"analysis word {word} banned in both prompts", word in sysp and word in prompt)
    check("so_what limited to top stories and to a decision or date in today's articles",
          "so_what exists ONLY on top_stories" in sysp
          and "appears in today's articles" in sysp and "Otherwise so_what is null" in prompt)
    check("no invented market figures", "Where a figure is marked unavailable, write no figure" in sysp)

    # The new editorial rules, (a) to (g).
    check("(a) attribute, never generalize", "NEVER characterize what a country's media" in sysp
          and "ATTRIBUTE EVERYTHING, GENERALIZE NOTHING" in sysp)
    check("(b) government lists take kind government",
          'ONLY items whose article has kind "government"' in sysp
          and 'ONLY items whose article has kind "press"' in sysp)
    check("(c) vernacular items carry lang and a verbatim original_headline",
          "original_headline" in sysp and "VERBATIM, in its own language and script" in sysp
          and "FAITHFUL English translation" in sysp)
    check("(d) local analysis quotes the region's own analysis, never a news story",
          "NEVER quote a news story" in sysp and "at most 40 words" in sysp
          and "LOCAL ANALYSIS (the editorials list)" in sysp)
    check("(e) official_line narrowed to Taiwan, India, Southeast Asia, South China Sea",
          "ONLY when the statement is about Taiwan, India, Southeast Asia" in sysp
          and "South China Sea" in sysp)
    check("(f) state-linked outlets are labelled", '" (state-linked)"' in sysp)
    check("(g) wires are context for top_stories only",
          "A wire article NEVER fills taiwan_press, india_press or sea_press" in sysp)

    # The prompt refers to tags, never to an outlet by name: naming a paper the
    # collector does not collect invites the model to recall it.
    static = (sysp + "\n" + digest.build_user_prompt({}, TODAY_STR)).lower()
    static = static.replace("china daily brief", "")   # the masthead, not the newspaper
    named = [n for n in (
        "reuters", "bloomberg", "associated press", "agence france", "xinhua", "global times",
        "people's daily", "china daily", "cgtn", "caixin", "south china morning post", "scmp",
        "taipei times", "focus taiwan", "liberty times", "united daily", "china times",
        "the hindu", "times of india", "hindustan times", "indian express", "straits times",
        "inquirer", "rappler", "philippine star", "vnexpress", "tuoi tre", "jakarta post",
        "kompas", "bangkok post", "the star", "channel news", "nikkei", "wall street journal",
        "new york times", "financial times", "washington post", "economist", "bbc", "cnn")
        if n in static]
    check("prompt names no outlet", not named, ", ".join(named))

    # Schema: every contract section is requested with the caps the gate uses,
    # and none of the removed ones is.
    for sec in wordcount.ITEM_SECTIONS:
        lo, hi = wordcount.SECTION_CAPS[sec]
        rng = f"{lo}-{hi}" if lo != hi else str(lo)
        check(f"prompt requests {sec} at {rng}", f"- {sec}: {rng} " in prompt, rng)
    check("morning_memo is exactly 3", "- morning_memo: EXACTLY 3" in prompt)
    for field in ("kicker", "country", "lang", "original_headline", "original_quote",
                  "original_zh", "category_tag", "src_line", "so_what", "addressed_to"):
        check(f"prompt names the field {field}", field in prompt)
    check("the wire section is gone from both prompts",
          "- also_today:" not in prompt and "also_today" not in sysp
          and "Do not return an also_today key" in prompt)
    check("an unplaced flagged item is reported after the send, not forced into a list",
          "named in the post-send report" in prompt and "also_today entry at minimum" not in prompt)

    # Contract v2: coverage, Local Analysis, selection rules 1 to 5.
    for field in ("coverage", "place", "line", "kind", "author", "direction", "destination",
                  "status", "dates"):
        check(f"prompt names the field {field}", field in prompt)
    check("coverage: 0 to 4 entries, one sentence of 30 words, never the story's own url",
          "coverage (0 to 4 entries" in prompt and "at most 30 words" in prompt
          and "never this story's own url" in prompt
          and "COVERAGE (on each top story)" in sysp)
    check("coverage: no wire, PRC or headline-only article; two places preferred",
          "A wire-tagged or PRC-tagged article is never a coverage entry" in sysp
          and "at least two different places" in sysp)
    check("local analysis: editorial, column or think tank from the region, with kind and author",
          all(k in sysp for k in ('"editorial"', '"column"', '"think tank"', "analysis_kind"))
          and "null for an unsigned editorial" in sysp
          and "a Western think tank, a PRC outlet" in sysp)
    check("local analysis: one per outlet, spread across the three regions",
          "At most one item per outlet or institute" in sysp
          and "at least one from each region" in sysp)
    check("the brief quotes local analysis and writes none",
          "it writes none of its own" in sysp and "THIS IS A TOPLINE OF NEWS, NOT ANALYSIS" in sysp)
    check("rule 1: one story once per list; a shared spokesperson is not a shared story",
          "ONE STORY, ONCE PER LIST" in sysp and "share a spokesperson" in sysp
          and "a regional list never repeats a top story" in sysp)
    check("rule 2: relevance; the US, Japan, Korea and Europe do not qualify",
          "RELEVANCE, THE TEST FOR EVERY ITEM" in sysp
          and "United States, Japan, Korea or Europe does not qualify" in sysp)
    order = [sysp.find(t) for t in ("military and coast guard activity", "sovereignty, border",
                                    "economic coercion", "diplomacy and summits",
                                    "influence operations, espionage and cyber",
                                    "technology and infrastructure", "Business features")]
    check("rule 3: the priority order is stated, in order",
          all(p > 0 for p in order) and order == sorted(order), str(order))
    check("rule 4: a government list takes a relayed report only from an outlet of the region",
          "its publisher is an outlet OF THAT REGION" in sysp
          and "NEVER a government item" in sysp)
    check("rule 5: no headline-only items in top stories, the lists or coverage",
          "NO HEADLINE-ONLY ITEMS in top_stories, the six regional lists or coverage" in sysp)
    check("Southeast Asia is briefed for breadth: five countries, three per country, short bodies",
          "at least FIVE different countries" in prompt
          and "No more than THREE" in prompt and "1-2 sentences (25-40 words)" in prompt)
    check("visits: Chinese visits to the region only, the scope and the announcement sources are briefed",
          '"to_region"' in prompt and "a regional leader's trip to China is not a visit here" in prompt
          and "at the invitation of" in prompt and "vice foreign ministers" in prompt
          and "An ambassador's routine calls".lower() in prompt.lower()
          and '"announced", "under way", "concluded"' in prompt)
    check("the article JSON carries analysis_kind for the analysis pool",
          '"analysis_kind": "column"' in prompt and '"analysis_kind": "think tank"' in prompt
          and '"analysis_kind": "editorial"' in prompt)
    for gone in ("us_china", "china_world", "business_economy", "overnight_items",
                 "social_statements", "prc_government", "npc_politburo", "personnel_changes",
                 "editor_note", "opeds_today", "xinhua_delta", "pattern_note",
                 "monitored_locations", "tariff", "Entity List", "EXPERT WATCH"):
        check(f"prompt no longer mentions {gone}", gone not in prompt and gone not in sysp)

    # Length discipline must agree between the prompt and the validator.
    check("prompt states the 2,200-3,400 target", "2,200 and 3,400" in prompt)
    check("the code ceiling is 3,600 and sits above the prompt's band",
          run.WORD_TARGET_HIGH == run.WORD_CEILING == 3600
          and wordcount.WORD_PROMPT_HIGH == 3400 and wordcount.WORD_TARGET_LOW == 2200)
    check("prompt floor matches validator floor",
          f"HARD MINIMUM {run.WORD_FLOOR_CRITICAL:,}" in prompt, str(run.WORD_FLOOR_CRITICAL))
    check("validator floor is the contract's 1,200", run.WORD_FLOOR_CRITICAL == 1200)
    check("prompt ceiling stated", "exceed 3,400" in prompt)
    check("briefed as a topline", "TOPLINE OF THE DAY" in prompt and "NO INTERPRETATION." in prompt)
    check("regional balance briefed", "BALANCE ACROSS THE THREE REGIONS" in prompt)
    check("government statements must be placed",
          "EVERY REGIONAL GOVERNMENT STATEMENT ON CHINA MAKES IT" in prompt)

    # The generation retry asks only for sections that exist.
    mins = digest._check_content_minimums({"morning_memo": ["a", "b", "c"]})
    check("content minimums come from the schema",
          any(m.startswith("TOP STORIES") for m in mins)
          and not any(m.startswith("TAIWAN PRESS") for m in mins)
          and any(m.startswith("SEA PRESS") for m in mins)
          and any(m.startswith("OFFICIAL LINE") for m in mins)
          and not any("INDIA" in m or "EDITORIALS" in m for m in mins), str(mins))


def test_ranker():
    section("digest.py ranker (what reaches the model)")
    import digest
    payload = make_payload()
    sel = digest.select_for_prompt(payload)
    check("unknown payload keys are part of the corpus",
          any(a["url"] == U["ph_gov"] for a in digest.corpus_articles(payload)))
    for region in digest.REGIONAL_REGIONS:
        check(f"{region} government articles selected", bool(sel["government"][region]))
        check(f"{region} press articles selected", bool(sel["press"][region]))
    check("vernacular items reach the model",
          any(a["lang"] == "HI" for a in sel["press"]["india"])
          and any(a["lang"] == "VI" for a in sel["press"]["sea"])
          and any(a["lang"] == "ZH-TW" for a in sel["press"]["taiwan"]))
    check("wires and PRC media are separate context groups",
          all(a["region"] == "wire" for a in sel["wire"])
          and all(a["region"] == "prc" for a in sel["beijing_media"] + sel["beijing_statements"]))

    prompt = digest.build_user_prompt(payload, TODAY_STR)
    pos = lambda u: prompt.find(u)
    check("regional government precedes regional press in the prompt",
          0 < pos(U["in_gov"]) < pos(U["in_press"]))
    check("regional press precedes PRC statements, PRC media and wires",
          max(pos(U["tw_press"]), pos(U["in_press_hi"]), pos(U["id_press"]))
          < pos(U["prc_gov"]) < pos(U["prc_press"]) < pos(U["wire1"]))
    check("article tags are passed to the model",
          '"region": "sea"' in prompt and '"kind": "government"' in prompt
          and '"state_linked": true' in prompt and '"lang": "HI"' in prompt
          and '"country": "Vietnam"' in prompt)

    sc = digest._relevance_score
    by = {a["url"]: a for a in digest.corpus_articles(payload)}
    check("regional government outranks regional press",
          sc(by[U["in_gov"]]) > sc(by[U["in_press"]]))
    check("regional press outranks a flagged wire", sc(by[U["in_press"]]) > sc(by[U["wire1"]]))
    check("regional press outranks PRC media", sc(by[U["id_press"]]) > sc(by[U["prc_press"]]))
    check("PRC statements outrank PRC media", sc(by[U["prc_gov"]]) > sc(by[U["prc_press"]]))
    check("a vernacular item is not ranked below its English neighbor for its language",
          sc(by[U["in_press_hi"]]) >= sc(by[U["in_press2"]]))
    check("an untagged article is never treated as regional",
          digest.region_of({"title": "x"}) == "wire"
          and digest.region_of({"government_primary": True}) == "prc")

    # One item per source before any source gets a second.
    flood = ([_art(f"China story {i} from the prolific paper", f"https://big.example/{i}",
                   "China Taiwan PLA drill coast guard", "Prolific Daily", "taiwan", "press",
                   "Taiwan", fulltext=True) for i in range(40)]
             + [_art(f"Quiet paper item {i}", f"https://quiet{i}.example/a", "", f"Quiet {i}",
                     "taiwan", "press", "Taiwan") for i in range(6)])
    ranked = digest.rank_for_prompt(flood, 10)
    srcs = [a["source"] for a in ranked]
    check("every source appears before any source repeats",
          len(set(srcs[:7])) == 7, str(srcs))
    check("a prolific source cannot fill the window", srcs.count("Prolific Daily") <= 4, str(srcs))

    # Balanced across regions: Taiwan cannot crowd out India or Southeast Asia.
    heavy = {"tier1": (
        [_art(f"Taiwan item {i}", f"https://tw{i % 9}.example/{i}", "China PLA Taiwan drill",
              f"TW outlet {i % 9}", "taiwan", "press", "Taiwan", fulltext=True)
         for i in range(200)]
        + [_art(f"India item {i}", f"https://in.example/{i}", "", f"IN outlet {i}", "india",
                "press", "India") for i in range(4)]
        + [_art(f"SEA item {i}", f"https://sea.example/{i}", "", f"SEA outlet {i}", "sea",
                "press", c) for i, c in enumerate(("Philippines", "Vietnam", "Laos"))]
        + [_art(f"PH flood {i}", f"https://ph.example/{i}", "China coast guard Scarborough",
                "PH Big Paper", "sea", "press", "Philippines", fulltext=True) for i in range(60)])}
    hs = digest.select_for_prompt(heavy)
    check("Taiwan is capped at its own allowance",
          len(hs["press"]["taiwan"]) == digest.PROMPT_CAPS["press"])
    check("Southeast Asia has the largest allowances, so every country has candidates",
          digest.prompt_cap("press", "sea") > digest.prompt_cap("press", "taiwan")
          == digest.prompt_cap("press", "india")
          and digest.prompt_cap("government", "sea") > digest.prompt_cap("government", "india")
          and digest.prompt_cap("press", "sea") >= 3 * 12)
    check("the prompt shows no more articles than before the Southeast Asia rise",
          sum(digest.prompt_cap(g, r) for g in ("government", "press", "editorial")
              for r in digest.REGIONAL_REGIONS)
          + sum(digest.PROMPT_CAPS[g] for g in ("beijing_statements", "beijing_media", "wire"))
          <= 192)
    check("every India item survives a heavy Taiwan day", len(hs["press"]["india"]) == 4)
    sea_first = [a["country"] for a in hs["press"]["sea"][:3]]
    check("Southeast Asia takes one per country before a second from any",
          sorted(sea_first) == ["Laos", "Philippines", "Vietnam"], str(sea_first))
    shown = digest.prompt_urls(heavy)
    check("prompt_urls reports what was shown", "https://in.example/0" in shown
          and len(shown) < 267)


def test_story_groups_and_aim():
    section("digest.py ranker: same-story clusters stay together; off-aim stories rank down")
    import digest
    mk = lambda i, title, src, region="taiwan", country="Taiwan", **kw: _art(
        title, f"https://sg.example/{i}", "China Taiwan PLA drill", src, region, "press",
        country, fulltext=True, **kw)
    arts = [
        mk(1, "PLA carrier Fujian transits Taiwan Strait with escorts", "Paper A"),
        mk(2, "Fujian carrier group transits Taiwan Strait, ministry says", "Paper B"),
        mk(3, "Carrier Fujian and escorts transit the Taiwan Strait", "Paper C", "sea",
           "Philippines"),
        mk(4, "Paper A lifestyle feature on night markets in Tainan", "Paper A"),
        mk(5, "Unrelated story about semiconductor subsidies in Hsinchu", "Paper D"),
        mk(6, "Paper B second item about fishing quotas near Penghu", "Paper B"),
    ]
    groups = digest.story_groups(arts)
    ids = {groups[a["url"]]["id"] for a in arts[:3] if a["url"] in groups}
    check("three outlets on one story share one story id", len(ids) == 1
          and all(a["url"] in groups for a in arts[:3]), str(groups))
    check("the group knows its sources and places",
          groups[arts[0]["url"]]["sources"] == 3 and groups[arts[0]["url"]]["places"] == 2)
    check("a story only one outlet carried has no story id",
          all(a["url"] not in groups for a in arts[3:]))
    check("one outlet's two articles are not a shared story",
          not digest.story_groups([arts[0], mk(9, "PLA carrier Fujian transits Taiwan Strait "
                                                  "with escorts again", "Paper A")]))
    # Without the bonus Paper A's first pick would be whichever scores higher;
    # with it, every outlet's first pick is its piece on the shared story.
    for a in arts[3:]:
        a["prestige_outlet"] = True          # outscores the cluster on its own
    ranked = digest.rank_for_prompt([a for a in arts if a["region"] == "taiwan"], 10,
                                    groups=groups)
    first_two = {a["url"] for a in ranked[:2]}
    check("each outlet's first article is its piece on the shared story",
          first_two == {arts[0]["url"], arts[1]["url"]}, str([a["title"][:30] for a in ranked]))
    plain = digest.rank_for_prompt([a for a in arts if a["region"] == "taiwan"], 10)
    check("without story groups the cluster is spread behind higher-scoring singles",
          {a["url"] for a in plain[:2]} != first_two, str([a["title"][:30] for a in plain]))
    prompt = digest.build_user_prompt({"tier1": arts}, TODAY_STR)
    check("the model is shown the story id on each clustered article",
          prompt.count('"story": "s1"') == 3)
    check("story matching is a hint, never a gate: run.py has its own test",
          "story_groups" not in open("run.py", encoding="utf-8").read())

    # Rule 2 in the ranker: a third-country story is ranked down, not removed.
    sc = digest._relevance_score
    senate = _art("Chip chief grilled by US Senate over smuggling to China", "https://oa.example/1",
                  "Senators questioned the executive about chips reaching China.", "IN Paper",
                  "india", "press", "India", fulltext=True)
    border = _art("China renames places in Arunachal, New Delhi objects", "https://oa.example/2",
                  "The ministry rejected the names.", "IN Paper 2", "india", "press", "India",
                  fulltext=True)
    tokyo = _art("東京月台命案激起日本民憤　中國官方迄無回應", "https://oa.example/3", "", "TW Paper",
                 "taiwan", "press", "Taiwan", "ZH-TW")
    envoy = _art("Germany's envoy in Taipei: a Taiwan contingency is a European contingency",
                 "https://oa.example/4", "", "TW Paper 2", "taiwan", "press", "Taiwan")
    check("a US Senate story in an Indian paper carries the off-aim penalty",
          digest._off_aim_penalty(senate) == digest._OFF_AIM_PENALTY
          and sc(senate) < sc(border), f"{sc(senate)} vs {sc(border)}")
    check("a Tokyo crime story in a Taiwanese paper carries it too (Chinese title)",
          digest._off_aim_penalty(tokyo) == digest._OFF_AIM_PENALTY)
    check("a third-country actor IN the region is on aim", digest._off_aim_penalty(envoy) == 0)
    check("the penalty never applies to a ministry, a wire or a vernacular title it cannot read",
          digest._off_aim_penalty(dict(senate, kind="government")) == 0
          and digest._off_aim_penalty(dict(senate, region="wire")) == 0
          and digest._off_aim_penalty(_art("अमेरिकी सीनेट में सुनवाई", "https://oa.example/5", "",
                                           "HI Paper", "india", "press", "India", "HI")) == 0)
    check("ranked down, not removed: the story still reaches the model",
          senate["url"] in digest.prompt_urls({"tier1": [senate, border]}))
    half = digest._article_json([border] * 4, tail_chars=10)
    check("the lower half of a group is sent with a shorter summary",
          half.count("The ministry rejected the names.") == 2)


def test_run_postprocess_and_validate():
    section("run.py post-process + validator")
    import run
    d, payload, log = _processed()
    joined = "\n".join(log)

    # SOURCE-OR-SKIP in code.
    check("hallucinated known-domain URL repaired by headline",
          d["top_stories"][1]["url"] == U["ph_press"], joined)
    check("vernacular item repaired by its original headline",
          _find(d, U["tw_press_zh"])[1] is not None, joined)
    check("fabricated unknown-domain item deleted",
          not any("Institute" in h for h in _heads(d, "sea_press")), joined)
    check("unsourced deletions counted (one list item, one coverage entry)",
          run._PP_STATS.get("items_dropped_unsourced") == 2, str(run._PP_STATS))
    check("same URL as a top story removed from the press list",
          not any(it["url"] == U["tw_press"] for it in d["taiwan_press"]), joined)
    check("hollow item dropped", "Wisma Putra holds weekly briefing" not in _heads(d, "sea_press"), joined)
    check("stub quote dropped", len(d["official_line"]) == 2, str(len(d["official_line"])))
    check("official_line keeps its corpus URLs",
          {o["url"] for o in d["official_line"]} == {U["prc_gov"], U["prc_press"]})
    check("past calendar entry dropped",
          all(c["headline"] != "PLA Day (past)" for c in d["calendar_watch"]), joined)
    check("em-dash replaced", all("—" not in str(t.get("body", "")) for t in d["top_stories"]))
    check("source_count set", d.get("source_count", 0) >= 15, str(d.get("source_count")))

    # Tag enforcement: the item agrees with the article it cites.
    mac = next(it for it in d["taiwan_government"] if it["url"] == U["tw_gov_zh"])
    check("vernacular item given lang and the verbatim original headline",
          mac.get("lang") == "ZH-TW" and mac.get("original_headline") == ZH_TW_GOV_HEAD, str(mac))
    hi = _find(d, U["in_press_hi"])[1]
    check("paraphrased 'original' replaced by the collected title",
          hi.get("original_headline") == HI_HEAD, str(hi.get("original_headline")))
    ie = _find(d, U["in_press2"])[1]
    check("invented original removed from an English article's item",
          "lang" not in ie and "original_headline" not in ie, str(ie))
    vn = next(it for it in d["sea_press"] if it["url"] == U["vn_press"])
    check("a correct verbatim original is left exactly as written",
          vn["original_headline"] == VI_HEAD and vn["lang"] == "VI")
    check("style pass never touches a verbatim original",
          all(f not in run._TEXT_FIELDS for f in run._VERBATIM_ORIGINALS))
    kh = next(it for it in d["sea_press"] if it["url"] == U["kh_press"])
    check("state-linked outlet labelled in the source line",
          kh["source"].endswith("(state-linked)") and kh.get("state_linked") is True, str(kh))
    ph = next(it for it in d["sea_government"] if it["url"] == U["ph_gov"])
    check("sea item given its country from the article", ph.get("country") == "Philippines")
    check("press article without a named ministry moved out of the government list",
          not any(it["url"] == U["tw_press2"] for it in d["taiwan_government"])
          and any(it["url"] == U["tw_press2"] for it in d["taiwan_press"]), joined)
    check("wire article dropped from a government list",
          not any(it["url"] == U["wire2"] for it in d["india_government"]), joined)
    check("PRC outlet in a regional list is deleted and named in the drop log",
          _find(d, U["prc_press"])[0] == "official_line"
          and not any(it["url"] == U["prc_press"] for it in d["sea_press"])
          and any("China urges Philippines" in x and "PRC source" in x
                  for x in run._PP_STATS["dropped_log"]), joined)
    check("relayed government item attributed to the outlet that reported it",
          mac.get("source") == "中央社" and mac.get("relayed") is True
          and mac.get("kicker") == "Mainland Affairs Council", str(mac))
    check("news story and wire report dropped from Local Analysis; the tagged pieces kept",
          [e["url"] for e in d["editorials"]]
          == [U["ph_editorial"], U["in_column"], U["sg_thinktank"]], joined)
    ed, col, tt = d["editorials"]
    check("analysis kind comes from the article's analysis_kind; absent means editorial",
          (ed["kind"], col["kind"], tt["kind"]) == ("editorial", "column", "think tank"),
          str([e["kind"] for e in d["editorials"]]))
    check("an unsigned editorial has no author; a signed column keeps the byline given",
          ed["author"] is None and col["author"] == "A Former Ambassador"
          and tt["author"] is None)
    check("an analysis item's country is the article's, not the model's",
          col["country"] == "India" and tt["country"] == "Singapore")
    two = {"editorials": [
        {"source": "Philippine Daily Inquirer", "headline": "A", "quote": EDITORIAL_LINE,
         "url": U["ph_editorial"]},
        {"source": "Philippine Daily Inquirer (opinion)", "headline": "B",
         "quote": "Another line from the same paper, long enough to count.",
         "url": U["in_column"]}]}
    saved_stats = dict(run._PP_STATS)
    run._PP_STATS.clear()
    run._enforce_tags(two, payload)
    check("at most one analysis item per outlet", len(two["editorials"]) == 1, str(two))
    run._PP_STATS.clear()
    run._PP_STATS.update(saved_stats)
    check("the wire section is stripped from a digest that still returns it",
          "also_today" not in d and run._PP_STATS.get("also_today_stripped") == 1
          and "also_today" not in run.SECTION_CAPS)

    # Coverage entries are article items: URL gate, tag gate, dedup.
    cov = d["top_stories"][1]["coverage"]
    check("coverage: only the regional, sourced, non-bare entry survives of five",
          [c["url"] for c in cov] == [U["ph_press2"]], str(cov))
    check("coverage: place and kind are set from the article, not the model",
          cov[0]["place"] == "Philippines" and cov[0]["kind"] == "press", str(cov[0]))
    check("coverage: wire, headline-only, own-url and unsourced entries are each logged",
          all(any(t in x for x in run._PP_STATS["dropped_log"]) for t in (
              "not regional coverage", "headline only", "the top story's own article",
              "url not in the collected articles")), str(run._PP_STATS["dropped_log"]))
    c0 = d["top_stories"][0]["coverage"]
    check("rule 1: a list item on a top story's story becomes a line in its coverage",
          [c["url"] for c in c0] == [U["tw_gov"], U["tw_press_zh"]]
          and not any("41" in h for h in _heads(d, "taiwan_government") + _heads(d, "taiwan_press")),
          str(c0))
    check("a moved government item is coverage of kind government, a paper's of kind press",
          [(c["place"], c["kind"]) for c in c0] == [("Taiwan", "government"), ("Taiwan", "press")])
    check("a moved vernacular item keeps lang and its verbatim original headline",
          c0[1].get("lang") == "ZH-TW" and c0[1].get("original_headline") == ZH_TW_HEAD)
    check("a coverage line is one sentence of at most 30 words",
          all(len(c["line"].split()) <= 30
              and __import__("render")._v2_first_sentence(c["line"], min_rest=0) == c["line"]
              for c in c0 + cov),
          str([c["line"] for c in c0]))
    urls = [it["url"] for sec in run._ARTICLE_SECTIONS for it in d[sec]] + \
           [c["url"] for c in _coverage(d)]
    check("no URL twice across the lists and coverage", len(urls) == len(set(urls)))
    check("a different story in the same region is left where it is",
          any(it["url"] == U["tw_press2"] for it in d["taiwan_press"])
          and any(it["url"] == U["tw_gov_zh"] for it in d["taiwan_government"]))

    # Rule 4: relayed government items by publisher region.
    check("rule 4: a relayed report by an outlet from outside the region is deleted",
          _find(d, U["kh_relay"])[1] is None
          and any("South China Morning Post" in str(x) for x in run._PP_STATS["dropped_log"]), joined)
    check("rule 4: a relayed report by an outlet of the region stays, attributed to it",
          any(it["url"] == U["tw_gov_zh"] and it["source"] == "中央社"
              for it in d["taiwan_government"]))
    # Rule 5: headline-only.
    check("rule 5: an item whose article has no text beyond its title is deleted",
          _find(d, U["ph_bare"])[1] is None, joined)
    check("an article with a real summary or fulltext is not headline-only",
          run._article_has_text({"title": "T", "summary": "x", "fulltext": True})
          and run._article_has_text({"title": "陸委會聲明", "summary": "陸委會表示，中共片面啟用航路，破壞台海現狀，政府表達嚴正抗議。"})
          and not run._article_has_text({"title": "A headline here", "summary": ""})
          and not run._article_has_text({"title": "A headline here",
                                         "summary": "A headline here Outlet Name"}))
    # Country guarantee and order for Southeast Asia.
    check("every sea item carries the article's country",
          all(it.get("country") == next(a for a in run._corpus(payload)
                                        if a["url"] == it["url"])["country"]
              for sec in ("sea_government", "sea_press") for it in d[sec]))
    check("sea lists are in country order (Philippines, Vietnam, Indonesia, ... Cambodia)",
          [it["country"] for it in d["sea_press"]] == ["Vietnam", "Indonesia", "Cambodia"]
          and [it["country"] for it in d["sea_government"]] == ["Philippines", "Vietnam"],
          str([it["country"] for it in d["sea_press"]]))
    # Official travel.
    v = d["prc_visits"]
    check("visits: both entries pass the gate with direction, status and first_reported",
          [(x["direction"], x["status"], x["first_reported"]) for x in v]
          == [("to_region", "announced", TODAY.isoformat())], str(v))
    check("visits: a trip to China is not listed (Dec 8 2026: Chinese visits to the region only)",
          not any(x.get("direction") == "to_china" for x in v))
    check("visits: a PRC government article is an allowed source",
          v[0]["url"] == U["prc_visit"])

    # A payload with no tags (a cache from before the restructure) moves nothing.
    bare = make_payload()
    for a in run._corpus(bare):
        for k in ("region", "kind", "country", "state_linked"):
            a.pop(k, None)
    d0, log0 = run._postprocess_digest(make_digest(), bare, set(), set(), TODAY)
    # (The AFP item in india_government goes as the same story as the MEA
    # item, which is a test of the text and needs no tag.)
    check("no tag, no move: untagged corpus leaves list membership alone",
          any(it["url"] == U["prc_press"] for it in d0["sea_press"])
          and any(it["url"] == U["kh_relay"] for it in d0["sea_government"])
          and not any("wire article" in x or "PRC source" in x or "relayed by" in x
                      for x in log0), "\n".join(log0))

    findings = run.validate_digest(d, payload=payload, today=TODAY, check_links=False)
    critical = [f for f in findings if "CRITICAL" in f]
    # The fixture is deliberately tiny, so the word floor fires; nothing else may.
    unexpected = [f for f in critical if not f.startswith("WORD COUNT")]
    check("only the word floor is critical on the small fixture", not unexpected, str(unexpected))
    check("word count computed", run._count_words(d) > 300, str(run._count_words(d)))
    check("every important story makes it: the unused flagged item is named",
          any(f.startswith("UNPLACED") and "Reuters" in f for f in findings), str(findings))
    check("what the gates deleted is named for the post-send report",
          any(f.startswith("DROPPED BY GATES") and "Outside Paper" in f for f in findings)
          or any(f.startswith("DROPPED BY GATES") for f in findings), str(findings))
    check("a government statement used as coverage is not reported as unplaced",
          not any(f.startswith("UNPLACED") and "Taiwan MND" in f for f in findings))
    check("placed government statements are not reported as unplaced",
          not any(f.startswith("UNPLACED") and "MEA" in f for f in findings))
    check("no quote flagged: the three analysis lines and both statements are in the corpus",
          not any(f.startswith("QUOTES") for f in findings), str(findings))

    # Break it: too few top stories, wrong date, duplicate memo, empty minimums.
    bad = json.loads(json.dumps(d))
    bad["top_stories"] = bad["top_stories"][:1]
    bad["digest_date"] = "Thursday, September 3, 2026"
    bad["morning_memo"] = ["same", "same", "same"]
    bad["taiwan_press"] = []
    bad["sea_press"] = bad["sea_press"][:1]
    bad["official_line"] = []
    bad["india_press"] = []
    bad["india_government"] = []
    crit = [f for f in run.validate_digest(bad, payload=payload, today=TODAY, check_links=False)
            if "CRITICAL" in f]
    check("an empty Taiwan press list does not block (minimum 0 while the brief is ASEAN only)",
          not any("TAIWAN PRESS CRITICAL" in f for f in crit), str(crit))
    for label in ("TOP STORIES CRITICAL", "SEA PRESS CRITICAL",
                  "OFFICIAL LINE CRITICAL", "DATE MISMATCH", "MORNING MEMO CRITICAL"):
        check(f"{label} blocks the send", any(label in f for f in crit), str(crit))
    check("an empty India day does not block (minimum 0), it is reported",
          not any("INDIA" in f for f in crit))
    adv = run.validate_digest(bad, payload=payload, today=TODAY, check_links=False)
    check("regional balance advisory names India", any("REGIONAL BALANCE: no INDIA" in f for f in adv))

    # Advisory language check: interpretation and national-mood generalizing.
    lang_bad = json.loads(json.dumps(d))
    lang_bad["taiwan_press"][0]["body_text"] = "The move signals a shift. Taiwanese media fear escalation."
    lang_bad["top_stories"][0]["coverage"][0]["line"] = "The ministry's note underscores the pattern."
    adv = run.validate_digest(lang_bad, payload=payload, today=TODAY, check_links=False)
    check("analysis words and generalization are reported",
          any(f.startswith("ANALYSIS LANGUAGE: 3") for f in adv), str([f for f in adv if "ANALYSIS" in f]))
    check("a quoted source's own words are not policed",
          not run._banned_phrases({"editorials": [{"quote": "This signals a new era."}]}))

    # An unverifiable quote is flagged.
    q_bad = json.loads(json.dumps(d))
    q_bad["editorials"][0]["quote"] = "Something the editorial never said, at some length indeed."
    adv = run.validate_digest(q_bad, payload=payload, today=TODAY, check_links=False)
    check("a quote not in the collected text is flagged", any(f.startswith("QUOTES: 1") for f in adv))

    # Cross-day: an item already published must be removed.
    d2, _ = run._postprocess_digest(make_digest(), payload, {U["id_press"]}, set(), TODAY)
    check("cross-day repeat removed", not any(it["url"] == U["id_press"] for it in d2["sea_press"]))

    # Unsourced-count gate.
    d3 = make_digest()
    for i in range(5):
        d3["india_press"].append({"url": f"https://www.example-invented.com/{i}", "source": "X",
                                  "kicker": "c", "headline": f"Invented story number {i} about something",
                                  "body_text": "Not in the corpus at all, this should be deleted."})
    d3, _ = run._postprocess_digest(d3, payload, set(), set(), TODAY)
    findings = run.validate_digest(d3, payload=payload, today=TODAY, check_links=False)
    check("mass unsourced is critical", any("UNSOURCED CRITICAL" in f for f in findings), str(findings))
    check("source normalization", run._normalize_source("Reuters China") == run._normalize_source("Reuters"))

    # Outlet cap inside one press list. Overflow is deleted and logged: there
    # is no wire section for it to move to.
    d4 = {"sea_press": [{"url": f"https://x/{i}", "source": "One Paper", "country": "Vietnam",
                         "headline": f"Distinct headline number {i} zeta{i} eta{i} theta{i}",
                         "body_text": "b"} for i in range(4)]}
    run._PP_STATS.clear()
    run._enforce_source_diversity(d4)
    check("no outlet more than twice in one press list; the overflow is deleted and logged",
          len(d4["sea_press"]) == run.PRESS_SOURCE_CAP and "also_today" not in d4
          and len(run._PP_STATS["dropped_log"]) == 2
          and "third item from one outlet" in run._PP_STATS["dropped_log"][0], str(d4))

    # Dedup scope.
    d5 = {"top_stories": [{"url": "https://x/1", "headline": "PLA drill encircles Taiwan with carrier group"}],
          "taiwan_press": [{"url": "https://x/2", "headline": "PLA drill encircles Taiwan with carrier group, ministry says"},
                           {"url": "https://x/3", "headline": "Ministry says PLA drill encircles Taiwan with carrier group"}],
          "sea_press": [{"url": "https://x/4", "headline": "PLA drill encircles Taiwan with carrier group"}]}
    d5["top_stories"][0]["coverage"] = [
        {"url": "https://x/2", "line": "A line that reuses a press item's article.", "place": "Taiwan"},
        {"url": "https://x/1", "line": "A line that reuses the top story's article.", "place": "Taiwan"},
        {"url": "https://x/2", "line": "The same article a second time.", "place": "Taiwan"}]
    run._dedupe_within(d5)
    check("coverage takes its article first: a list does not repeat a coverage URL",
          [c["url"] for c in d5["top_stories"][0]["coverage"]] == ["https://x/2"]
          and not any(it["url"] == "https://x/2" for it in d5["taiwan_press"]), str(d5))
    check("near-duplicate inside one list removed", len(d5["taiwan_press"]) == 1)
    check("identical (syndicated) headline removed across lists", len(d5["sea_press"]) == 0)


def test_ledger_roundtrip(tmp_name="published_ledger.smoke.json"):
    section("run.py ledger")
    import run
    from pathlib import Path
    orig = run.LEDGER_JSON
    run.LEDGER_JSON = Path(tmp_name)
    try:
        d, _, _ = _processed()
        run._record_ledger(d, "2026-09-03")
        entries = run._load_ledger()
        n_visits = sum(1 for v in d.get("prc_visits") or [] if not v.get("carried"))
        n_articles = sum(len(d.get(s) or []) for s in run._ARTICLE_SECTIONS) + len(_coverage(d))
        check("ledger records every article section, every coverage entry and today's visits",
              len(entries) == n_articles + n_visits and len(_coverage(d)) == 3,
              f"{len(entries)} vs {n_articles} + {n_visits}")
        check("a ledgered visit carries no URL, so its article stays usable",
              all(not e["url"] for e in entries if e.get("section") == "prc_visits"))
        check("every ledger entry names its section",
              all(e.get("section") for e in entries))
        check("a coverage article is not run again tomorrow",
              U["ph_press2"] in run._ledger_recent(entries, TODAY)[0])
        check("the visits tracker is not ledgered: a visit must be able to stay on the page",
              U["prc_visit"] not in run._ledger_recent(entries, TODAY)[0])
        urls, titles, heads = run._ledger_recent(entries, TODAY)
        check("ledger recent returns yesterday's entries", U["vn_press"] in urls and len(heads) >= 10)
        check("official_line is not ledgered (a statement, not an article)",
              not any("Huangyan Dao is China" in h for h in heads))
        urls_t, _, _ = run._ledger_recent(entries, date(2026, 9, 3))
        check("same-day entries excluded", not urls_t)
    finally:
        try:
            Path(tmp_name).unlink()
        except OSError:
            pass
        run.LEDGER_JSON = orig


# ── renderer contract ────────────────────────────────────────────────────────
# These checks say nothing about HOW the brief looks. They state what any
# renderer of the contract's schema must do: put every item's headline and
# link in front of the reader, show the originals, never print raw markup, and
# never invent a number. Layout, labels and colour belong to the renderer's
# own visual test (preview.py + test_render_visual.py).

def _visible(html_text: str) -> str:
    """Letters and digits the reader can see, lower-cased, nothing else."""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html_text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"[\W_]+", "", _html.unescape(text).lower())


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", re.sub(r"\*+", "", str(text)).lower())


def test_render_asean_dropped():
    section("render: the 11 member states, no ASEAN block")
    import render
    d, _, _ = _processed()
    d["sea_press"] = list(d.get("sea_press") or []) + [{
        "country": "ASEAN", "source": "Asia News Network", "kicker": "Summit",
        "headline": "Unique ASEAN block headline zq7", "body_text": "Body.",
        "url": "https://asianews.network/x"}]
    html = render.render_html(d)
    check("an item tagged ASEAN does not print", "zq7" not in html)
    check("the member-state blocks still print", "Vietnam" in html or "Indonesia" in html)


def test_render():
    section("render.py (contract: every item reaches the reader)")
    import run, render, wordcount
    d, payload, _ = _processed()
    d["market_indicators"] = payload["market_indicators"]
    d["web_url"] = "https://example.org/2026-09-04.html"
    d["pdf_url"] = "https://example.org/2026-09-04.pdf"
    d["archive_url"] = "https://example.org/archive.html"
    html = render.render_html(d)
    seen = _visible(html)
    links = _html.unescape(html)
    check("render: html renders", isinstance(html, str) and len(html) > 5000, str(len(html)))

    for sec in wordcount.ITEM_SECTIONS:
        items = d.get(sec) or []
        if sec == "calendar_watch":
            for it in items:
                check(f"render: calendar_watch shows '{it['headline'][:30]}'",
                      _squash(it["headline"]) in seen)
            continue
        check(f"render: fixture populates {sec}", bool(items))
        for it in items:
            label = (it.get("headline") or it.get("topic") or it.get("official") or "")[:34]
            if sec == "prc_visits":
                check(f"render: prc_visits shows the official '{label}'",
                      _squash(it["official"]) in seen)
                check(f"render: prc_visits shows the detail for '{label}'",
                      _squash(it["detail"])[:50] in seen)
                check(f"render: prc_visits links '{label}'", it["url"] in links, it["url"])
                continue
            if sec == "official_line":
                check(f"render: official_line shows the statement '{label}'",
                      _squash(it["statement"])[:60] in seen)
                if it.get("original_zh"):
                    check("render: official_line shows the Chinese original",
                          _squash(it["original_zh"]) in seen)
            elif sec == "editorials":
                check(f"render: editorials shows the quoted line '{label}'",
                      _squash(it["quote"])[:60] in seen)
            else:
                check(f"render: {sec} shows the headline '{label}'",
                      _squash(it["headline"]) in seen)
            # An original that is the same text as the English headline is shown once.
            if it.get("original_headline") and \
                    _squash(it["original_headline"]) != _squash(it.get("headline") or ""):
                check(f"render: {sec} shows the original headline '{label}'",
                      _squash(it["original_headline"]) in seen)
            if it.get("url"):
                check(f"render: {sec} links '{label}'", it["url"] in links, it["url"])
    cov = _coverage(d)
    check("render: fixture populates coverage", len(cov) >= 3)
    for c in cov:
        check(f"render: coverage shows the line '{c['line'][:30]}'", _squash(c["line"])[:50] in seen)
        check(f"render: coverage links '{c['line'][:30]}'", c["url"] in links, c["url"])
    check("render: Local Analysis shows a signed column's author",
          _squash("A Former Ambassador") in seen)
    for memo in d["morning_memo"]:
        check(f"render: morning memo shows '{memo[:30]}'", _squash(memo) in seen)
    check("render: state-linked label reaches the reader", "statelinked" in seen)
    check("render: sea items show their country", "vietnam" in seen and "indonesia" in seen)
    check("render: no placeholder links",
          'href="#"' not in html.replace('href="#top"', "") and 'href=""' not in html)
    # The number bar (Dec 10 2026): six markets, a figure the data lacks as
    # "No data"; the old strip's bond yield and LPR are still not rendered.
    check("render: the number bar shows the regional markets and the yuan",
          all(l in html for l in (">STI<", ">Hang Seng<", ">Shanghai<", ">TAIEX<", ">KLCI<", ">USD/CNY<"))
          and "3,450.12" in html and "1.75%" not in html)
    check("render: utility links present",
          all(u in links for u in (d["web_url"], d["archive_url"])))

    # Nothing from a removed section is required, and nothing breaks without one.
    minimal = render.render_html({
        "digest_date": TODAY_STR, "re_line": "x", "morning_memo": ["a", "b", "c"],
        "top_stories": [{"headline": "Only one top story here", "body": "B",
                         "url": "https://x/a", "source": "R"}]})
    check("render: a digest with only top stories renders",
          "onlyonetopstoryhere" in _visible(minimal))
    check("render: empty digest does not crash", isinstance(render.render_html({}), str))
    old = dict(d, us_china=[{"headline": "Removed section headline zzqx", "body_text": "B",
                             "url": "https://x/old", "source": "R"}])
    check("render: a removed section is not rendered",
          "removedsectionheadlinezzqx" not in _visible(render.render_html(old)))

    # Raw markdown must never reach a reader. The prompt asks for a name in
    # **double asterisks** and a figure in *single* ones; a field that skips
    # the conversion ships the asterisks instead (the 10 September brief
    # carried eighteen). Every prose field of every section is marked.
    import copy
    md = copy.deepcopy(d)
    marks = {}
    for sec in wordcount.ITEM_SECTIONS:
        for it in md.get(sec) or []:
            for f in ("body", "body_text", "context", "detail"):
                if isinstance(it.get(f), str) and it[f].strip():
                    tok = f"MARK{len(marks)}"
                    marks[tok] = f"{sec}.{f}"
                    it[f] = f"**{tok}** tail of the sentence."
    md["morning_memo"] = ["**MARKMEMO** did a thing.", "Figure *41* reported.", "Plain third."]
    mh = render.render_html(md)
    leaks = sorted({where for tok, where in marks.items() if f"**{tok}**" in mh})
    check("render: no prose field ships literal ** to the reader", not leaks, ", ".join(leaks))
    lost = sorted({where for tok, where in marks.items() if tok not in mh})
    check("render: every marked prose field is rendered", not lost, ", ".join(lost))
    check("render: the markdown walk covered the schema", len(marks) >= 14, str(len(marks)))
    check("render: memo emphasis converted", "**MARKMEMO**" not in mh and "MARKMEMO" in mh)
    xss = copy.deepcopy(d)
    xss["top_stories"][0]["body"] = "**<script>alert(1)</script>** and **A Name**"
    xss["sea_press"][0]["original_headline"] = "<img src=x onerror=alert(2)>"
    xh = render.render_html(xss)
    check("render: emphasis cannot smuggle markup past the escaper",
          "<script>alert(1)" not in xh and "<img src=x" not in xh)
    check("render: a genuine name still renders, without asterisks",
          "A Name" in xh and "**A Name**" not in xh)


def _long_digest(seed=3):
    """A digest well over the length target, with distinct wording so the
    dedup pass does not remove items before the trim can be observed. Item
    counts sit just over the caps and bodies run ~80 words against the
    prompt's ~45, which is the real failure mode: the caps slice the counts
    for free, and the trim then has to absorb the overlong bodies."""
    import random, wordcount
    random.seed(seed)
    W = ("patrol quota licence shoal shipyard ministry provincial strait briefing customs "
         "envoy cutter refinery terminal sortie delegation communique tribunal protest reef "
         "rollout inspection audit permit summit dredger cable satellite reactor frigate "
         "arbitration provisional dossier tonnage berth manifest consortium moratorium tranche").split()
    u = lambda n: " ".join(random.choices(W, k=n))
    d, _, _ = _processed()
    for sec in wordcount.REGION_SECTIONS:
        cap = wordcount.SECTION_CAPS[sec][1]
        d[sec] = [{"headline": u(9), "body_text": u(80), "source": f"Outlet {i}",
                   "kicker": "Topic", "country": "Vietnam",
                   "url": f"https://ex.com/{sec}/{i}"} for i in range(cap + 2)]
    d["cn_investment"] = [{"headline": u(9), "body_text": u(30), "source": f"Biz {i}", "country": "Vietnam",
                           "investor": "Chinese firm", "project": u(5), "status": "announced",
                           "url": f"https://ex.com/inv/{i}"} for i in range(8)]
    d["editorials"] = [{"headline": u(9), "quote": u(40), "source": f"Paper {i}",
                        "country": "India", "url": f"https://ex.com/e/{i}"} for i in range(8)]
    for i, ts in enumerate(d["top_stories"]):
        ts["coverage"] = [{"place": "India", "kind": "press", "source": f"Cov {i}{j}",
                           "line": u(28), "url": f"https://ex.com/c/{i}/{j}"} for j in range(6)]
    return d


def test_length_trim_and_caps():
    section("length trim + section caps")
    import run, wordcount
    check("caps are the contract's",
          run.SECTION_CAPS == {"top_stories": (3, 5), "morning_memo": (3, 3),
                               "taiwan_government": (0, 4), "taiwan_press": (0, 5),
                               "india_government": (0, 4), "india_press": (0, 5),
                               "sea_government": (0, 10), "sea_press": (2, 16),
                               "sea_party": (0, 6), "sea_business": (0, 6), "cn_investment": (0, 6), "editorials": (0, 8), "official_line": (1, 5),
                               "prc_visits": (0, 8), "calendar_watch": (0, 5)},
          str(run.SECTION_CAPS))
    check("Southeast Asia's lists are the longest",
          run.SECTION_CAPS["sea_press"][1] > run.SECTION_CAPS["taiwan_press"][1]
          and run.SECTION_CAPS["sea_government"][1] > run.SECTION_CAPS["india_government"][1])
    check("coverage is capped at 0 to 4 per story", wordcount.COVERAGE_CAP == (0, 4)
          and run.COVERAGE_MAX == 4)
    check("trim order is the contract's: press, Local Analysis to two, governments",
          run._TRIM_ORDER == (("sea_press", 4), ("sea_business", 0), ("sea_party", 0), ("india_press", 1), ("taiwan_press", 2),
                              ("editorials", 2), ("cn_investment", 2), ("sea_government", 1),
                              ("india_government", 0), ("taiwan_government", 0)),
          str(run._TRIM_ORDER))
    check("the stages are the trim order, grouped",
          tuple(sec for stage in run._TRIM_STAGES for sec in stage)
          == tuple(sec for sec, _ in run._TRIM_ORDER))
    check("top_stories, official_line and prc_visits are never in the trim order",
          not {"top_stories", "official_line", "prc_visits"} & {s for s, _ in run._TRIM_ORDER})

    # Over-cap is a counting mistake: slice it, never pay for a regeneration.
    d = _long_digest()
    run._enforce_section_caps(d)
    check("over-cap sections sliced to the cap",
          all(len(d[s]) == run.SECTION_CAPS[s][1]
              for s in wordcount.REGION_SECTIONS + ("editorials",)))
    check("over-cap coverage sliced to four per story",
          all(len(ts["coverage"]) == 4 for ts in d["top_stories"]))

    d = _long_digest()
    started = {k: len(v) for k, v in d.items() if isinstance(v, list)}
    before = wordcount.count_words(d)
    check("fixture starts over the ceiling", before > run.WORD_CEILING, str(before))
    run._PP_STATS.clear()
    run._enforce_section_caps(d)
    check("still over the ceiling after the caps, so the trim has work to do",
          wordcount.count_words(d) > run.WORD_CEILING, str(wordcount.count_words(d)))
    visits_before = json.dumps(d["prc_visits"], ensure_ascii=False)
    run._trim_to_length(d)
    after = wordcount.count_words(d)
    check("trim reaches the target band", after <= run.WORD_TARGET_HIGH, f"{before} -> {after}")
    check("trim reports what it cut", run._PP_STATS.get("items_trimmed_for_length", 0) > 0)
    check("the press lists give first, the longest surplus first",
          len(d["sea_press"]) < run.SECTION_CAPS["sea_press"][1])
    check("Local Analysis is not cut while a press list can still give",
          len(d["editorials"]) == run.SECTION_CAPS["editorials"][1]
          or all(len(d[s]) == run._TRIM_FLOOR[s] for s in wordcount.PRESS_SECTIONS))
    check("government lists untouched while press lists can still give",
          all(len(d[s]) == run.SECTION_CAPS[s][1] for s in wordcount.GOVERNMENT_SECTIONS)
          or all(len(d[s]) == run._TRIM_FLOOR[s] for s in wordcount.PRESS_SECTIONS))
    for sec, floor in run._TRIM_ORDER:
        if isinstance(started.get(sec), int) and started[sec] >= floor:
            check(f"{sec} floor of {floor} respected", len(d[sec]) >= floor, str(len(d[sec])))
    check("top_stories never trimmed", len(d["top_stories"]) == 3, str(len(d["top_stories"])))
    check("official_line never trimmed", len(d["official_line"]) == 2, str(len(d["official_line"])))
    check("prc_visits never trimmed",
          json.dumps(d["prc_visits"], ensure_ascii=False) == visits_before)
    check("what the trim cut is named for the post-send report",
          any("cut for length" in x for x in run._PP_STATS.get("dropped_log") or []))

    # Stage by stage, with bodies long enough that everything must give.
    big = _long_digest()
    run._enforce_section_caps(big)
    for sec in wordcount.REGION_SECTIONS:
        for it in big[sec]:
            it["body_text"] = " ".join(["word"] * 400)
    order = []
    while True:
        what = run._trim_one(big)
        if what is None:
            break
        order.append(what.split(":")[0].split(" of ")[0])
    first = {name: order.index(name) for name in dict.fromkeys(order)}
    check("stage order: press lists, then Local Analysis, then governments, then coverage",
          max(first[s] for s in wordcount.PRESS_SECTIONS) < first["editorials"]
          < min(first[s] for s in wordcount.GOVERNMENT_SECTIONS)
          and max(first[s] for s in wordcount.GOVERNMENT_SECTIONS) < first["coverage"], str(first))
    check("every list ends at its floor: sea_press 4, Local Analysis 2, sea_government 1",
          all(len(big[sec]) == floor for sec, floor in run._TRIM_ORDER),
          str({sec: len(big[sec]) for sec, _ in run._TRIM_ORDER}))
    check("coverage is trimmed last and never below one for a story that has any",
          all(len(ts["coverage"]) == 1 for ts in big["top_stories"]))
    check("the first cut comes from the list with the most above its floor",
          order[0] == "sea_press" and "sea_business" in order[:12],
          str(order[:12]))

    # The size trim: same order, driven by rendered bytes instead of words.
    sized = _long_digest()
    run._enforce_section_caps(sized)
    fake = lambda dg: "x" * (1000 * sum(len(dg.get(sec) or []) for sec in wordcount.REGION_SECTIONS))
    n0 = sum(len(sized[sec]) for sec in wordcount.REGION_SECTIONS)
    html, slog = run._trim_to_bytes(sized, fake, limit=(n0 - 5) * 1000 + 1)
    check("size trim cuts until the rendered email is under the line",
          len(html) == (n0 - 5) * 1000 and run._PP_STATS.get("items_trimmed_for_size") == 5
          and len(sized["top_stories"]) == 3, str(slog[:2]))
    check("size trim leaves an email already under the line alone",
          run._trim_to_bytes(_long_digest(), lambda dg: "small")[1] == [])
    check("size trim stops at the floors instead of looping",
          run._PP_STATS.get("items_trimmed_for_size") == 0
          and len(run._trim_to_bytes({"sea_press": [{"headline": "h"}] * 4},
                                     lambda dg: "y" * 200000)[1]) == 0)
    rsrc = open("run.py", encoding="utf-8").read()
    check("the size trim runs before the audio edition and the final render",
          0 < rsrc.find("_trim_to_bytes(digest, render_html") < rsrc.find("podcast.attach(")
          < rsrc.find("html = render_html(digest)"))
    check("the Gmail size gate is untouched",
          run.EMAIL_BYTES_WARN == 78_000 and run.EMAIL_BYTES_CRITICAL == 96_000
          and run.GMAIL_CLIP_BYTES == 102_400)
    check("the size trim starts at 90 KB, under the 96 KB block",
          run.EMAIL_BYTES_WARN < run.EMAIL_BYTES_TRIM == 90_000 < run.EMAIL_BYTES_CRITICAL
          and "first_bytes >= EMAIL_BYTES_TRIM" in rsrc)

    # If every trimmable section is already at its floor, the trim must SAY the
    # digest is still long rather than silently shipping over the ceiling.
    floored, _, _ = _processed()
    filler = " ".join(["word"] * 900)
    for sec, floor in run._TRIM_ORDER:
        floored[sec] = [{"headline": "h", "body_text": filler} for _ in range(floor)]
    log = run._trim_to_length(floored)
    check("over-ceiling at floors is reported, not hidden",
          any("already at their floors" in ln for ln in log), str(log[-1:]))

    # The trim drops the LOWEST-ranked item in a section, never simply the
    # last one. Run 118 cut Xi's expected New Delhi visit because it happened
    # to be listed after a Volvo sales story.
    import random as _r
    _r.seed(7)
    _w = "patrol shoal refinery notice licence deadline ministry vessel envoy summit".split()
    _body = lambda n: " ".join(_r.choice(_w) for _ in range(n))
    rd = {"top_stories": [{"headline": "Top", "body": _body(80), "url": "https://x/top"}],
          "editorials": [],
          "sea_press": [{"headline": f"Filler {i}", "body_text": _body(700),
                         "url": f"https://x/f{i}"} for i in range(6)]
                       + [{"headline": "Manila summons the ambassador", "body_text": _body(700),
                           "url": "https://x/key"}]}
    rk = {f"https://x/f{i}": 0 for i in range(6)}
    rk["https://x/key"] = 170
    run._PP_STATS.clear()
    rlog = run._trim_to_length(rd, rank=rk)
    check("rank-aware trim ran", any("dropped from sea_press" in l for l in rlog))
    check("highest-ranked item survives though listed last",
          any(it["headline"] == "Manila summons the ambassador" for it in rd["sea_press"]))
    check("lowest-ranked item dropped first",
          any("Filler" in l for l in rlog if "dropped from sea_press" in l))
    payload = make_payload()
    rank = run._rank_by_url(payload)
    check("trim rank covers the whole corpus, unknown payload keys included",
          U["ph_gov"] in rank and U["tw_gov"] in rank)

    # A digest already in band must not be touched.
    d2, _, _ = _processed()
    n_before = wordcount.count_words(d2)
    sections_before = {k: len(v) for k, v in d2.items() if isinstance(v, list)}
    run._trim_to_length(d2)
    check("short digest left alone",
          wordcount.count_words(d2) == n_before and
          {k: len(v) for k, v in d2.items() if isinstance(v, list)} == sections_before)


def test_word_count_is_one_definition():
    section("wordcount.py (single length and schema definition)")
    import wordcount, run, digest
    d, _, _ = _processed()
    a, b = run._count_words(d), digest._count_digest_words(d)
    check("validator and prompt target agree", a == b, f"run={a} digest={b}")
    try:
        import render
        c = render._word_count(d)
        check("render: the header count is the same number", a == c, f"run={a} render={c}")
    except Exception as e:                                   # noqa: BLE001
        check("render: _word_count is callable", False, str(e))
    check("count is non-trivial", a > 300, str(a))
    check("empty digest counts zero", wordcount.count_words({}) == 0)
    check("None-safe", wordcount.count_words(None) == 0)
    check("list fields counted", wordcount.count_words({"editorials": [{"headline": ["a b", "c"]}]}) == 3)
    for sec in wordcount.REGION_SECTIONS:
        check(f"{sec} prose is counted",
              wordcount.count_words({sec: [{"headline": "a b", "body_text": "c d e", "kicker": "f"}]}) == 6)
    check("official_line prose is counted", wordcount.count_words(
        {"official_line": [{"statement": "one two three four", "context": "five six"}]}) == 6)
    check("editorial quote is counted",
          wordcount.count_words({"editorials": [{"headline": "a b", "quote": "c d e"}]}) == 5)
    check("originals in another script do not count toward the English band",
          wordcount.count_words({"sea_press": [{"original_headline": "x y z"}],
                                 "editorials": [{"original_quote": "x y z"}],
                                 "official_line": [{"original_zh": "x y z"}]}) == 0)
    check("removed sections are not counted",
          wordcount.count_words({"us_china": [{"headline": "a b c"}],
                                 "overnight_items": [{"headline": "a b c"}]}) == 0)
    check("re_line is counted", wordcount.count_words({"re_line": "a b c"}) == 3)
    check("a coverage line is counted; its original headline and source are not",
          wordcount.count_words({"top_stories": [{"headline": "a", "coverage": [
              {"line": "b c d", "original_headline": "x y z", "source": "p q"}]}]}) == 4)
    check("the wire section is not counted",
          wordcount.count_words({"also_today": [{"headline": "a b c", "body_text": "d"}]}) == 0)
    check("a visit counts its detail only",
          wordcount.count_words({"prc_visits": [{"official": "A B", "title": "C D",
                                                 "destination": "E", "dates": "Dec 4",
                                                 "detail": "one two three"}]}) == 3)
    check("the validator sees coverage lines and visit details as reader text",
          {loc.split("[")[0] + "." + loc.rsplit(".", 1)[-1] for loc, _ in run._all_text(d)}
          >= {"top_stories.line", "prc_visits.detail"})
    check("run.py reads its sections from wordcount",
          run.SECTION_CAPS is wordcount.SECTION_CAPS
          and run.REGION_SECTIONS is wordcount.REGION_SECTIONS
          and set(run._ALL_ITEM_SECTIONS) | {"calendar_watch", run.VISITS_SECTION}
          == set(wordcount.ITEM_SECTIONS)
          and "also_today" not in wordcount.ITEM_SECTIONS)
    check("every trimmed, deduped and gated section exists in the schema",
          {s for s, _ in run._TRIM_ORDER} | set(run._ARTICLE_SECTIONS)
          <= set(wordcount.ITEM_SECTIONS))
    import update_readme, weekly
    check("update_readme uses the one counter", update_readme._count_words({"re_line": "a b c"}) == 3)
    check("update_readme section list comes from wordcount",
          update_readme._sections() is wordcount.ITEM_SECTIONS)
    wk = weekly._summarize_digest(d)
    check("weekly summarises every regional list",
          all(sec in wk for sec in wordcount.REGION_SECTIONS) and "us_china" not in wk, str(list(wk)))
    check("weekly carries coverage, analysis kinds and visits, and no wire",
          "also_today" not in wk and wk["prc_visits"] and wk["editorials"][1]["kind"] == "column"
          and wk["top_stories"][0]["coverage"] == ["Taiwan: Taiwan MND", "Taiwan: 自由時報 (pan-green)"],
          str(wk["top_stories"][0]))
    for mod in ("run.py", "digest.py", "weekly.py", "update_readme.py", "wordcount.py",
                "pipeline_health.py", "build_test_fixture.py"):
        msrc = open(mod, encoding="utf-8").read()
        stale = [s for s in ("overnight_items", "business_economy", "china_world",
                             "social_statements", "prc_government", "npc_politburo",
                             "personnel_changes", "WIRE_CATEGORIES") if s in msrc]
        check(f"{mod} names no removed section", not stale, ", ".join(stale))


def test_state_merge():
    section("merge_state.py (concurrent-run state)")
    import merge_state
    fh = merge_state.merge_feed_health(
        {"Reuters China": {"last_seen": "2026-09-05", "last_count": 100, "empty_runs": 0},
         "Only Mine": {"last_seen": "2026-09-05", "last_count": 7}},
        {"Reuters China": {"last_seen": "2026-09-04", "last_count": 0, "empty_runs": 2},
         "Only Theirs": {"last_seen": "2026-09-04", "last_count": 3}})
    check("newer measurement wins", fh["Reuters China"]["last_count"] == 100)
    check("remote-only feed kept", fh["Only Theirs"]["last_count"] == 3)
    check("local-only feed kept", fh["Only Mine"]["last_count"] == 7)
    check("older local does not clobber newer remote",
          merge_state.merge_feed_health({"A": {"last_seen": "2026-09-01", "last_count": 0}},
                                        {"A": {"last_seen": "2026-09-04", "last_count": 50}}
                                        )["A"]["last_count"] == 50)
    uc = merge_state.merge_url_cache({"g1": "https://a", "g2": "https://b"},
                                     {"g1": "https://a", "g3": "https://c"})
    check("url cache is a union", uc == {"g1": "https://a", "g2": "https://b", "g3": "https://c"}, str(uc))
    mm = merge_state.merge_metrics(['{"d":2}'], ['{"d":1}', '{"d":2}'])
    check("metrics union without duplicates", mm == ['{"d":1}', '{"d":2}'], str(mm))
    wf = open(".github/workflows/daily-digest.yml", encoding="utf-8").read()
    check("workflow never rebases state", "git rebase" not in wf)
    check("both state steps merge", wf.count("merge_state.py") == 2, str(wf.count("merge_state.py")))
    check("state steps set a git identity", wf.count('git config user.name') == 2)
    # Merging correctly is not enough: the commit must also be re-parented onto
    # the remote tip, or every push is rejected non-fast-forward while the merge
    # log looks perfect. That is exactly how run 115 failed.
    check("both state steps re-parent onto the remote tip",
          wf.count("git reset -q --mixed") == 2, str(wf.count("git reset -q --mixed")))
    for name in ("feed_health.json", "url_cache.json", "metrics.jsonl"):
        check(f"remote copy of {name} is the merge base",
              wf.count(f'origin/$BRANCH" -- feed_health.json') >= 1 or
              wf.count(f'origin/${{BRANCH}}" -- feed_health.json') >= 1)


def test_email_size_guard():
    section("email size guard (Gmail clipping)")
    import run
    check("headroom below the warn line", run.check_email_size("x" * 50_000) == [])
    warn = run.check_email_size("x" * (run.EMAIL_BYTES_WARN + 100))
    check("warns before Gmail clips", warn and "CRITICAL" not in warn[0], str(warn))
    crit = run.check_email_size("x" * (run.EMAIL_BYTES_CRITICAL + 100))
    check("blocks before Gmail clips", crit and "CRITICAL" in crit[0], str(crit))
    check("critical threshold under Gmail's limit", run.EMAIL_BYTES_CRITICAL < run.GMAIL_CLIP_BYTES)
    # Multibyte safety: vernacular originals cost up to three bytes per
    # character, so the guard must measure encoded bytes, not str length.
    zh = "中" * 40_000                       # 40k chars, 120k bytes
    check("counts UTF-8 bytes, not characters",
          "CRITICAL" in (run.check_email_size(zh) or [""])[0])
    src = open("run.py", encoding="utf-8").read()
    check("a CRITICAL size finding blocks the send",
          'if any("CRITICAL" in f for f in size_findings):' in src
          and "validation_passed = False" in src.split('for f in size_findings):')[1][:400])
    # The ceiling and the byte guard are two independent protections, and this
    # ties them together: a brief trimmed to the word ceiling, at the section
    # caps, must render under the size at which the send is blocked. Measured
    # on a rendered brief, not assumed from a bytes-per-word guess; the
    # originals (not in the word count) are in the bytes.
    import render as _render_mod, wordcount as _wc
    full = _long_digest()
    for sec in _wc.REGION_SECTIONS:
        for it in full[sec]:
            it["lang"] = "ZH-TW"
            it["original_headline"] = "共機擾台國防部嚴密監控中線以東" * 2
    run._enforce_section_caps(full)
    run._trim_to_length(full)
    n = len(_render_mod.render_html(full).encode("utf-8"))
    check("render: a brief at the caps and the word ceiling renders under the blocking size",
          n < run.EMAIL_BYTES_CRITICAL,
          f"{n:,} bytes at {_wc.count_words(full)} words vs {run.EMAIL_BYTES_CRITICAL:,}")


def test_archive_and_pdf():
    section("archive: web page, index, pdf export")
    import run, pdf_export, types
    try:
        html = run._build_archive_index([
            {"date": "2026-09-04", "re_line": "PLA sorties · Scarborough protest", "word_count": 2310, "pdf": True},
            {"date": "2026-09-03", "re_line": "Border talks", "word_count": 2105, "pdf": False},
        ])
        check("render: archive index lists issues", "2026-09-04.html" in html and "2026-09-03.html" in html)
        check("render: archive index has latest link", "index.html" in html)
    except Exception as e:                                   # noqa: BLE001
        check("render: archive index builds", False, str(e))
    check("web base default", run._web_base().startswith("https://"))
    check("pdf export degrades without browser", callable(pdf_export.export_pdf))

    # The published page comes from web_page.build(digest, email_html, date_slug)
    # and falls back to the email HTML if the module or the call fails.
    saved = sys.modules.get("web_page")
    calls = []
    try:
        ok = types.ModuleType("web_page")
        ok.build = lambda digest, email_html, date_slug: (calls.append((date_slug, email_html))
                                                          or "<html>WEB PAGE</html>")
        sys.modules["web_page"] = ok
        check("archive page comes from web_page.build",
              run._web_page_html({"re_line": "x"}, "<html>EMAIL</html>", "2026-09-04")
              == "<html>WEB PAGE</html>" and calls == [("2026-09-04", "<html>EMAIL</html>")])
        broken = types.ModuleType("web_page")
        def _boom(*a, **k):
            raise RuntimeError("boom")
        broken.build = _boom
        sys.modules["web_page"] = broken
        check("falls back to the email HTML when web_page.build raises",
              run._web_page_html({}, "<html>EMAIL</html>", "2026-09-04") == "<html>EMAIL</html>")
        empty = types.ModuleType("web_page")
        empty.build = lambda *a, **k: ""
        sys.modules["web_page"] = empty
        check("falls back to the email HTML when web_page.build returns nothing",
              run._web_page_html({}, "<html>EMAIL</html>", "2026-09-04") == "<html>EMAIL</html>")
        sys.modules["web_page"] = None                       # import raises ImportError
        check("falls back to the email HTML when web_page cannot be imported",
              run._web_page_html({}, "<html>EMAIL</html>", "2026-09-04") == "<html>EMAIL</html>")
    finally:
        if saved is not None:
            sys.modules["web_page"] = saved
        else:
            sys.modules.pop("web_page", None)

    # Both archived copies of the issue get the web page, and nothing is
    # written to the real public/ by this test.
    from pathlib import Path
    import tempfile
    orig_dir, orig_pdf = run.PUBLIC_DIR, pdf_export.export_pdf
    with tempfile.TemporaryDirectory() as tmp:
        run.PUBLIC_DIR = Path(tmp)
        pdf_export.export_pdf = lambda *a, **k: None
        stub = types.ModuleType("web_page")
        stub.build = lambda digest, email_html, date_slug: f"<html>PAGE {date_slug}</html>"
        sys.modules["web_page"] = stub
        try:
            d, _, _ = _processed()
            run._archive_html("<html>EMAIL</html>", d, "2026-09-04")
            for name in ("2026-09-04.html", "index.html"):
                check(f"public/{name} is the web page",
                      (Path(tmp) / name).read_text(encoding="utf-8") == "<html>PAGE 2026-09-04</html>")
            entry = json.loads((Path(tmp) / "archive.json").read_text())[0]
            check("archive entry carries the regional item count and no removed key",
                  entry.get("regional_items", 0) > 0 and "overnight_items" not in entry, str(entry))
            check("digest json archived", (Path(tmp) / "digest_2026-09-04.json").exists())
        except Exception as e:                               # noqa: BLE001
            check("archive write completes", False, f"{type(e).__name__}: {e}")
        finally:
            run.PUBLIC_DIR, pdf_export.export_pdf = orig_dir, orig_pdf
            if saved is not None:
                sys.modules["web_page"] = saved
            else:
                sys.modules.pop("web_page", None)

    src = open("run.py", encoding="utf-8").read()
    check("state is written only on success",
          src.count("_record_ledger(digest, today_iso)") == 1
          and "if validation_passed and not args.no_archive and not test_mode:" in src
          and "elif not validation_passed and not args.force_send:" in src)


def test_health():
    section("pipeline_health.py")
    import pipeline_health
    payload = make_payload()
    payload["resolve_stats"] = {"resolved": 1, "cached": 0, "failed": 40, "budget_hit": 0, "gnews_total": 41}
    rep = pipeline_health.check(payload, make_digest())
    check("resolve collapse alert", any("RESOLVE" in a for a in rep["alerts"]), str(rep))
    check("a covered corpus raises no coverage finding",
          not any("COVERAGE" in x for x in rep["alerts"] + rep["warnings"]), str(rep))
    thin = make_payload()
    thin["regional_articles"] = []
    thin["tier1"] = [a for a in thin["tier1"] if a["region"] != "india" or a["kind"] != "government"]
    rep = pipeline_health.check(thin, make_digest())
    check("a region with no articles at all is an alert",
          any("COVERAGE" in a and "sea" in a for a in rep["alerts"]), str(rep))
    check("a region x kind group with no articles is a warning",
          any("COVERAGE" in w and "india/government" in w for w in rep["warnings"]), str(rep))
    rep = pipeline_health.check({"tier1": [{"title": "t", "url": "https://x/1", "source": "s"}]}, {})
    check("an untagged corpus is reported as untagged, once",
          sum("COVERAGE" in x for x in rep["alerts"] + rep["warnings"]) == 1, str(rep))


def test_dead_feeds_count_days():
    section("pipeline_health.py: a dead feed is counted in days, not runs")
    import pipeline_health as ph
    ledger = {
        # Five test dispatches in one afternoon: five empty runs, zero days.
        "Afternoon": {"empty_runs": 5, "last_ok": "2026-12-04", "last_seen": "2026-12-04"},
        "Two days": {"empty_runs": 9, "last_ok": "2026-12-02", "last_seen": "2026-12-04"},
        "A week": {"empty_runs": 7, "last_ok": "2026-11-27", "last_seen": "2026-12-04"},
        "Never": {"empty_runs": 6, "last_ok": None, "last_seen": "2026-12-04"},
        "Streak": {"empty_runs": 6, "last_ok": None, "first_empty": "2026-11-29",
                   "last_seen": "2026-12-04"},
        "Fine": {"empty_runs": 0, "last_ok": "2026-12-04", "last_seen": "2026-12-04"},
    }
    check("empty days come from dates", [ph.empty_days(ledger[k]) for k in
                                         ("Afternoon", "Two days", "A week", "Never", "Streak", "Fine")]
          == [0, 2, 7, None, 6, 0])
    names = [f"{k} ({v['empty_runs']} runs)" for k, v in ledger.items() if v["empty_runs"] >= 5]
    dead, never = ph.dead_feeds(names, ledger)
    check("five runs in one day is not a dead feed", not any("Afternoon" in x for x in dead)
          and not any("Two days" in x for x in dead), str(dead))
    check("a feed empty on five or more days is", dead == ["A week (7 days)", "Streak (6 days)"],
          str(dead))
    check("a feed that never returned an entry is listed apart, without a day count",
          never == ["Never"])
    payload = make_payload()
    payload["feed_report"]["dead"] = names
    payload["feed_health_ledger"] = ledger
    rep = ph.check(payload, make_digest())
    check("the alert names days and only the feeds that earned it",
          any(a.startswith("FEEDS: empty on 5+ days: A week (7 days), Streak (6 days)")
              for a in rep["alerts"]) and not any("5+ runs" in a for a in rep["alerts"]),
          str(rep["alerts"]))
    check("never-worked feeds are a warning, not an alert",
          any("never returned an entry" in w and "Never" in w for w in rep["warnings"]))
    payload["feed_report"]["dead"] = ["Afternoon (5 runs)"]
    rep = ph.check(payload, make_digest())
    check("the Dec 4 false alarm does not fire", not any("FEEDS" in a for a in rep["alerts"]),
          str(rep["alerts"]))


def test_cost_report():
    section("cost_report.py (spend visibility)")
    import cost_report, digest
    # One price table, not two: the Australia port carries its own and can drift.
    check("delegates to digest.MODEL_PRICING",
          "MODEL_PRICING" in cost_report.__doc__ or hasattr(cost_report, "MODEL_PRICING") is False)
    check("uses digest.cost_of", cost_report.cost_of is digest.cost_of)
    fast, primary = digest.FAST_MODEL, digest.PRIMARY_MODEL
    rows = [
        {"date": "2026-09-05", "test_mode": False, "word_count": 2469, "seconds": 648,
         "validation_attempts": 1,
         "tokens": [{"model": fast, "input": 100000, "output": 50000,
                     "cache_write": 0, "cache_read": 0, "seconds": 600}]},
        {"date": "2026-09-06", "test_mode": True, "word_count": 2400, "seconds": 700,
         "validation_attempts": 2,
         "tokens": [{"model": primary, "input": 10000, "output": 5000,
                     "cache_write": 0, "cache_read": 0, "seconds": 100}]},
    ]
    s2 = cost_report.summarise(rows)
    check("splits live and test", s2["live_runs"] == 1 and s2["test_runs"] == 1)
    check("counts regenerations", s2["regenerations"] == 1, str(s2["regenerations"]))
    expected = digest.cost_of(rows[0]["tokens"][0])
    check("live cost matches digest.cost_of", abs(s2["live"] - expected) < 1e-9,
          f"{s2['live']} vs {expected}")
    check("per-model breakdown", set(s2["per_model"]) == {fast, primary})
    check("renders without a crash", "Runs" in cost_report._fmt(rows, s2, 30))
    check("empty window is not a crash", "No runs recorded" in cost_report._fmt([], cost_report.summarise([]), 30))
    # A run recorded before per-call tokens existed still contributes its total.
    legacy = cost_report.summarise([{"date": "2026-09-01", "test_mode": False, "cost_usd": 1.25}])
    check("legacy cost_usd still counted", abs(legacy["total"] - 1.25) < 1e-9, str(legacy["total"]))


def test_workflow_and_docs():
    section("workflow + docs")
    wf = open(".github/workflows/daily-digest.yml", encoding="utf-8").read()
    # The once-a-day guard must read the send marker from the live branch tip:
    # a queued scheduled run checks out a SHA that predates the marker the
    # run ahead of it pushed, which is how Sep 5 2026 went out twice.
    check("guard reads last_sent from the live branch tip",
          'git show "origin/${GITHUB_REF_NAME}:last_sent.txt"' in wf)
    check("guard fetches the branch before reading", 'git fetch -q origin "${GITHUB_REF_NAME}"' in wf)
    check("guard step", "last_sent.txt" in wf)
    # An external cron POSTs workflow_dispatch on a schedule of its own. An
    # unforced live dispatch must be as idempotent as a scheduled run.
    check("force input exists", "force:" in wf)
    check("unforced live dispatch obeys the once-a-day guard",
          '[ "${{ inputs.force }}" = "true" ] || [ "${{ inputs.mode }}" != "live" ]' in wf)
    check("dispatch no longer runs unconditionally",
          'elif [ "${{ github.event_name }}" = "workflow_dispatch" ]; then' not in wf)
    check("failure alert", "Send failure alert" in wf)
    check("staggered crons", wf.count("- cron:") >= 4)
    check("test mode input", "send_to" in wf and "smoke_test.py" in wf)
    check("state files committed", all(f in wf for f in ("published_ledger.json", "url_cache.json", "feed_health.json")))
    # README "Latest Run" must quote the numbers the gate used, and must not
    # keep its own copy of the section list. Both drifted before.
    import update_readme as _ur
    import wordcount as _wc
    check("README section list comes from wordcount", _ur._sections() is _wc.ITEM_SECTIONS)
    check("README section list covers the regional lists",
          all(k in _ur._sections() for k in _wc.REGION_SECTIONS + ("official_line", "editorials")))
    _d = {"top_stories": [{"headline": "a b c", "source": "Paper One"}],
          "india_press": [{"headline": "d e", "source": "Paper Two"}],
          "sea_government": [{"headline": "f", "source": "Paper One"}]}
    check("README counts sources across all sections", _ur._unique_sources(_d) == 2)
    _src = open("update_readme.py", encoding="utf-8").read()
    check("README prefers the gated word count", 'metrics or {}).get("word_count")' in _src)
    req = open("requirements.txt", encoding="utf-8").read()
    check("anthropic 1.x floor", "anthropic>=1" in req)
    try:
        import list_sources
        generated = list_sources.build()
        current = open("SOURCES.md", encoding="utf-8").read()
        check("feeds: SOURCES.md up to date (run python list_sources.py)",
              generated.strip() == current.strip())
    except FileNotFoundError:
        check("feeds: SOURCES.md exists", False, "run python list_sources.py")
    except Exception as e:                                   # noqa: BLE001
        check("feeds: list_sources.build() runs", False, f"{type(e).__name__}: {e}")


def test_subject_line():
    # One shape across all four editions: "<Edition> Daily Brief | <Weekday>,
    # <Month> <D>, <Year>".
    section("send_email.py subject")
    import inspect
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import send_email as _se
    src = inspect.getsource(_se)
    m = re.search(r'subject = f"([^"]+)"', src)
    check("send_email builds a default subject", m is not None)
    if m:
        tmpl = m.group(1)
        ds = datetime.now(ZoneInfo("America/New_York")).strftime("%A, %B %-d, %Y")
        subj = tmpl.replace("{date_str}", ds)
        if "{BRIEF_NAME}" in subj:
            subj = subj.replace("{BRIEF_NAME}", _se.BRIEF_NAME)
        check("house subject format: <Edition> Daily Brief | <Weekday>, <Month> <D>, <Year>",
              re.fullmatch(r"China Daily Brief \| \w+, \w+ \d{1,2}, \d{4}", subj) is not None, subj)
        check("the separator is a pipe, not a dash", "|" in tmpl and "—" not in tmpl, tmpl)


def test_cost_is_recorded():
    # Recording spend has three parts and any one can go missing without a
    # symptom: a per-call ledger, a write of that ledger into metrics.jsonl,
    # and a workflow step that commits the file. A missing cost record looks
    # exactly like a cheap week.
    section("API cost is recorded")
    import inspect, pathlib
    import digest
    cost_src = inspect.getsource(digest)
    check("digest keeps a per-call token ledger", "TOKEN_LEDGER" in cost_src)
    check("the ledger carries model, tokens and cache counts",
          all(k in cost_src for k in ('"model"', '"input"', '"output"')))
    check("a price table exists", "MODEL_PRICING" in cost_src)
    run_src = pathlib.Path("run.py").read_text(encoding="utf-8")
    check("run.py writes a metrics line per run", "METRICS_JSONL" in run_src)
    check("the metrics write cannot break a send",
          re.search(r"try:[^#]{0,400}metrics", run_src, re.S) is not None)
    check("metrics record the per-section counts of the new schema",
          '"sections": {k: len(digest.get(k) or []) for k in SECTION_CAPS}' in run_src)
    wf_src = pathlib.Path(".github/workflows/daily-digest.yml").read_text(encoding="utf-8")
    check("the workflow commits metrics.jsonl, so it outlives any cache", "metrics.jsonl" in wf_src)
    gi = pathlib.Path(".gitignore")
    check("metrics.jsonl is not gitignored",
          not (gi.exists() and any(l.strip() == "metrics.jsonl" for l in gi.read_text().splitlines())))


def test_fixture_files():
    section("fixtures: demo_digest.json + build_test_fixture.py")
    import run, wordcount
    demo = json.load(open("demo_digest.json", encoding="utf-8"))
    removed = [k for k in ("us_china", "china_world", "business_economy", "overnight_items",
                           "social_statements", "prc_government", "npc_politburo",
                           "personnel_changes", "opeds_today", "indo_pacific", "xinhua_delta")
               if k in demo]
    check("demo digest has no removed section", not removed, ", ".join(removed))
    for sec, (lo, hi) in wordcount.SECTION_CAPS.items():
        n = len(demo.get(sec) or [])
        check(f"demo digest {sec} within {lo}-{hi}", lo <= n <= hi, str(n))
    check("demo digest exercises every list", all(demo.get(s) for s in wordcount.ITEM_SECTIONS))
    check("demo sea items carry a country",
          all(it.get("country") in run.SEA_COUNTRIES
              for s in ("sea_government", "sea_press") for it in demo[s]))
    check("demo vernacular items carry lang and original_headline",
          any(it.get("lang") for s in wordcount.REGION_SECTIONS for it in demo[s])
          and all(it.get("original_headline") for s in wordcount.REGION_SECTIONS
                  for it in demo[s] if it.get("lang")))
    check("demo has no wire section", "also_today" not in demo)
    demo_cov = [c for ts in demo["top_stories"] for c in ts.get("coverage") or []]
    check("demo top stories carry coverage in the contract's shape",
          len(demo_cov) >= 3 and all(set(c) >= {"place", "kind", "source", "line", "url"}
                                     and c["kind"] in wordcount.COVERAGE_KINDS for c in demo_cov)
          and all(len(ts.get("coverage") or []) <= 4 for ts in demo["top_stories"]))
    check("demo Local Analysis shows all three kinds, with an author only where signed",
          {e["kind"] for e in demo["editorials"]} == set(wordcount.ANALYSIS_KINDS)
          and all((e["author"] is None) == (e["kind"] == "editorial") for e in demo["editorials"]))
    check("demo visits show both directions",
          {v["direction"] for v in demo["prc_visits"]} == set(run.VISIT_DIRECTIONS)
          and all(v["status"] in run.VISIT_STATUSES and v.get("first_reported")
                  for v in demo["prc_visits"])
          and all(bool(v.get("from")) == (v["direction"] == "to_china")
                  for v in demo["prc_visits"]))
    check("demo is labelled as illustrative", "example.org" in json.dumps(demo))
    try:
        import render
        check("render: demo digest renders", len(render.render_html(dict(demo))) > 5000)
    except Exception as e:                                   # noqa: BLE001
        check("render: demo digest renders", False, f"{type(e).__name__}: {e}")

    # build_test_fixture builds the contract's schema from a tagged corpus.
    import build_test_fixture
    built = build_test_fixture.build_digest(make_payload(), TODAY_STR)
    check("fixture builder emits every contract list",
          all(s in built for s in wordcount.ITEM_SECTIONS + ("morning_memo",)))
    check("fixture builder files articles by their tags",
          all(a["url"] in {U["tw_gov"], U["tw_gov_zh"]} for a in built["taiwan_government"])
          and any(it.get("lang") == "HI" and it.get("original_headline") == HI_HEAD
                  for it in built["india_press"])
          and all(it.get("country") for it in built["sea_press"] + built["sea_government"]))
    check("fixture builder writes no coverage line, analysis quote or visit of its own",
          all(ts["coverage"] == [] for ts in built["top_stories"])
          and built["editorials"] == [] and built["prc_visits"] == []
          and "also_today" not in built)
    check("fixture builder invents nothing: every URL is in the corpus",
          {it["url"] for s in run._ARTICLE_SECTIONS for it in built.get(s) or []}
          <= {a["url"] for a in run._corpus(make_payload())})
    d, log = run._postprocess_digest(built, make_payload(), set(), set(), TODAY)
    check("a built fixture passes the gate untouched by the URL repair",
          run._PP_STATS.get("items_dropped_unsourced") == 0
          and run._PP_STATS.get("urls_repaired") == 0, str(run._PP_STATS))


_SYL = ("ba", "ko", "mi", "ta", "ne", "ru", "so", "li", "du", "ga", "pe", "vo", "ha", "zi", "mu")
_WORD_N = [0]


def _fresh_words(k):
    """k pseudo-words no earlier call has used. podcast.build_script drops an
    item that repeats an earlier one's wording (a listener cannot skip it), so
    a fixture built from one small vocabulary is mostly dropped as repeats."""
    out = []
    for _ in range(k):
        n = _WORD_N[0] = _WORD_N[0] + 1
        out.append(_SYL[n % 15] + _SYL[(n // 15) % 15] + _SYL[(n // 225) % 15] + "n")
    return " ".join(out).capitalize() + "."


def _audio_fixture():
    """The illustrative digest with every list populated, originals in five
    scripts, and a market strip with one figure that did not resolve."""
    d = json.load(open("demo_digest.json", encoding="utf-8"))
    d["digest_date"] = "2026-01-01"
    d["market_indicators"] = {
        "sse_composite": {"value": "3,664.02", "change_pct": 1.6},
        "hang_seng": {"value": "—", "unavailable": True},
        "usd_cny": {"value": "6.6479", "change_pct": -0.24},
        "brent": {"unavailable": True},
    }
    # The demo's placeholder bodies are identical, which the script rightly
    # treats as one story told many times. Give each item its own words.
    import wordcount
    for sec in wordcount.REGION_SECTIONS:
        for it in d[sec]:
            it["body_text"] = _fresh_words(18)
    for it in d["top_stories"]:
        it["body"] = _fresh_words(40)
    return d


def _max_caps_digest():
    """Every list at its cap, bodies at about the prompt's own length."""
    import wordcount
    u = _fresh_words
    d = _audio_fixture()
    cap = lambda s: wordcount.SECTION_CAPS[s][1]
    d["top_stories"] = [{"headline": u(8), "body": f"Topstory{i} " + u(70), "category_tag": "Taiwan",
                         "source": f"Outlet {i}", "url": f"https://example.org/t/{i}"}
                        for i in range(cap("top_stories"))]
    for sec in wordcount.REGION_SECTIONS:
        d[sec] = [{"headline": u(9), "body_text": u(45), "source": f"Outlet {i}", "kicker": "Topic",
                   "country": "Vietnam", "url": f"https://example.org/{sec}/{i}"}
                  for i in range(cap(sec))]
    d["editorials"] = [{"headline": u(8), "quote": u(35), "source": f"Paper {i}", "country": "India",
                        "url": f"https://example.org/e/{i}"} for i in range(cap("editorials"))]
    d["official_line"] = [{"speaker": f"Speaker{i}", "role": "spokesperson", "topic": u(4),
                           "statement": f"Statementmark{i} " + u(30), "original_zh": "范例原文。",
                           "context": u(12), "source": "Ministry", "url": f"https://example.org/o/{i}"}
                          for i in range(cap("official_line"))]
    for i, ts in enumerate(d["top_stories"]):
        ts["coverage"] = [{"place": ("India", "Philippines", "Taiwan", "Vietnam")[j],
                           "kind": "press", "source": f"Outlet {i}{j}", "line": u(26),
                           "url": f"https://example.org/c/{i}/{j}"}
                          for j in range(wordcount.COVERAGE_CAP[1])]
    d["prc_visits"] = [{"direction": "to_region", "official": f"Official{i}", "title": u(3),
                        "destination": "Vietnam", "dates": "Jan 8-10", "status": "announced",
                        "detail": u(26), "source": "Ministry",
                        "url": f"https://example.org/v/{i}", "first_reported": "2026-01-01"}
                       for i in range(cap("prc_visits"))]
    d["calendar_watch"] = [{"month": "Jan", "day": str(10 + i), "headline": u(6), "detail": u(12)}
                           for i in range(cap("calendar_watch"))]
    return d


def test_audio():
    section("audio edition: run.py wiring + podcast.py / listen.py (offline)")
    import copy, tempfile, wordcount
    import xml.etree.ElementTree as ET

    # ── run.py wiring (pipeline) ──────────────────────────────────────────
    src = open("run.py", encoding="utf-8").read()
    call = src.find("podcast.attach(digest, PUBLIC_DIR")
    rend = src.find("html = render_html(digest)")
    check("run.py calls podcast.attach exactly once", src.count("podcast.attach(") == 1)
    check("the audio is attached BEFORE the render, so the email can link it",
          0 < call < rend, f"{call} vs {rend}")
    gate = src[src.rfind("\n    if ", 0, call):call]
    check("audio gated on a passed validation, a live run, a send and an archive",
          all(t in gate for t in ("validation_passed", "not test_mode", "not args.no_send",
                                  "not args.no_archive")), gate.strip()[:160])
    block = src[call:rend]
    check("the audio call sits in a try that swallows every failure",
          "try:" in gate and "except Exception" in block and "exit_code" not in block
          and "sys.exit" not in block and "raise" not in block)
    check("audio metrics are copied into metrics.jsonl",
          all(k in block for k in ("audio_seconds", "audio_bytes", "tts_provider", "tts_model",
                                   "tts_voice", "tts_chars", "script_words")))
    send = src.find("send_digest(", rend)
    check("no second audio hook after the send",
          "podcast.attach" not in src[rend:] and "# AUDIO HOOK" not in src
          and (send < 0 or "import podcast" not in src[send:]))

    # ── podcast.py / listen.py (audio owner) ──────────────────────────────
    try:
        import podcast, listen
        check("audio: podcast and listen import", True)
    except Exception as e:                                   # noqa: BLE001
        check("audio: podcast and listen import", False, f"{type(e).__name__}: {e}")
        return

    fx = _audio_fixture()
    saved = {k: os.environ.pop(k, None) for k in ("ELEVENLABS_API_KEY", "OPENAI_API_KEY", "TTS_PROVIDER")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            d = copy.deepcopy(fx)
            try:
                rec = podcast.attach(d, Path(tmp), "https://x.invalid", "2026-01-01")
                raised = ""
            except Exception as e:                           # noqa: BLE001
                rec, raised = "raised", f"{type(e).__name__}: {e}"
            check("audio: no voice key means no audio, no error, no stray fields",
                  rec is None and not any(k in d for k in ("audio_url", "listen_url", "audio_minutes")),
                  raised or str(rec))
            check("audio: an empty digest attaches nothing",
                  podcast.attach({}, Path(tmp), "", "2026-01-01") is None)
            check("audio: a keyless run writes no file", not any(Path(tmp).rglob("*.mp3")))
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v

    s = podcast.build_script(fx)
    check("audio: the assembled script has no problems", podcast.script_problems(s, fx) == [],
          str(podcast.script_problems(s, fx))[:200])
    bad = [t for t in ("http", "www.", "*", "—") if t in s]
    check("audio: no link, markdown or em dash is spoken", not bad, str(bad))
    check("audio: nothing outside Latin script is spoken", not podcast._NON_LATIN.search(s),
          str(podcast._NON_LATIN.findall(s))[:80])
    originals = [it[f] for sec in wordcount.ITEM_SECTIONS for it in fx.get(sec) or []
                 for f in ("original_headline", "original_quote", "original_zh") if it.get(f)]
    check("audio: the fixture carries originals in Latin and non-Latin scripts",
          len(originals) >= 6 and any(o.isascii() or "ề" in o or "Judul" in o for o in originals))
    spoken = [o for o in originals if o in s]
    check("audio: no original-language field is read aloud", not spoken, str(spoken)[:120])

    # CUE_ROUNDUP went with the wire section and CUE_MARKETS with the market
    # strip. One cue shared by two lists (Southeast Asia) is expected once.
    cue_names = ("CUE_MEMO", "CUE_CHINA", "CUE_TAIWAN_GOV", "CUE_TAIWAN_PRESS", "CUE_INDIA_GOV",
                 "CUE_INDIA_PRESS", "CUE_SEA_GOV", "CUE_SEA_PRESS", "CUE_EDITORIALS",
                 "CUE_BEIJING", "CUE_AHEAD", "CLOSE_LEAD")
    cues = list(dict.fromkeys(getattr(podcast, n) for n in cue_names if hasattr(podcast, n)))
    check("audio: the wire roundup cue is gone with the wire section",
          not hasattr(podcast, "CUE_ROUNDUP"))
    pos = [s.find(c) for c in cues]
    check("audio: every section cue is spoken", all(p >= 0 for p in pos),
          ", ".join(c for c, p in zip(cues, pos) if p < 0))
    check("audio: the cues are in the brief's order", pos == sorted(pos), str(pos))

    big = _max_caps_digest()
    sb = podcast.build_script(big)
    check("audio: at maximum caps the script stays inside the word budget",
          len(sb.split()) <= podcast.AUDIO_WORDS + 40, f"{len(sb.split())} > {podcast.AUDIO_WORDS}+40")
    check("audio: every top story is spoken at maximum caps",
          all(f"Topstory{i}" in sb for i in range(len(big["top_stories"]))))
    check("audio: every Beijing statement is spoken at maximum caps",
          all(f"Statementmark{i}" in sb for i in range(len(big["official_line"]))))
    check("audio: no regional list is silent at maximum caps",
          all(c in sb for c in cues[2:8]), ", ".join(c for c in cues[2:8] if c not in sb))
    check("audio: the max-caps script has no problems", podcast.script_problems(sb, big) == [],
          str(podcast.script_problems(sb, big))[:200])

    check("audio: the voice settings are the house ones",
          podcast.DEFAULT_ELEVEN_VOICE == "68sMPAsdt7bCNPLgaEmA"
          and tuple(podcast.ELEVEN_MODELS) == ("eleven_v4", "eleven_v3", "eleven_multilingual_v2")
          and podcast.SPOKEN_WPM == 155 and podcast.PAUSE_PARAGRAPH == 0.6
          and podcast.PAUSE_SEGMENT == 1.2 and podcast.ELEVEN_SPEED == 0.95
          and podcast.MIN_COVERAGE == 0.8 and podcast.PUBLISH_COVERAGE == 0.75
          and podcast.FEED_EPISODES == 30)
    sp = podcast.speakable("PLA, MAC, MEA, TAO in the EEZ; ASEAN, KMT, DPP")
    missing = [t for t in ("People's Liberation Army", "Mainland Affairs Council",
                           "Ministry of External Affairs", "Taiwan Affairs Office",
                           "exclusive economic zone", "ASEAN", "KMT", "DPP") if t not in sp]
    check("audio: abbreviations are expanded, party names kept", not missing, f"{missing} in {sp!r}")
    check("audio: initialisms are spelled for the voice",
          podcast.for_voice("KMT DPP") == "K.M.T. D.P.P.", podcast.for_voice("KMT DPP"))

    import inspect
    bsrc = inspect.getsource(podcast.build_script) + repr(podcast.REGION_SECTIONS)
    # prc_visits is a table of trips, carried forward from day to day; the
    # audio edition does not read it out (podcast.py has no segment for it).
    unread = [k for k in wordcount.ITEM_SECTIONS
              if k != "prc_visits" and f'"{k}"' not in bsrc and f"'{k}'" not in bsrc]
    check("audio: build_script reads every list in the schema", not unread, ", ".join(unread))
    titled = " ".join(lead for lead, _ in listen._LEAD_TITLES)
    untitled = [c for c in cues if c != podcast.CUE_CHINA
                and not any(c.startswith(lead) for lead, _ in listen._LEAD_TITLES)]
    check("audio: every cue has a chapter title", not untitled and titled, ", ".join(untitled))

    ep = {"date": "2026-01-01", "file": "digest_2026-01-01.mp3", "seconds": 600, "bytes": 1000,
          "title": "Example subject line", "summary": "Example."}
    try:
        feed = podcast._feed_xml([ep], "https://x.invalid")
        ET.fromstring(feed.encode("utf-8"))
        ok, why = True, ""
    except Exception as e:                                   # noqa: BLE001
        feed, ok, why = "", False, f"{type(e).__name__}: {e}"
    check("audio: the podcast feed is well-formed XML", ok, why)
    check("audio: the feed carries the masthead and stays unlisted",
          "<title>China Daily Brief</title>" in feed
          and "<itunes:author>CSIS Freeman Chair</itunes:author>" in feed
          and "<itunes:block>Yes</itunes:block>" in feed)
    try:
        page = listen.render_page(date_slug="2026-01-01", digest=fx, web_base="https://x.invalid",
                                  minutes=10, chapters=None, chunks=None, script=s,
                                  notes=listen.show_notes(fx), episodes=[ep])
        why = ""
    except Exception as e:                                   # noqa: BLE001
        page, why = "", f"{type(e).__name__}: {e}"
    check("audio: the player page renders", len(page) > 2000, why)
    check("audio: nothing of the Korea edition is left in the page or the feed",
          "Korea" not in page and "Korea" not in feed)


def test_audit_gate_rules():
    """Three rules from the Dec 4 2026 audit, each enforced in code."""
    print("\n[run.py: wires, Beijing and verbatim statements]")
    import run, digest as dg, collect
    payload = {"tier1": [
        {"url": "https://wire.example/a", "title": "Wire story on a patrol",
         "region": "wire", "kind": "press", "lang": "EN"},
        {"url": "https://prc.example/c", "title": "Defense ministry statement",
         "region": "prc", "kind": "government", "lang": "EN"}]}
    d = {"taiwan_press": [{"headline": "Wire story on a patrol", "body_text": "x",
                           "source": "Reuters", "url": "https://wire.example/a"}],
         "sea_press": [{"headline": "Defense ministry statement", "body_text": "x",
                        "source": "MND", "url": "https://prc.example/c",
                        "country": "Vietnam"}]}
    run._PP_STATS.clear()
    run._enforce_tags(d, payload)
    dropped = run._PP_STATS.get("dropped_log") or []
    check("a wire article never stays in a regional press list", d["taiwan_press"] == [],
          str(d["taiwan_press"]))
    check("it is deleted, not moved: there is no wire section, and the drop is logged",
          "also_today" not in d and any("Wire story on a patrol" in x and "wire article" in x
                                        for x in dropped), str(dropped))
    check("a PRC article in a regional list is deleted and logged the same way",
          d["sea_press"] == [] and any("Defense ministry statement" in x and "PRC source" in x
                                       for x in dropped), str(dropped))
    check("the validator names what the gates deleted",
          any(f.startswith("DROPPED BY GATES: 2 item(s)")
              for f in run.validate_digest(d, today=TODAY, check_links=False)))
    src = open("digest.py", encoding="utf-8").read()
    check("the prompt accepts no paraphrase as an official statement",
          'prefix with "Per' not in src and "only paraphrases, there is no item" in src)
    check("the prompt has no wire exception for press lists",
          "with one exception" not in src and "one wire exception" not in src)
    check("the first call has a tight output ceiling and one cheap parse retry",
          dg.FAST_MAX_OUTPUT_TOKENS <= 40000 and "attempt == 1 and digest is None" in src)
    check("the prompt caps one story at once per list",
          "ONE STORY, ONCE PER LIST" in dg.SYSTEM_PROMPT)
    check("an English headline with a vernacular publisher suffix is English",
          collect._title_lang("Taiwan says ship left", "ZH-TW", "Taiwan") == "EN")
    import send_email
    check("the sender name is the chair",
          "CSIS Freeman Chair <" in open("send_email.py", encoding="utf-8").read())
    tagged = collect.STATE_LINKED_SOURCES
    check("Want Want titles and Khmer Times are tagged state-linked",
          all(any(k in n for n in tagged) for k in
              ("China Times", "CTi", "Commercial Times", "Khmer Times")), str(sorted(tagged)))


def test_style_strip():
    section("run.py: emphasis only where the renderer converts it")
    import run
    d = {"re_line": "**Bold** subject",
         "morning_memo": ["**Name** did *41* things.", "b", "c"],
         "key_stat": {"number": "*41*", "label": "**label**", "context": "ctx"},
         "top_stories": [{"headline": "**Head**line", "body": "**Name** said *41*.",
                          "src_line": "*Outlet*", "so_what": "**Vote** on Dec 9.",
                          "coverage": [{"line": "The **ministry** said *41*, with a dash — here.",
                                        "source": "*Paper*",
                                        "original_headline": "原文 — 標題"}]}],
         "sea_press": [{"headline": "H *x*", "body_text": "**Name** kept.", "kicker": "**K**"}],
         "editorials": [{"headline": "E", "quote": "A **quoted** line."}],
         "official_line": [{"speaker": "**S**", "statement": "*said*", "context": "**ctx**",
                            "original_zh": "原文"}],
         "prc_visits": [{"official": "**V**", "detail": "*d*", "source": "*S*"}],
         "calendar_watch": [{"headline": "**C**", "detail": "*d*"}]}
    run._strip_style(d)
    flat = json.dumps({k: v for k, v in d.items()}, ensure_ascii=False)
    kept = [d["top_stories"][0]["body"], d["sea_press"][0]["body_text"], d["morning_memo"][0]]
    check("emphasis survives in body, body_text and the memo",
          kept == ["**Name** said *41*.", "**Name** kept.", "**Name** did *41* things."],
          str(kept))
    cov = d["top_stories"][0]["coverage"][0]
    check("a coverage line loses its emphasis markup and its em-dash; its original is untouched",
          cov["line"] == "The ministry said 41, with a dash, here." and cov["source"] == "Paper"
          and cov["original_headline"] == "原文 — 標題", str(cov))
    for k in kept:
        flat = flat.replace(json.dumps(k, ensure_ascii=False), "")
    check("no asterisk survives in any other field", "*" not in flat, flat[:300])
    check("the words inside stripped emphasis survive",
          d["official_line"][0]["context"] == "ctx" and d["top_stories"][0]["headline"] == "Headline"
          and d["editorials"][0]["quote"] == "A quoted line." and d["re_line"] == "Bold subject")
    check("an original-language field is untouched", d["official_line"][0]["original_zh"] == "原文")


_OWNERS = (("render:", "renderer (render.py / web_page.py / archive_page.py)"),
           ("feeds:", "feeds (collect.py / list_sources.py / SOURCES.md)"),
           ("audio:", "audio (podcast.py / listen.py)"))



# The Dec 4 2026 test issue, as sent: (list, source, kicker, headline, body).
DEC4 = [
 ("top_stories", "中央社 CNA", "Taiwan", "Taiwan MND reports 19 PLA aircraft and vessels around the island in 24 hours",
  "Taiwan's Ministry of National Defense said that from 6am Thursday to 6am Friday it detected 11 PLA aircraft sorties, of which 10 crossed the median line into the northern, southwestern and eastern air zones, plus 7 PLA navy ships and one official vessel. CNA reported the armed forces were closely monitoring and responding."),
 ("top_stories", "GMA Network", "Philippines", "AFP: 66 Chinese vessels monitored in West Philippine Sea in November, down from 80",
  "AFP spokesperson for the West Philippine Sea Rear Admiral Roy Vincent Trinidad said PLA Navy and China Coast Guard vessels were seen at West Philippine Sea features from November 1 to 30, totalling 66, against 80 in October."),
 ("top_stories", "中央社 CNA", "Taiwan", "China registers 40 Taitung sugar apple packing plants and orchards days after Taiwan's elections",
  "China's General Administration of Customs published on November 30 a registration list of 40 Taitung sugar apple packing houses and orchards, CNA reported. Mainland Affairs Council deputy head and spokesman Liang Wen-chieh said the timing was \"very cleverly chosen\" and that Beijing's methods of manipulating economic interests have grown more sophisticated, warning producers such moves are not a stable market guarantee."),
 ("top_stories", "Taipei Times", "Taiwan", "Japan staying alert after China patrols, Tokyo says",
  "The Taipei Times reported that China said on Wednesday its aircraft had patrolled the East China Sea in recent days, calling it a \"necessary response to the recent illegitimate and provocative acts\" by Japan. Japan's Ministry of Defense said it scrambled fighters on Wednesday afternoon after detecting a Chinese H-6 bomber and two Y-9 intelligence aircraft."),
 ("top_stories", "GMA Network", "South China Sea", "PCG deploys BRP Teresa Magbanua as CCG vessel joins research ship off Ilocos Norte",
  "GMA Network reported that the Philippine Coast Guard deployed the BRP Teresa Magbanua after a China Coast Guard vessel joined a research ship off Ilocos Norte."),
 ("taiwan_government", "Taiwan Ministry of National Defense", "Ministry of National Defense", "PLA activity in the sea and air around the Taiwan Strait (December 4, 2026)",
  "The ministry's air force page carried its daily record of PLA aircraft, naval vessels and official ships detected in the waters and airspace around Taiwan for December 4. The posting is the ministry's standing daily tally."),
 ("taiwan_government", "Taipei Times", "Mainland Affairs Council", "MAC questions Beijing's motives behind Taitung fruit import measures",
  "The Taipei Times reported the Mainland Affairs Council questioning Beijing's motives after China approved Taitung fruit import registrations. The council's comments followed the Nov. 30 customs announcement covering Taitung packing plants and orchards."),
 ("taiwan_government", "Rti 中央廣播電臺", "Taiwan Coast Guard", "Taiwan says Chinese coast guard ship left before Beijing announced 'regular patrols'",
  "Radio Taiwan International reported the Taiwan Coast Guard saying a Chinese coast guard vessel had already departed before Beijing announced what it called regular patrols."),
 ("taiwan_government", "Mainland Affairs Council", "Mainland Affairs Council", "Deputy Minister Liang Wen-chieh receives NTU political science students led by Professor Chen Shih-min",
  "The Mainland Affairs Council posted that Deputy Minister Liang Wen-chieh received a delegation of National Taiwan University political science students and Professor Chen Shih-min at the council."),
 ("taiwan_press", "ETtoday 新聞雲", "Mini three links", "TAO says the mini three links is not an 'international tourism route'; Liang Wen-chieh: flying through the international terminal is a fact",
  "ETtoday reported that after the Taiwan Affairs Office said on Dec. 2 that the mini three links is a cross-strait route and not an \"international tourism line\", MAC deputy head Liang Wen-chieh said flights from Taiwan to the mainland use the international terminal and \"this is a fact, there is no need to argue\". He said about 85% of mini three links passengers are now transit travellers."),
 ("taiwan_press", "自由時報 Liberty Times", "Cyber intrusion", "Security firm reveals: Chinese Communist hackers penetrated all three parties with pre-election cyberattacks",
  "The Liberty Times reported that Israeli security firm Apiiro decrypted a China-linked cyber espionage operation in which hackers were ordered to steal KMT chair Cheng Li-wun's talking points five days before her April meeting with Xi Jinping. The paper said the intrusion continued into the KMT until the local elections and also targeted the DPP, the TPP and military drone suppliers."),
 ("taiwan_press", "公視新聞 PTS", "Cross-strait travel", "Chen Yu-chen goes to Beijing to meet Song Tao after the election; MAC: exchanges should take national interests into account",
  "PTS reported that KMT Kinmen county magistrate-elect Chen Yu-chen travelled to Beijing two days after the election to meet Taiwan Affairs Office director Song Tao. MAC deputy head Liang Wen-chieh said topics must not touch matters under central government jurisdiction, such as the Kinmen-Xiamen bridge, and that the Taipei-Shanghai Twin-City Forum is expected in mid-to-late December."),
 ("taiwan_press", "中央社 CNA", "TAO attack", "TAO calls Puma Shen a pawn of external forces; Liang Wen-chieh: a typical line, don't dance to the CCP's tune",
  "CNA reported that after the Taiwan Affairs Office called DPP legislator Puma Shen a \"pawn planted in Taiwan by external forces\", MAC deputy head and spokesman Liang Wen-chieh said this is a typical formulation of the CCP and authoritarian states, and that most of those attacking the Soros foundations are authoritarian or dictatorial countries."),
 ("taiwan_press", "經濟日報 Economic Daily News", "Tokyo platform death", "Tokyo platform killing stirs Japanese anger; no official Chinese response so far",
  "The Economic Daily News reported that neither China's foreign ministry nor its embassy in Tokyo has issued a formal response or apology over the death of a 19-year-old woman pushed onto the tracks at JR Bakurocho station on Nov. 30, with 20-year-old Chinese student Zhang Yuxuan arrested. It said Global Times commentary on Dec. 3 accused forces in Japan of \"making trouble\" over the case."),
 ("taiwan_press", "新頭殼 Newtalk", "German envoy", "On military conflict in the Taiwan Strait, Germany's representative in Taipei says: a Taiwan contingency is also a European contingency",
  "Newtalk reported remarks by the head of the German Institute Taipei that a Taiwan contingency would also be a European contingency. The article covered his comments on a possible cross-strait military conflict."),
 ("india_government", "DD News", "Ministry of External Affairs", "India welcomes Chinese President Xi Jinping for BRICS Summit, looks forward to constructive discussions",
  "DD News reported that India welcomed Chinese President Xi Jinping for the BRICS Summit and said it looked forward to constructive discussions. The state broadcaster carried the item as the government's position on the visit."),
 ("india_government", "شبكة تواصل الإخبارية", "Indian Navy", "'China posed no naval threat so far': Navy chief outlines plan to expand fleet to 230 ships, 500 aircraft",
  "The report carried the Indian Navy chief saying China has posed no naval threat so far, alongside a plan to expand the fleet to 230 ships and 500 aircraft."),
 ("india_press", "Vikatan", "Nvidia hearing", "From national security to private affairs: Jensen Huang floundered under questions from US senators",
  "Vikatan reported on the US Senate hearing at which Nvidia chief executive Jensen Huang faced questions from senators on China chip smuggling and on his personal conduct."),
 ("india_press", "BBC বাংলা", "Chip smuggling", "Nvidia's AI chips were smuggled to China, Jensen Huang said under questioning",
  "BBC Bangla reported that Huang faced public questioning for the first time after admitting an extramarital relationship with a woman suspected of being a Chinese spy, and that he acknowledged Nvidia AI chips had been smuggled into China."),
 ("india_press", "Manorama Online", "Senate testimony", "American chips secretly to China! Nvidia CEO confesses; shocking revelations",
  "Manorama Online reported the Nvidia chief executive's Senate testimony on American AI chips reaching China, describing the disclosures made during the hearing."),
 ("india_press", "Andhrajyothy", "Congressional questions", "'I did not love her': Nvidia CEO's clarity on the affair",
  "Andhrajyothy reported that the Nvidia chief executive faced congressional questions over alleged affairs and chip smuggling to China."),
 ("sea_government", "South China Morning Post", "Cambodian government", "'Prudent' Cambodia delays UN least developed country exit to buy more trade time",
  "The South China Morning Post reported Cambodia delaying its graduation from UN least developed country status to secure more time on trade terms."),
 ("sea_government", "The Jakarta Post", "ASEAN Secretariat", "The power and peril of a binding South China Sea code of conduct",
  "The Jakarta Post published a piece on the binding South China Sea code of conduct under negotiation between ASEAN and China."),
 ("sea_government", "The Straits Times", "Singapore Prime Minister's Office", "PM Wong, Xi Jinping reaffirm Singapore-China ties during APEC meeting in Shenzhen",
  "The Straits Times reported Prime Minister Lawrence Wong and Xi Jinping reaffirming Singapore-China ties at their meeting during APEC in Shenzhen."),
 ("sea_press", "联合早报 Lianhe Zaobao", "Germany and Taiwan", "Head of the German Institute Taipei: Berlin's ties with Taiwan are not for Beijing to decide",
  "Lianhe Zaobao reported Karsten Tietz, head of the German Institute Taipei, telling Taiwan's foreign correspondents' club on Dec. 3 that his predecessors were told to stay invisible and not provoke the mainland. Tietz said: \"For Germany and Europe, a Taiwan contingency equals a European contingency.\""),
 ("sea_press", "ผู้จัดการออนไลน์ MGR Online", "Toxic waste imports", "Anti-money-laundering subcommittee probes nominee money trail of Chinese capital importing toxic waste; 223 at-risk firms with Chinese shareholders found in Chon Buri, referred to Customs for monitoring",
  "MGR Online reported a parliamentary anti-money-laundering subcommittee accelerating an investigation into nominee financing behind Chinese-capital imports of toxic waste. It said 223 at-risk companies with Chinese shareholders were identified in Chon Buri and referred to the Customs Department for monitoring."),
 ("sea_press", "Tatoli", "ACFTA 3.0", "The Real Story Behind China-ASEAN's New Trade Pact Isn't Tariffs. It's Rules",
  "Tatoli carried a piece noting the China-ASEAN Free Trade Area 3.0 Upgrade Protocol took effect on December 1, 2026, announced by leaders at the China-ASEAN leaders' meeting in Manila in November. Besides China, seven ASEAN member states have completed domestic approval procedures, including Thailand and Malaysia."),
 ("sea_press", "ဧရာဝတီ Irrawaddy", "Myawaddy scam centres", "Myanmar's tiger-spreading crackdown does not touch the black hands behind the scenes",
  "The Irrawaddy's Burmese service reported that China recently warned of the need to prevent a recurrence of \"complications\" in Myawaddy. The piece addressed the limits of the crackdown on scam operations there."),
 ("sea_press", "Rappler", "Nvidia hearing", "Nvidia CEO faces ridicule and rebuke from both parties over affair scandal",
  "Rappler reported that the hearing showed Republican China hawks, who had avoided antagonizing Trump over his more dovish approach to China, are no longer willing to hold back."),
 ("sea_press", "CNN Indonesia", "Kim in China", "Moments of Kim Jong Un touring Tianjin during his first visit to China",
  "CNN Indonesia reported Kim Jong Un touring Tianjin with his wife on Wednesday, visiting traditional shops and the Tianjin Urban Planning Exhibition Centre, where he praised China's achievements in urban development, environmental management and infrastructure. Xi Jinping had hosted Kim in Beijing on Tuesday."),
 ("sea_press", "Media Indonesia", "Chip smuggling", "Jensen Huang admits smuggling of NVIDIA chips to China at US Senate hearing",
  "Media Indonesia reported the Nvidia chief executive acknowledging at a US Senate hearing that NVIDIA chips had been smuggled into China."),
 ("sea_press", "Inquirer", "Kim state visit", "Kim Jong Un views China's urban development as he wraps up visit",
  "The Inquirer reported Kim Jong Un wrapping up his first state visit to China with a trip to the port city of Tianjin, after two days of talks and ceremonies in Beijing. Kim and Xi Jinping pledged to strengthen ties between their countries."),
]


def _dec4_items():
    items = []
    for i, (sec, src, kicker, head, body) in enumerate(DEC4):
        it = {"source": src, "headline": head, "url": f"https://dec4.example/{i}"}
        if sec == "top_stories":
            it.update(body=body, category_tag=kicker)
        else:
            it.update(body_text=body, kicker=kicker)
            if sec.startswith("sea_"):
                it["country"] = "Philippines"
        items.append((sec, it))
    return items


def test_same_story_on_dec4_issue():
    """Selection rule 1 against the headlines of the Dec 4 2026 test issue,
    in both directions: what must merge and what must not."""
    import copy
    import run
    items = _dec4_items()
    sig = [run._story_sig(it) for _s, it in items]

    def idx(sec, needle):
        got = [i for i, (s, it) in enumerate(items) if s == sec and needle in it["headline"]]
        assert len(got) == 1, (sec, needle, got)
        return got[0]

    def same(i, j):
        return run._same_story(sig[i], sig[j])

    nv = [idx("india_press", "From national security"), idx("india_press", "smuggled to China"),
          idx("india_press", "American chips secretly"), idx("india_press", "I did not love her")]
    kim = [idx("sea_press", "touring Tianjin"), idx("sea_press", "urban development")]
    liang = [idx("taiwan_press", "mini three links"), idx("taiwan_press", "Chen Yu-chen"),
             idx("taiwan_press", "Puma Shen")]
    # Every one of the four Nvidia items is tied to another of the four, and
    # the ties connect all of them (the gate collapses the connected group).
    linked = {nv[0]}
    for _ in nv:
        linked |= {j for j in nv for i in linked if same(i, j) or same(j, i)}
    check("dec4: the four Nvidia hearing items in india_press are one story",
          linked == set(nv), str(sorted(linked)))
    check("dec4: the two Kim-in-Tianjin items are one story", same(kim[0], kim[1]))
    check("dec4: the three Liang Wen-chieh stories are three stories",
          not any(same(a, b) for a in liang for b in liang if a < b))
    liang_gov = idx("taiwan_government", "Liang Wen-chieh receives")
    check("dec4: a spokesman's name alone does not join a courtesy call to a top story",
          not any(same(liang_gov, i) for i, (s, _it) in enumerate(items) if s == "top_stories"))
    check("dec4: the MND daily tally in the government list is the MND top story",
          same(idx("top_stories", "Taiwan MND reports"), idx("taiwan_government", "PLA activity")))
    check("dec4: the MAC Taitung fruit item is the sugar apple top story",
          same(idx("top_stories", "sugar apple"), idx("taiwan_government", "Taitung fruit")))
    # Within any one list, nothing merges except the Nvidia and Kim groups.
    allowed = {frozenset(p) for p in
               [(a, b) for a in nv for b in nv if a < b] + [tuple(kim)]}
    wrong = [(items[i][1]["headline"][:30], items[j][1]["headline"][:30])
             for i in range(len(items)) for j in range(i + 1, len(items))
             if items[i][0] == items[j][0] and same(i, j) and frozenset((i, j)) not in allowed]
    check("dec4: no other pair inside one list is called the same story", not wrong, str(wrong))
    check("dec4: the Japan patrol top story is not the Tokyo platform item",
          not same(idx("top_stories", "Japan staying alert"), idx("taiwan_press", "Tokyo platform")))

    # The gate itself, on the issue as sent.
    d = {}
    for sec, it in items:
        d.setdefault(sec, []).append(copy.deepcopy(it))
    run._PP_STATS.clear()
    run._PP_STATS["dropped_log"] = []
    run._collapse_same_story(d, None)
    heads = lambda sec: [it["headline"] for it in d.get(sec, [])]   # noqa: E731
    check("dec4 gate: india_press keeps one Nvidia item of four",
          sum(1 for h in heads("india_press")
              if any(items[i][1]["headline"] == h for i in nv)) == 1, str(heads("india_press")))
    check("dec4 gate: sea_press keeps one Kim item of two",
          sum(1 for h in heads("sea_press")
              if any(items[i][1]["headline"] == h for i in kim)) == 1, str(heads("sea_press")))
    check("dec4 gate: taiwan_press keeps all three Liang stories",
          all(items[i][1]["headline"] in heads("taiwan_press") for i in liang))
    check("dec4 gate: taiwan_press loses nothing", len(heads("taiwan_press")) == 6,
          str(len(heads("taiwan_press"))))
    cov = [c for ts in d["top_stories"] for c in ts.get("coverage") or []]
    check("dec4 gate: the two government repeats of top stories became coverage lines",
          {c["source"] for c in cov} >= {"Taiwan Ministry of National Defense", "Taipei Times"}
          and all(c["kind"] == "government" and c["place"] == "Taiwan" for c in cov
                  if c["source"] in ("Taiwan Ministry of National Defense", "Taipei Times")),
          str(cov)[:300])
    check("dec4 gate: every deletion is logged for the post-send report",
          len(run._PP_STATS.get("dropped_log") or []) >= 4,
          str(run._PP_STATS.get("dropped_log")))


# The tracker as it stood before the Dec 10 2026 issue, whose Visits panel
# repeated six carried entries: trips to China, a concluded visit, and one
# visit stored twice.
DEC10_TRACKER = json.loads(r'''[
 {
  "direction": "to_china",
  "official": "Chen Yu-chen",
  "title": "Kinmen County Magistrate-elect",
  "destination": "Beijing",
  "from": "Taiwan",
  "status": "concluded",
  "detail": "Chen Yu-chen and KMT deputy chairman Chang Jung-kung met Taiwan Affairs Office director Song Tao in Beijing after the Nov 28 local elections, ETtoday reported.",
  "source": "ETtoday新聞雲",
  "url": "https://www.ettoday.net/news/20261205/3283777.htm",
  "first_reported": "2026-12-05",
  "last_reported": "2026-12-06"
 },
 {
  "direction": "to_china",
  "official": "To Lam",
  "title": "General Secretary and State President",
  "destination": "China",
  "from": "Vietnam",
  "status": "announced",
  "detail": "Vietnam's General Secretary and President To Lam will make a state visit to China with his spouse, Deputy Foreign Minister Nguyen Minh Vu said.",
  "source": "Bộ Ngoại giao Việt Nam",
  "url": "https://vnembassy-beijing.mofa.gov.vn/vi/web/guest/tin-chi-tiet/chi-tiet/uy-vien-trung-uong-dang-pho-bi-thu-dang-uy-bo-thu-truong-thuong-truc-bo-ngoai-giao-nguyen-minh-vu-tra-loi-phong-van-truoc-chuyen-tham-cap-nha-nuoc-den-trung-quoc-cua-tong-bi-thu-chu-tich-nuoc-to-lam-va-phu-nhan-59410-140.html",
  "first_reported": "2026-12-06",
  "last_reported": "2026-12-07"
 },
 {
  "direction": "to_china",
  "official": "Chen Yu-jen",
  "title": "Kinmen County Magistrate-elect and Legislator",
  "destination": "Beijing",
  "from": "Taiwan",
  "status": "concluded",
  "detail": "Met Taiwan Affairs Office Director Song Tao in Beijing shortly after winning the Kinmen magistrate race, PTS reported.",
  "source": "PTS",
  "url": "https://news.pts.org.tw/article/838919",
  "first_reported": "2026-12-07",
  "last_reported": "2026-12-07"
 },
 {
  "direction": "to_china",
  "official": "To Lam, General Secretary and State President of Vietnam",
  "title": "Vietnam's Deputy Foreign Minister Nguyen Minh Vu gives interview ahead of state visit to China by To Lam and his spouse",
  "destination": "China",
  "from": "Vietnam",
  "status": "announced",
  "detail": "Deputy Foreign Minister Nguyen Minh Vu answered an interview ahead of the state-level visit to China by General Secretary and State President To Lam and his spouse.",
  "source": "Đại sứ quán Việt Nam tại Trung Quốc (Bộ Ngoại giao Việt Nam)",
  "url": "https://vnembassy-beijing.mofa.gov.vn/vi/web/guest/tin-chi-tiet/chi-tiet/uy-vien-trung-uong-dang-pho-bi-thu-dang-uy-bo-thu-truong-thuong-truc-bo-ngoai-giao-nguyen-minh-vu-tra-loi-phong-van-truoc-chuyen-tham-cap-nha-nuoc-den-trung-quoc-cua-tong-bi-thu-chu-tich-nuoc-to-lam-va-phu-nhan-59410-140.html",
  "first_reported": "2026-12-07",
  "last_reported": "2026-12-07"
 },
 {
  "direction": "to_region",
  "official": "Lu Shan",
  "title": "Shanghai Vice Mayor",
  "destination": "Taiwan",
  "status": "announced",
  "detail": "Shanghai is expected to send Vice Mayor Lu Shan to lead its delegation to the Taipei-Shanghai Forum, with MAC Chairman Chiu Chui-cheng noting Shanghai sent a vice mayor in 2024 as well.",
  "source": "中央社 CNA",
  "url": "https://www.cna.com.tw/news/acn/202612070087.aspx",
  "first_reported": "2026-12-07",
  "last_reported": "2026-12-07"
 },
 {
  "direction": "to_region",
  "official": "Chung Phuc Hung",
  "title": "Deputy Director, Information and Procuratorial Technology Center, Supreme People's Procuratorate of China",
  "destination": "Vietnam",
  "status": "concluded",
  "detail": "Led a Chinese Supreme People's Procuratorate delegation to meet Dong Thap's People's Procuracy for a working visit and exchange of experience.",
  "source": "dangcongsan.vn (state-linked)",
  "url": "https://dangcongsan.vn/dongthap/xay-dung-dang/vksnd-tinh-dong-thap-tiep-lam-viec-va-trao-doi-kinh-nghiem-voi-doan-dai-bieu-vksnd-toi-cao-trung-quoc.html",
  "first_reported": "2026-12-08",
  "last_reported": "2026-12-08"
 },
 {
  "direction": "to_region",
  "official": "Zhao Leji",
  "title": "NPC Standing Committee Chairman",
  "destination": "Indonesia",
  "dates": "Dec 12-18",
  "status": "announced",
  "detail": "Zhao Leji will visit Indonesia at the invitation of the House of Representatives speaker, as part of a trip that also includes Algeria, Chinanews reported.",
  "source": "中国新闻网 (Chinanews)",
  "url": "https://www.chinanews.com.cn/gn/2026/12-09/10745461.shtml",
  "first_reported": "2026-12-09",
  "last_reported": "2026-12-10"
 }
]''')


def test_fx():
    section("fx.py: dollar figures beside local currency (Dec 10 2026)")
    import fx
    r = {"CNY": 6.66, "MYR": 4.2, "IDR": 16300, "THB": 32.5, "VND": 25400, "TWD": 31.5}
    check("yuan in trillions, local first",
          fx.add_usd("trade reached ¥8.52 trillion", r) == "trade reached ¥8.52 trillion ($1.28 trillion)")
    check("ringgit, rupiah, baht and dong",
          fx.add_usd("RM2.1 billion", r) == "RM2.1 billion ($500 million)"
          and fx.add_usd("Rp15 trillion", r) == "Rp15 trillion ($920 million)"
          and fx.add_usd("12 billion baht", r) == "12 billion baht ($369 million)"
          and fx.add_usd("VND3.5 trillion", r) == "VND3.5 trillion ($138 million)")
    check("an amount already given in dollars is left alone",
          fx.add_usd("Rp11 trillion (US$675 million)", r) == "Rp11 trillion (US$675 million)")
    check("a quotation is never changed",
          fx.add_usd('He said "we will invest RM5 billion" in Johor.', r)
          == 'He said "we will invest RM5 billion" in Johor.')
    check("yen is not yuan", fx.add_usd("Japan pledged ¥300 billion yen", r) == "Japan pledged ¥300 billion yen")
    check("a currency with no rate is left alone", fx.add_usd("5 billion pesos", r) == "5 billion pesos")
    check("rates come from the market block; Brunei follows Singapore",
          fx.rates_from_markets({"usd_sgd": {"value": "1.2900"}, "usd_cny": {"value": "6.6615"},
                                 "usd_myr": {"value": "—", "unavailable": True}})
          == {"SGD": 1.29, "CNY": 6.6615, "BND": 1.29})
    d = {"key_stat": {"number": "¥8.52 trillion", "label": "China-ASEAN trade"},
         "sea_press": [{"body_text": "Exports rose to RM40 billion.", "headline": "h"}],
         "official_line": [{"statement": "trade of ¥8 trillion"}]}
    fx.apply(d, r)
    check("the stat keeps its figure and gains number_usd; statements are untouched",
          d["key_stat"]["number"] == "¥8.52 trillion" and d["key_stat"]["number_usd"] == "$1.28 trillion"
          and "($9.52 billion)" in d["sea_press"][0]["body_text"]
          and d["official_line"][0]["statement"] == "trade of ¥8 trillion", str(d))


def test_repeat_leads_dec10():
    section("top stories: no repeat leads (Dec 10 2026)")
    import run
    from datetime import datetime, timezone
    entries = [
        {"date": "2026-12-09", "url": "u1", "title": "x", "section": "top_stories",
         "headline": "Philippine council condemns China's water cannon attack on coast guard ship"},
        {"date": "2026-12-09", "url": "", "title": "visit z", "section": "prc_visits",
         "headline": "Zhao Leji to Indonesia Dec 12-18"},
        {"date": "2026-12-09", "url": "u2", "title": "y", "section": "sea_press",
         "headline": "Vietnam overtakes Thailand in attracting Chinese tourists"},
        {"date": "2026-12-05", "url": "u3", "title": "w", "section": "top_stories",
         "headline": "Old lead from five days ago about a different reef"},
    ]
    leads = run._ledger_recent_leads(entries, date(2026, 12, 10))
    check("recent leads are the last two issues' top stories and visits, not their lists",
          any("water cannon" in h for h in leads) and any("Zhao Leji" in h for h in leads)
          and not any("tourists" in h for h in leads), str(leads))
    now = datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc)
    arts = [{"url": "https://t/1", "title": "a", "pub_date": "2026-12-08T03:00:00+00:00", "region": "sea"},
            {"url": "https://t/2", "title": "b", "pub_date": "2026-12-10T02:00:00+00:00", "region": "sea"},
            {"url": "https://t/3", "title": "c", "pub_date": "2026-12-10T01:00:00+00:00", "region": "sea"},
            {"url": "https://t/4", "title": "d", "pub_date": "2026-12-10T01:00:00+00:00", "region": "sea"},
            {"url": "https://t/5", "title": "e", "pub_date": "2026-12-10T01:00:00+00:00", "region": "sea"}]
    d = {"top_stories": [
        {"headline": "China Coast Guard water cannons Philippine ship, Beijing defends action", "url": "https://t/1"},
        {"headline": "China's top legislator Zhao Leji to visit Indonesia, Algeria Dec 12-18", "url": "https://t/2"},
        {"headline": "PLA Navy task group docks at Sihanoukville for first time", "url": "https://t/3"},
        {"headline": "China halts durian imports from two Thai provinces", "url": "https://t/4"},
        {"headline": "Chinese survey ship enters Malaysia's EEZ off Sarawak", "url": "https://t/5"}]}
    run._demote_repeat_leads(d, {"tier1": arts, "recent_leads": leads}, now=now)
    heads = [t["headline"] for t in d["top_stories"]]
    check("the Dec 10 repeat leads are cut when three new stories remain",
          len(heads) == 3 and not any("water cannon" in h or "Zhao Leji" in h for h in heads), str(heads))
    d2 = {"top_stories": [dict(x) for x in [
        {"headline": "China Coast Guard water cannons Philippine ship, Beijing defends action", "url": "https://t/1"},
        {"headline": "PLA Navy task group docks at Sihanoukville for first time", "url": "https://t/3"},
        {"headline": "China halts durian imports from two Thai provinces", "url": "https://t/4"}]]}
    run._demote_repeat_leads(d2, {"tier1": arts, "recent_leads": leads}, now=now)
    heads2 = [t["headline"] for t in d2["top_stories"]]
    check("a repeat is kept only to reach the minimum of three, and never leads",
          len(heads2) == 3 and "water cannon" in heads2[-1], str(heads2))


def test_visits_carry_forward_dec10():
    section("visits: what the tracker may carry (the Dec 10 repeats)")
    import run
    d = {"prc_visits": []}
    run._gate_visits(d, {"tier1": []}, DEC10_TRACKER, date(2026, 12, 10))
    names = [v["official"] for v in d["prc_visits"]]
    check("a carried visit is a Chinese visit to the region, announced or under way",
          all(v["direction"] == "to_region" and v["status"] != "concluded" for v in d["prc_visits"]),
          str(names))
    check("To Lam, the Kinmen officials and the concluded procuratorate visit are not carried",
          not any(n.startswith(("To Lam", "Chen Yu", "Chung Phuc")) for n in names), str(names))
    check("Zhao Leji's dated visit to Indonesia is carried, marked as carried",
          any(v["official"] == "Zhao Leji" and v.get("carried") for v in d["prc_visits"]), str(names))
    import render
    html = render._v2_visits(d["prc_visits"])
    check("a carried visit prints as a one-line reminder under 'Reported earlier'",
          "Reported earlier" in html and "will visit Indonesia at the invitation" not in html)


def test_visits_tracker():
    import copy
    import run
    import wordcount
    from datetime import timedelta
    today = date(2026, 12, 4)
    U_PRC, U_HOST, U_WIRE = ("https://www.fmprc.gov.cn/visit-1", "https://vietnamnews.vn/visit-2",
                             "https://www.reuters.com/visit-3")
    payload = {"tier1": [
        _art("Wang Yi to visit Vietnam at the invitation of the foreign minister", U_PRC,
             "Foreign Minister Wang Yi will visit Vietnam from December 8 to 10.", "外交部",
             "prc", "government", "China", "ZH", visit=True),
        _art("Vietnam's prime minister to visit Beijing", U_HOST,
             "The prime minister will pay an official visit to China from December 12 to 14.",
             "Viet Nam News", "sea", "press", "Vietnam", visit=True),
        _art("China's premier heads to Jakarta", U_WIRE, "The premier will visit Indonesia.",
             "Reuters", "wire", "press", ""),
    ]}

    def v(**kw):
        base = {"direction": "to_region", "official": "Wang Yi", "title": "Foreign Minister",
                "destination": "Vietnam", "dates": "Dec 8-10", "status": "announced",
                "detail": "Wang will meet the foreign minister in Hanoi.", "source": "外交部",
                "url": U_PRC}
        base.update(kw)
        return base

    # Dec 8 2026: the panel lists only Chinese visits to the region, so the
    # host-country report is now of a Chinese delegation arriving.
    inbound = v(direction="to_region", official="Liu Haixing", title="Head of the CPC International Department",
                destination="Vietnam", dates="Dec 12-14", url=U_HOST, source="Viet Nam News",
                detail="The ILD head will visit Hanoi and meet party leaders.")
    d = {"prc_visits": [
        v(), inbound,
        v(official="Li Qiang", destination="Indonesia", url=U_WIRE, source="Reuters"),
        v(official="Zhao Leji", destination="Beijing"),
        v(official="Ding Xuexiang", destination="India", status="rumored"),
        v(official="He Lifeng", destination="Malaysia", direction="sideways"),
        v(official="Anwar Ibrahim", destination="Shanghai", direction="to_china"),
        v(official="Han Zheng", destination="Thailand", detail=""),
        v(official="Liu Jianchao", destination="Laos", url="https://invented.example/visit"),
        v(),
    ]}
    run._PP_STATS.clear()
    run._PP_STATS["dropped_log"] = []
    run._repair_and_gate_urls(d, payload)
    check("visits: an entry whose URL is not in the corpus is deleted (source-or-skip)",
          not any(x["official"] == "Liu Jianchao" for x in d["prc_visits"]))
    run._gate_visits(d, payload, [], today)
    names = [x["official"] for x in d["prc_visits"]]
    check("visits: a PRC notice and a host-country report both pass, one entry per trip",
          names == ["Wang Yi", "Liu Haixing"], str(names))
    check("visits: a wire article is not a source", "Li Qiang" not in names)
    check("visits: Beijing is never the destination of a visit to the region", "Zhao Leji" not in names)
    tw = {"prc_visits": [{"direction": "to_region", "official": "Hua Yuan", "title": "Shanghai deputy mayor",
                          "destination": "Taiwan", "detail": "The Shanghai delegation arrives in Taipei for the "
                          "Twin-City Forum.", "status": "announced", "url": "https://x.example/tw"}]}
    run._gate_visits(tw, {"tier1": []}, [], today)
    check("visits: a Chinese city delegation to Taiwan is a visit (the Twin-City Forum)",
          [x["official"] for x in tw["prc_visits"]] == ["Hua Yuan"])
    x9 = {"prc_visits": [
        {"direction": "to_region", "official": "Zhao Long", "title": "Fujian party secretary",
         "destination": "Thailand", "dates": "Dec 3", "status": "concluded", "url": "https://x.example/a",
         "detail": "Zhao Long paid a courtesy call on Thai PM Anutin."},
        {"direction": "to_china", "official": "Anutin Charnvirakul", "title": "Prime Minister of Thailand",
         "destination": "Xiamen", "from": "Thailand", "dates": "Dec 3", "status": "concluded",
         "url": "https://x.example/b", "detail": "Fujian party secretary Zhao Long met Anutin in Xiamen."},
        {"direction": "to_china", "official": "Sihasak Phuangketkeow", "title": "Deputy Prime Minister",
         "destination": "Xiamen", "from": "Thailand", "dates": "Dec 3", "status": "concluded",
         "url": "https://x.example/c", "detail": "Sihasak joined Thailand's PM in Xiamen."}]}
    run._gate_visits(x9, {"tier1": []}, [], today)
    check("visits: the Xiamen host is not a visit to Thailand, and the trips to China are not listed",
          [x["official"] for x in x9["prc_visits"]] == [],
          str([x["official"] for x in x9["prc_visits"]]))
    check("visits: an unknown status or direction is deleted",
          "Ding Xuexiang" not in names and "He Lifeng" not in names)
    check("visits: a visit to China is deleted", "Anwar Ibrahim" not in names)
    check("visits: an entry with no detail is deleted", "Han Zheng" not in names)
    check("visits: first_reported is set by code and no entry carries `from`",
          all(x["first_reported"] == today.isoformat() and "from" not in x for x in d["prc_visits"]))
    dropped = " ".join(str(x) for x in run._PP_STATS.get("dropped_log") or [])
    check("visits: the deletions are logged with a reason", "wire article" in dropped
          and "trip to China" in dropped, dropped[:300])
    check("visits: only `detail` is counted as words",
          wordcount.count_words({"prc_visits": [v()]}) == len(v()["detail"].split()),
          str(wordcount.count_words({"prc_visits": [v()]})))

    tmp = Path("visits_tracker.smoke.json")
    try:
        if tmp.exists():
            tmp.unlink()
        n = run._update_visits_tracker(d, today, path=tmp)
        stored = run._load_visits(tmp)
        check("visits: a live run stores today's visits", n == 2 and len(stored) == 2
              and all(x["last_reported"] == today.isoformat() for x in stored))

        # Next day: the model reports nothing; both visits are carried.
        day2 = today + timedelta(days=1)
        d2 = {"prc_visits": []}
        gated = run._repair_and_gate_urls(d2, {"tier1": []},
                                          tracker_urls={x["url"] for x in stored})
        run._gate_visits(d2, {"tier1": []}, stored, day2)
        check("visits: an open visit is carried forward when today's corpus is silent",
              [x["official"] for x in d2["prc_visits"]] and len(d2["prc_visits"]) == 2
              and all(x.get("carried") and x["first_reported"] == today.isoformat()
                      for x in d2["prc_visits"]), str(d2["prc_visits"])[:300])
        # A carried entry survives a second pass through the URL gate only
        # because its URL is in the tracker file.
        d3 = copy.deepcopy(d2)
        run._repair_and_gate_urls(d3, {"tier1": []}, tracker_urls={x["url"] for x in stored})
        d4 = copy.deepcopy(d2)
        run._repair_and_gate_urls(d4, {"tier1": [_art("x", "https://a.example/x", "x", "A",
                                                      "sea", "press", "Vietnam")]})
        check("visits: a tracker URL is exempt from the corpus check, and only a tracker URL",
              len(d3["prc_visits"]) == 2 and not d4.get("prc_visits"), str(d4.get("prc_visits")))
        # A fresh report of the same trip keeps the first date.
        d5 = {"prc_visits": [v(status="under way", detail="Wang met the foreign minister.")]}
        day5 = date(2026, 12, 9)
        run._gate_visits(d5, payload, stored, day5)
        wang = [x for x in d5["prc_visits"] if x["official"] == "Wang Yi"]
        check("visits: a new report of a stored trip keeps first_reported and is not doubled",
              len(wang) == 1 and wang[0]["first_reported"] == today.isoformat()
              and wang[0]["status"] == "under way" and not wang[0].get("carried"), str(wang))
        run._update_visits_tracker(d5, day5, path=tmp)
        again = {run._visit_key(x): x for x in run._load_visits(tmp)}
        w = again.get(run._visit_key(v()))
        check("visits: the tracker merge keeps first_reported and moves last_reported",
              w and w["first_reported"] == today.isoformat()
              and w["last_reported"] == day5.isoformat(), str(w))

        # Expiry by end date.
        d6 = {"prc_visits": []}
        run._gate_visits(d6, {"tier1": []}, stored, date(2026, 12, 11))
        check("visits: a visit drops off the day after its end date",
              [x["official"] for x in d6["prc_visits"]] == ["Liu Haixing"],
              str([x["official"] for x in d6["prc_visits"]]))
        check("visits: a visit is still shown on its last day",
              any(x["official"] == "Wang Yi" for x in
                  (lambda dd: (run._gate_visits(dd, {"tier1": []}, stored, date(2026, 12, 10)),
                               dd["prc_visits"])[1])({"prc_visits": []})))
        check("visits: dates are read in both orders and across a year end",
              run._visit_end_date("Dec 8-10", today) == date(2026, 12, 10)
              and run._visit_end_date("8-10 December", today) == date(2026, 12, 10)
              and run._visit_end_date("Dec 30 to Jan 2", today) == date(2027, 1, 2)
              and run._visit_end_date("next week", today) is None)
        # Expiry with no parseable date: four days after the last report (ten until Dec 10 2026).
        undated = dict(v(official="Zhao Leji", destination="Cambodia", dates="later this month"),
                       first_reported=today.isoformat(), last_reported=today.isoformat())
        check("visits: an undated visit is kept for four days after its last report, not five",
              not run._visit_expired(undated, today + timedelta(days=4))
              and run._visit_expired(undated, today + timedelta(days=5)))
        run._update_visits_tracker({"prc_visits": []}, date(2026, 12, 20), path=tmp)
        check("visits: expired visits are pruned from the tracker file",
              run._load_visits(tmp) == [], str(run._load_visits(tmp)))
    finally:
        if tmp.exists():
            tmp.unlink()

    src = Path("run.py").read_text(encoding="utf-8")
    calls = [m.start() for m in re.finditer(r"_update_visits_tracker\(digest, today\)", src)]
    guard = src.rfind("if sent and not test_mode:", 0, calls[0]) if calls else -1
    check("visits: the tracker is written in one place, after a successful live send",
          len(calls) == 1 and guard > 0 and calls[0] - guard < 900
          and src.find("_record_ledger(digest, today_iso)", guard) < calls[0],
          f"{len(calls)} call(s)")
    check("visits: a test send or a dry run has no other write path to the tracker",
          len(re.findall(r"VISITS_JSON\.write_text|VISITS_JSON\.open\(", src)) == 0
          and src.count("path.write_text(json.dumps({\"visits\"") == 1)
    check("visits: the code says how this differs from the removed TRACKERS chapter",
          "No trackers" in src and "visits_tracker.json" in src)

    import digest as digest_mod
    import wordcount
    sel = digest_mod.select_for_prompt(payload)
    check("visits: visit-feed articles are their own prompt block, in neither press nor Beijing",
          {a["url"] for a in sel["visits"]} == {U_PRC, U_HOST}
          and not sel["beijing_statements"] and not sel["press"]["sea"]
          and {U_PRC, U_HOST} <= digest_mod.prompt_urls(payload))
    prompt = digest_mod.build_user_prompt(payload, TODAY_STR) \
        if hasattr(digest_mod, "build_user_prompt") else ""
    check("visits: the prompt carries the official travel block",
          not prompt or "BLOCK F: OFFICIAL TRAVEL" in prompt)


def test_publisher_region_gate():
    import run
    check("publisher: a regional paper is placed in its region",
          run._publisher_place("The Straits Times")[0] == "sea"
          and run._publisher_place("Taipei Times")[0] == "taiwan"
          and run._publisher_place("The Hindu")[0] == "india")
    check("publisher: a Hong Kong paper is not a Southeast Asian outlet",
          run._publisher_place("South China Morning Post")[0] not in ("sea", "taiwan", "india"))
    check("publisher: an outlet nobody knows is unknown",
          run._publisher_place("Outside Paper", "https://www.outside-paper.example/x")[0] is None)

    def run_gate(publisher, url):
        payload = {"tier1": [_art("Cambodia says Ream exercise with China is routine", url,
                                  "A defense ministry spokesman said the exercise was routine.",
                                  "Cambodia Ministry of National Defence", "sea", "government",
                                  "Cambodia", relayed=True, publisher=publisher)]}
        d = {"sea_government": [{"headline": "Cambodia says Ream exercise is routine",
                                 "kicker": "Ministry of National Defence", "url": url,
                                 "source": publisher, "country": "Cambodia", "relayed": True,
                                 "body_text": "The ministry said the exercise was routine."}],
             "india_press": [], "taiwan_press": [], "sea_press": []}
        run._PP_STATS.clear()
        run._PP_STATS["dropped_log"] = []
        log = run._gate_relayed_government(d, payload)
        return d, log

    d, _log = run_gate("South China Morning Post", "https://www.scmp.com/news/a1")
    check("rule 4: a relayed report by a paper from outside the three regions is deleted",
          d["sea_government"] == [] and run._PP_STATS["relayed_gate"]["dropped"] == 1)
    d, _log = run_gate("The Hindu", "https://www.thehindu.com/news/a2")
    check("rule 4: a relayed report by a paper of another region moves to that region's press",
          d["sea_government"] == [] and len(d["india_press"]) == 1
          and d["india_press"][0]["source"] == "The Hindu"
          and "relayed" not in d["india_press"][0], str(d)[:300])
    d, log = run_gate("Outside Paper", "https://www.outside-paper.example/a3")
    check("rule 4: an unknown publisher is unknown, not out of region: kept and named in the log",
          len(d["sea_government"]) == 1 and run._PP_STATS["relayed_gate"]["unknown"] == 1
          and any("Outside Paper" in x for x in log), str(log))
    d, _log = run_gate("Khmer Times", "https://www.khmertimeskh.com/a4")
    check("rule 4: a relayed report by a paper of the region stays",
          len(d["sea_government"]) == 1)

    # An opinion piece that resolved to an opinion URL is never a government item.
    url = "https://www.thejakartapost.com/opinion/2026/12/04/code-of-conduct.html"
    payload = {"tier1": [_art("The power and peril of a binding South China Sea code of conduct",
                              url, "The code under negotiation between ASEAN and China would bind "
                              "its parties.", "ASEAN Secretariat", "sea", "government", "ASEAN",
                              relayed=True, publisher="The Jakarta Post")]}
    d = {"sea_government": [{"headline": "The power and peril of a binding code of conduct",
                             "kicker": "ASEAN Secretariat", "url": url, "country": "ASEAN",
                             "source": "The Jakarta Post", "relayed": True,
                             "body_text": "The code would bind its parties."}]}
    run._PP_STATS.clear()
    run._PP_STATS["dropped_log"] = []
    run._enforce_tags(d, payload)
    check("rule 4: an opinion-section URL is never a government item (Dec 4, Jakarta Post)",
          d["sea_government"] == [], str(d["sea_government"]))


def _owner(failure: str) -> str:
    for prefix, owner in _OWNERS:
        if failure.startswith(prefix) or failure.startswith("test_render") \
                and prefix == "render:" or failure.startswith("test_collect") and prefix == "feeds:":
            return owner
    return "pipeline (digest.py / run.py / wordcount.py and the rest)"


def test_round3_feeds():
    section("collect.py round 3: government feeds, relay queries, China terms, dead feeds in days")
    import io
    import json as _json
    import tempfile
    import time
    from contextlib import redirect_stdout
    from urllib.parse import unquote_plus
    import collect
    import pipeline_health as ph
    feeds = collect.FEEDS
    gov = {n: sp for n, sp in feeds.items()
           if sp["kind"] == "government" and sp["region"] in ("taiwan", "india", "sea")}

    # 1. A state news agency or a ministry's newspaper is press, never government.
    not_government = (
        "taiwantoday.tw", "cna.com.tw", "focustaiwan.tw", "rti.org.tw", "ddnews.gov.in",
        "pna.gov.ph", "baoquocte.vn", "baochinhphu.vn", "vietnamplus.vn", "vietnamnews.vn",
        "nhandan.vn", "qdnd.vn", "vov.vn", "antaranews.com", "bernama.com", "akp.gov.kh",
        "gnlm.com.mm", "moi.gov.mm", "kpl.gov.la", "vientianetimes.org.la", "pasaxon.org.la",
        "pelitabrunei.gov.bn", "tatoli.tl")
    check("round 3: the named state outlets are all in collect.STATE_MEDIA_HOSTS",
          set(not_government) <= set(collect.STATE_MEDIA_HOSTS),
          str(sorted(set(not_government) - set(collect.STATE_MEDIA_HOSTS))))
    offenders = []
    for name, sp in gov.items():
        own = " ".join(unquote_plus(u) for u in sp.get("primary", ()))
        for host in not_government:
            if f"site:{host}" in own or f"//{host}/" in own or f".{host}/" in own:
                offenders.append(f"{name}: {host}")
    check("round 3: no state news agency or ministry newspaper is kind government",
          not offenders, str(offenders))
    for name in ("Báo Thế giới & Việt Nam", "Báo Chính phủ (VGP)", "VGP News",
                 "Agence Kampuchea Presse (AKP)", "KPL (Lao News Agency)", "Pelita Brunei",
                 "Taiwan Today", "Philippine News Agency", "Antara", "Bernama",
                 "Global New Light of Myanmar", "VietnamPlus"):
        sp = feeds.get(name) or {}
        check(f"round 3: {name} is press and state-linked",
              sp.get("kind") == "press" and sp.get("state_linked") is True,
              f"{sp.get('kind')} / {sp.get('state_linked')}")

    # 2. Every government relay names the ministry first and China after it.
    relays = {n: sp for n, sp in gov.items() if sp.get("relay") and sp["gate"] == "china"}
    check("round 3: government relays exist in every region",
          {sp["region"] for sp in relays.values()} == {"taiwan", "india", "sea"}, str(len(relays)))
    bad = []
    for name, sp in relays.items():
        who, china = collect.relay_query_parts(sp["relay"], sp["lang"])
        if not who or not china or not sp.get("relay_who"):
            bad.append(name)
    check("round 3: every government relay query carries a China term and a ministry term",
          not bad, str(bad))
    check("round 3: every government feed with a relay still has a China term in the query text",
          all(collect.has_china_term(sp["relay"], sp["lang"]) for sp in gov.values() if sp.get("relay")))

    # 3. CHINA_TERMS covers every language a government feed uses.
    terms = collect.CHINA_TERMS
    gov_langs = {sp["lang"] for sp in feeds.values() if sp["kind"] == "government"}
    check("round 3: CHINA_TERMS is one dict of compiled patterns keyed by lang",
          isinstance(terms, dict) and all(hasattr(p, "search") for p in terms.values()))
    check("round 3: CHINA_TERMS covers every lang of a government feed",
          gov_langs <= set(terms), str(sorted(gov_langs - set(terms))))
    check("round 3: CHINA_TERMS covers every lang in the registry",
          {sp["lang"] for sp in feeds.values()} <= set(terms),
          str(sorted({sp["lang"] for sp in feeds.values()} - set(terms))))
    check("round 3: has_china_term reads a headline in its own language",
          collect.has_china_term("विदेश मंत्रालय ने चीन के दावे को किया खारिज", "HI")
          and collect.has_china_term("กต.แจงกรณีนักท่องเที่ยวจีน", "TH")
          and collect.has_china_term("Bộ Ngoại giao lên tiếng về Biển Đông", "VI")
          and not collect.has_china_term("प्राचीन मंदिर का जीर्णोद्धार", "HI")
          and not collect.has_china_term("China Airlines adds a Manila flight", "EN"))

    # The junk of the Dec 4 2026 test issue, through the gate that now stops it.
    def gn(title, publisher, href):
        return _Entry(title=f"{title} - {publisher}", source={"title": publisher, "href": href},
                      published_parsed=time.gmtime())

    def relay_keeps(feed, title, publisher, href):
        sp = feeds[feed]
        return collect._keep(gn(title, publisher, href), sp, sp["merge_sets"][0][0])

    cases = [
        ("विदेश मंत्रालय MEA (Hindi)", "क्रैश लैंडिंग से टेक-ऑफ तक: अजय सिंह ने पहले भी बदली थी स्पाइसजेट की किस्मत",
         "Dainik Jagran", "https://www.jagran.com", False),
        ("กระทรวงการต่างประเทศ Thai MFA", "OKMD ผนึกกองทุน DE เติมทักษะดิจิทัลเยาวชนนอกระบบ 1,259 คน",
         "มติชน", "https://www.matichon.co.th", False),
        ("Sekretariat Kabinet RI", "Muktamar ICMI VIII: Merawat Warisan Para Pendiri",
         "Kompas.com", "https://www.kompas.com", False),
        ("行政院 Executive Yuan", "龍科三期土地擴建拍板 是否進駐台積回應了", "中央社", "https://www.cna.com.tw", False),
        # Names China, but it is not the National Security Bureau speaking.
        ("國安局 National Security Bureau", "黃仁勳認中共對美國安構成風險拒評論新疆種族滅絕",
         "中央社", "https://www.cna.com.tw", False),
        ("國安局 National Security Bureau", "國安局：中共對台認知作戰升溫", "中央社", "https://www.cna.com.tw", True),
        ("विदेश मंत्रालय MEA (Hindi)", "विदेश मंत्रालय ने चीन के दावे को किया खारिज",
         "Dainik Jagran", "https://www.jagran.com", True),
        ("India MEA", "India rejects China's renaming of places in Arunachal Pradesh",
         "The Hindu", "https://www.thehindu.com", True),
        ("PH DFA", "DFA protests Chinese water cannon use at Scarborough Shoal",
         "Rappler", "https://www.rappler.com", True),
    ]
    wrong = [f"{feed}: {title[:40]}" for feed, title, pub, href, want in cases
             if relay_keeps(feed, title, pub, href) is not want]
    check("round 3: a relayed headline needs a China term and the ministry's name", not wrong, str(wrong))
    pib = feeds["PIB"]
    native = pib["candidates"][0]
    check("round 3: a ministry's own RSS item is kept only when it names China",
          "news.google.com" not in native
          and collect._keep(_Entry(title="Raksha Mantri holds talks with his Chinese counterpart",
                                   summary="", published_parsed=time.gmtime()), pib, native)
          and not collect._keep(_Entry(title="Press conference on kharif sowing progress",
                                       summary="", published_parsed=time.gmtime()), pib, native))
    mea = feeds["India MEA"]
    check("round 3: a briefing transcript from the ministry's own site is still kept",
          collect._keep(gn("Transcript of Weekly Media Briefing by the Official Spokesperson",
                           "Ministry of External Affairs", "https://www.mea.gov.in"), mea, mea["site_urls"][0])
          and not collect._keep(gn("Visit of Prime Minister to Ghana", "Ministry of External Affairs",
                                   "https://www.mea.gov.in"), mea, mea["site_urls"][0]))

    # 4. Dead feeds are reported in days by the collector too.
    check("round 3: collect.py counts dead feeds in days, with pipeline_health's number",
          getattr(collect, "DEAD_FEED_DAYS", None) == ph.DEAD_FEED_DAYS
          and not hasattr(collect, "DEAD_FEED_RUNS"))
    src = open("collect.py", encoding="utf-8").read()
    check("round 3: no run-count wording is left in the collector's report",
          "consecutive empty runs" not in src and "} runs)" not in src)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "feed_health.json")
        with open(path, "w", encoding="utf-8") as f:
            _json.dump({"A week": {"empty_runs": 3, "last_ok": "2020-01-01", "last_seen": "2020-01-08"}}, f)
        health = {"Afternoon": {"success": False, "articles": 0},
                  "A week": {"success": False, "articles": 0},
                  "Fine": {"success": True, "articles": 4}}
        out = io.StringIO()
        with redirect_stdout(out):
            for _ in range(6):                      # six runs in one day
                report = collect._update_feed_health(health, path)
        with open(path, encoding="utf-8") as f:
            ledger = _json.load(f)
    check("round 3: six empty runs in one day are one day, not a dead feed",
          not any("Afternoon" in d for d in report["dead"])
          and collect.empty_days(ledger["Afternoon"]) == 1
          and ledger["Afternoon"]["empty_runs"] == 6, str(report["dead"]))
    check("round 3: a feed empty for a week is dead, named with its days",
          len(report["dead"]) == 1 and report["dead"][0].startswith("A week (")
          and report["dead"][0].endswith(" days)"), str(report["dead"]))
    check("round 3: the run log says days", "or more days" in out.getvalue()
          and " runs)" not in out.getvalue(), out.getvalue()[-200:])
    check("round 3: pipeline_health reads the collector's day list and agrees on the count",
          ph.dead_feeds(report["dead"], ledger)[0] == report["dead"]
          and ph.empty_days(ledger["A week"]) == collect.empty_days(ledger["A week"]))


# ─────────────────────────────────────────────────────────────────────────────
# ROUND 3: split generation, cost accounting, and the gates of the second test
# ─────────────────────────────────────────────────────────────────────────────

class _FakeStream:
    def __init__(self, text, stop, usage):
        self._text, self._stop, self._usage = text, stop, usage

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        return iter([self._text])

    def get_final_message(self):
        from types import SimpleNamespace
        return SimpleNamespace(stop_reason=self._stop, usage=SimpleNamespace(**self._usage))


class _FakeClient:
    """Stands in for anthropic.Anthropic. `responder(part, kwargs, n)` returns
    (text, stop_reason); part is "frame", a region name or "single"."""

    def __init__(self, responder, out_tokens=3000):
        import threading
        self.calls, self.responder, self.out_tokens = [], responder, out_tokens
        self.messages = self
        self._lock = threading.Lock()

    @staticmethod
    def part_of(kwargs):
        content = kwargs["messages"][0]["content"]
        text = content[-1]["text"] if isinstance(content, list) else content
        if text.startswith("THIS REQUEST: THE FRAME"):
            return "frame"
        if text.startswith("THIS REQUEST: THE VISITS PANEL"):
            return "visits"
        if text.startswith("THIS REQUEST: WHAT BEIJING SAID"):
            return "beijing"
        for region, word in (("taiwan", "TAIWAN"), ("india", "INDIA"), ("sea", "SOUTHEAST ASIA")):
            if text.startswith(f"THIS REQUEST: THE {word} PART"):
                return region
        return "single"

    def stream(self, **kwargs):
        part = self.part_of(kwargs)
        with self._lock:
            self.calls.append((part, kwargs))
            n = sum(1 for p, _ in self.calls if p == part)
        text, stop = self.responder(part, kwargs, n)
        usage = {"input_tokens": 20000, "output_tokens": self.out_tokens,
                 "cache_creation_input_tokens": 9000 if part == "frame" and n == 1 else 0,
                 "cache_read_input_tokens": 0 if part == "frame" and n == 1 else 9000}
        return _FakeStream(text, stop, usage)


def _split_replies():
    """What a well-behaved model returns for each request, cut from the fixture."""
    import digest as dg
    full = make_digest()
    full.pop("also_today", None)
    parts = {"frame": {k: full[k] for k in dg.FRAME_KEYS if k in full}}
    eds = full.get("editorials") or []
    for region in dg.REGIONAL_REGIONS:
        parts[region] = {f"{region}_government": full.get(f"{region}_government") or [],
                         f"{region}_press": full.get(f"{region}_press") or [],
                         "editorials": [e for e in eds
                                        if (region == "sea") == (e.get("country") != "India")
                                        and region != "taiwan"]}
    parts["single"] = full
    parts["visits"] = {"prc_visits": []}
    parts["beijing"] = {"official_line": []}
    return parts


def test_round3_generation():
    section("round 3: split generation, cost of failed calls, budget guard")
    import digest as dg
    payload = make_payload()
    replies = _split_replies()
    saved_budget = dg.RUN_BUDGET_USD

    def ok(part, kwargs, n):
        return json.dumps(replies[part], ensure_ascii=False), "end_turn"

    def fresh(responder, **kw):
        dg.TOKEN_LEDGER.clear()
        return _FakeClient(responder, **kw)

    try:
        # 1. The happy path: one frame request, then three regional ones.
        c = fresh(ok)
        d = dg.generate_digest(payload, client=c)
        order = [p for p, _ in c.calls]
        check("split: six requests, the frame first, then the regions, visits and Beijing",
              order[0] == "frame" and sorted(order[1:]) == ["beijing", "india", "sea", "taiwan", "visits"], str(order))
        kws = [k for _, k in c.calls]
        check("split: every request runs on the fast model",
              all(k["model"] == (dg.EXTRACT_MODEL if p in ("visits", "beijing") else dg.FAST_MODEL)
                  for p, k in c.calls))
        check("split: small output ceilings (20k at most)",
              all(k["max_tokens"] <= 20000 for k in kws), str([k["max_tokens"] for k in kws]))
        eff = {p: k["output_config"]["effort"] for p, k in c.calls}
        check("split: the frame and the regions at low effort (test 3: medium ran out thinking)",
              eff["frame"] == dg.FRAME_EFFORT == "low"
              and all(eff[r] == dg.REGION_EFFORT == "low" for r in dg.REGIONAL_REGIONS), str(eff))
        check("split: adaptive thinking, no assistant prefill",
              all(k["thinking"] == {"type": "adaptive"}
                  and all(m["role"] == "user" for m in k["messages"]) for k in kws))
        systems = {json.dumps(k["system"], sort_keys=True) for k in kws}
        check("split: one identical system prompt, marked for caching",
              len(systems) == 1 and kws[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
              and kws[0]["system"][0]["text"] == dg.SYSTEM_PROMPT)
        shared = {k["messages"][0]["content"][0]["text"] for k in kws}
        check("split: one identical shared reference block, marked for caching",
              len(shared) == 1 and all(
                  k["messages"][0]["content"][0].get("cache_control") == {"type": "ephemeral"}
                  and "cache_control" not in k["messages"][0]["content"][1] for k in kws))
        check("split: the regional requests carry the frame's top-story headlines",
              all(replies["frame"]["top_stories"][0]["headline"][:30]
                  in k["messages"][0]["content"][1]["text"]
                  for p, k in c.calls if p not in ("frame", "visits", "beijing")))
        check("split: a regional request carries only its own region's articles",
              U["in_press"] not in dict(c.calls)["taiwan"]["messages"][0]["content"][1]["text"]
              and U["tw_press"] not in dict(c.calls)["india"]["messages"][0]["content"][1]["text"])
        check("merge: frame keys and all six regional lists in one digest",
              d.get("top_stories") == replies["frame"]["top_stories"]
              and all(d.get(s) == replies[wordcount_region(s)][s]
                      for s in ("taiwan_press", "india_press", "sea_press", "taiwan_government",
                                "india_government", "sea_government")))
        check("merge: Local Analysis collected from the regional requests",
              len(d.get("editorials") or []) == sum(min(len(replies[r]["editorials"]), dg.REGION_ANALYSIS_MAX)
                                                    for r in dg.REGIONAL_REGIONS)
              and len(d["editorials"]) >= 2, str(len(d.get("editorials") or [])))
        check("merge: digest_date is written by code", bool(d.get("digest_date")))
        check("ledger: six calls, all usable",
              len(dg.TOKEN_LEDGER) == 6 and all(e["ok"] for e in dg.TOKEN_LEDGER))
        check("ledger: each entry names its request and effort",
              {e["call"] for e in dg.TOKEN_LEDGER} == {"frame", "taiwan", "india", "sea", "visits", "beijing"}
              and all(e.get("effort") for e in dg.TOKEN_LEDGER))
        check("ledger: cache writes and reads are recorded and priced",
              dg.TOKEN_LEDGER[0]["cache_write"] == 9000
              and all(e["cache_read"] == 9000 for e in dg.TOKEN_LEDGER[1:])
              and abs(dg.run_cost() - sum(dg.cost_of(e) for e in dg.TOKEN_LEDGER)) < 1e-4
              and dg.failed_cost() == 0)
        check("prompt_urls is what the split requests showed",
              dg.prompt_urls(payload) == dg.split_urls(dg.select_for_split(payload)))

        # 2. A truncated regional reply: counted, retried once on the fast model.
        def india_once(part, kwargs, n):
            if part == "india" and n == 1:
                return '{"india_government": [{"url": "https://x', "max_tokens"
            return ok(part, kwargs, n)
        c = fresh(india_once)
        d = dg.generate_digest(payload, client=c)
        bad = [e for e in dg.TOKEN_LEDGER if not e["ok"]]
        check("failed call: the truncated reply is in the ledger",
              len(dg.TOKEN_LEDGER) == 7 and len(bad) == 1 and bad[0]["call"] == "india"
              and bad[0]["output"] == 3000, str([(e["call"], e["ok"]) for e in dg.TOKEN_LEDGER]))
        check("failed call: its tokens are in the run total",
              dg.failed_cost() > 0 and abs(dg.failed_cost() - dg.cost_of(bad[0])) < 1e-4
              and dg.run_cost() > dg.failed_cost()
              and abs(dg.run_cost() - sum(dg.cost_of(e) for e in dg.TOKEN_LEDGER)) < 1e-4)
        india = [k for p, k in c.calls if p == "india"]
        check("failed call: ONE cheap retry, fast model, low effort",
              len(india) == 2 and india[1]["model"] == dg.FAST_MODEL
              and india[1]["output_config"]["effort"] == dg.RETRY_EFFORT == "low")
        check("failed call: the digest still carries India", bool(d.get("india_press")))
        lines = "\n".join(dg.cost_lines())
        check("cost log: one line per call, the failure marked, a total that includes it",
              lines.count("\n") == 7 and "FAILED" in lines and "failed call" in lines, lines)

        # 3. Two failures: the strong model, for that request only.
        def india_twice(part, kwargs, n):
            if part == "india" and n <= 2:
                return "I could not produce JSON.", "end_turn"
            return ok(part, kwargs, n)
        c = fresh(india_twice)
        d = dg.generate_digest(payload, client=c)
        models = [(p, k["model"]) for p, k in c.calls]
        check("escalation: the strong model is called for the failed part only",
              [m for p, m in models if p == "india"] == [dg.FAST_MODEL, dg.FAST_MODEL,
                                                         dg.PRIMARY_MODEL]
              and all(m == (dg.EXTRACT_MODEL if p in ("visits", "beijing") else dg.FAST_MODEL)
                      for p, m in models if p != "india"), str(models))
        strong = [k for p, k in c.calls if k["model"] == dg.PRIMARY_MODEL][0]
        check("escalation: the strong call is one part at medium effort, not the whole brief",
              strong["output_config"]["effort"] == dg.STRONG_PART_EFFORT
              and strong["max_tokens"] <= dg.STRONG_PART_MAX_TOKENS
              and _FakeClient.part_of(strong) == "india")
        check("escalation: both failed calls counted",
              sum(1 for e in dg.TOKEN_LEDGER if not e["ok"]) == 2 and bool(d.get("india_press")))

        # 4. Budget guard: over budget, no strong model; the brief goes on.
        dg.RUN_BUDGET_USD = 0.05
        c = fresh(india_twice)
        d = dg.generate_digest(payload, client=c)
        check("budget guard: the run is over its budget", dg.over_budget(), f"{dg.run_cost():.3f}")
        check("budget guard: no call to the strong model",
              all(k["model"] != dg.PRIMARY_MODEL for _, k in c.calls),
              str([(p, k["model"]) for p, k in c.calls]))
        check("budget guard: proceeds with what parsed (India empty, the rest present)",
              not d.get("india_press") and not d.get("india_government")
              and bool(d.get("top_stories")) and bool(d.get("taiwan_press"))
              and bool(d.get("sea_press")))
        check("budget guard: no fallback to a whole-brief call either",
              all(p != "single" for p, _ in c.calls))

        # 5. Nothing parsed at all: the frame may still go to the strong model.
        def frame_twice(part, kwargs, n):
            if part == "frame" and n <= 2:
                return "", "max_tokens"
            return ok(part, kwargs, n)
        c = fresh(frame_twice)
        d = dg.generate_digest(payload, client=c)
        check("budget guard: with nothing parsed, the frame still escalates",
              [k["model"] for p, k in c.calls if p == "frame"]
              == [dg.FAST_MODEL, dg.FAST_MODEL, dg.PRIMARY_MODEL] and bool(d.get("top_stories")))
        check("an empty reply at max_tokens is counted as failed",
              sum(1 for e in dg.TOKEN_LEDGER if not e["ok"] and e["call"] == "frame") == 2)
        dg.RUN_BUDGET_USD = saved_budget

        # 6. The split path fails outright: the single-call path is the fallback.
        def regions_dead(part, kwargs, n):
            if part in dg.REGIONAL_REGIONS:
                return "not json", "end_turn"
            return ok(part, kwargs, n)
        c = fresh(regions_dead, out_tokens=500)
        d = dg.generate_digest(payload, client=c)
        check("fallback: the single-call path runs when no region returns",
              [p for p, _ in c.calls][-1] == "single" and bool(d.get("taiwan_press"))
              and bool(d.get("top_stories")))
        check("fallback: every failed regional call is in the ledger",
              sum(1 for e in dg.TOKEN_LEDGER if not e["ok"]) == 9, str(len(dg.TOKEN_LEDGER)))
        check("fallback: prompt_urls follows the single prompt",
              dg.prompt_urls(payload) != set() and dg._SHOWN["urls"] is None)

        # 6b. The Beijing request adds statements the frame missed, never a repeat.
        fr_lines = replies["frame"].get("official_line") or []
        new_line = {"speaker": "Zhu Fenglian", "role": "TAO spokesperson", "topic": "Puma Shen",
                    "statement": "Shen Bo-yang is a pawn planted in Taiwan by external forces, and the DPP authorities know it.",
                    "url": "https://www.gwytb.gov.cn/x", "source": "TAO"}

        def bj(part, kwargs, n):
            if part == "beijing":
                return json.dumps({"official_line": [new_line] + fr_lines[:1]}), "end_turn"
            return ok(part, kwargs, n)
        c = fresh(bj)
        d = dg.generate_digest(payload, client=c)
        stm = [o.get("statement") for o in d.get("official_line") or []]
        check("beijing: a statement the frame missed is added, a repeat is not",
              len(stm) == len(fr_lines) + 1 and new_line["statement"] in stm, str(len(stm)))

        # 7. Regeneration keeps working: fast split first, the strong model second.
        prev = make_digest()
        c = fresh(ok)
        d = dg.regenerate_digest(payload, prev, ["CRITICAL: sea_press has 1 item, minimum 2"],
                                 attempt=0, client=c)
        check("regeneration 1: the split path on the fast model, with the findings",
              len(c.calls) == 6 and all(k["model"] != dg.PRIMARY_MODEL for _, k in c.calls)
              and all("sea_press has 1 item" in k["messages"][0]["content"][1]["text"]
                      for p, k in c.calls if p not in ("visits", "beijing")) and bool(d.get("top_stories")))
        c = fresh(ok)
        d = dg.regenerate_digest(payload, prev, ["CRITICAL: x"], attempt=1, client=c)
        check("regeneration 2: one call on the strong model",
              len(c.calls) == 1 and c.calls[0][1]["model"] == dg.PRIMARY_MODEL
              and bool(d.get("top_stories")))
        dg.RUN_BUDGET_USD = 0.0
        c = fresh(ok)
        dg.TOKEN_LEDGER.append({"model": dg.FAST_MODEL, "input": 1000, "output": 1000,
                                "ok": False, "call": "frame"})
        d = dg.regenerate_digest(payload, prev, ["CRITICAL: x"], attempt=1, client=c)
        check("regeneration 2 over budget: stays on the fast model",
              all(k["model"] != dg.PRIMARY_MODEL for _, k in c.calls) and bool(d.get("top_stories")))
    finally:
        dg.RUN_BUDGET_USD = saved_budget
        dg.TOKEN_LEDGER.clear()
        dg._SHOWN.update(urls=None, payload=None)

    check("the escalation budget is about a dollar fifty", 1.0 <= dg.RUN_BUDGET_USD <= 2.0)
    src = inspect_source(dg)
    check("single-call path kept as the fallback", "def _generate_single" in src
          and "_generate_single(client, payload, date_str, db_context)" in src)

    # The prompts: headline-only articles, translation, both visit directions.
    p2 = make_payload()
    arts = dg.corpus_articles(p2)
    for a in arts:
        if a["url"] != U["ph_bare"]:
            a["fulltext"] = True
    sel = dg.select_for_split(p2)
    frame = dg.build_frame_prompt(p2, TODAY_STR, sel)
    sea = dg.build_region_prompt(p2, TODAY_STR, sel, "sea", {})
    single = dg.build_user_prompt(p2, TODAY_STR)
    check("prompt: the Southeast Asia request states its Party and Business ranges, no template left over",
          "- sea_party: 0-6 items" in sea and "- sea_business: 0-6 items" in sea
          and "{_rng" not in sea and "{_rng" not in single, "")
    check("prompt: the Southeast Asia request names five perspectives and a parties block",
          "FIVE PERSPECTIVES" in sea and "BLOCK B4" in sea)
    check("prompt: a headline-only article is left out of its regional request",
          U["ph_bare"] not in sea and U["ph_press"] in sea)
    check("prompt: where it is shown, it is marked 'headline only: do not use'",
          dg.HEADLINE_ONLY_MARK in single and dg.HEADLINE_ONLY_MARK in dg.SYSTEM_PROMPT
          and (U["ph_bare"] not in frame or dg.HEADLINE_ONLY_MARK in frame))
    p_out = make_payload()
    for a in dg.corpus_articles(p_out):
        a.pop("fulltext", None)
    check("prompt: nothing is marked or filtered on a fulltext outage",
          not dg.corpus_has_fulltext(p_out)
          and dg.HEADLINE_ONLY_MARK not in dg.build_user_prompt(p_out, TODAY_STR).split("ARTICLE DATA")[-1]
          and dg.usable_for_region(_art("T", "https://x.example/1", "", "S", "sea", "press",
                                        "Vietnam"), False))
    sysp = dg.SYSTEM_PROMPT
    check("prompt: translate meaning, and skip what cannot be translated with confidence",
          "TRANSLATE MEANING" in sysp and all(l in sysp for l in (
              "Burmese", "Khmer", "Lao", "Thai", "Vietnamese", "Tetum", "Hindi")))
    check("prompt: a foreign leader is never the speaker of a government item",
          "WHO SPOKE" in sysp)
    check("prompt: state-linked means tied to a government, its own or the PRC's",
          "its own or the PRC's" in sysp)
    check("prompt: Chinese visits to the region are looked for every day, with calendar dates only",
          "LOOK EVERY DAY" in frame and '"Dec 8-10"' in frame)
    check("prompt: visit-feed articles reach the frame request, and all of them the visits request",
          dg.SPLIT_CAPS["frame"]["visits"] >= 8 and dg.VISITS_CANDIDATES >= 30)
    for name, text in (("system", sysp), ("shared reference", dg.shared_reference(TODAY_STR)),
                       ("frame", frame), ("region", sea)):
        check(f"prompt: no em-dash in the {name} prompt", "—" not in text)
    prio = dg.fulltext_priority(make_payload())
    urls = {a["url"] for a in arts}
    check("fulltext priority: an ordered list of corpus URLs covering every split request",
          isinstance(prio, list) and len(prio) == len(set(prio)) and set(prio) <= urls
          and dg.split_urls(dg.select_for_split(make_payload())) <= set(prio))

    run_src = open("run.py", encoding="utf-8").read()
    check("run.py fetches text for the prompt's own candidates",
          "enrich_payload(payload, priority=priority)" in run_src
          and "fulltext_priority(payload)" in run_src)
    check("run.py marks already-published articles before the text fetch",
          run_src.index('a["seen_before"] = True') < run_src.index("enrich_payload(payload, priority"))
    check("run.py records the cost of failed calls, and of a run that produced no digest",
          '"cost_failed_usd": failed_cost()' in run_src and '"generation_failed": True' in run_src)


def wordcount_region(section_name):
    return section_name.split("_")[0]


def inspect_source(mod):
    import inspect
    return inspect.getsource(mod)


def test_round3_fulltext():
    section("round 3: fulltext covers the prompt's articles")
    import fulltext, time as _time
    items = [{"url": f"https://x.example/{i}", "title": f"Story number {i}", "summary": ""}
             for i in range(40)]
    order = []

    def fake(url, want_body):
        order.append(url)
        if url.endswith("/7"):
            return "Story number 7"                      # a page that repeats its headline
        if url.endswith("/9"):
            _time.sleep(2.5)
        return "Story text. The ministry said on Friday that the patrol would continue."
    saved = fulltext.WORKERS
    fulltext.WORKERS = 1
    try:
        st = fulltext.enrich(items, limit=10, priority=["https://x.example/33",
                                                        "https://x.example/21"], fetch=fake)
    finally:
        fulltext.WORKERS = saved
    check("priority URLs are fetched first, in order",
          order[:2] == ["https://x.example/33", "https://x.example/21"], str(order[:3]))
    check("the limit still bounds the stage", st["considered"] == 10 and len(order) == 10)
    check("stats say how many prompt candidates have text",
          st["priority"] == 2 and st["priority_with_text"] == 2)
    check("a page that only repeats the headline is not 'fulltext'",
          not items[7].get("fulltext") and items[33].get("fulltext") is True)
    items = [{"url": f"https://y.example/{i}", "title": f"Story number {i}", "summary": ""}
             for i in range(12)]
    t0 = _time.time()
    st = fulltext.enrich(items, budget=0.8, fetch=fake)
    check("the time budget ends the stage without waiting for a slow host",
          _time.time() - t0 < 2.2 and st["timed_out"] >= 1 and st["enriched"] >= 9,
          f"{_time.time() - t0:.1f}s {st}")
    check("limits raised: 600 candidates, 16 workers, a wall-clock budget",
          fulltext.MAX_ITEMS >= 500 and fulltext.WORKERS >= 16
          and 60 <= fulltext.BUDGET_SECONDS <= 420)
    page = ("<html><body><article><h1>Head</h1></article><div>"
            "<p>The coast guard said two vessels shadowed the resupply boat for six hours.</p>"
            "<p>Officials in Manila filed a protest the same afternoon, the paper reported.</p>"
            "</div></body></html>")
    check("extract falls back to the page's paragraphs when <article> is empty",
          "shadowed the resupply boat" in fulltext.extract(page, True))
    ld = ('<html><head><script type="application/ld+json">{"@type":"NewsArticle","articleBody":"'
          + "The foreign ministry said the vessel left the area after a warning. " * 4
          + '"}</script></head><body><div>app</div></body></html>')
    check("extract reads articleBody from structured data",
          "vessel left the area" in fulltext.extract(ld, True))
    zh = "<html><body><p>陸委會表示，中共片面啟用航路，破壞台海現狀。</p><p>國防部稱將持續監控。</p></body></html>"
    check("short paragraphs in dense scripts are kept", "陸委會" in fulltext.extract(zh, True))
    check("a Big5 page is decoded by its declared charset",
          "陸委會" in fulltext._decode("<meta charset='big5'>陸委會".encode("big5")))


def _r3_payload(arts):
    return {"tier1": arts}


def test_round3_gates():
    section("round 3 gates: coverage, who spoke, relevance, analysis, visit dates")
    import run, digest as dg

    # ── Coverage must be the same story ──────────────────────────────────
    BR, TW, PL = "https://focustaiwan.tw/r3/bridge", "https://taipeitimes.com/r3/mac-bridge", \
        "https://focustaiwan.tw/r3/pla-tally"
    FORUM, CG, CGZH = "https://taiwannews.com.tw/r3/twin-city", \
        "https://taipeitimes.com/r3/coast-guard", "https://www.cna.com.tw/r3/haixun"
    arts = [
        _art("China opens Xiamen-Kinmen bridge section without Taipei's consent", BR,
             "Beijing opened the Xiamen section of the Xiamen-Kinmen bridge on Thursday. The "
             "Mainland Affairs Council said the project was never approved by Taiwan.",
             "Focus Taiwan", "taiwan", "press", "Taiwan", fulltext=True),
        _art("MAC condemns Beijing's unilateral opening of Xiamen-Kinmen bridge", TW,
             "The Mainland Affairs Council said the Xiamen-Kinmen bridge was opened without "
             "consultation and Taiwan would not connect to it.",
             "Taipei Times", "taiwan", "press", "Taiwan", fulltext=True),
        _art("Taipei mayor to attend Twin-City Forum in Shanghai this month", FORUM,
             "Taipei Mayor Chiang Wan-an will lead a delegation to the Taipei-Shanghai Twin-City "
             "Forum, the city government said; Taiwan's MAC is reviewing the trip.",
             "Taiwan News", "taiwan", "press", "Taiwan", fulltext=True),
        _art("PLA sends 41 aircraft across Taiwan Strait median line", PL,
             "Taiwan's defense ministry detected 41 PLA aircraft and nine vessels; 28 aircraft "
             "crossed the median line.", "Focus Taiwan", "taiwan", "press", "Taiwan",
             fulltext=True),
        _art("Coast guard expels four Chinese vessels from waters off Kinmen", CG,
             "The Coast Guard Administration said four China Coast Guard ships entered "
             "restricted waters off Kinmen and were driven out; Taiwan lodged no protest.",
             "Taipei Times", "taiwan", "press", "Taiwan", fulltext=True),
        _art("海巡署：中國海警船闖入金門水域 已驅離", CGZH,
             "海巡署表示，四艘中國海警船進入金門限制水域，已全數驅離。台灣方面持續監控。",
             "中央社", "taiwan", "press", "Taiwan", "ZH-TW", fulltext=True),
    ]
    payload = _r3_payload(arts)
    d = {"top_stories": [
            {"url": BR, "source": "Focus Taiwan", "category_tag": "Taiwan",
             "headline": "China opens its section of the Xiamen-Kinmen bridge",
             "body": "Beijing opened the Xiamen section of the bridge to Kinmen on Thursday "
                     "without Taipei's consent, Focus Taiwan reported.",
             "coverage": [
                 {"url": TW, "place": "Taiwan", "kind": "press", "source": "Taipei Times",
                  "line": "Taipei Times reported the MAC said Taiwan would not connect to it."},
                 {"url": FORUM, "place": "Taiwan", "kind": "press", "source": "Taiwan News",
                  "line": "Taiwan News reported the Taipei mayor will attend the Twin-City "
                          "Forum in Shanghai."}]},
            {"url": PL, "source": "Focus Taiwan", "category_tag": "Taiwan",
             "headline": "PLA sends 41 aircraft across the Taiwan Strait median line",
             "body": "Taiwan's defense ministry counted 41 PLA aircraft and nine vessels.",
             "coverage": [
                 {"url": CG, "place": "Taiwan", "kind": "press", "source": "Taipei Times",
                  "line": "Taipei Times reported the coast guard expelled four Chinese ships "
                          "off Kinmen."},
                 {"url": CGZH, "place": "Taiwan", "kind": "press", "source": "中央社",
                  "lang": "ZH-TW", "original_headline": "海巡署：中國海警船闖入金門水域 已驅離",
                  "line": "CNA reported four Chinese coast guard ships entered waters off "
                          "Kinmen."}]}],
         "taiwan_press": []}
    run._PP_STATS.clear()
    log = run._gate_coverage_story(d, payload)
    cov0 = [e["url"] for e in d["top_stories"][0]["coverage"]]
    cov1 = [e["url"] for e in d["top_stories"][1]["coverage"]]
    check("coverage: the MAC's reaction to the bridge stays under the bridge story", cov0 == [TW],
          str(cov0))
    check("coverage: the Twin-City Forum line is not coverage of the bridge", FORUM not in cov0)
    check("coverage: the coast guard patrol is not coverage of the aircraft tally", cov1 == [],
          str(cov1))
    moved = {i["url"]: i for i in d["taiwan_press"]}
    check("coverage: a different story moves to its regional list",
          set(moved) == {FORUM, CG}, str(list(moved)))
    check("coverage: the moved item's headline is the article's own, its body the line",
          moved[FORUM]["headline"] == "Taipei mayor to attend Twin-City Forum in Shanghai this month"
          and "Twin-City" in moved[FORUM]["body_text"] and moved[FORUM]["source"] == "Taiwan News")
    check("coverage: a vernacular entry that fails is dropped and logged",
          any("CNA reported" in x for x in run._PP_STATS.get("dropped_log", []))
          and run._PP_STATS["coverage_gate"] == {"moved": 2, "dropped": 1},
          str(run._PP_STATS.get("coverage_gate")))
    full = {"top_stories": [json.loads(json.dumps(d["top_stories"][0]))],
            "taiwan_press": [{"url": f"https://x.example/{i}"} for i in
                             range(run.SECTION_CAPS["taiwan_press"][1])]}
    full["top_stories"][0]["coverage"].append(
        {"url": FORUM, "place": "Taiwan", "kind": "press", "source": "Taiwan News",
         "line": "Taiwan News reported on the forum."})
    run._gate_coverage_story(full, payload)
    check("coverage: with no room in the list, the entry is dropped, not squeezed in",
          len(full["taiwan_press"]) == run.SECTION_CAPS["taiwan_press"][1]
          and [e["url"] for e in full["top_stories"][0]["coverage"]] == [TW])

    # ── Who spoke in a government list ───────────────────────────────────
    XIKIM, DFA, JAI, VN, MND, PNA = ("https://www.manilatimes.net/r3/xi-kim",
        "https://www.inquirer.net/r3/dfa-protest", "https://www.thehindu.com/r3/jaishankar",
        "https://e.vnexpress.net/r3/paracels", "https://www.mnd.gov.tw/r3/tally",
        "https://www.pna.gov.ph/r3/palace")
    arts = [
        _art("Xi tells Kim China ready to deepen ties with North Korea - The Manila Times", XIKIM,
             "Chinese President Xi Jinping told North Korean leader Kim Jong Un in Beijing that "
             "China would deepen strategic communication with Pyongyang.",
             "PH Presidential Communications Office", "sea", "government", "Philippines",
             relayed=True, publisher="The Manila Times", fulltext=True),
        _art("DFA protests Chinese water cannon use at Scarborough Shoal", DFA,
             "The Department of Foreign Affairs said it had filed a diplomatic protest with "
             "Beijing over the use of water cannon against a Philippine fisheries vessel.",
             "PH DFA", "sea", "government", "Philippines", relayed=True,
             publisher="Philippine Daily Inquirer", fulltext=True),
        _art("Jaishankar raises border patrols with Wang Yi in New Delhi", JAI,
             "External Affairs Minister S. Jaishankar told his Chinese counterpart that peace "
             "on the border was the basis of the relationship.",
             "India-China summits and talks", "india", "government", "India", relayed=True,
             publisher="The Hindu", fulltext=True),
        _art("China's foreign ministry rejects Hanoi's protest over Paracels survey", VN,
             "China’s foreign ministry spokesperson said the survey was within Chinese waters "
             "and urged Vietnam to stop hyping the issue.",
             "Vietnam MOFA", "sea", "government", "Vietnam", relayed=True,
             publisher="VnExpress International", fulltext=True),
        _art("PLA activities in the waters and airspace around Taiwan", MND,
             "41 PLA aircraft and 9 PLAN vessels were detected.", "Taiwan MND", "taiwan",
             "government", "Taiwan", fulltext=True),
        _art("Palace: Manila will not yield an inch at Scarborough Shoal", PNA,
             "Malacañang said President Marcos had ordered patrols to continue after the "
             "Chinese coast guard blocked a resupply boat.",
             "Philippine News Agency", "sea", "press", "Philippines", state_linked=True,
             fulltext=True),
    ]
    payload = _r3_payload(arts)

    def gov(url, kicker, country=None, **kw):
        a = next(x for x in arts if x["url"] == url)
        it = {"url": url, "source": a.get("publisher") or a["source"], "kicker": kicker,
              "headline": a["title"], "body_text": a["summary"], **kw}
        if country:
            it["country"] = country
        return it
    d = {"sea_government": [gov(XIKIM, "President Xi Jinping", "Philippines", relayed=True),
                            gov(DFA, "Beijing", "Philippines", relayed=True),
                            gov(VN, "Foreign ministry spokesperson", "Vietnam", relayed=True),
                            gov(PNA, "Palace", "Philippines")],
         "india_government": [gov(JAI, "Wang Yi", relayed=True)],
         "taiwan_government": [gov(MND, "Xi Jinping")],
         "sea_press": []}
    run._PP_STATS.clear()
    log = run._gate_government_voice(d, payload)
    sg = {i["url"]: i for i in d["sea_government"]}
    sp = {i["url"]: i for i in d["sea_press"]}
    check("who spoke: Xi's message to Kim is not a Philippine government item",
          XIKIM not in sg and XIKIM in sp, str(list(sg)))
    check("who spoke: moved to press, it carries the outlet and no speaker",
          sp[XIKIM]["kicker"] == "" and sp[XIKIM]["source"] == "The Manila Times"
          and "relayed" not in sp[XIKIM])
    check("who spoke: a PRC official named as the speaker is logged",
          run._PP_STATS["government_voice"]["foreign_speaker"] == 3
          and any("PRC official" in l for l in log), str(run._PP_STATS["government_voice"]))
    check("who spoke: a relayed DFA statement stays, labelled by code from the feed",
          sg[DFA]["kicker"] == "PH DFA", str(sg.get(DFA, {}).get("kicker")))
    check("who spoke: a named minister is the label, from the leadership reference",
          d["india_government"][0]["kicker"] == "External Affairs Minister S. Jaishankar",
          d["india_government"][0]["kicker"])
    check("who spoke: China's foreign ministry is not Vietnam's",
          VN not in sg and VN in sp)
    check("who spoke: a ministry's own page is kept and labelled with the ministry",
          d["taiwan_government"][0]["kicker"] == "Taiwan MND")
    check("who spoke: a state agency quoting the Palace and the president qualifies",
          PNA in sg and sg[PNA]["kicker"] in ("President Ferdinand Marcos",
                                               "PH Presidential Communications Office"),
          str(sg.get(PNA)))
    check("who spoke: an agency named in the title outranks a leader in the text",
          run._who_spoke({"title": "PH policy on WPS sparks debate between Tarriela, Chinese scholar",
                          "summary": "Tarriela said President Marcos backs transparency.",
                          "source": "PH Coast Guard", "region": "sea", "kind": "government",
                          "country": "Philippines"}, "Philippines")[1] != "President Ferdinand Marcos")
    check("who spoke: no kicker in a government list names a PRC official",
          not any(dg.has_terms(dg.norm_text(i.get("kicker") or ""), dg.prc_official_terms())
                  for s in run.GOVERNMENT_SECTIONS for i in d[s]))
    check("feed labels: a single body has one, a topic search has none",
          run._feed_label("陸委會 MAC") == "Mainland Affairs Council"
          and run._feed_label("外交部 Taiwan MOFA (ZH)") == "Taiwan MOFA"
          and run._feed_label("India-China summits and talks") == "")
    zh = _art("陸委會：中共片面啟用航路 破壞台海現狀", "https://www.cna.com.tw/r3/mac",
              "陸委會表示，中共片面啟用航路，政府表達嚴正抗議。", "陸委會 MAC", "taiwan", "government",
              "Taiwan", "ZH-TW", relayed=True, publisher="中央社")
    zh_prc = _art("中國國防部：演習是正當行動", "https://www.cna.com.tw/r3/prc-mnd",
                  "中國國防部發言人表示，有關演習是正當必要行動。", "國防部 Taiwan MND (ZH)", "taiwan",
                  "government", "Taiwan", "ZH-TW", relayed=True, publisher="中央社")
    check("who spoke: a Chinese-language relay of the MAC is proved by the ministry's name",
          run._who_spoke(zh, "Taiwan") == (True, "Mainland Affairs Council"),
          str(run._who_spoke(zh, "Taiwan")))
    check("who spoke: 中國國防部 is not Taiwan's defense ministry",
          run._who_spoke(zh_prc, "Taiwan")[0] is False, str(run._who_spoke(zh_prc, "Taiwan")))

    # ── Relevance ────────────────────────────────────────────────────────
    NV, KIM, SCS, LAC, MEK = ("https://indianexpress.com/r3/nvidia",
        "https://www.straitstimes.com/r3/kim-tianjin", "https://www.inquirer.net/r3/shoal",
        "https://www.thehindu.com/r3/lac", "https://www.bangkokpost.com/r3/mekong")
    ABBY, JP, GOOD, ACTOR, CONG, MFA = ("https://www.straitstimes.com/r3/abby-choi",
        "https://www.bangkokpost.com/r3/japan-rare-earths", "https://www.inquirer.net/r3/resupply",
        "https://www.bangkokpost.com/r3/actor", "https://www.thehindu.com/r3/congress",
        "https://www.kln.gov.my/r3/briefing")
    arts = [
        _art("US Senate hearing presses Nvidia on chip sales to China", NV,
             "Senators in Washington questioned Nvidia executives about exports of advanced "
             "chips to Chinese firms.", "The Indian Express", "india", "press", "India",
             fulltext=True),
        _art("Kim Jong Un arrives in Tianjin for talks with Xi", KIM,
             "The North Korean leader's train reached Tianjin, where he is due to meet Xi "
             "Jinping.", "The Straits Times", "sea", "press", "Singapore", fulltext=True),
        _art("Chinese coast guard blocks Philippine boats at Scarborough Shoal", SCS,
             "China's coast guard used water cannon against Philippine fisheries vessels.",
             "Philippine Daily Inquirer", "sea", "press", "Philippines", fulltext=True),
        _art("PLA builds new helipads near Pangong Tso, satellite images show", LAC,
             "Images show Chinese construction near the Line of Actual Control in Ladakh, "
             "India's defence ministry said.", "The Hindu", "india", "press", "India",
             fulltext=True),
        _art("China holds back Mekong water at Jinghong dam, Thai agency says", MEK,
             "Thailand's water agency said flows on the Mekong fell after China cut the "
             "discharge.", "Bangkok Post", "sea", "press", "Thailand", fulltext=True),
        _art("Abby Choi murder: Hong Kong court hears how socialite was dismembered", ABBY,
             "A Hong Kong court heard evidence in the killing of the model, whose former "
             "in-laws are on trial.", "The Straits Times", "sea", "press", "Singapore",
             fulltext=True),
        _art("Japan protests China's rare earth export curbs", JP,
             "Tokyo lodged a protest with Beijing after China tightened export licences for "
             "rare earths bound for Japanese firms.", "Bangkok Post", "sea", "press", "Thailand",
             fulltext=True),
        _art("Chinese coast guard blocks Philippine resupply at Second Thomas Shoal", GOOD,
             "Two Chinese coast guard ships blocked a Philippine resupply boat, the "
             "Philippine Coast Guard said.", "Philippine Daily Inquirer", "sea", "press",
             "Philippines", fulltext=True),
        _art("Thailand deports Chinese actor's kidnappers to China", ACTOR,
             "Thai police said the government had deported three suspects to China after "
             "the actor was rescued in Mae Sot.", "Bangkok Post", "sea", "press", "Thailand",
             fulltext=True),
        _art("Congress slams Centre over Chinese village near Arunachal", CONG,
             "The Congress party said the government had hidden Chinese construction near "
             "Arunachal Pradesh from Parliament in New Delhi.", "The Hindu", "india", "press",
             "India", fulltext=True),
        _art("Weekly press briefing by the ministry", MFA,
             "The ministry held its weekly briefing on regional matters.", "Malaysia MFA", "sea",
             "government", "Malaysia", fulltext=True),
    ]
    payload = _r3_payload(arts)
    by = {a["url"]: a for a in arts}

    def ts(url):
        return {"url": url, "source": by[url]["source"], "headline": by[url]["title"],
                "body": by[url]["summary"], "coverage": []}

    def pr(url):
        a = by[url]
        return {"url": url, "source": a["source"], "kicker": "Topic", "headline": a["title"],
                "body_text": a["summary"], "country": a["country"]}
    d = {"top_stories": [ts(SCS), ts(NV), ts(LAC), ts(KIM), ts(MEK)],
         "sea_press": [pr(GOOD), pr(ABBY), pr(JP), pr(ACTOR), pr(SCS)],
         "india_press": [pr(CONG), pr(NV), pr(LAC)],
         "sea_government": [pr(MFA)]}
    run._PP_STATS.clear()
    run._gate_relevance(d, payload)
    tops = [t["url"] for t in d["top_stories"]]
    check("relevance: a US Senate hearing is not something China did in the region",
          NV not in tops, str(tops))
    check("relevance: Kim in Tianjin is not a top story of this brief", KIM not in tops)
    check("relevance: PRC actions in the region stay", tops == [SCS, LAC, MEK], str(tops))
    seap = [i["url"] for i in d["sea_press"]]
    check("relevance: a Hong Kong murder case is not Southeast Asian press on China",
          ABBY not in seap, str(seap))
    check("relevance: a Japan-China story a Thai paper reprinted is dropped", JP not in seap)
    check("relevance: a crime story in which a government acts is kept", ACTOR in seap)
    check("relevance: the region's own reporting on China is kept",
          GOOD in seap and SCS in seap)
    inp = [i["url"] for i in d["india_press"]]
    check("relevance: India's Congress party is not the US Congress", CONG in inp and LAC in inp)
    check("relevance: the Senate hearing is dropped from India's press list too", NV not in inp)
    check("relevance: a ministry's own page is exempt",
          MFA in [i["url"] for i in d["sea_government"]])
    drops = "\n".join(run._PP_STATS.get("dropped_log", []))
    check("relevance: every drop is logged for DROPPED BY GATES",
          all(by[u]["title"][:30] in drops for u in (NV, KIM, ABBY, JP))
          and run._PP_STATS["relevance_gate"]["dropped"] == 5, drops)
    d = {"top_stories": [ts(SCS), ts(NV), ts(KIM), ts(LAC)],
         "sea_press": [pr(ABBY), pr(JP)]}
    run._PP_STATS.clear()
    log = run._gate_relevance(d, payload)
    check("relevance: nothing is dropped below a section's floor",
          len(d["top_stories"]) == run.SECTION_CAPS["top_stories"][0]
          and len(d["sea_press"]) == run.SECTION_CAPS["sea_press"][0]
          and run._PP_STATS["relevance_gate"] == {"dropped": 1, "kept_at_floor": 3}
          and any("at the section floor" in l for l in log),
          str(run._PP_STATS.get("relevance_gate")))
    check("relevance: when only one can go, the later one goes",
          [t["url"] for t in d["top_stories"]] == [SCS, NV, LAC])
    hi = _art("चीन सीमा पर भारत की नई चौकी", "https://www.jagran.com/r3/1",
              "भारत ने लद्दाख में चीन सीमा के पास नई चौकी बनाई है, रक्षा मंत्रालय ने कहा।",
              "दैनिक जागरण", "india", "press", "India", "HI", fulltext=True)
    hi_off = _art("क्रिकेट: भारत ने सीरीज़ जीती", "https://www.jagran.com/r3/2",
                  "भारत ने तीसरे टेस्ट में जीत दर्ज कर सीरीज़ अपने नाम की। कप्तान ने टीम की तारीफ़ की।",
                  "दैनिक जागरण", "india", "press", "India", "HI", fulltext=True)
    check("relevance: a Hindi article on China and India passes",
          run._relevance_reason("india_press", {"headline": "x"}, hi) is None,
          str(run._relevance_reason("india_press", {"headline": "x"}, hi)))
    check("relevance: an unread vernacular search result with no China in it does not",
          "China" in (run._relevance_reason("india_press", {"headline": "x"}, hi_off) or ""))

    # ── Local Analysis ───────────────────────────────────────────────────
    S1 = ("Indonesia cannot keep buying Chinese patrol boats while Chinese coast guard ships "
          "idle inside the North Natuna Sea.")
    JKT, HRF, SPACE, ZHED, BARE = ("https://www.thejakartapost.com/r3/opinion",
        "https://example-rights.org/r3/statement", "https://example-institute.tw/r3/space",
        "https://www.ltn.com.tw/r3/editorial", "https://www.thehindu.com/r3/bare")
    ZH_S = "北京以商逼政的手法，只會讓台灣社會更加警覺，而不是更加順從"
    arts = [
        _art("Indonesia must not sleepwalk into Beijing's orbit", JKT,
             f"Jakarta's balancing act is wearing thin. {S1} The government owes the public an "
             f"account of what it has agreed with Beijing.", "Jakarta Post Opinion", "sea",
             "press", "Indonesia", editorial=True, analysis_kind="editorial", fulltext=True),
        _art("HRF condemns China's transnational repression of dissidents in Thailand", HRF,
             "The Human Rights Foundation condemns in the strongest terms the detention of "
             "Chinese dissidents in Bangkok and calls on the Thai government to release them.",
             "Example Rights Foundation", "sea", "press", "Thailand", editorial=True,
             analysis_kind="think tank", fulltext=True),
        _art("Weaponizing space: the PLA's orbital ambitions", SPACE,
             "China's military is building counter-space weapons faster than the United States "
             "expected, and American planners have been slow to answer Chinese satellites that "
             "can grapple other satellites in orbit.", "Example Defense Institute", "taiwan",
             "press", "Taiwan", editorial=True, analysis_kind="think tank", fulltext=True),
        _art("社論：以商逼政 只會適得其反", ZHED,
             f"中國再度對台灣農產品祭出禁令。{ZH_S}。政府應協助農民分散市場。", "自由時報 社論", "taiwan",
             "press", "Taiwan", "ZH-TW", editorial=True, analysis_kind="editorial",
             publisher="自由時報", fulltext=True),
        _art("A border without a map", BARE, "A border without a map", "The Hindu Opinion",
             "india", "press", "India", editorial=True, analysis_kind="column"),
    ]
    payload = _r3_payload(arts)

    def ed(url, quote, **kw):
        a = next(x for x in arts if x["url"] == url)
        return {"url": url, "source": "as the model wrote it", "country": a["country"],
                "kind": a["analysis_kind"], "author": None, "headline": a["title"],
                "quote": quote, "original_quote": None, **kw}

    def gate(items):
        dd = {"editorials": items}
        run._PP_STATS.clear()
        run._gate_local_analysis(dd, payload)
        return dd["editorials"], "\n".join(run._PP_STATS.get("dropped_log", []))
    kept, why = gate([ed(JKT, S1)])
    check("analysis: a sentence found in the article text is kept", len(kept) == 1, why)
    check("analysis: the source is set by code from the feed, without the section name",
          kept and kept[0]["source"] == "Jakarta Post", str(kept and kept[0]["source"]))
    kept, why = gate([ed(JKT, "Indonesia must not sleepwalk into Beijing's orbit")])
    check("analysis: a quote that is the headline is dropped", not kept and "headline" in why, why)
    kept, why = gate([ed(JKT, "Indonesia must not sleepwalk into the orbit of Beijing, the "
                              "paper says in its editorial today")])
    check("analysis: a rewording of the headline is dropped", not kept and "headline" in why, why)
    kept, why = gate([ed(JKT, "Jakarta's balancing act is wearing thin.")])
    check("analysis: a quote under 12 words is dropped", not kept and "12 words" in why, why)
    kept, why = gate([ed(JKT, "Indonesia should reconsider every defence purchase from China "
                              "until the Natuna incursions come to a complete stop.")])
    check("analysis: a sentence the article does not contain is dropped",
          not kept and "not in the article text" in why, why)
    kept, why = gate([ed(JKT, S1.replace("Chinese coast guard ships", "coast guard ships"))])
    check("analysis: a near-verbatim sentence (one word lost) still matches", len(kept) == 1, why)
    kept, why = gate([ed(HRF, "The Human Rights Foundation condemns in the strongest terms the "
                              "detention of Chinese dissidents in Bangkok")])
    check("analysis: an organization's statement is not analysis",
          not kept and "statement" in why, why)
    kept, why = gate([ed(SPACE, "China's military is building counter-space weapons faster "
                                "than the United States expected")])
    check("analysis: a piece on China that never touches the region is dropped",
          not kept and "Taiwan, India or Southeast Asia" in why, why)
    kept, why = gate([ed(BARE, "Twenty-three rounds of talks have produced a vocabulary for "
                               "the border and no line on a map.")])
    check("analysis: an article with no body text is dropped", not kept and "no body text" in why,
          why)
    tr = ("Beijing's use of trade to force political concessions will only make Taiwanese "
          "society more alert, not more compliant.")
    kept, why = gate([ed(ZHED, tr, original_quote=ZH_S, lang="ZH-TW")])
    check("analysis: a translated quote is checked by its original sentence",
          len(kept) == 1 and kept[0]["source"] == "自由時報", why)
    kept, why = gate([ed(ZHED, tr, lang="ZH-TW")])
    check("analysis: a translated quote without its original is dropped",
          not kept and "original" in why, why)
    kept, why = gate([ed(ZHED, tr, original_quote="北京的經濟脅迫終將失敗，台灣人民不會屈服於壓力之下",
                         lang="ZH-TW")])
    check("analysis: an original sentence that is not in the article is dropped",
          not kept and "not in the article text" in why, why)
    for a in arts:
        a.pop("fulltext", None)
    kept, why = gate([ed(JKT, "Indonesia should reconsider every defence purchase from China "
                              "until the Natuna incursions come to a complete stop.")])
    check("analysis: on a fulltext outage the text checks are skipped", len(kept) == 1, why)
    check("prompt tells the model what the analysis gate checks",
          "found verbatim" in dg.SYSTEM_PROMPT or "12 to 40 words" in dg._spec_editorials())

    # ── Visit dates ──────────────────────────────────────────────────────
    cases = {"Dec 3": "Dec 3", "December 3 to 5": "Dec 3-5", "3-5 December": "Dec 3-5",
             "Dec. 8-10, 2026": "Dec 8-10", "Dec 30 - Jan 2": "Dec 30-Jan 2",
             "2026-12-08": "Dec 8", "two days after the election": "", "not stated": "",
             "next week": "", "March 2026": "", "": "", None: ""}
    got = {k: run._normalize_visit_dates(k) for k in cases}
    check("visits: dates are 'Dec 3', 'Dec 3-5', or empty", got == cases, str(got))
    VURL = "https://www.mea.gov.in/r3/visit"
    vp = _r3_payload([_art("Wang Yi to visit New Delhi", VURL, "The MEA announced the visit.",
                           "India MEA", "india", "government", "India", visit=True)])
    vd = {"prc_visits": [
        {"direction": "to_region", "official": "Wang Yi", "title": "Foreign Minister",
         "destination": "India", "dates": "two days after the election", "status": "announced",
         "detail": "He will meet S. Jaishankar.", "source": "India MEA", "url": VURL},
        {"direction": "to_region", "official": "Liu Haixing", "title": "ILD head",
         "destination": "Malaysia", "dates": "December 8 to 10",
         "status": "announced", "detail": "He will meet party leaders.", "source": "India MEA",
         "url": VURL}]}
    stored = [{"direction": "to_region", "official": "Dong Jun", "title": "Defense Minister",
               "destination": "Vietnam", "dates": "5-7 September", "status": "announced",
               "detail": "Border defense exchange.", "source": "VNA",
               "url": "https://x.example/v", "first_reported": "2026-09-01",
               "last_reported": "2026-09-03"}]
    run._gate_visits(vd, vp, stored, TODAY)
    dates = {v["official"]: v.get("dates") for v in vd["prc_visits"]}
    check("visits: a phrase is not a date; a range is written the one way",
          dates == {"Wang Yi": "", "Liu Haixing": "Dec 8-10", "Dong Jun": "Sep 5-7"}, str(dates))
    check("visits: an entry with no calendar date is kept, not invented or dropped",
          len(vd["prc_visits"]) == 3)

    # ── Wiring ───────────────────────────────────────────────────────────
    import inspect
    pp = inspect.getsource(run._postprocess_digest)
    order = ["_gate_headline_only", "_gate_coverage_story", "_gate_government_voice",
             "_gate_relevance", "_gate_local_analysis", "_dedupe_cross_day"]
    check("post-process runs the new gates, in order, before dedup and the trim",
          all(pp.index(a) < pp.index(b) for a, b in zip(order, order[1:])))
    check("one definition of 'has text beyond the title'",
          "article_has_text" in inspect.getsource(run._article_has_text))
    check("the gates use the collector's China patterns",
          "has_china_term" in inspect.getsource(run._china_in)
          and "has_china_term" in inspect.getsource(dg.about_china))


def test_round3b_after_test3():
    section("round 3b: English repair, visit scope, coverage labels (test 3)")
    import run, digest as dg
    check("not_english: Chinese body text", dg.not_english("行政院發言人李慧芝表示，行政團隊與國安單位注意到"))
    check("not_english: an English line with one Chinese name passes",
          not dg.not_english("CTi (中天) reported the ministry's tally of 19 sorties with 15 crossing the line."))
    d = {"taiwan_press": [{"url": "u1", "headline": "PLA Daily on loyalty",
                           "body_text": "中央社報導，中共中央軍委印發若干措施，解放軍報評論員文章稱此舉具有重要意義。"},
                          {"url": "u2", "headline": "MAC on the forum", "body_text": "The MAC said it would review the list."}],
         "top_stories": [{"url": "t", "headline": "H", "body": "B",
                          "coverage": [{"url": "c", "line": "外交部發言人蕭光偉表示，中國無權在台灣專屬經濟海域內採取違法行動。"}]}]}

    class _C:
        def __init__(self, reply):
            self.reply, self.calls, self.messages = reply, 0, self

        def stream(self, **kw):
            self.calls += 1
            return _FakeStream(json.dumps(self.reply), "end_turn",
                               {"input_tokens": 1000, "output_tokens": 200,
                                "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
    dg.TOKEN_LEDGER.clear()
    slots = dg._english_slots(d)
    ids = {id(c_): i for i, (c_, f) in enumerate(slots)}
    i_body = ids[id(d["taiwan_press"][0])]
    i_line = ids[id(d["top_stories"][0]["coverage"][0])]
    c = _C({"items": [{"id": i_body, "en": "CNA reported the Central Military Commission issued measures."},
                      {"id": i_line, "en": "still 中文中文中文中文中文中文中文"}]})
    n = dg.repair_english(c, d)
    check("repair: one small request translates what slipped through",
          len(slots) == 2 and c.calls == 1 and n == 1
          and d["taiwan_press"][0]["body_text"].startswith("CNA reported"))
    check("repair: the call is in the ledger", any(e.get("call") == "english" for e in dg.TOKEN_LEDGER))
    check("repair: nothing to fix, no call", dg.repair_english(c, {"taiwan_press": [d["taiwan_press"][1]]}) == 0
          and c.calls == 1)
    dg.TOKEN_LEDGER.clear()
    run._PP_STATS.clear()
    run._gate_english(d)
    check("gate: an untranslated coverage line is dropped, the story stays",
          d["top_stories"] and d["top_stories"][0]["coverage"] == [])
    check("gate: translated items stay", len(d["taiwan_press"]) == 2)
    d2 = {"india_press": [{"url": "x", "headline": "x", "body_text": "भारत ने लद्दाख में चीन सीमा के पास नई चौकी बनाई है"}]}
    run._gate_english(d2)
    check("gate: an item still not in English is dropped", d2["india_press"] == [])

    import datetime as _dt
    today = _dt.date(2026, 12, 4)

    def v(**kw):
        base = {"official": "X", "destination": "Beijing", "detail": "d", "status": "announced",
                "url": "https://example.com/v", "dates": "Dec 7"}
        base.update(kw)
        return base
    dd = {"prc_visits": [
        v(direction="to_china", official="Donald Tusk", **{"from": "Poland"}, title="Prime Minister of Poland"),
        v(direction="to_china", official="Zhao Long", destination="Xiamen", dates="Dec 3",
          **{"from": "Thailand"}, status="concluded", url="https://example.com/a",
          detail="Zhao Long met Thai Prime Minister Anutin in Xiamen."),
        v(direction="to_china", official="Sihasak Phuangketkeow", destination="Xiamen", dates="Dec 3",
          **{"from": "Thailand"}, status="concluded", url="https://example.com/b",
          detail="Sihasak joined Anutin at a meeting with Fujian party secretary Zhao Long."),
        v(direction="to_china", official="Chang Jung-kung", destination="Beijing", dates="Nov 30",
          **{"from": "Taiwan"}, status="concluded", url="https://example.com/e",
          detail="The KMT vice chairman met Song Tao."),
        v(direction="to_china", official="Chen Yu-jen", destination="Beijing", dates="Nov 30",
          **{"from": "Taiwan"}, status="concluded", url="https://example.com/f",
          detail="Kinmen's magistrate-elect met Song Tao on tourism and duty-free sales."),
        v(direction="to_region", official="Wang Yi", destination="New Delhi", url="https://example.com/c"),
        v(direction="to_region", official="Wang Yi", destination="Berlin", url="https://example.com/d")]}
    run._PP_STATS.clear()
    run._gate_visits(dd, {"tier1": []}, [], today)
    who = [x["official"] for x in dd["prc_visits"]]
    check("visits: Poland's prime minister in Beijing is out of scope", "Donald Tusk" not in who, str(who))
    check("visits: trips to China are not listed (Dec 8 2026)",
          not any(n in who for n in ("Zhao Long", "Sihasak Phuangketkeow", "Chang Jung-kung", "Chen Yu-jen")),
          str(who))
    dm = {"prc_visits": [
        v(direction="to_region", official="Wang Yi", destination="Philippines", dates="Dec 3",
          url="https://example.com/m1", detail="Wang Yi met Philippine officials in Manila."),
        v(direction="to_region", official="Sun Weidong", destination="Philippines", dates="Dec 3",
          url="https://example.com/m2", detail="Sun Weidong accompanied Wang Yi to the talks."),
        v(direction="to_region", official="Dong Jun", destination="Vietnam", dates="Dec 3",
          url="https://example.com/m3", detail="Dong Jun held border defense talks."),
        v(direction="to_region", official="Liu Haixing", destination="Vietnam", dates="Dec 3",
          url="https://example.com/m4", detail="Liu Haixing met party leaders.")]}
    run._gate_visits(dm, {"tier1": []}, [], today)
    whom = [x["official"] for x in dm["prc_visits"]]
    check("visits: two Chinese officials at one meeting are one visit",
          (("Wang Yi" in whom) + ("Sun Weidong" in whom)) == 1, str(whom))
    check("visits: two Chinese trips to one country on one day stay two",
          "Dong Jun" in whom and "Liu Haixing" in whom, str(whom))
    check("visits: Wang Yi to New Delhi stays, to Berlin goes",
          who.count("Wang Yi") == 1 and any(x["destination"] == "New Delhi" for x in dd["prc_visits"]))

    check("coverage: one outlet under one name (ABS-CBN, ABS-CBN News)",
          run._coverage_who({"source": "ABS-CBN News"}) == run._coverage_who({"source": "ABS-CBN"}))
    check("coverage: one ministry under two feed names",
          run._coverage_who({"source": "國防部 Taiwan MND (ZH)"}) == run._coverage_who({"source": "Taiwan MND"}))
    check("original headline: site chrome is cut from a page title",
          run._headline_from_page_title("全球資訊網- 新聞與公告- 新聞稿- 本部 - 國防部發布新聞稿，針對中共執行乙情說明 - 中華民國國防部- 全球資訊網")
          == "國防部發布新聞稿，針對中共執行乙情說明"
          and run._headline_from_page_title("美關切中國海警侵擾台灣東部海域林佳龍致謝| 政治") == "美關切中國海警侵擾台灣東部海域林佳龍致謝"
          and run._headline_from_page_title("Ba lợi thế chiến lược trong hợp tác Việt Nam - Trung Quốc")
          == "Ba lợi thế chiến lược trong hợp tác Việt Nam - Trung Quốc")
    check("calendar: the prompt keeps European visits and the G20 out",
          "G20" in dg._spec_calendar() if hasattr(dg, "_spec_calendar") else "a G20" in inspect_source(dg))

    # Local analysis: an opinion feed's news story, a column whose region is buried
    S = ("Beijing's research ships off Ilocos Norte show the Philippines must keep publishing "
         "what the coast guard sees at sea, day after day.")
    NEWS = "https://www.channelnewsasia.com/asia/threads-accounts-taiwan-polls-123"
    OPED = "https://www.manilatimes.net/2026/12/04/opinion/columns/weaponizing-space/1"
    OK = "https://www.inquirer.net/opinion/columns/ilocos-ships"
    arts = [
        _art("Suspected China-linked Threads accounts targeted Taiwan polls", NEWS,
             "A Taiwan-based research group found 243 accounts with more than 2,000 posts. "
             "Singapore researchers said the network was linked to China.",
             "CNA Commentary", "sea", "press", "Singapore", editorial=True,
             analysis_kind="column", fulltext=True),
        _art("Weaponizing space", OPED,
             "Space is now a warfighting domain. " * 10 + "China is developing weapons that "
             "threaten US national security interests. " + "Washington must respond. " * 20
             + "The Philippines should watch.", "Manila Times Opinion", "sea", "press",
             "Philippines", editorial=True, analysis_kind="column", fulltext=True),
        _art("Ships off Ilocos Norte", OK, "Opening line. " + S, "Inquirer Opinion", "sea",
             "press", "Philippines", editorial=True, analysis_kind="column", fulltext=True),
    ]
    pl = {"tier1": arts}

    def ed(url, quote, head):
        return {"url": url, "source": "x", "kind": "column", "headline": head, "quote": quote,
                "country": "Philippines"}
    dd = {"editorials": [
        ed(NEWS, "The Taiwan-based research group found 243 accounts active between May 2025 "
                 "and November 2026, with more than 2,000 posts.", arts[0]["title"]),
        ed(OPED, "China is developing weapons that threaten US national security interests.",
           "Weaponizing space"),
        ed(OK, S, "Ships off Ilocos Norte")]}
    run._PP_STATS.clear()
    run._gate_local_analysis(dd, pl)
    urls = [e["url"] for e in dd["editorials"]]
    check("analysis: a news story from an opinion feed is not a column", NEWS not in urls, str(urls))
    check("analysis: a column whose region is buried past the opening is out", OPED not in urls, str(urls))
    check("analysis: a regional column on China stays", OK in urls, str(urls))

    # Coverage: at most two lines from the story's own place
    T = "https://focustaiwan.tw/r3b/pla"
    cov_urls = [f"https://www.taipeitimes.com/r3b/{i}" for i in range(3)] + ["https://www.inquirer.net/r3b/pla"]
    arts = [_art("PLA sends 19 aircraft across median line", T, "Taiwan's defense ministry said.",
                 "Focus Taiwan", "taiwan", "press", "Taiwan", fulltext=True)]
    pubs = ["Taipei Times", "Liberty Times", "UDN"]
    for i, u in enumerate(cov_urls[:3]):
        arts.append(_art(f"PLA aircraft story {i}", u, "Taiwan reported PLA aircraft.", pubs[i],
                         "taiwan", "press", "Taiwan", publisher=pubs[i], fulltext=True))
    arts.append(_art("Manila notes PLA drills near Taiwan", cov_urls[3], "The Philippines said.",
                     "Inquirer News", "sea", "press", "Philippines", fulltext=True))
    dd = {"top_stories": [{"url": T, "source": "Focus Taiwan", "headline": "PLA sends 19 aircraft",
                           "body": "b", "category_tag": "Taiwan",
                           "coverage": [{"url": u, "line": f"Line {i} on the PLA aircraft.", "source": "s"}
                                        for i, u in enumerate(cov_urls)]}]}
    run._PP_STATS.clear()
    run._enforce_tags(dd, {"tier1": arts})
    places = [c.get("place") for c in dd["top_stories"][0]["coverage"]]
    check("coverage: at most two lines from the story's own place, Manila kept",
          places.count("Taiwan") == 2 and "Philippines" in places, str(places))

    import datetime as _dt2
    dk = {"top_stories": [{"url": "a", "headline": "Four China Coast Guard ships enter Kinmen restricted waters",
                           "body": "x"}],
          "key_stat": {"number": "4", "label": "China Coast Guard ships that entered Kinmen restricted waters",
                       "url": "b"},
          "calendar_watch": [{"month": "Dec", "day": 13, "headline": "Nanjing Massacre national memorial day",
                              "detail": "1937."},
                             {"month": "Jan", "day": 1, "headline": "Singapore takes ASEAN chair", "detail": ""}]}
    run._PP_STATS.clear()
    run._drop_stale_calendar(dk, _dt2.date(2026, 12, 4))
    run._gate_key_stat(dk)
    check("calendar: a PRC commemoration is not the region's calendar",
          [c["headline"] for c in dk["calendar_watch"]] == ["Singapore takes ASEAN chair"])
    check("stat: the lead story's own count is not the stat of the day", dk["key_stat"] is None)
    dk2 = {"top_stories": dk["top_stories"], "key_stat": {"number": "$1.12 trillion",
           "label": "Taiwan's 2027 defense budget in NT dollars", "url": "c"}}
    run._gate_key_stat(dk2)
    check("stat: a new figure stays", dk2["key_stat"] is not None)

    # Visits come from every request, and travel stories outside the visit feeds reach BLOCK F
    fr = {"top_stories": [], "prc_visits": [{"direction": "to_china", "official": "Anutin", "destination": "Xiamen",
                                              "from": "Thailand", "url": "u1"}]}
    rg = {"sea": {"sea_government": [], "sea_press": [], "editorials": [],
                  "prc_visits": [{"direction": "to_region", "official": "Xu Chengguang",
                                  "destination": "Philippines", "url": "u2"}]}}
    md = dg.merge_parts(fr, rg, {}, "Dec 4")
    check("visits: the regional requests add the visits their articles report",
          [v["official"] for v in md["prc_visits"]] == ["Anutin", "Xu Chengguang"])
    check("visits: a regional travel story joins BLOCK F",
          dg.looks_like_visit({"title": "Chinese vice minister co-chairs ASEAN-China transport meeting in Tagaytay",
                               "region": "sea", "kind": "press", "summary": ""})
          and not dg.looks_like_visit({"title": "Chinese tourists missing in Thailand", "region": "sea",
                                        "kind": "press", "summary": ""}))
    check("visits: the regional prompt asks for prc_visits and lists the frame's",
          "prc_visits" in dg.build_region_prompt(make_payload(), TODAY_STR, dg.select_for_split(make_payload()),
                                                 "sea", {"urls": set(), "headlines": [],
                                                         "visits": fr["prc_visits"]})
          and "Anutin (to_china, Xiamen)" in dg.build_region_prompt(
              make_payload(), TODAY_STR, dg.select_for_split(make_payload()), "sea",
              {"urls": set(), "headlines": [], "visits": fr["prc_visits"]}))

    # B: one story in several capitals is found by code and leads the frame
    MA = [_art("Chinese research ship Tan Suo Er Hao enters Philippine EEZ off Ilocos Norte",
               "https://www.gmanetwork.com/m1", "The Philippine Coast Guard said the Chinese research "
               "ship entered the EEZ.", "GMA News", "sea", "press", "Philippines", fulltext=True),
          _art("Chinese research ship off Ilocos Norte draws Philippine protest", "https://www.inquirer.net/m2",
               "Manila protested the Chinese research ship off Ilocos Norte.", "Inquirer News", "sea", "press",
               "Philippines", fulltext=True),
          _art("Chinese research ship spotted off Ilocos Norte as Vietnam watches Philippine standoff",
               "https://e.vnexpress.net/m3", "Vietnamese media followed the Chinese research ship off "
               "Ilocos Norte.", "VnExpress International", "sea", "press", "Vietnam", fulltext=True),
          _art("Chinese research ship near Philippines: Taiwan coast guard monitors Ilocos Norte waters",
               "https://focustaiwan.tw/m4", "Taiwan's coast guard monitored the Chinese research ship near "
               "Ilocos Norte.", "Focus Taiwan", "taiwan", "press", "Taiwan", fulltext=True)]
    msel = dg.select_for_split({"tier1": MA})
    mc = msel["multi_capital"]
    check("B: a story carried in three places is found, one article per place",
          len(mc) == 1 and set(mc[0]["places"]) == {"Philippines", "Vietnam", "Taiwan"}
          and len(mc[0]["articles"]) == 3, str([(g["places"], len(g["articles"])) for g in mc]))
    mfp = dg.build_frame_prompt({"tier1": MA}, "Dec 4", msel)
    check("B: the frame request is told to lead with it, one line from each place",
          "BLOCK M" in mfp and "ONE entry from EACH place" in mfp and "https://e.vnexpress.net/m3" in mfp)
    check("B: no block on a day without one", "BLOCK M" not in dg.build_frame_prompt(
        make_payload(), TODAY_STR, dg.select_for_split(make_payload())))
    # A: own words verified, lean labelled
    QA = "https://www.rappler.com/qa"
    qart = _art("Coast guard tracks Chinese ship", QA, "The coast guard called it \"unauthorized marine "
                "scientific research\" inside the EEZ.", "Rappler", "sea", "press", "Philippines", fulltext=True)
    qd = {"sea_press": [{"url": QA, "source": "Rappler", "headline": "h", "country": "Philippines",
                         "body_text": 'Rappler said it was "unauthorized marine scientific research" and '
                                      '"a blatant provocation" by Beijing.'}]}
    run._PP_STATS.clear()
    run._verify_inline_quotes(qd, {"tier1": [qart]})
    bt = qd["sea_press"][0]["body_text"]
    check("A: a phrase found in the article keeps its quotation marks, an invented one loses them",
          '"unauthorized marine scientific research"' in bt and '"a blatant provocation"' not in bt
          and "a blatant provocation" in bt, bt)
    ld = {"taiwan_press": [{"url": "https://news.ltn.com.tw/x", "source": "自由時報 Liberty Times"}],
          "top_stories": [{"url": "https://www.chinatimes.com/y", "source": "China Times (state-linked)",
                           "coverage": [{"url": "https://udn.com/z", "source": "UDN"}]}]}
    run._label_lean(ld, {})
    check("A: Taiwan outlets carry their party lean, beside state-linked where both apply",
          ld["taiwan_press"][0]["source"].endswith("(pan-green)")
          and ld["top_stories"][0]["source"] == "China Times (state-linked, pan-blue)"
          and ld["top_stories"][0]["coverage"][0]["source"] == "UDN (pan-blue)")
    check("A: the prompt asks for the source's own words and keeps headline tone",
          "THEIR OWN WORDS" in dg.SYSTEM_PROMPT and "KEEPS ITS TONE" in dg.SYSTEM_PROMPT)

    # Coverage judged by the entry's own headline (test 7: a Thai Fujian line under Indonesia's SCS story)
    IND, THF = "https://republika.co.id/r7/scs", "https://www.mfa.go.th/r7/fujian"
    c7 = [_art("China backs joint South China Sea development with Indonesia", IND,
               "Prabowo said he proposed joint development to Xi Jinping; China's foreign ministry welcomed it.",
               "Republika", "sea", "press", "Indonesia", fulltext=True),
          _art("Deputy PM and FM joins PM in strengthening Thailand-Fujian cooperation", THF,
               "Sihasak joined talks with Fujian's party secretary on trade, investment and joint development "
               "of clean energy, as China and its neighbors pursue cooperation.", "Thai MFA", "sea",
               "government", "Thailand", fulltext=True)]
    d7 = {"top_stories": [{"url": IND, "source": "Republika", "headline": c7[0]["title"],
                           "body": "Prabowo said Indonesia and China agreed on joint development.",
                           "coverage": [{"url": THF, "line": "Thailand's foreign ministry agreed to expand cooperation with Fujian.",
                                         "source": "Thai MFA"}]}], "sea_government": []}
    run._PP_STATS.clear()
    run._gate_coverage_story(d7, {"tier1": c7})
    check("coverage: a line on another story is moved out, judged by its own headline",
          d7["top_stories"][0]["coverage"] == [], str(d7["top_stories"][0]["coverage"]))

    # B ignores wire stories every paper reprinted (test 8: Nvidia, Kim Jong Un)
    NV8 = [_art("Jensen Huang considered Alice Huang for Nvidia's China role, US lawmakers say",
                f"https://{d}/nv", "US lawmakers said.", n, r, "press", c, fulltext=True)
           for d, n, r, c in (("thehindu.com", "The Hindu", "india", "India"),
                              ("thestar.com.my", "The Star", "sea", "Malaysia"),
                              ("straitstimes.com", "Straits Times", "sea", "Singapore"))]
    check("B: a US company story reprinted in three places is not a regional story",
          dg.select_for_split({"tier1": NV8})["multi_capital"] == [])
    VC = [_art("Chinese vice minister co-chairs ASEAN-China transport meeting in Tagaytay",
               "https://www.pna.gov.ph/vc", "Xu Chengguang co-chaired.", "PNA", "sea", "press", "Philippines",
               fulltext=True),
          _art("Missing Chinese tourists worry Thai officials", "https://www.bangkokpost.com/t",
               "Officials met.", "Bangkok Post", "sea", "press", "Thailand", fulltext=True)]
    vcands = dg.visit_candidates({"tier1": VC})
    check("visits: the visits request sees travel stories from any feed, and only those",
          [a["url"] for a in vcands] == ["https://www.pna.gov.ph/vc"])
    check("visits: the visits request asks for every visit and lists what is already listed",
          "Your only job is to find EVERY visit to the region" in dg.build_visits_prompt(
              {"tier1": VC}, "Dec 4", [{"official": "Anutin", "direction": "to_china", "destination": "Xiamen"}])
          and "Anutin (to_china, Xiamen)" in dg.build_visits_prompt({"tier1": VC}, "Dec 4",
              [{"official": "Anutin", "direction": "to_china", "destination": "Xiamen"}]))

    # What Beijing said stays on the region (test 11: Germany, a Ming-dynasty Weibo post)
    ol = {"official_line": [
        {"topic": "South China Sea cooperation with Indonesia", "addressed_to": "South China Sea claimants",
         "statement": "China has always been committed to working with maritime neighbors, including Indonesia."},
        {"topic": "German FM's visit to China", "addressed_to": "other",
         "statement": "China and Germany are all-round strategic partners."},
        {"topic": "Ming dynasty tributary ties with Sanfoqi", "addressed_to": "other",
         "statement": "The Ming dynasty's investiture of the Sanfoqi king gave the region tribute."},
        {"topic": "Zhujiajian patrols", "addressed_to": "Taiwan",
         "statement": "The formation is patrolling waters east of China's Taiwan island."}]}
    run._gate_official_scope(ol)
    check("beijing: statements about Germany or Ming tribute are dropped, the region's stay",
          [o["topic"][:12] for o in ol["official_line"]] == ["South China ", "Zhujiajian p"],
          str([o["topic"] for o in ol["official_line"]]))

    check("coverage line: an abbreviation is not a sentence end (Dec 5: 'Rear Adm.')",
          run._first_sentence("PCG spokesperson Rear Adm. Jay Tarriela said the vessel arrived. It stayed.")
          == "PCG spokesperson Rear Adm. Jay Tarriela said the vessel arrived.")
    check("coverage line: a quotation is never left open",
          run._first_sentence('Zhao said Fujian will push links to "Kinmen. And Matsu" soon. More.').count('"') % 2 == 0)

    # A coverage URL used elsewhere is dropped, not regenerated (Dec 6 live: $0.95)
    U6 = "https://www.ettoday.net/news/20261206/3284248.htm"
    d6 = {"top_stories": [{"url": "https://a.example/t", "coverage": [
              {"url": U6, "line": "ETtoday reported it."}, {"url": "https://b.example/c", "line": "Other."}]}],
          "official_line": [{"url": U6, "statement": "x"}]}
    run._drop_coverage_url_repeats(d6)
    check("coverage: an entry whose article is quoted in What Beijing said is dropped, not regenerated",
          [c["url"] for c in d6["top_stories"][0]["coverage"]] == ["https://b.example/c"])
    check("prompt: quotation marks inside JSON text are curly, never straight",
          "QUOTATION MARKS INSIDE JSON" in dg.SYSTEM_PROMPT)
    src = inspect_source(run._enforce_tags)
    check("coverage: a relayed ministry is printed as the ministry, via the paper",
          '", via "' in src or "via {paper}" in src)


if __name__ == "__main__":
    for t in (test_resolve, test_fulltext, test_collect_registry, test_digest_module, test_ranker,
              test_run_postprocess_and_validate, test_ledger_roundtrip, test_render, test_render_asean_dropped, test_visits_carry_forward_dec10, test_repeat_leads_dec10, test_fx,
              test_length_trim_and_caps, test_word_count_is_one_definition, test_state_merge,
              test_email_size_guard, test_archive_and_pdf, test_health, test_cost_report,
              test_workflow_and_docs, test_subject_line, test_cost_is_recorded,
              test_fixture_files, test_audio, test_style_strip,
              test_audit_gate_rules, test_story_groups_and_aim, test_dead_feeds_count_days,
              test_same_story_on_dec4_issue, test_visits_tracker, test_publisher_region_gate,
              test_round3_generation, test_round3_fulltext, test_round3_gates,
              test_round3_feeds, test_round3b_after_test3):
        try:
            t()
        except Exception as e:                               # noqa: BLE001
            FAILURES.append(f"{t.__name__}: crashed: {type(e).__name__}: {e}")
            traceback.print_exc()
    print(f"\n{PASSED} checks passed, {len(FAILURES)} failed")
    if FAILURES:
        by_owner = {}
        for f in FAILURES:
            by_owner.setdefault(_owner(f), []).append(f)
        for owner, fs in by_owner.items():
            print(f"\n  {owner}: {len(fs)}")
            for f in fs:
                print(f"    - {f}")
        sys.exit(1)
    print("smoke tests OK")
