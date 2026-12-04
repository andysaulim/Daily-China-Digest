"""Render a representative brief for the visual check.

    python3 preview.py --all && BRIEF_HTML=preview.html python3 test_render_visual.py

Writes preview.html (the email) and preview_web.html (the published page). The digest is
real: its items ran in the issue of December 4, 2026, regrouped into the schema the brief
now carries (coverage under a top story, Southeast Asia by country, local analysis). The
Southeast Asia lists are filled to the size they are allowed to reach, 14 press items and
several government ones across ten countries, with six items from the issues of November
29 to December 3 added to get there. Where the issue text carried no link the outlet's
home page stands in. --all adds the audio card.
"""
import pathlib
import sys

import render
import web_page

_ZH = "ZH-TW"

DIGEST = {
    "re_line": "19 PLA aircraft and vessels around Taiwan · 66 Chinese vessels in the West Philippine Sea "
               "· Taitung sugar apple registrations after the elections",
    "web_url": "https://andysaulim.github.io/Daily-China-Digest/2026-12-04.html",
    "pdf_url": "https://andysaulim.github.io/Daily-China-Digest/2026-12-04.pdf",
    "archive_url": "https://andysaulim.github.io/Daily-China-Digest/archive.html",
    "digest_date": "2026-12-04",
    # Kept in the digest as background; nothing renders it.
    "market_indicators": {"sse_composite": {"value": "3,629.79", "change_pct": -1.2},
                          "usd_cny": {"value": "6.6672", "change_pct": 0.1},
                          "brent": {"value": "89.27", "change_pct": -6.7},
                          "hang_seng": {"value": "22,368.24", "change_pct": -1.4}},
    "morning_memo": [
        "Taiwan's **Ministry of National Defense** said it detected 11 PLA aircraft, 7 navy ships and one "
        "official vessel around Taiwan in the 24 hours to 6am, with 10 aircraft crossing the median line "
        "into the northern, southwestern and eastern air zones.",
        "Armed Forces of the Philippines West Philippine Sea spokesperson Rear Admiral **Roy Vincent "
        "Trinidad** said 66 Chinese vessels were monitored over West Philippine Sea features from "
        "November 1 to 30, down from 80 in October.",
        "Taiwan Affairs Office spokesperson **Zhu Fenglian** told a Beijing briefing that no change in the "
        "island's political landscape can alter the direction of cross-strait relations, after Taiwan's "
        "Nov. 28 local elections."],
    "top_stories": [
        {"category_tag": "Taiwan", "source": "中央社 CNA", "src_line": "中央社 CNA",
         "headline": "Taiwan MND reports 19 PLA aircraft and vessels around the island in 24 hours",
         "body": "Taiwan's Ministry of National Defense said that from 6am Thursday to 6am Friday it "
                 "detected 11 PLA aircraft sorties, of which 10 crossed the median line into the northern, "
                 "southwestern and eastern air zones, plus 7 PLA navy ships and one official vessel. CNA "
                 "reported the armed forces were closely monitoring and responding.",
         "url": "https://www.cna.com.tw/",
         "coverage": [
             {"place": "Taiwan", "kind": "government", "source": "Taiwan Ministry of National Defense",
              "line": "The ministry's air force page carried its daily record of PLA aircraft, naval vessels "
                      "and official ships detected in the waters and airspace around Taiwan for December 4.",
              "url": "https://www.mnd.gov.tw/", "lang": _ZH,
              "original_headline": "中共解放軍臺海周邊海、空域動態（115年12月4日）"},
             {"place": "Singapore", "kind": "press", "source": "联合早报 Lianhe Zaobao",
              "line": "Lianhe Zaobao reported Karsten Tietz, head of the German Institute Taipei, saying: "
                      "\"For Germany and Europe, a Taiwan contingency equals a European contingency.\"",
              "url": "https://www.zaobao.com.sg/", "lang": "ZH",
              "original_headline": "德国在台协会处长：德台关系不由北京说了算"},
             {"place": "Taiwan", "kind": "press", "source": "新頭殼 Newtalk",
              "line": "Newtalk reported remarks by the head of the German Institute Taipei on a possible "
                      "cross-strait military conflict, that a Taiwan contingency would also be a European "
                      "contingency.",
              "url": "https://newtalk.tw/", "lang": _ZH,
              "original_headline": "談兩岸爆發軍事衝突 德駐台代表大膽表態：台灣有事也是歐洲有事！"}]},
        {"category_tag": "Philippines", "source": "GMA Network", "src_line": "GMA Network",
         "headline": "AFP: 66 Chinese vessels monitored in West Philippine Sea in November, down from 80",
         "body": "AFP spokesperson for the West Philippine Sea Rear Admiral Roy Vincent Trinidad said PLA "
                 "Navy and China Coast Guard vessels were seen at West Philippine Sea features from "
                 "November 1 to 30, totalling 66, against 80 in October. Trinidad said the figures "
                 "\"underscore the continued conduct of [illegal, coercive, aggressive, and deceptive] "
                 "activities that undermine the rules-based international order.\"",
         "url": "https://www.gmanetwork.com/news/",
         "coverage": []},
        {"category_tag": "Taiwan", "source": "中央社 CNA", "src_line": "中央社 CNA",
         "headline": "China registers 40 Taitung sugar apple packing plants and orchards days after "
                     "Taiwan's elections",
         "body": "China's General Administration of Customs published on November 30 a registration list of "
                 "40 Taitung sugar apple packing houses and orchards, CNA reported.",
         "url": "https://www.cna.com.tw/news/acn/",
         "coverage": [
             {"place": "Taiwan", "kind": "government", "source": "Mainland Affairs Council",
              "line": "Deputy head and spokesman Liang Wen-chieh said the timing was \"very cleverly chosen\" "
                      "and that Beijing's methods of manipulating economic interests have grown more "
                      "sophisticated.",
              "url": "https://www.mac.gov.tw/"},
             {"place": "Taiwan", "kind": "press", "source": "Taipei Times",
              "line": "The Taipei Times reported the Mainland Affairs Council questioning Beijing's motives "
                      "after China approved Taitung fruit import registrations.",
              "url": "https://www.taipeitimes.com/",
              "original_headline": "MAC questions Beijing's motives behind Taitung fruit import measures"},
             {"place": "Taiwan", "kind": "press", "source": "TaiwanPlus",
              "line": "TaiwanPlus reported that China's approval of sugar apple imports carries risks for "
                      "Taiwanese growers.",
              "url": "https://www.taiwanplus.com/"}]}],
    "key_stat": {"number": "66", "label": "Chinese vessels in the West Philippine Sea in November",
                 "context": "The Armed Forces of the Philippines said PLA Navy and China Coast Guard vessels "
                            "were seen at West Philippine Sea features from November 1 to 30, compared with "
                            "80 in October.",
                 "source": "GMA Network"},
    "taiwan_government": [
        {"kicker": "Taiwan Coast Guard", "source": "Rti 中央廣播電臺", "relayed": True,
         "headline": "Taiwan says Chinese coast guard ship left before Beijing announced 'regular patrols'",
         "body_text": "Radio Taiwan International reported the Taiwan Coast Guard saying a Chinese coast "
                      "guard vessel had already departed before Beijing announced what it called regular "
                      "patrols.",
         "original_headline": "WATCH: Taiwan says Chinese coast guard ship left before Beijing announced "
                              "‘regular patrols’",
         "url": "https://www.rti.org.tw/"},
        {"kicker": "", "source": "Mainland Affairs Council", "lang": _ZH,
         "headline": "Deputy Minister Liang Wen-chieh receives NTU political science students led by "
                     "Professor Chen Shih-min",
         "body_text": "The Mainland Affairs Council posted that Deputy Minister Liang Wen-chieh received a "
                      "delegation of National Taiwan University political science students and Professor "
                      "Chen Shih-min at the council.",
         "original_headline": "台灣大學政治系系學會陳世民教授師生拜會梁文傑副主委接見",
         "url": "https://www.mac.gov.tw/News.aspx"}],
    "taiwan_press": [
        {"kicker": "Mini three links", "source": "ETtoday 新聞雲", "lang": _ZH,
         "headline": "TAO says the mini three links is not an 'international tourism route'; Liang "
                     "Wen-chieh: flying through the international terminal is a fact",
         "body_text": "ETtoday reported that after the Taiwan Affairs Office said on Dec. 2 that the mini "
                      "three links is a cross-strait route and not an \"international tourism line\", MAC "
                      "deputy head Liang Wen-chieh said flights from Taiwan to the mainland use the "
                      "international terminal and \"this is a fact, there is no need to argue\". He said "
                      "about 85% of mini three links passengers are now transit travellers.",
         "original_headline": "國台辦稱小三通非「國際旅遊線」　梁文傑：走國際航廈是事實",
         "url": "https://www.ettoday.net/"},
        {"kicker": "Cyber intrusion", "source": "自由時報 Liberty Times", "lang": _ZH,
         "headline": "Security firm reveals: Chinese Communist hackers penetrated all three parties with "
                     "pre-election cyberattacks",
         "body_text": "The Liberty Times reported that Israeli security firm Apiiro decrypted a China-linked "
                      "cyber espionage operation in which hackers were ordered to steal KMT chair **Cheng "
                      "Li-wun**'s talking points five days before her April meeting with Xi Jinping. The "
                      "paper said the intrusion continued into the KMT until the local elections and also "
                      "targeted the DPP, the TPP and military drone suppliers.",
         "original_headline": "資安業者驚爆：中共駭客選前網攻滲透藍綠白三黨",
         "url": "https://www.ltn.com.tw/"},
        {"kicker": "Cross-strait travel", "source": "公視新聞 PTS", "lang": _ZH,
         "headline": "Chen Yu-chen goes to Beijing to meet Song Tao after the election; MAC: exchanges "
                     "should take national interests into account",
         "body_text": "PTS reported that KMT Kinmen county magistrate-elect Chen Yu-chen travelled to "
                      "Beijing two days after the election to meet Taiwan Affairs Office director Song Tao. "
                      "MAC deputy head Liang Wen-chieh said topics must not touch matters under central "
                      "government jurisdiction, such as the Kinmen-Xiamen bridge, and that the "
                      "Taipei-Shanghai Twin-City Forum is expected in mid-to-late December.",
         "original_headline": "陳玉珍選後赴北京會宋濤 陸委會：盼交流兼顧國家利益",
         "url": "https://news.pts.org.tw/"},
        {"kicker": "TAO attack", "source": "中央社 CNA", "lang": _ZH,
         "headline": "TAO calls Puma Shen a pawn of external forces; Liang Wen-chieh: a typical line, "
                     "don't dance to the CCP's tune",
         "body_text": "CNA reported that after the Taiwan Affairs Office called DPP legislator Puma Shen a "
                      "\"pawn planted in Taiwan by external forces\", MAC deputy head and spokesman Liang "
                      "Wen-chieh said this is a typical formulation of the CCP and authoritarian states, "
                      "and that most of those attacking the Soros foundations are authoritarian or "
                      "dictatorial countries.",
         "original_headline": "國台辦批沈伯洋是外部勢力棋子　梁文傑：典型說法勿隨中共起舞",
         "url": "https://www.cna.com.tw/news/acn/202612040001.aspx"}],
    "india_government": [
        {"kicker": "Ministry of External Affairs", "source": "DD News", "relayed": True,
         "headline": "India welcomes Chinese President Xi Jinping for BRICS Summit, looks forward to "
                     "constructive discussions",
         "body_text": "DD News reported that India welcomed Chinese President Xi Jinping for the BRICS "
                      "Summit and said it looked forward to constructive discussions. The state broadcaster "
                      "carried the item as the government's position on the visit.",
         "url": "https://ddnews.gov.in/"},
        {"kicker": "Indian Navy", "source": "شبكة تواصل الإخبارية", "relayed": True,
         "headline": "'China posed no naval threat so far': Navy chief outlines plan to expand fleet to "
                     "230 ships, 500 aircraft",
         "body_text": "The report carried the Indian Navy chief saying China has posed no naval threat so "
                      "far, alongside a plan to expand the fleet to 230 ships and 500 aircraft.",
         "original_headline": "‘China posed no naval threat so far’: Navy chief outlines plan to expand "
                              "fleet to 230 ships, 500 aircraft",
         "url": "https://www.indiannavy.nic.in/"}],
    "india_press": [
        {"kicker": "Tibet", "source": "Tibetan Review",
         "headline": "Ex-foreign secretary proffers 'China-controlled Tibet' narrative to counter "
                     "Beijing's 'disputed Indian-administered Kashmir' call",
         "body_text": "Tibetan Review reported a former Indian foreign secretary proposing a "
                      "\"China-controlled Tibet\" formulation in response to Beijing's language on Kashmir.",
         "url": "https://www.tibetanreview.net/"},
        {"kicker": "Visas", "source": "Business Standard",
         "headline": "China extends visa-free entry for 49 countries until December 2028",
         "body_text": "Business Standard reported China extending visa-free entry for 49 countries until "
                      "December 2028.",
         "url": "https://www.business-standard.com/"},
        {"kicker": "Chip smuggling", "source": "BBC বাংলা", "lang": "BN",
         "headline": "Nvidia's AI chips were smuggled to China, Jensen Huang said under questioning",
         "body_text": "BBC Bangla reported that Huang acknowledged Nvidia AI chips had been smuggled into "
                      "China.",
         "original_headline": "এনভিডিয়ার এআই চিপ চীনে পাচার হয়েছে, জেরায় বললেন জেনসেন হুয়াং",
         "url": "https://www.bbc.com/bengali"}],
    "sea_government": [
        {"country": "Philippines", "kicker": "Philippine Coast Guard", "source": "CNA", "relayed": True,
         "headline": "Manila challenges Chinese research vessel inside its EEZ",
         "body_text": "The Tan Suo Er Hao entered the Philippine EEZ Nov. 26 after departing Sanya and did "
                      "not respond to radio challenges from a coast guard aircraft.",
         "url": "https://www.channelnewsasia.com/east-asia/philippines-challenges-chinese-vessel-over-illegal-survey-northern-province-6590451"},
        {"country": "Singapore", "kicker": "Prime Minister's Office", "source": "The Straits Times",
         "relayed": True,
         "headline": "PM Wong, Xi Jinping reaffirm Singapore-China ties during APEC meeting in Shenzhen",
         "body_text": "The Straits Times reported Prime Minister Lawrence Wong and Xi Jinping reaffirming "
                      "Singapore-China ties at their meeting during APEC in Shenzhen.",
         "url": "https://www.straitstimes.com/"},
        {"country": "Cambodia", "kicker": "Cambodian government", "source": "South China Morning Post",
         "relayed": True,
         "headline": "'Prudent' Cambodia delays UN least developed country exit to buy more trade time",
         "body_text": "The South China Morning Post reported Cambodia delaying its graduation from UN least "
                      "developed country status to secure more time on trade terms.",
         "url": "https://www.scmp.com/"}],
    "sea_press": [
        {"country": "Singapore", "kicker": "Germany and Taiwan", "source": "联合早报 Lianhe Zaobao", "lang": "ZH",
         "headline": "Head of the German Institute Taipei: Berlin's ties with Taiwan are not for Beijing "
                     "to decide",
         "body_text": "Lianhe Zaobao reported Karsten Tietz, head of the German Institute Taipei, telling "
                      "Taiwan's foreign correspondents' club on Dec. 3 that his predecessors were told to "
                      "stay invisible and not provoke the mainland.",
         "original_headline": "德国在台协会处长：德台关系不由北京说了算",
         "url": "https://www.zaobao.com.sg/realtime/china"},
        {"country": "Thailand", "kicker": "Toxic waste imports", "source": "ผู้จัดการออนไลน์ MGR Online",
         "lang": "TH",
         "headline": "Anti-money-laundering subcommittee probes nominee money trail of Chinese capital "
                     "importing toxic waste; 223 at-risk firms with Chinese shareholders found in Chon "
                     "Buri, referred to Customs for monitoring",
         "body_text": "MGR Online reported a parliamentary anti-money-laundering subcommittee accelerating "
                      "an investigation into nominee financing behind Chinese-capital imports of toxic "
                      "waste. It said 223 at-risk companies with Chinese shareholders were identified in "
                      "Chon Buri and referred to the Customs Department for monitoring.",
         "original_headline": "อนุ กมธ.ฟอกเงินเร่งสอบเส้นเงินนอมินีทุนจีนนำเข้าขยะพิษ "
                              "เจอบริษัทเสี่ยงคนจีนถือหุ้น 223 แห่งในชลบุรี ส่งต่อกรมศุลฯ เฝ้าระวัง",
         "url": "https://mgronline.com/"},
        {"country": "Timor-Leste", "kicker": "ACFTA 3.0", "source": "Tatoli",
         "headline": "The Real Story Behind China-ASEAN's New Trade Pact Isn't Tariffs. It's Rules",
         "body_text": "Tatoli carried a piece noting the China-ASEAN Free Trade Area 3.0 Upgrade Protocol "
                      "took effect on December 1, 2026, announced by leaders at the China-ASEAN leaders' "
                      "meeting in Manila in November. Besides China, seven ASEAN member states have "
                      "completed domestic approval procedures, including Thailand and Malaysia.",
         "url": "https://en.tatoli.tl/"},
        {"country": "Myanmar", "kicker": "Myawaddy scam centres", "source": "ဧရာဝတီ Irrawaddy", "lang": "MY",
         "headline": "Myanmar's tiger-spreading crackdown does not touch the black hands behind the scenes",
         "body_text": "The Irrawaddy's Burmese service reported that China recently warned of the need to "
                      "prevent a recurrence of \"complications\" in Myawaddy. The piece addressed the limits "
                      "of the crackdown on scam operations there.",
         "original_headline": "နောက်ကွယ်မှ လက်မည်းကြီးများအား မြန်မာ ကျားဖြန့်နှိမ်နင်းရေး မထိပါး",
         "url": "https://burma.irrawaddy.com/"},
        {"country": "Philippines", "kicker": "Ilocos Norte", "source": "GMA Network",
         "headline": "PCG deploys BRP Teresa Magbanua as CCG vessel joins research ship off Ilocos Norte",
         "body_text": "GMA Network reported that the Philippine Coast Guard deployed the BRP Teresa Magbanua "
                      "after a China Coast Guard vessel joined a research ship off Ilocos Norte.",
         "url": "https://www.gmanetwork.com/news/topstories/"},
        {"country": "Philippines", "kicker": "Scarborough Shoal", "source": "South China Morning Post",
         "headline": "China declares Scarborough Shoal reefs 'healthy and vigorous' after marine survey",
         "body_text": "China's Ministry of Ecology and Environment said Thursday that \"the environmental "
                      "quality of the Huangyan Dao waters remained excellent\", the third such annual "
                      "report.",
         "url": "https://www.scmp.com/news/china"},
        {"country": "Philippines", "kicker": "Nvidia hearing", "source": "Rappler",
         "headline": "Nvidia CEO faces ridicule and rebuke from both parties over affair scandal",
         "body_text": "Rappler reported that the hearing showed Republican China hawks, who had avoided "
                      "antagonizing Trump over his more dovish approach to China, are no longer willing to "
                      "hold back.",
         "url": "https://www.rappler.com/"},
        {"country": "Philippines", "kicker": "Kim state visit", "source": "Inquirer",
         "headline": "Kim Jong Un views China's urban development as he wraps up visit",
         "body_text": "The Inquirer reported Kim Jong Un wrapping up his first state visit to China with a "
                      "trip to the port city of Tianjin, after two days of talks and ceremonies in Beijing.",
         "url": "https://www.inquirer.net/"},
        {"country": "Indonesia", "kicker": "Kim in China", "source": "CNN Indonesia", "lang": "ID",
         "headline": "Moments of Kim Jong Un touring Tianjin during his first visit to China",
         "body_text": "CNN Indonesia reported Kim Jong Un touring Tianjin with his wife on Wednesday, "
                      "visiting traditional shops and the Tianjin Urban Planning Exhibition Centre. Xi "
                      "Jinping had hosted Kim in Beijing on Tuesday.",
         "original_headline": "Momen Kim Jong Un Keliling Tianjin saat Perdana Kunjungan ke China",
         "url": "https://www.cnnindonesia.com/"},
        {"country": "Indonesia", "kicker": "Chip smuggling", "source": "Media Indonesia", "lang": "ID",
         "headline": "Jensen Huang admits smuggling of NVIDIA chips to China at US Senate hearing",
         "body_text": "Media Indonesia reported the Nvidia chief executive acknowledging at a US Senate "
                      "hearing that NVIDIA chips had been smuggled into China.",
         "original_headline": "Jensen Huang Akui Penyelundupan Cip NVIDIA ke Tiongkok di Sidang Senat AS",
         "url": "https://mediaindonesia.com/"},
        {"country": "ASEAN", "kicker": "Code of conduct", "source": "The Jakarta Post",
         "headline": "The power and peril of a binding South China Sea code of conduct",
         "body_text": "The Jakarta Post published a piece on the binding South China Sea code of conduct "
                      "under negotiation between ASEAN and China.",
         "url": "https://www.thejakartapost.com/"},
        {"country": "Malaysia", "kicker": "", "source": "The Star",
         "headline": "China unveils humanoid military robot ahead of Zhuhai air show",
         "body_text": "China showed a life-size humanoid military robot for the first time; it is due to "
                      "make its public debut at the Zhuhai air show next week.",
         "url": "https://www.thestar.com.my/aseanplus/aseanplus-news/2026/12/04/china-unveils-humanoid-military-robot-ahead-of-zhuhai-air-show"},
        {"country": "Cambodia", "kicker": "", "source": "The Star",
         "headline": "China and Cambodia to conduct joint military exercise in mid-December",
         "body_text": "The two militaries are holding the exercise in Cambodia from late November to "
                      "mid-December under the codename \"Golden Dragon-2026.\"",
         "url": "https://www.thestar.com.my/aseanplus/aseanplus-news/2026/11/24/china-and-cambodia-to-conduct-joint-military-exercise-in-mid-december"},
        {"country": "Vietnam", "kicker": "", "source": "Reuters",
         "headline": "Vietnam-China joint venture opens auto plant, breaks ground on chip and robotics "
                     "sites",
         "body_text": "A Vietnam-China joint venture launched an automobile factory and began construction "
                      "of chip and robotics plants.",
         "url": "https://www.reuters.com/markets/emerging/vietnam-china-jv-launches-automobile-factory-starts-building-chip-robotics-2026-11-30/"}],
    "editorials": [
        {"source": "自由時報 Liberty Times", "country": "Taiwan", "kind": "editorial", "author": None,
         "lang": _ZH,
         "headline": "Editorial: The CCP's 2028 election interference starts with the KMT",
         "quote": "With only 13 months to the 2028 presidential and legislative elections, Beijing's "
                  "operating model of external pressure, cultivating proxies and collaborators internally, "
                  "and using new technology to wage information warfare will become more frequent.",
         "original_quote": "距離二〇二八總統及立委大選僅十三個月，北京這套外部加強施壓、內部培植代理人與協力者，"
                           "乃至運用新興科技發動訊息戰等操作模式，將更為頻繁。",
         "url": "https://talk.ltn.com.tw/"},
        {"source": "聯合早報 Lianhe Zaobao", "country": "Singapore", "kind": "column", "author": "Yao Zhanxin",
         "lang": "ZH",
         "headline": "Yao Zhanxin: Multipolarity does not equal multilateralism",
         "quote": "Multipolarity may expand the space for cooperation, or it may evolve into a pattern in "
                  "which great powers mutually recognise spheres of influence.",
         "original_quote": "多极化既可能扩大合作空间，也可能演变成大国相互承认势力范围的格局。",
         "url": "https://www.zaobao.com.sg/forum"}],
    "official_line": [
        {"speaker": "Zhu Fenglian", "role": "Taiwan Affairs Office spokesperson",
         "topic": "Taiwan's local election results",
         "statement": "No matter how the political landscape on the island changes, it cannot change the "
                      "direction and trend of cross-strait relations moving forward, still less can it "
                      "block the historical trend that the motherland must be and will be reunified.",
         "original_zh": "无论岛内政治格局怎么变化，都改变不了两岸关系向前发展的方向和趋势，更阻挡不了祖国必须统一、也必然统一的历史大势。",
         "context": "Zhu was asked at the Taiwan Affairs Office regular press conference about the results "
                    "of Taiwan's nine-in-one local elections.",
         "source": "第一财经 (state-linked)", "url": "https://www.yicai.com/"},
        {"speaker": "Zhu Fenglian", "role": "Taiwan Affairs Office spokesperson",
         "topic": "Taiwan fruit imports",
         "statement": "On the premise of compliance with the relevant inspection and quarantine rules, we "
                      "welcome more high-quality Taiwanese agricultural and fishery products to be sold to "
                      "the mainland, so that compatriots on both sides share the dividends of peaceful and "
                      "integrated cross-strait development.",
         "original_zh": "在符合相关检验检疫规定的前提下，欢迎更多台湾优质农渔产品销到大陆，让两岸同胞共享两岸关系和平发展、融合发展的红利。",
         "context": "Zhu was responding to the General Administration of Customs publishing a new batch of "
                    "registrations for Taiwanese sugar apple packing plants and orchards.",
         "source": "第一财经 (state-linked)", "url": "https://www.yicai.com/news/"},
        {"speaker": "Xu Chenghua", "role": "Eastern Theater Command spokesperson, senior colonel",
         "topic": "East China Sea combat readiness patrols",
         "statement": "Recently, the Eastern Theater Command of the Chinese People's Liberation Army "
                      "organized military aircraft to conduct combat readiness patrols in relevant "
                      "airspace of the East China Sea. This is a necessary response to a series of recent "
                      "infringement and provocation activities by the Japanese side.",
         "original_zh": "近日，中国人民解放军东部战区组织军机位东海相关空域开展战备巡航，这是对日方近期一系列侵权挑衅活动的必要回应。",
         "context": "The Eastern Theater Command issued the statement after Japan's Ministry of Defense "
                    "scrambled fighters on detecting a Chinese H-6 bomber and two Y-9 aircraft over the "
                    "East China Sea.",
         "source": "凤凰网", "url": "https://www.ifeng.com/"}],
    "also_today": [
        {"category": "Taiwan", "source": "Taiwan News",
         "headline": "China's BladeAI simulates Chinese assault on Taiwan",
         "body_text": "Taiwan News reported on BladeAI, a Chinese system it said simulates an assault on "
                      "Taiwan.",
         "url": "https://www.taiwannews.com.tw/"},
        {"category": "Taiwan", "source": "Focus Taiwan",
         "headline": "Taiwan to review Shanghai delegation's visit for Twin-City Forum",
         "body_text": "The Mainland Affairs Council said a joint review meeting next week will assess entry "
                      "applications for Shanghai delegates attending the Taipei-Shanghai Twin-City Forum.",
         "url": "https://focustaiwan.tw/"},
        {"category": "Taiwan", "source": "三立新聞 SETN", "lang": _ZH,
         "headline": "China's export controls feed Taiwanese makers; 15 robotics stocks in focus",
         "body_text": "SETN reported China will impose export controls on legged robots from December 29, "
                      "with institutions naming 15 Taiwanese robotics-related stocks to watch.",
         "original_headline": "中國出口管制餵養台廠 15檔機器人概念股受矚",
         "url": "https://www.setn.com/"},
        {"category": "Taiwan", "source": "民視新聞 FTV",
         "headline": "Taiwanese-language hit labelled 'Taiwan, China'; lyricist slams 'despicable conduct'",
         "body_text": "FTV reported a lyricist condemning the labelling of a Taiwanese-language song as from "
                      "\"Taiwan, China\".",
         "url": "https://www.ftvnews.com.tw/"},
        {"category": "India", "source": "The Tribune",
         "headline": "Tibetan activist warns of impunity after UK police close probe into Chinese embassy "
                     "misconduct",
         "body_text": "The Tribune reported a Tibetan activist warning of impunity after UK police ended "
                      "their investigation into alleged threats by Chinese embassy personnel.",
         "url": "https://www.tribuneindia.com/"},
        {"category": "India", "source": "Reuters",
         "headline": "India's JSW launches own-brand car leveraging Chinese technology",
         "body_text": "Reuters reported India's JSW launching an own-brand car built on Chinese technology.",
         "url": "https://www.reuters.com/"},
        {"category": "Beijing", "source": "中华人民共和国商务部 MOFCOM",
         "headline": "Version 3.0 takes effect: China and ASEAN press the 'accelerator' on cooperation",
         "body_text": "China's Ministry of Commerce posted that the ACFTA 3.0 upgrade protocol has entered "
                      "into force.",
         "url": "https://www.mofcom.gov.cn/"}],
    "calendar_watch": [
        {"month": "Dec", "day": 13, "date": "2026-12-13",
         "headline": "Nanjing Massacre National Memorial Day",
         "event": "Nanjing Massacre National Memorial Day",
         "detail": "China marks its national memorial day for the Nanjing Massacre."},
        {"month": "Dec", "day": 14, "date": "2026-12-14",
         "headline": "G20 Leaders' Summit, Doral", "event": "G20 Leaders' Summit, Doral",
         "detail": "The United States hosts the G20 leaders' summit on Dec 14-15; Xi Jinping's attendance "
                   "is to be confirmed."},
        {"month": "Dec", "day": 29, "date": "2026-12-29",
         "headline": "China's legged robot export controls take effect",
         "event": "China's legged robot export controls take effect",
         "detail": "SETN reported that Chinese authorities will implement export controls on legged robots "
                   "from December 29."}],
}


if __name__ == "__main__":
    d = dict(DIGEST)
    if "--all" in sys.argv:
        d["audio_url"] = "https://andysaulim.github.io/Daily-China-Digest/digest_2026-12-04.mp3"
        d["listen_url"] = "https://andysaulim.github.io/Daily-China-Digest/listen/2026-12-04.html"
        d["audio_minutes"] = 11
    html = render.render_html(dict(d))
    pathlib.Path("preview.html").write_text(html, encoding="utf-8")
    page = web_page.build(dict(d), html, d["digest_date"])
    pathlib.Path("preview_web.html").write_text(page, encoding="utf-8")
    print(f"preview.html written ({len(html.encode('utf-8')):,} bytes), "
          f"preview_web.html ({len(page.encode('utf-8')):,} bytes)")
