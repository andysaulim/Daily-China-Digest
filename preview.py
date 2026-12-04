"""Render a representative brief for the visual check.

    python3 preview.py && BRIEF_HTML=preview.html python3 test_render_visual.py

Writes preview.html (the email) and preview_web.html (the published page). The digest is
real: every item ran in the archived issues of Nov 29 to Dec 3, 2026, regrouped into the
sections this brief now carries, so the check measures the layout on the kind of copy it
will hold. There are no regional editorials in that week's archive, so that list is empty
here; pass --all to add one labeled specimen item so the Editorials card is measured too.
"""
import pathlib
import sys

import render
import web_page

DIGEST = {'re_line': "Coast guard patrols east of Taiwan · Atemoya list after the KMT's Taitung win · Survey ship off "
            'Ilocos Norte',
 'web_url': 'https://andysaulim.github.io/Daily-China-Digest/2026-12-03.html',
 'pdf_url': 'https://andysaulim.github.io/Daily-China-Digest/2026-12-03.pdf',
 'digest_date': '2026-12-03',
 'market_indicators': {'sse_composite': {'value': '3,664.02', 'change_pct': 1.6},
                       'usd_cny': {'value': '6.6479', 'change_pct': -0.24},
                       'brent': {'value': '90.91', 'change_pct': -4.97},
                       'hang_seng': {'value': '22,536.62', 'change_pct': 1.39}},
 'morning_memo': ['Taiwan condemned a **China Coast Guard** patrol east of Green Island and Orchid Island as '
                  'a breach of international law; its defense ministry sees *no signs* of large-scale PLA '
                  'drills.',
                  'Beijing added *40 Taitung packagers* to its approved atemoya export list days after the '
                  'county elected a **KMT** commissioner. DPP lawmakers call it election interference.',
                  'The **Philippine Coast Guard** sent an aircraft to challenge a Chinese research vessel '
                  '*49 nautical miles* off Ilocos Norte; the ship did not answer radio calls.'],
 'top_stories': [{'category_tag': 'Taiwan',
                  'headline': 'China Coast Guard patrols east of Taiwan after the local elections',
                  'body': "Taiwan's Coast Guard Administration detected two CCG ships, one *186 nautical "
                          'miles* east of Green Island, the other 53 nautical miles east of Orchid Island. '
                          'Ocean Affairs Council Deputy Minister **Raymond Sung** said "China cannot acquire '
                          'jurisdiction that did not previously exist through repeated declarations or '
                          'forced intervention." The paper said China has publicized at least seven such '
                          'patrols since June.',
                  'source': 'Taipei Times',
                  'src_line': 'per Taipei Times: "Taiwan condemns China Coast Guard patrol off its east '
                              'coast"',
                  'url': 'https://www.taipeitimes.com/News/taiwan/archives/2026/12/01/2003868682'},
                 {'category_tag': 'Taiwan',
                  'headline': 'Beijing adds 40 Taitung exporters to atemoya list after KMT win',
                  'body': "China's Taiwan Affairs Office added 40 Taitung-based packagers to its approved "
                          "atemoya export list, citing a need to suppress 'Taiwan independence' and promote "
                          "the '1992 consensus.' **DPP** lawmakers called the move election interference "
                          "after Taitung elected a KMT county commissioner in last week's local vote.",
                  'source': 'Taipei Times',
                  'src_line': 'per Taipei Times',
                  'url': 'https://www.taipeitimes.com/News/taiwan/archives/2026/12/03/2003868801'},
                 {'category_tag': 'Philippines',
                  'headline': 'Chinese survey vessel challenged off Ilocos Norte',
                  'body': 'The Philippine Coast Guard deployed an aircraft Nov. 28 to challenge the Chinese '
                          'research vessel **Tan Suo Er Hao**, monitored roughly *49 nautical miles* '
                          'northwest of Burgos town without authorization from Manila. The deep-sea vessel, '
                          'operated by the Chinese Academy of Sciences, entered the Philippine EEZ Nov. 26 '
                          'after departing Sanya, Hainan, and did not respond to radio challenges.',
                  'source': 'CNA',
                  'src_line': 'per CNA',
                  'url': 'https://www.channelnewsasia.com/east-asia/philippines-challenges-chinese-vessel-over-illegal-survey-northern-province-6590451'}],
 'key_stat': {'number': '7',
              'label': 'China Coast Guard patrols near Taiwan that Beijing has publicized since June',
              'context': 'The latest put two ships east of Green Island and Orchid Island after the Nov. 28 '
                         'local elections.',
              'source': 'Taipei Times'},
 'calendar_watch': [{'month': 'Dec',
                     'day': 13,
                     'headline': 'Nanjing Massacre National Memorial Day',
                     'event': 'Nanjing Massacre National Memorial Day',
                     'detail': 'Annual state commemoration marking the start of the 1937 Nanjing Massacre.',
                     'date': '2026-12-13'},
                    {'month': 'Dec',
                     'day': 14,
                     'headline': "G20 Leaders' Summit, Doral (Miami)",
                     'event': "G20 Leaders' Summit, Doral (Miami)",
                     'detail': 'US-hosted summit runs Dec. 14-15; Xi Jinping attendance to be confirmed.',
                     'date': '2026-12-14'},
                    {'month': 'Dec',
                     'day': 16,
                     'headline': 'India-EU Free Trade Agreement signing, Brussels',
                     'event': 'India-EU Free Trade Agreement signing, Brussels',
                     'detail': 'MOFCOM flagged the planned signing in its Dec. 3 reporting on regional trade '
                               'developments.',
                     'date': '2026-12-16'}],
 'also_today': [{'category': 'Taiwan',
                 'source': 'Taipei Times',
                 'headline': 'Japan names Koichi Ito as new top envoy to Taiwan',
                 'body_text': 'The Japan-Taiwan Exchange Association announced the appointment.',
                 'url': 'https://www.taipeitimes.com/News/taiwan/archives/2026/12/03/2003868798'},
                {'category': 'Taiwan',
                 'source': 'SCMP',
                 'headline': 'Taipei prepares to host Twin City Forum with Shanghai in mid- to late December',
                 'body_text': 'The forum is one of the few institutionalised cross-strait channels.',
                 'url': 'https://www.scmp.com/news/china/politics/article/3376316/taipei-plans-key-dialogue-shanghai-uncertainties-remain-both-sides'},
                {'category': 'Southeast Asia',
                 'source': 'MOFCOM 商务部',
                 'headline': 'China-ASEAN free trade upgrade protocol takes effect',
                 'body_text': "MOFCOM said the 3.0 protocol is 'releasing new momentum for regional economic "
                              "cooperation.'",
                 'url': 'https://fec.mofcom.gov.cn/article/xwdt/xwdtqtzx/xwtzhzcj/202612/9717.html'},
                {'category': 'Southeast Asia',
                 'source': 'PRC Ministry of National Defense',
                 'headline': 'PLA Southern Theater Command, coast guard patrol Scarborough Shoal',
                 'body_text': 'Both announced patrols at Huangyan Dao on Nov. 29.',
                 'url': 'http://www.mod.gov.cn/gfbw/qwfb/yw_214049/16502714.html'}],
 'taiwan_government': [{'kicker': 'Ministry of National Defense',
                        'source': 'Taipei Times',
                        'headline': 'No signs of major PLA drills after coast guard patrols',
                        'body_text': "Taiwan's Ministry of National Defense said it has detected no signs "
                                     'the PLA is preparing large-scale drills, a day after the China Coast '
                                     "Guard launched a new round of 'law enforcement patrols' east of "
                                     'Taiwan.',
                        'url': 'https://www.taipeitimes.com/News/taiwan/archives/2026/12/02/2003868736'},
                       {'kicker': 'Ministry of Foreign Affairs',
                        'source': 'Taipei Times',
                        'headline': "Taiwan again excluded from Interpol's Hong Kong general assembly",
                        'body_text': "Taiwan was excluded again from Interpol's 94th General Assembly, held "
                                     "this week in Hong Kong, the foreign ministry said. Interpol's "
                                     'secretariat said it cannot grant Taiwan observer status because China '
                                     'is a member.',
                        'url': 'https://www.taipeitimes.com/News/taiwan/archives/2026/12/02/2003868741'}],
 'taiwan_press': [{'kicker': 'Cross-Strait',
                   'source': 'Taipei Times',
                   'headline': 'US urges China to end Taiwan coercion after DPP election gains',
                   'body_text': "The US State Department said Taiwanese 'must be able to exercise their "
                                "democratic rights free from Beijing's intimidation and coercion,' "
                                'congratulating Taiwan on local elections in which the ruling DPP more than '
                                'doubled the cities and counties it controls.',
                   'url': 'https://www.taipeitimes.com/News/front/archives/2026/12/03/2003868787'},
                  {'kicker': 'Opposition',
                   'source': 'Taiwan News',
                   'headline': 'KMT chair Cheng Li-wun apologizes for election defeats, dodges resignation '
                               'question',
                   'body_text': "KMT Chairwoman **Cheng Li-wun** apologized for the party's local election "
                                'losses but declined to address calls for her resignation.',
                   'url': 'https://www.taiwannews.com.tw/en/news/6483756'},
                  {'kicker': 'Semiconductors',
                   'source': 'Liberty Times',
                   'headline': 'Gigabyte says Shanghai-traced GB300 server was a legal Malaysia sample',
                   'body_text': '',
                   'url': 'https://ec.ltn.com.tw/article/breakingnews/5657722',
                   'lang': 'ZH-TW'}],
 'india_government': [],
 'india_press': [{'kicker': 'Aviation',
                  'source': 'Nikkei Asia',
                  'headline': 'Taiwan and India resume direct flights after six-year hiatus',
                  'body_text': 'Direct flights between Taiwan and India resumed Tuesday, giving travelers a '
                               'nonstop link for the first time in more than six years.',
                  'url': 'https://asia.nikkei.com/business/travel-leisure/taiwan-and-india-kick-start-direct-flights-after-more-than-6-year-hiatus'},
                 {'kicker': 'Commodities',
                  'source': 'Bloomberg',
                  'headline': 'Palm oil rises as Chinese, Indian buying boosts sentiment',
                  'body_text': 'Palm oil prices rose on increased Chinese and Indian purchases.',
                  'url': 'https://www.bloomberg.com/news/articles/2026-12-02/palm-oil-rises-as-chinese-and-indian-buying-boost-sentiment'}],
 'sea_government': [{'kicker': 'Coast Guard',
                     'source': 'CNA',
                     'headline': 'Manila challenges Chinese research vessel inside its EEZ',
                     'body_text': 'The Tan Suo Er Hao entered the Philippine EEZ Nov. 26 after departing '
                                  'Sanya and did not respond to radio challenges from a coast guard '
                                  'aircraft.',
                     'url': 'https://www.channelnewsasia.com/east-asia/philippines-challenges-chinese-vessel-over-illegal-survey-northern-province-6590451',
                     'country': 'Philippines'}],
 'sea_press': [{'kicker': '',
                'source': 'The Star',
                'headline': 'China unveils humanoid military robot ahead of Zhuhai air show',
                'body_text': 'China showed a life-size humanoid military robot for the first time; it is due '
                             'to make its public debut at the Zhuhai air show next week.',
                'url': 'https://www.thestar.com.my/aseanplus/aseanplus-news/2026/12/04/china-unveils-humanoid-military-robot-ahead-of-zhuhai-air-show',
                'country': 'Malaysia'},
               {'kicker': '',
                'source': 'The Star',
                'headline': 'China and Cambodia to conduct joint military exercise in mid-December',
                'body_text': 'The two militaries are holding the exercise in Cambodia from late November to '
                             'mid-December under the codename "Golden Dragon-2026."',
                'url': 'https://www.thestar.com.my/aseanplus/aseanplus-news/2026/11/24/china-and-cambodia-to-conduct-joint-military-exercise-in-mid-december',
                'country': 'Cambodia'},
               {'kicker': '',
                'source': 'Reuters',
                'headline': 'Vietnam-China joint venture opens auto plant, breaks ground on chip and '
                            'robotics sites',
                'body_text': 'A Vietnam-China joint venture launched an automobile factory and began '
                             'construction of chip and robotics plants.',
                'url': 'https://www.reuters.com/markets/emerging/vietnam-china-jv-launches-automobile-factory-starts-building-chip-robotics-2026-11-30/',
                'country': 'Vietnam'},
               {'kicker': '',
                'source': 'Reuters',
                'headline': 'Gigabyte traces banned Nvidia chips reportedly in China to a Malaysian customer',
                'body_text': "Taiwan's Gigabyte said it had traced banned Nvidia chips reportedly found in "
                             'China to a Malaysian customer.',
                'url': 'https://www.reuters.com/world/asia-pacific/taiwans-gigabyte-says-it-did-not-introduce-alice-huang-nvidia-ceo-2026-11-30/',
                'country': 'Malaysia'}],
 'official_line': [{'speaker': 'Zhu Fenglian',
                    'role': 'Taiwan Affairs Office spokesperson',
                    'topic': 'Cross-Strait risk through 2028',
                    'statement': "No matter how the island's political landscape changes, it cannot change "
                                 'the direction and trend of cross-strait relations moving forward.',
                    'original_zh': '无论岛内政治格局怎么变化，都改变不了两岸关系向前发展的方向和趋势',
                    'addressed_to': 'Taiwan',
                    'context': "A Taiwanese reporter asked about cross-strait risk between Saturday's "
                               'nine-in-one elections and 2028 at the Dec 2 regular press briefing.',
                    'source': 'Taiwan Affairs Office',
                    'url': 'https://m.sohu.com/a/1109447157_163278?scm=10001.325_13-325_13.0.0-0-0-0-0.5_1334'},
                   {'speaker': 'Zhu Fenglian',
                    'role': 'Taiwan Affairs Office spokesperson',
                    'topic': "Taipei 101 labeled 'Chinese Taipei' in a travel show",
                    'statement': 'The labeling in question is accurate and standard. Taiwan is part of '
                                 'China, and compatriots on both sides of the Strait belong to the same '
                                 'Chinese nation.',
                    'original_zh': '相关标注规范无误。台湾是中国的一部分，两岸同胞同属中华民族，都是中国人。',
                    'addressed_to': 'Taiwan',
                    'context': "A reporter asked about public reaction after singer Jay Chou's travel show "
                               "labeled Taipei 101 'Chinese Taipei' in promotional material.",
                    'source': 'Taiwan Affairs Office',
                    'url': 'https://m.sohu.com/a/1109634377_253235?scm=10001.325_13-325_13.0.0-0-0-0-0.5_1334'}],
 'editorials': [],
 'archive_url': 'https://andysaulim.github.io/Daily-China-Digest/archive.html'}

SPECIMEN_EDITORIAL = {
    "source": "Specimen Daily", "country": "Specimen", "lang": "ZH-TW",
    "headline": "Layout specimen, not a real editorial",
    "quote": "This line stands where one sentence from a regional paper's editorial would be quoted.",
    "original_quote": "此處為版面樣本，並非真實社論。", "url": "https://example.org/specimen"}


if __name__ == "__main__":
    d = dict(DIGEST)
    if "--all" in sys.argv:
        d["editorials"] = [SPECIMEN_EDITORIAL]
        d["audio_url"] = "https://example.org/specimen.mp3"
        d["audio_minutes"] = 11
    html = render.render_html(dict(d))
    pathlib.Path("preview.html").write_text(html, encoding="utf-8")
    page = web_page.build(dict(d), html, d["digest_date"])
    pathlib.Path("preview_web.html").write_text(page, encoding="utf-8")
    print(f"preview.html written ({len(html.encode('utf-8')):,} bytes), "
          f"preview_web.html ({len(page.encode('utf-8')):,} bytes)")
