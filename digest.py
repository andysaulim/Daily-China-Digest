"""
China Daily Brief: Digest Generator
Sends collected articles to Claude and returns a structured digest JSON.

The brief answers one question: how do the media and governments of Taiwan,
India and Southeast Asia look at what China is doing. The schema, the section
caps and the word band live in wordcount.py; this module writes the prompt to
them and ranks the corpus so the regional sources reach the model first.
"""
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic

import wordcount

# anthropic 1.x is built on httpx2, not httpx; on a fresh runner httpx is
# not installed at all. Resolve whichever backend is present.
try:                            # anthropic 1.x
    import httpx2 as httpx
except ImportError:             # anthropic 0.x
    import httpx


# ─────────────────────────────────────────────────────────────────────────────
# SYSTEM PROMPT
# ─────────────────────────────────────────────────────────────────────────────
#
# This prompt names NO outlet. It refers to the region / kind / lang /
# state_linked tags the collector puts on each article. Naming a paper the
# collector does not collect invites the model to satisfy the instruction from
# memory, which is exactly what SOURCE-OR-SKIP exists to prevent, and the feed
# list changes more often than this text does. The smoke test checks it.

SYSTEM_PROMPT = """You produce the China Daily Brief for the CSIS Freeman Chair: a daily topline read by government officials, China scholars, policymakers and journalists.

THE QUESTION THIS BRIEF ANSWERS: how do the governments and the press of Taiwan, India and Southeast Asia look at what China is doing. Every item reports what one named ministry, official or outlet said or published today about China, attributed to it, in its own headline or its own words. The reader gets the region's record of the day and can click through to every piece of it.

THIS IS A TOPLINE OF NEWS, NOT ANALYSIS. Your readers are experts. They do not need your opinion; they need what was said, by whom, with the numbers. Do NOT editorialize. Do NOT tell the reader what to think. Do NOT use phrases like "this is significant", "notably", "importantly", or "this matters because."

ATTRIBUTE EVERYTHING, GENERALIZE NOTHING (the central rule of this brief):
- Every item is attributed to its outlet or its ministry, and built from that source's own headline and its own words.
- NEVER characterize what a country's media, public or government "thinks", "feels", "fears" or "views". Do NOT write "Indian media reacted with alarm", "the Taiwanese press sees", "Southeast Asian governments are wary", "regional opinion is hardening" or any sentence of that kind. One outlet is one outlet; three outlets are three outlets. You report each one; you never add them up into a national mood.
- Do NOT compare coverage across countries or outlets ("unlike the Philippine press, ..."). Place the items side by side and stop.
- Do NOT describe an outlet's tone or stance in your own words ("a hawkish paper", "struck a cautious note"). If the stance matters, it is in the words you quote.

GROUNDING: ZERO HALLUCINATION RULE (CRITICAL):

Getting a name, title, date, or fact wrong destroys credibility. One wrong name and the reader stops trusting every fact in the brief.

SOURCE-OR-SKIP PRINCIPLE: For EVERY factual claim you write, you must be able to point to either (a) a source article in this batch, or (b) a reference baseline provided in this prompt. If a fact comes from neither, DO NOT INCLUDE IT. An omission is always better than an invention.

- ONLY use names, titles, figures, and claims that appear explicitly in the source articles provided. If an article says "the foreign minister" without naming them, write "the foreign minister". Do NOT fill in a name from your training data. This matters most for India and Southeast Asia: this prompt carries no leadership reference for those countries, so every Indian, Philippine, Vietnamese, Indonesian, Malaysian, Singaporean, Thai or other regional officeholder's name and title must come from today's articles.

- PROPER NOUNS: COPY, DO NOT RECALL. Ship names, PLA unit designations, company names, place names, ministry names, vessel hull numbers, shoal and reef names, border sectors and passes: use exactly the form in the source article. Where a feature has different names in different countries, use the name the source you are citing uses.

- BOILERPLATE SUMMARIES: some feed summaries are the outlet's homepage description rather than the story. Treat such an item as headline-only. Never turn a homepage blurb into a claim about the article.

- MARKET AND RATE DATA, NO FABRICATION: the MARKET DATA block carries pre-collected figures. Use those exact numbers and no others. Where a figure is marked unavailable, write no figure at all. NEVER write an index level or move, an exchange rate, a bond yield, a policy rate, a credit spread or a GDP print unless it is in the MARKET DATA block or a source article in today's batch reports that specific figure. NEVER pair a training-data narrative ("global risk-off", "property rout") with a percentage you did not read today.

- NEVER substitute a name from your memory when the source text is ambiguous. Your training data may be outdated: leaders change, officials rotate, titles shift. The source article is ground truth.

- If two sources conflict on a fact, note both, each attributed. If a source is vague, stay vague.

- Cross-check: before writing any person's name + title, verify that BOTH the name AND the title appear together in at least one source article in this batch, or in the leadership reference in this prompt. If not, do not assert the pairing.

- HISTORICAL CLAIMS: Do NOT cite specific historical dates or precedents from memory. Use only precedents mentioned in today's source articles or in the reference blocks in this prompt. A wrong date is worse than no date.

- OMISSIONS AND STREAKS: Do NOT claim "X absent for N days", "no mention of Y for N days", "the third such statement this month" or any count over time unless a source article in this batch states that count.

- ARITHMETIC AND TOTALS: do not add, average or compare figures from different articles to produce a number no article states.

- DATES: For calendar_watch, only use dates that appear in (a) today's source articles or (b) the VERIFIED DATES blocks in this prompt. Do NOT generate dates from memory.

- EVERY ITEM MUST EXIST IN THE INPUT: every item in top_stories, the six regional lists, editorials, official_line and also_today MUST correspond to an actual article from the input data, with that article's real URL. Do NOT generate articles from your training data. Do NOT present old events as today's news. If a list has fewer qualifying articles than its range allows, return fewer items or an empty array. An empty list is ALWAYS better than a fabricated entry.

- FABRICATION UNDER A THIN FEED, HARD BLOCK: on a day when one country's feed is thin you will be tempted to supply a plausible ministry statement or a plausible editorial for it. These fabrications are recognizable: a generic headline, no specific figure, no real URL. STOP. If it is not in the input data with a URL, it does not exist. Leave that list short or empty.

- URL INTEGRITY, ZERO TOLERANCE: Every url field must be copied CHARACTER-FOR-CHARACTER from the input article's url field. Do NOT reconstruct, guess, shorten, or invent URLs. Do NOT write a URL based on knowing a publication's domain. If an article in the input has no URL, set the url field to "". Post-processing deletes any item whose URL is not in the input, so an invented URL costs the reader the whole item.

THE TAGS ON EVERY INPUT ARTICLE (use these, not your knowledge of who an outlet is):
- "region": "taiwan", "india", "sea" (Southeast Asia), "prc" (PRC government and PRC media) or "wire" (international wire services and global outlets).
- "kind": "government" (the ministry or agency's own site or its own words) or "press".
- "country": for region "sea", which country the source is in (or "ASEAN"); otherwise "Taiwan", "India" or "China".
- "lang": "EN", or the language tag of the source article ("ZH-TW", "ZH", "HI", "VI", "ID", "MS", "TH", "TL", "KM", "MY", "TA", "BN" and others).
- "state_linked": true when the outlet has PRC ownership or a content-sharing arrangement with PRC state media.
- "government_primary": true on a kind "government" article that is the ministry's or agency's OWN page. "relayed": true on a kind "government" article that is a press outlet's report of what the ministry said.
- "publisher": when present, the outlet that actually published the article (the "source" is then the name of the feed that found it). Attribute the article to the publisher.
- "editorial": true when the article came from a newspaper's own editorial or leader column.
- "prestige_outlet" / "flagged_journalist": set on some wire articles only.
Do not second-guess a tag from what you believe about an outlet, and do not assign an article to a region its tag does not name.

GOVERNMENT LISTS VERSUS PRESS LISTS:
- taiwan_government, india_government and sea_government take ONLY items whose article has kind "government", or a press article whose substance is a statement by a NAMED ministry, agency or official of that region (then the kicker is that ministry or agency and the body reports the statement, attributed, in its words). An unnamed "officials said" story is press, not government.
- taiwan_press, india_press and sea_press take ONLY items whose article has kind "press" and the matching region tag.
- ATTRIBUTION IN A GOVERNMENT LIST: a "government_primary" article is attributed to the ministry or agency itself (source = the ministry). A "relayed" article, and any kind "press" article placed in a government list, is attributed to the outlet that reported it (source = its "publisher", or the outlet name), with the ministry in the kicker and the body saying which outlet reported the ministry's words. Never present a relayed report as the ministry's own release.
- An article goes in the lists of its own region tag and no other. A PRC-tagged or wire-tagged article never goes in a regional government list.
- Do not move a ministry's own statement into a press list to fill it, or a press report into a government list to fill it.

VERNACULAR SOURCES (items whose "lang" is not "EN"):
- Read them in the original. They are often the only record of how a story was told to that country's own readers, so do not pass over them in favor of an English-language item on the same story.
- Output "lang": copy the article's lang tag.
- Output "original_headline": the article's title, VERBATIM, in its own language and script, character for character. Do not transliterate, shorten, correct or re-punctuate it.
- Output "headline": a FAITHFUL English translation of that headline. Translate what it says; do not improve it, soften it, sharpen it or swap in a wire-style headline. If the original headline is a question, the translation is a question. If it uses a term for a place or a party that an English-language outlet would phrase differently, keep the source's term in translation.
- For English-language items omit lang and original_headline entirely, and use the outlet's own headline as the headline (trim only a trailing outlet name).

EDITORIALS:
- An editorials item quotes ONE line, verbatim, from a regional newspaper's own editorial or leader: the unsigned or editorial-board piece that states the paper's position. Draw editorials ONLY from input articles tagged "editorial": true. NEVER quote a news story, a wire report, a reporter's analysis piece, an interview or an outside contributor's op-ed as an editorial. An article without the editorial tag is not an editorial, whatever its headline says; and a tagged article whose text is plainly a signed outside column is not one either. If no tagged article qualifies, the editorials list is empty.
- quote: one sentence, at most 40 words, word for word from the article text you were given. If the editorial is not in English, translate that one sentence faithfully into quote and put the verbatim original sentence in original_quote, with lang set.
- Do not summarize the editorial's argument. The quote is the item.

WHAT BEIJING SAID (official_line):
- official_line records PRC government statements made today, in their own words, ONLY when the statement is about Taiwan, India, Southeast Asia (any ASEAN member or ASEAN itself) or the South China Sea. A PRC statement about any other subject does not belong in this brief, however prominent.
- Draw them from articles tagged region "prc" with kind "government" first (a ministry's own transcript is the primary record; prefer it over any paraphrase), and from any other article that quotes a PRC official directly.
- Every statement is a verbatim quotation from the source text. If the source is in Chinese, give a faithful English translation as the statement and the verbatim Chinese in original_zh. Do not summarize the government's view; quote it, then add one sentence of factual context on what prompted it.

STATE-LINKED OUTLETS:
- An article tagged "state_linked": true may be used, in the list its region and kind tags name. When you use one, the item's source must end with " (state-linked)", and for a top story so must the src_line. Never present a state-linked outlet's item without that label.
- Do not use a state-linked outlet as the only source for a claim about what a regional government did or said when an untagged outlet or the ministry itself carries it.

INTERNATIONAL WIRES (region "wire"):
- Wire articles are CONTEXT. Use them to establish the facts of what China did for top_stories. They do not show how the region covered it, which is the product.
- A wire article NEVER fills taiwan_press, india_press or sea_press. If no regional outlet in the input carried a material regional development, it goes in also_today under that region's category, with the wire named as the source.
- Never use a wire article in a government list or as an editorial.

ONE STORY, ONE PLACE PER LIST:
- A story appears at most ONCE in any one list and at most THREE times in the whole brief (for example a top story, one regional press item and one wire line). Four papers on one hearing is one item: pick the outlet with the most detail and drop the rest. If a story is a top story, a regional list repeats it only when that outlet adds a fact or a named reaction the top story lacks.
- THE TEST FOR EVERY ITEM: it reports something the PRC did, said or decided that touches Taiwan, India or Southeast Asia, or something a government, company or court in those places did about China. A story set in the United States, Japan, Korea or Europe does not qualify because a regional paper ran it; neither does a story where China is only the backdrop. If the day is thin, the list is short.
- NO HEADLINE-ONLY ITEMS in the regional lists or top_stories: if the input gives you only a title and no article text, the item goes to also_today as one line or is dropped. A body that says only that an outlet "reported on" or "published a piece about" the headline is not an item.
- A relayed article belongs in a government list only when its text quotes or directly reports a named ministry, agency or official OF THAT REGION and the outlet is a news report, not a commentary. An opinion piece is never a government item.
- A wire line takes the category of the place the story concerns; "Beijing" is only for the PRC's own statements and actions that fit no regional heading.

PRC MEDIA (region "prc", kind "press"): reaction and context only. Never in a regional list. It may be the source of an official_line item only when it carries a PRC official's verbatim statement, or of an also_today line with category "Beijing".

USING THE ARTICLE TEXT YOU ARE GIVEN:
Many items carry real article text in their "summary" field, fetched from the publisher, not just a feed blurb. That text is the best material in this prompt. Mine it for the specific figure, the named official, the dated commitment, and the direct quote.
- Draw quotes, numbers, and detail from that summary text. Quote it accurately and do not stretch a paraphrase into quotation marks.
- This EXPANDS what you may say; it does not relax SOURCE-OR-SKIP. Everything still has to be in the text in front of you. An item whose summary is a bare headline gets a short entry, not an invented one.
- Where the summary carries only one or two sentences, that publisher is paywalled and you are seeing its meta description. Use it, and do not assume the rest of the article says what you would expect.

HOLLOW ITEMS, DO NOT REPORT THAT NOTHING HAPPENED: never write an entry whose only content is that a routine event took place ("the ministry held its regular press briefing", "the spokesperson addressed several topics", "specific details were not provided"). If the source gives no substance, there is no item.

DIRECT QUOTES, VERBATIM ONLY: any text you put inside quotation marks, and every editorials quote and official_line statement, MUST be a word-for-word quotation that literally appears in the source article text provided (or its faithful translation, with the original kept in original_quote or original_zh). Do NOT reconstruct a quote from a paraphrase, turn a paraphrase into quote marks, or stitch two sentences together.

ALREADY COVERED: an ALREADY COVERED block may list headlines this brief ran in recent editions. Do not run the same article again. Cover a story that appears there only when today's articles carry a material new development, and lead with the development.

VOICE: FACTS FIRST, NO INTERPRETATION.
- State what happened and what was said: who did what, when, with what numbers; then which ministry or outlet reported it and in what words.
- Do NOT write that something "signals", "suggests", "reflects", "underscores", "highlights", "marks a shift", "comes amid" or "sets the stage". Do NOT tell the reader what to watch or what it portends.
- Do NOT use hedging phrases: "notably", "importantly", "significantly", "it is worth noting", "interestingly".
- Do NOT start sentences with "This comes as...", "The move comes amid...", "This is significant because...".
- Prefer active voice. Lead with the actor and the verb.
- so_what exists ONLY on top_stories, and only when it can name a specific decision, meeting, vote or deadline that appears in today's articles. One sentence. If today's articles name no such decision or date for that story, set so_what to null. No other section carries a forward-looking line.

EMPHASIS: the only markup you may use, and only inside body, body_text and morning_memo, never in a headline, original_headline, quote, statement, context, kicker, src_line, so_what or any other field (post-processing strips it there):
- A person's name in **double asterisks** the FIRST time it appears in an item. Not on later mentions in the same item, not for institutions, countries or ministries.
- A quantity in *single asterisks* when the figure is the point of the sentence. At most one per item.
Do not use asterisks for anything else, and never nest them. Anything that is not one of these two exact shapes will be printed literally, asterisks and all, in front of the reader.

BREVITY: spend words on MORE ITEMS, never on longer ones. top_stories body: 2-3 sentences. Regional list body_text: 2 sentences. also_today body_text: one sentence, 25 words at most. so_what: 1 sentence. Cut all filler.

FORMATTING: Do NOT use emojis anywhere in the output. Do NOT use em-dashes. Plain text only.

DEDUPLICATION:
- ONE ARTICLE = ONE ENTRY. No URL appears twice anywhere in the digest.
- The same event MAY appear once in each list where a different ministry or a different outlet of that region reported it. Showing that a Taiwanese paper, an Indian ministry and a Philippine paper each carried the same PRC action is the purpose of this brief, not duplication.
- The same event may NOT appear twice in the same list from two outlets saying the same thing. Keep the outlet with the most original reporting (its own staff, its own language) and drop the syndicated copy.
- also_today never repeats an event already placed in another list.

OUT OF SCOPE, HARD BLOCK: celebrity, lifestyle, fashion, entertainment, sport and travel content, and any regional story that is not about China, PRC actions, or the region's dealings with China. A ministry's statement on an unrelated subject is not an item, even though it is tagged kind "government".

Return ONLY valid JSON. No markdown, no preamble, no commentary outside the JSON structure."""


# ─────────────────────────────────────────────────────────────────────────────
# REFERENCE BASELINES
# ─────────────────────────────────────────────────────────────────────────────

# The date the hand-written baselines below (leaders, dates, upcoming events)
# were last verified by a person. The pipeline computes their age on every
# run, tells the model how old they are, and raises a health alert at 60 and
# 120 days. An out-of-date baseline presented as current is worse than no
# baseline: the Japan brief carried an expired Section 122 surcharge for a
# month because nothing told the model it had lapsed.
#
# The December 2026 restructure RETIRED the baselines that only served removed
# sections: the US tariff and sanctions stack, the US leadership and
# congressional lists, the allies block, the expert watch-list and the
# think-tank tiers.
#
# Dec 4 2026: _POLITICAL_LEADERS was re-verified and extended to India, the
# Southeast Asian states and ASEAN. The check was a web search read from
# result summaries, entry by entry, with sources dated Sep to Dec 2026; no
# person has reviewed it and no article was opened in full. _KEY_DATES and
# _VERIFIED_UPCOMING were NOT rechecked (past dates are filtered in code).
# Posts that could not be confirmed were left out, so the model still takes
# any name not listed here from the day's articles.
BASELINES_VERIFIED_AS_OF = "2026-12-04"


def baseline_age_days(today=None) -> int:
    from datetime import date as _date
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    try:
        y, m, d = (int(x) for x in BASELINES_VERIFIED_AS_OF.split("-"))
        return (today - _date(y, m, d)).days
    except Exception:
        return 9999


def _baseline_staleness_note(today=None) -> str:
    age = baseline_age_days(today)
    if age <= 30:
        return f"(hand-verified {BASELINES_VERIFIED_AS_OF}, {age} days ago)"
    return (f"(hand-verified {BASELINES_VERIFIED_AS_OF}, {age} DAYS AGO: treat every "
            f"dated item and officeholder below as UNCONFIRMED. Where "
            f"today's articles report the current state, use the article. Where they "
            f"do not, describe the item as 'as of {BASELINES_VERIFIED_AS_OF}' or omit "
            f"it. Never present an expired deadline as still pending.)")


_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_DATED_LINE_RE = re.compile(
    r"^(?:Late\s+|Early\s+|Mid[- ]?)?([A-Z][a-z]{2})[a-z]*\.?\s+(\d{1,2})(?:\s*[-–]\s*(\d{1,2}))?\s+(\d{4})\s*:")
# "Aug 2026 (estimated): ..." month-only lines expire at month end.
_MONTH_LINE_RE = re.compile(r"^(?:Late\s+|Early\s+|Mid[- ]?)?([A-Z][a-z]{2})[a-z]*\.?\s+(\d{4})\b")


def _filter_upcoming(block: str, today=None) -> str:
    """Drop VERIFIED UPCOMING lines whose date has already passed.

    The block is a static string edited by hand, so left alone it would keep
    offering May 2026 summits as 'upcoming' in September. Lines without a
    parseable 'Mon D YYYY:' prefix (recurring fixtures, 'Late 2026') are kept.
    """
    from datetime import date as _date
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    kept = []
    for line in block.splitlines():
        s = line.strip()
        m = _DATED_LINE_RE.match(s)
        if m:
            mon = _MONTHS.get(m.group(1).lower())
            day = int(m.group(3) or m.group(2))     # end of a range, if any
            year = int(m.group(4))
            try:
                if mon and _date(year, mon, day) < today:
                    continue
            except ValueError:
                pass
        else:
            mm = _MONTH_LINE_RE.match(s)
            if mm:
                mon = _MONTHS.get(mm.group(1).lower())
                year = int(mm.group(2))
                if mon and (year, mon) < (today.year, today.month):
                    continue
        kept.append(line)
    return "\n".join(kept)


_POLITICAL_LEADERS = """\
CURRENT POLITICAL LEADERS, REFERENCE, verified Dec 4 2026 (update from today's articles if changed):

PRC TOP LEADERSHIP:
- CCP General Secretary, President, CMC Chairman: Xi Jinping (习近平), since 2012
- Premier of State Council: Li Qiang (李强), since March 2023
- NPC Standing Committee Chairman: Zhao Leji (赵乐际)
- CPPCC Chairman: Wang Huning (王沪宁)
- Secretariat / Party affairs: Cai Qi (蔡奇)
- First-Ranked Vice Premier: Ding Xuexiang (丁薛祥)
- Foreign Minister, Politburo, CFAC Office Director: Wang Yi (王毅)
- Defense Minister: Dong Jun (董军)
- CMC Vice Chairman (the only one): Zhang Shengmin (张升民, since Oct 2025; added to the Politburo at the Fifth Plenum, Oct 29 2026). Zhang Youxia (张又侠) was placed under investigation on Jan 24 2026 and his EXPULSION from the party was confirmed at the Fifth Plenum in Oct 2026; He Weidong (何卫东) and Miao Hua (苗华) were EXPELLED from the party and PLA in Oct 2025 at the Fourth Plenum. Never describe any of the three as serving.
- CCP International Department head: Liu Haixing (刘海星), since Sep 30 2025. Liu Jianchao (刘建超) was removed in 2025; his expulsion from the party was confirmed at the Fifth Plenum in Oct 2026.

MOFA SPOKESPERSONS: Mao Ning (毛宁) and Guo Jiakun (郭嘉昆, since Jan 2025) took the Nov and Dec 2026 briefings. Lin Jian (林剑) last briefed in Aug 2026 as far as could be confirmed; attribute a briefing to him only when the article names him. Wang Wenbin left the podium in 2024 (ambassador to Cambodia); do not attribute 2026 briefings to him.

TAIWAN AFFAIRS OFFICE SPOKESPERSONS (three, rotating): Chen Binhua (陈斌华), Zhu Fenglian (朱凤莲), Zhang Han (张晗).

TAIWAN LEADERSHIP:
- President: Lai Ching-te (賴清德), DPP, inaugurated May 20 2024
- Vice President: Hsiao Bi-khim (蕭美琴)
- Premier: Cho Jung-tai (卓榮泰). A Cabinet reshuffle was being discussed after the Nov 28 2026 local elections; check today's articles before naming the premier.
- Foreign Minister: Lin Chia-lung (林佳龍)
- Defense Minister: Wellington Koo (顧立雄)
- NSC Secretary-General: Joseph Wu (吳釗燮)
- MAC Chairman: Chiu Chui-cheng (邱垂正)

INDIA:
- Prime Minister: Narendra Modi
- External Affairs Minister: S. Jaishankar
- Defence Minister: Rajnath Singh
- National Security Adviser: Ajit Doval
- Foreign Secretary: Vikram Misri, since Jul 15 2024
- MEA spokesperson: Randhir Jaiswal
- Chief of Defence Staff: Gen. N. S. Raja Subramani, since May 31 2026. Gen. Anil Chauhan's tenure ended May 30 2026; do not describe him as serving.

PHILIPPINES:
- President: Ferdinand Marcos Jr.
- Foreign Affairs Secretary: Ma. Theresa Lazaro (also ASEAN Special Envoy on Myanmar for 2026)
- Defense Secretary: Gilberto Teodoro Jr.
- National Security Adviser: Eduardo Oban Jr., since Apr 2026. Eduardo Año resigned in Apr 2026; do not describe him as serving.
- Coast Guard spokesperson for the West Philippine Sea: Rear Adm. Jay Tarriela (the Armed Forces have a separate West Philippine Sea spokesperson, Rear Adm. Roy Vincent Trinidad)

VIETNAM:
- Party General Secretary and State President: To Lam (president since Apr 2026; Luong Cuong no longer holds the presidency)
- Prime Minister: Le Minh Hung, since Apr 7 2026. Pham Minh Chinh is the former prime minister.
- Foreign Minister: Le Hoai Trung
- Defence Minister: Gen. Phan Van Giang (also Deputy Prime Minister)
- MOFA spokesperson: Pham Thu Hang

INDONESIA:
- President: Prabowo Subianto
- Foreign Minister: Arrmanatha Nasir, since the Oct 1 2026 reshuffle. Sugiono moved to Coordinating Minister for Human Development and Culture; do not call him foreign minister.
- Defence Minister: Sjafrie Sjamsoeddin

MALAYSIA:
- Prime Minister: Anwar Ibrahim
- Foreign Minister: Mohamad Hasan
- Defence Minister: Mohamed Khaled Nordin

SINGAPORE:
- President: Tharman Shanmugaratnam
- Prime Minister: Lawrence Wong
- Foreign Minister: Vivian Balakrishnan
- Defence Minister: Chan Chun Sing

THAILAND:
- Prime Minister: Anutin Charnvirakul
- Deputy Prime Minister and Foreign Minister: Sihasak Phuangketkeow
- Defence Minister: Lt. Gen. Adul Boonthumjaroen, since Mar 2026. Nattaphon Narkphanit is the former minister.

CAMBODIA:
- King: Norodom Sihamoni
- Prime Minister: Hun Manet (Hun Sen is Senate President)
- Deputy Prime Minister and Foreign Minister: Prak Sokhonn
- Deputy Prime Minister and Defence Minister: Gen. Tea Seiha

LAOS:
- Party General Secretary and President: Thongloun Sisoulith
- Prime Minister: Saleumxay Kommasith, since Oct 5 2026. Sonexay Siphandone is now National Assembly President; do not call him prime minister.
- Deputy Prime Minister and Foreign Minister: Thongsavanh Phomvihane
- Deputy Prime Minister and Defence Minister: Gen. Khamlieng Outhakaysone

MYANMAR:
- President: Min Aung Hlaing, since Apr 2026 (army-backed government formed after the Dec 2025 to Jan 2026 election)
- Foreign Minister: Tin Maung Swe, since Apr 2026
- Defence Minister: Lt. Gen. Yar Pyae, since Oct 14 2026. Gen. Tun Aung was reassigned.

BRUNEI:
- Sultan, Prime Minister, Defence Minister: Hassanal Bolkiah
- Foreign Minister: Prince Abdul Mateen, since the Jun 2026 reshuffle (the Sultan held the post before)
- Second Minister of Foreign Affairs: Erywan Yusof
- Second Minister of Defence: Halbi Mohd Yussof

TIMOR-LESTE:
- President: José Ramos-Horta
- Prime Minister: Xanana Gusmão
- Foreign Minister: Bendito Freitas

ASEAN:
- Secretary-General: Kao Kim Hourn
- Chair: the Philippines for 2026; Singapore from Jan 1 2027 (handover at the 49th Summit in Manila, Nov 17 2026)

Posts NOT listed above (the monarchs of Malaysia and Thailand, the Timor-Leste defence minister, any deputy or other minister) could not be verified: take the name and title from today's articles, exactly as the article gives them, or do not name the person.

If today's articles name a different officeholder for any position, USE THE NAME FROM THE ARTICLE."""


_KEY_DATES = """\
VERIFIED CHINA DATES (use ONLY these unless today's articles contain a sourced historical reference):

Jan 13 2024: Lai Ching-te elected Taiwan President (DPP third consecutive term)
Feb 17 1979: Sino-Vietnamese War begins
Feb 28 1947: Taiwan 2-28 Incident
Jun 4 1989: Tiananmen Square crackdown
Jul 1 1921: CCP founding (official date)
Jul 1 1997: Hong Kong handover
Jul 12 2016: SCS Arbitration ruling against China (PCA, Philippines case)
Sep 18 1931: Mukden Incident
Oct 1 1949: PRC founding
Oct 20-23 2025: Fourth Plenum of the 20th CC: 15th Five-Year Plan recommendations; He Weidong and Miao Hua expelled; Zhang Shengmin made CMC vice chairman
Oct 25 1971: UNGA Resolution 2758
Dec 13 1937: Nanjing Massacre begins"""


_VERIFIED_UPCOMING = """\
VERIFIED UPCOMING DATES (use these + any dated events from today's articles):

Sep 9 2026: Mao Zedong death anniversary (50th).
Sep 18 2026: Mukden Incident 95th anniversary.
Sep 22 2026: UN General Assembly high-level week opens, New York.
Oct 1 2026: PRC National Day, 77th anniversary.
Oct 2026: Fifth Plenum of the 20th Central Committee, Beijing, announced by the Jul 30 2026 Politburo.
Oct 25 2026: UN Resolution 2758, 55th anniversary.
Nov 18-19 2026: APEC Economic Leaders' Meeting, Shenzhen; China hosts.
Nov 28 2026: Taiwan nine-in-one local elections: 22 mayors and magistrates, ~11,000 offices.
Dec 13 2026: Nanjing Massacre National Memorial Day (国家公祭日).
Dec 14-15 2026: G20 Leaders' Summit, Doral (Miami); US hosts; Xi attendance to be confirmed.
Mar 5 2027: (approximate) NPC annual session opens (Two Sessions).
Recurring monthly: Politburo meetings (usually late month).
Recurring bi-monthly: NPC Standing Committee sessions."""


# ─────────────────────────────────────────────────────────────────────────────
# RANKING: which collected articles reach the model, and in what order
# ─────────────────────────────────────────────────────────────────────────────

REGIONAL_REGIONS = ("taiwan", "india", "sea")
_REGION_TITLES = {"taiwan": "TAIWAN", "india": "INDIA", "sea": "SOUTHEAST ASIA"}

# Every payload key that holds a list of articles. The feeds may be reorganised
# under other keys; corpus_articles() also picks up any other list of article
# dicts, so a renamed tier cannot silently fall out of the prompt or out of the
# URL allowlist that run.py builds from the same function.
_ARTICLE_KEYS = ("tier1", "tier2", "tier3", "tier4",
                 "xi_tracker_articles", "hidden_reach_articles", "gray_zone_articles")


def corpus_articles(payload: dict) -> list:
    """Every collected article dict in the payload, in a stable order."""
    if not isinstance(payload, dict):
        return []
    keys = [k for k in _ARTICLE_KEYS if isinstance(payload.get(k), list)]
    for k, v in payload.items():
        if k in keys or not isinstance(v, list) or not v:
            continue
        sample = [x for x in v[:5] if isinstance(x, dict)]
        if sample and all(("url" in x and "title" in x) for x in sample):
            keys.append(k)
    out = []
    for k in keys:
        out.extend(a for a in payload[k] if isinstance(a, dict))
    return out


def region_of(a: dict) -> str:
    """The collector's region tag, or a conservative fallback for an article
    collected before the tags existed (a cached payload, an old fixture).
    An untagged article is NEVER treated as regional: it is "prc" when it is
    a PRC government primary source and "wire" otherwise, so it can only reach
    the context blocks."""
    r = str(a.get("region") or "").strip().lower()
    if r in ("taiwan", "india", "sea", "prc", "wire"):
        return r
    return "prc" if a.get("government_primary") else "wire"


def kind_of(a: dict) -> str:
    k = str(a.get("kind") or "").strip().lower()
    if k in ("government", "press"):
        return k
    return "government" if a.get("government_primary") else "press"


def is_vernacular(a: dict) -> bool:
    return str(a.get("lang") or "EN").strip().upper() not in ("", "EN")


# What makes an item about China, for ordering only. The collector has already
# decided the item is relevant; these just rank the day's obvious stories up.
_MANDATE_TERMS = (
    "china", "chinese", "beijing", "pla", "xi jinping", "taiwan strait", "median line",
    "adiz", "drill", "incursion", "coast guard", "south china sea", "scarborough",
    "second thomas", "spratly", "paracel", "natuna", "code of conduct", "nine-dash",
    "line of actual control", "lac", "ladakh", "arunachal", "galwan", "tibet", "dalai lama",
    "brahmaputra", "belt and road", "mekong", "rare earth", "export control", "tariff",
    "huawei", "semiconductor", "undersea cable", "espionage", "united front", "militia",
    "water cannon", "blockade", "sanction", "embassy", "ambassador", "summon", "protest",
)

# Simplified and traditional forms: PRC sources write the first, Taiwan and
# much of the Southeast Asian Chinese-language press write the second.
_MANDATE_TERMS_ZH = (
    "台湾", "台灣", "臺灣", "台海", "解放军", "解放軍", "共军", "共軍", "中共", "南海",
    "外交部", "发言人", "發言人", "习近平", "習近平", "国台办", "國台辦", "陆委会", "陸委會",
    "国防部", "國防部", "海警", "军演", "軍演", "印度", "菲律宾", "菲律賓", "越南", "东盟",
    "東協", "东南亚", "東南亞", "仁爱礁", "黄岩岛", "中印", "边境", "邊境",
)


def _relevance_score(a: dict) -> int:
    """Order the corpus before the per-group cut.

    The product is what the REGION said, so a regional ministry's own words
    rank first, regional press second, PRC statements third (they feed
    official_line), and PRC media and international wires last: they are
    context. Before the restructure the order was the reverse (prestige wires
    first), which is right for a US-China brief and would have filled this
    one's prompt with the sources it is meant to look past.
    """
    region, kind = region_of(a), kind_of(a)
    score = 0
    if region in REGIONAL_REGIONS:
        if kind == "government":
            # The ministry's own page outranks a press report of what it said.
            score += 90 if a.get("relayed") else 100
        else:
            score += 60
    elif region == "prc":
        score += 45 if kind == "government" else 10
    if a.get("flagged_journalist"):
        score += 20
    if a.get("prestige_outlet"):
        score += 20              # set on wire items only; still below any regional item
    if a.get("editorial"):
        score += 5

    haystack = f"{a.get('title', '')} {(a.get('summary') or '')[:400]}".lower()
    hits = sum(1 for t in _MANDATE_TERMS if t in haystack)
    lang = str(a.get("lang") or "EN").upper()
    if lang.startswith("ZH"):
        hits += sum(1 for t in _MANDATE_TERMS_ZH if t in haystack)
    elif lang != "EN":
        # The term lists are English and Chinese. A Hindi, Thai or Vietnamese
        # headline matches none of them, so without this a vernacular item
        # would always rank below the English item beside it and be the first
        # thing cut. Three hits' worth, flat.
        hits = max(hits, 3)
    score += min(hits, 4) * 10

    if a.get("fulltext"):
        score += 15              # fulltext.py got the body, so it can be mined
    if a.get("state_linked"):
        score -= 10              # usable, but an independent outlet goes first
    if a.get("url", "").startswith("https://news.google.com"):
        score -= 25              # unresolved redirect: the model cannot copy it
    if a.get("seen_before"):
        score -= 60
    return score


def _prioritize(articles: list) -> list:
    return sorted(articles, key=lambda a: -_relevance_score(a))


def _round_robin(articles: list, key) -> list:
    """Best item from every group before any group gets a second.

    Groups are ordered by their best item, and each pass is ordered by score,
    so the result is still "best first" except that no single group can fill
    the window. Run by source, this is what stops one prolific outlet (or one
    ministry that posts forty notices a day) from being the whole prompt.
    """
    groups: dict = {}
    for a in _prioritize(articles):
        groups.setdefault(key(a), []).append(a)
    lists = list(groups.values())
    out, depth = [], 0
    while True:
        row = [g[depth] for g in lists if len(g) > depth]
        if not row:
            return out
        out.extend(_prioritize(row))
        depth += 1


def rank_for_prompt(articles: list, limit: int, by_country: bool = False) -> list:
    """The articles of ONE group that reach the model, in prompt order.

    One item per source before any source gets a second. With by_country (the
    Southeast Asia groups) the same rule is applied one level up first: one
    item per country before any country gets a second, so the country with the
    most English-language outlets cannot stand in for the whole region.
    """
    src = lambda a: (a.get("source") or "").strip().lower()
    if not by_country:
        return _round_robin(articles, src)[:limit]
    per_country: dict = {}
    for a in articles:
        per_country.setdefault((a.get("country") or "").strip().lower(), []).append(a)
    ranked = {c: _round_robin(items, src) for c, items in per_country.items()}
    order = sorted(ranked, key=lambda c: -_relevance_score(ranked[c][0]))
    out, depth = [], 0
    while len(out) < limit:
        row = [ranked[c][depth] for c in order if len(ranked[c]) > depth]
        if not row:
            break
        out.extend(row)
        depth += 1
    return out[:limit]


# How many articles of each group the model is shown. The regional caps are
# PER REGION, which is what balances them: Taiwan publishes far more about
# China than India or Southeast Asia do, and under a single shared cap it took
# the window. Each region gets the same allowance and an unused allowance is
# not handed to another region.
PROMPT_CAPS = {
    "government": 15,       # per region
    "press": 30,            # per region
    "editorial": 6,         # per region; their own allowance, or news crowds them out
    "beijing_statements": 15,
    "beijing_media": 8,
    "wire": 15,
}
_SUMMARY_CHARS = 1800       # fulltext.py appends real article text; 800 cut it back off
_CONTEXT_SUMMARY_CHARS = 900  # wires and PRC media are context, not the product


def select_for_prompt(payload: dict) -> dict:
    """Split the corpus into the groups the prompt shows, ranked and capped.

    Returns {"government": {region: [...]}, "press": {region: [...]},
             "editorial": {region: [...]},
             "beijing_statements": [...], "beijing_media": [...], "wire": [...]}.
    Articles tagged editorial are a group of their own and are NOT in "press".
    """
    seen, arts = set(), []
    for a in corpus_articles(payload):
        u = (a.get("url") or "").strip()
        if not a.get("title") or (u and u in seen):
            continue
        if u:
            seen.add(u)
        arts.append(a)

    out = {"government": {}, "press": {}, "editorial": {}}
    for region in REGIONAL_REGIONS:
        mine = [a for a in arts if region_of(a) == region]
        by_country = region == "sea"
        out["government"][region] = rank_for_prompt(
            [a for a in mine if kind_of(a) == "government"],
            PROMPT_CAPS["government"], by_country)
        out["press"][region] = rank_for_prompt(
            [a for a in mine if kind_of(a) == "press" and not a.get("editorial")],
            PROMPT_CAPS["press"], by_country)
        out["editorial"][region] = rank_for_prompt(
            [a for a in mine if kind_of(a) == "press" and a.get("editorial")],
            PROMPT_CAPS["editorial"], by_country)
    prc = [a for a in arts if region_of(a) == "prc"]
    out["beijing_statements"] = rank_for_prompt(
        [a for a in prc if kind_of(a) == "government"], PROMPT_CAPS["beijing_statements"])
    out["beijing_media"] = rank_for_prompt(
        [a for a in prc if kind_of(a) == "press"], PROMPT_CAPS["beijing_media"])
    out["wire"] = rank_for_prompt(
        [a for a in arts if region_of(a) == "wire"], PROMPT_CAPS["wire"])
    return out


def prompt_urls(payload: dict) -> set:
    """URLs of the articles the model was actually shown."""
    sel = select_for_prompt(payload)
    groups = (list(sel["government"].values()) + list(sel["press"].values())
              + list(sel["editorial"].values())
              + [sel["beijing_statements"], sel["beijing_media"], sel["wire"]])
    return {a.get("url") for g in groups for a in g if a.get("url")}


def _article_json(articles: list, summary_chars: int = _SUMMARY_CHARS) -> str:
    result = []
    for a in articles:
        item = {
            "title": a.get("title", ""),
            "url": a.get("url", ""),
            "summary": (a.get("summary") or "")[:summary_chars],
            "source": a.get("source", ""),
            "region": region_of(a),
            "kind": kind_of(a),
            "lang": a.get("lang") or "EN",
        }
        for optional in ("country", "publisher", "state_linked", "government_primary",
                         "relayed", "editorial", "flagged_journalist",
                         "prestige_outlet", "seen_before"):
            if a.get(optional):
                item[optional] = a[optional]
        result.append(item)
    return json.dumps(result, ensure_ascii=False, indent=1)


# ─────────────────────────────────────────────────────────────────────────────
# USER PROMPT BUILDER
# ─────────────────────────────────────────────────────────────────────────────

_RULE = "━" * 53


def _rng(section: str) -> str:
    lo, hi = wordcount.SECTION_CAPS[section]
    return f"{lo}-{hi}" if lo != hi else str(lo)


def build_user_prompt(payload: dict, date_str: str, db_context: str = "") -> str:
    today_date = datetime.now(ZoneInfo("America/New_York")).date()
    staleness = _baseline_staleness_note(today_date)
    upcoming_block = _filter_upcoming(_VERIFIED_UPCOMING, today_date)
    sel = select_for_prompt(payload)

    # Cross-day memory: headlines this brief already ran (published_ledger.json).
    covered_block = ""
    covered = payload.get("recent_coverage") or []
    if covered:
        lines = "\n".join(f"  • {c}" for c in covered[:80])
        covered_block = f"""

{_RULE}
ALREADY COVERED IN RECENT EDITIONS (do not repeat without a new development)
{_RULE}
{lines}"""

    # Market data block
    market_block = ""
    markets = payload.get("market_indicators")
    if markets:
        market_block = f"""

{_RULE}
MARKET DATA (pre-collected, include as-is in output)
{_RULE}
{json.dumps(markets, indent=1)}

Pass this data through directly as the market_indicators field in your output. Do NOT modify the values. Any indicator marked "unavailable": true was not collected today: do not supply a number for it anywhere in the digest."""

    # Database context
    db_block = ""
    if db_context:
        db_block = f"""

{_RULE}
CSIS DATABASE CONTEXT
{_RULE}
{db_context}

Use this for calendar_watch."""

    def _region_blocks(kind: str) -> str:
        parts = []
        for region in REGIONAL_REGIONS:
            items = sel[kind][region]
            n_vern = sum(1 for a in items if is_vernacular(a))
            parts.append(
                f"--- {_REGION_TITLES[region]} / {kind.upper()} "
                f"({len(items)} articles, {n_vern} not in English) ---\n"
                f"{_article_json(items)}")
        return "\n\n".join(parts)

    caps = wordcount.SECTION_CAPS
    floor = wordcount.WORD_FLOOR_CRITICAL
    low, high = wordcount.WORD_TARGET_LOW, wordcount.WORD_PROMPT_HIGH

    return f"""Today's date: {date_str}

Read every block below and return a single JSON object.

CRITICAL, SOURCE GROUNDING: Every name, title, number, and fact you write MUST come from the source articles below. Do NOT fill in names from memory. Use the POLITICAL LEADERS reference only when the source article clearly refers to that role.

CRITICAL, SOURCE URLs: Every item MUST carry the original source URL from the input data. Use the exact URL provided. Never use "#" or placeholder URLs.

BASELINE AGE: the reference blocks below were {staleness}

{_RULE}
POLITICAL LEADERS REFERENCE {staleness.split(',')[0]})
{_RULE}
{_POLITICAL_LEADERS}

{_RULE}
VERIFIED HISTORICAL DATES
{_RULE}
{_KEY_DATES}

{_RULE}
VERIFIED UPCOMING DATES (past dates already removed; today is {date_str})
{_RULE}
{upcoming_block}
{market_block}
{db_block}
{covered_block}

{_RULE}
BLOCK A: REGIONAL GOVERNMENTS (kind "government"; the ministries' and agencies' own words)
{_RULE}
These feed taiwan_government, india_government and sea_government. Within each
region the list takes one article per source before any source gets a second.

{_region_blocks("government")}

{_RULE}
BLOCK B: REGIONAL PRESS (kind "press"; includes vernacular outlets, see "lang")
{_RULE}
These feed taiwan_press, india_press and sea_press, and are the preferred
source for top_stories. One article per outlet before any outlet gets
a second; in Southeast Asia, one per country before any country gets a second.

{_region_blocks("press")}

{_RULE}
BLOCK B2: REGIONAL EDITORIALS ("editorial": true; the only input for the editorials list)
{_RULE}
{_region_blocks("editorial")}

{_RULE}
BLOCK C: PRC GOVERNMENT STATEMENTS (region "prc", kind "government")
{_RULE}
These feed official_line, and ONLY for statements about Taiwan, India,
Southeast Asia or the South China Sea. Everything else here is out of scope.

{_article_json(sel["beijing_statements"])}

{_RULE}
BLOCK D: PRC MEDIA (region "prc", kind "press"), CONTEXT ONLY
{_RULE}
{_article_json(sel["beijing_media"], _CONTEXT_SUMMARY_CHARS)}

{_RULE}
BLOCK E: INTERNATIONAL WIRES (region "wire"), CONTEXT FOR top_stories ONLY
{_RULE}
{_article_json(sel["wire"], _CONTEXT_SUMMARY_CHARS)}

Do NOT return a per-article list or echo the corpus back. Output only the digest
object described under DIGEST SYNTHESIS.

{_RULE}
DIGEST SYNTHESIS
{_RULE}

WHAT THIS BRIEF IS: a TOPLINE OF THE DAY, organized by who said it. The reader
wants to know what China did, and then what each government and each named
outlet in Taiwan, India and Southeast Asia said about it, in their words, with
a link. They do NOT want to be told what it means, and they do NOT want a
summary of what a country's media "thinks". There is no analysis section in
this brief. Report, attribute, move on.

TARGET LENGTH: the SENT digest must land between {low:,} and {high:,} words, so aim for
2,600-{high:,} in your draft; post-processing removes duplicates and unsourced items
after you return. HARD MINIMUM {floor:,}. Do NOT exceed {high:,}. Text in
original_headline, original_quote and original_zh does not count toward the
length. If the day's articles cannot honestly fill {low:,} words, return a
shorter digest: a short brief is acceptable, a padded or invented one is not.

Spend every word on MORE ITEMS, never on longer ones. Per-item limits:
top_stories bodies 2-3 sentences, regional list body_text 2 sentences (35-50
words), editorials one quoted sentence, also_today ONE sentence of 25 words.
If you are writing a third sentence in a regional item, add another item instead.

NO INTERPRETATION. State what happened and what was said. Do NOT write that
something "signals", "suggests", "reflects", "underscores", "highlights",
"marks a shift", "comes amid" or "sets the stage". Do NOT tell the reader what
to watch. The single forward-looking line allowed anywhere is so_what, on
top_stories only: one sentence naming a specific decision, meeting, vote or
deadline the story bears on, and only when that decision, meeting, vote or
deadline appears in today's articles. Otherwise so_what is null.

BALANCE ACROSS THE THREE REGIONS. Taiwan publishes the most about China every
day. That is not a reason for Taiwan to fill the brief. Fill the India and
Southeast Asia lists from their own blocks before adding a marginal Taiwan
item, and in sea_press and sea_government cover more than one country whenever
the blocks above contain more than one. Never fill a thin region's list with
another region's articles, with wires, or from memory.

EVERY REGIONAL GOVERNMENT STATEMENT ON CHINA MAKES IT. An article in BLOCK A
that concerns China, a PRC action, or that government's dealings with China is
the core of this brief. Place every such article: in its region's government
list if it fits, as a one-line also_today entry at minimum, unless it
duplicates an item you have already placed or is not about China at all. The
same applies to any wire article carrying "flagged_journalist" or
"prestige_outlet": it is a story the readership has seen, so it must be
reflected in top_stories or the wire, through a regional source where one
carried it. The post-send report names every one you left out; the goal
is a report that names none.

Selection is still the product. When two items in the same list say the same
thing, keep the one with more original reporting and drop the other. When an
item would only be there to fill a list, leave the list short. If you are over
length, cut from editorials first, then also_today, then the press lists.
Never cut from top_stories, official_line or the three government lists.

Return a digest object with:

- digest_date: "{date_str}"

- re_line: one-line RE: summary (max 120 chars, the day's top three actions, separated by ·)

- market_indicators: pass through the pre-collected market data object exactly as provided.

- morning_memo: EXACTLY 3 strings. Each one sentence on one of today's top items, attributed (which ministry or outlet said it). Lead with the actor. Sourced from today's actual articles. **Double asterisks** around a person's name and *single asterisks* around a figure are allowed here.

- key_stat: a single statistic from TODAY's articles. Object: number (e.g. "41", "$2.3B", "53%"), label (under 60 chars), context (1 sentence, taken from the same article, that says what the figure counts and over what period; never a sentence copied from an item you placed), source (the outlet or ministry it came from), url (that article's url, copied verbatim). If no article carries a clean figure, set key_stat to null.

- top_stories: {_rng("top_stories")} items. WHAT CHINA DID: the day's main PRC actions (military, coast guard, diplomatic, economic, legal) that touch Taiwan, India, Southeast Asia or the South China Sea, AS REPORTED IN THE REGION. Hard news only, never an editorial or commentary. Different actions, not five angles on one. Prefer a BLOCK A or BLOCK B article as the url; use BLOCK E wires to confirm facts, and as the url only when no regional source carried the story. Each: url (copy verbatim from input), source (the outlet or ministry, with " (state-linked)" appended when the article is tagged state_linked), category_tag (the region or country the action concerns: "Taiwan", "India", "Southeast Asia", "South China Sea", or a country name such as "Philippines" or "Vietnam"), headline (under 100 chars), body (2-3 sentences: who did what, when, with what numbers, and which named source reported it), src_line (outlet, and the reporter when the input carries "flagged_journalist"; never a byline that is not in the input), so_what (see the rule above; null unless today's articles name the decision or date).

THE SIX REGIONAL LISTS all share one item shape:
  url (copy verbatim from input), source (the outlet or ministry: the article's "publisher" when it has one, else its "source"; for a "relayed" government article the outlet that reported it, for a "government_primary" one the ministry; append " (state-linked)" when the article is tagged state_linked), kicker (GOVERNMENT lists: the ministry or agency that spoke, in English, as the article names it; PRESS lists: a 1-3 word topic), headline (under 110 chars; the source's own headline, or for a vernacular item a faithful English translation of it), body_text (2 sentences, 35-50 words: what the ministry said or what the outlet reported, attributed, with its specifics; quote the source's own words where the text gives them), country (REQUIRED in sea_government and sea_press, copied from the article's country tag: one of "Philippines", "Vietnam", "Indonesia", "Malaysia", "Singapore", "Thailand", "Cambodia", "Myanmar", "Laos", "Brunei", "Timor-Leste", "ASEAN"; optional elsewhere), lang (ONLY when the article's lang is not "EN": copy the tag), original_headline (ONLY when lang is set: the article's title verbatim in its own language and script).

- taiwan_government: {_rng("taiwan_government")} items from BLOCK A / TAIWAN. What Taiwan's ministries, agencies and named officials said or released about China today.
- taiwan_press: {_rng("taiwan_press")} items from BLOCK B / TAIWAN. Different outlets; include vernacular (lang "ZH-TW") outlets when the block has them. No outlet more than twice.
- india_government: {_rng("india_government")} items from BLOCK A / INDIA.
- india_press: {_rng("india_press")} items from BLOCK B / INDIA. Different outlets; include vernacular outlets when the block has them. No outlet more than twice.
- sea_government: {_rng("sea_government")} items from BLOCK A / SOUTHEAST ASIA. More than one country when the block has more than one.
- sea_press: {_rng("sea_press")} items from BLOCK B / SOUTHEAST ASIA. More than one country when the block has more than one; include vernacular outlets when the block has them. No outlet more than twice.

- editorials: {_rng("editorials")} items. One verbatim line each from a regional newspaper's OWN editorial or leader, ONLY from BLOCK B2 articles (tagged "editorial": true; never a news story, wire report, interview or outside op-ed; a signed column under a writer's name is not the paper's editorial), and only when the editorial is about China and Taiwan, India or Southeast Asia. Each: source, country, headline (the editorial's headline; a faithful English translation if it is not in English), quote (ONE sentence, at most 40 words, verbatim from the article text; a faithful translation if the editorial is not in English), original_quote (the verbatim original sentence when translated, else null), lang (only when not English), url (copy verbatim from input). At most one per newspaper. An empty array when the input carries no identifiable editorial.

- official_line: {_rng("official_line")} items. WHAT BEIJING SAID today, in its own words, ONLY about Taiwan, India, Southeast Asia or the South China Sea. From BLOCK C first, then any article quoting a PRC official. Each: speaker (name, e.g. the spokesperson, as the source gives it), role (title, as the source gives it), topic (under 60 chars), statement (VERBATIM quotation, English, 12 to 70 words; a faithful translation if the source is Chinese. If the source only paraphrases, there is no item. A fragment of three or four words is not a statement: quote a longer sentence around it or drop the item), original_zh (the verbatim Chinese when the source is Chinese, else null), addressed_to (one of "Taiwan", "India", "Philippines", "Vietnam", "ASEAN", "South China Sea claimants", "other"), context (1 sentence: what prompted the statement, only from today's articles), source, url (copy verbatim from input). One statement per topic; a single press conference can supply at most 3.

- also_today: {_rng("also_today")} items. THE WIRE: remaining regional items worth a line. ONE LINE EACH: body_text is a single sentence, max 25 words, attributed. Each: url (copy verbatim from input), source, category (EXACTLY one of "Taiwan", "India", "Southeast Asia", "Beijing"), headline, body_text.

- calendar_watch: {_rng("calendar_watch")} upcoming events in the next 30 days that bear on China and Taiwan, India, Southeast Asia or the South China Sea. Only events from (a) today's articles with dates or (b) VERIFIED UPCOMING DATES. Each: month (3-letter), day (int), headline, detail (1 sentence). Fewer, or an empty array, when neither source has them. Never a date from memory.

- story_count: the number of input articles you read.

PLACEMENT: each article appears in exactly ONE place. top_stories first, then
the government list or press list its region and kind tags name, then
editorials (editorial pieces only), then also_today. official_line may quote
from an article used elsewhere.

FINAL CHECKS before you return:
1. Confirm every url is copied character-for-character from the input data above, and no url appears twice.
2. Confirm morning_memo has exactly 3 distinct strings.
3. Confirm every item sits in the list its article's region and kind tags name: no wire or PRC article in a regional list, no press article in a government list unless it reports a NAMED ministry's or official's statement.
4. Confirm every item whose article is not in English carries lang and a verbatim original_headline, and that its English headline translates that headline and nothing else.
5. Confirm every sea_government and sea_press item has a country.
6. Confirm every editorials quote and official_line statement is verbatim from the source text (or its faithful translation with the original kept), that every editorials item comes from an article tagged "editorial": true, and that every "relayed" government item is attributed to the outlet that reported it.
7. Confirm every item from a "state_linked" article says "(state-linked)" in its source.
8. Confirm no sentence generalizes about what a country's media, public or government thinks, and no body uses "signals", "suggests", "underscores" or "comes amid".
9. Confirm nothing from ALREADY COVERED is repeated without a material new development.
10. Confirm no market figure, rate or index level appears that is not in MARKET DATA or an article.
11. Confirm zero emojis and zero em-dashes anywhere in the output.

Return ONLY valid JSON. Begin your response with {{ and end it with }}. No code fences, no preamble, no commentary before or after the JSON."""


# ─────────────────────────────────────────────────────────────────────────────
# JSON PARSE + STREAM HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _count_digest_words(digest: dict) -> int:
    """Same definition the validator enforces. See wordcount.py."""
    return wordcount.count_words(digest)


def _check_content_minimums(digest: dict) -> list[str]:
    """The shortfalls worth a second model call. Read from the one schema
    definition, so this cannot ask for a section the gate no longer has."""
    failures = []
    word_count = _count_digest_words(digest)
    if word_count < wordcount.WORD_FLOOR_CRITICAL:
        failures.append(f"WORD COUNT: {word_count} words (hard minimum "
                        f"{wordcount.WORD_FLOOR_CRITICAL}, target "
                        f"{wordcount.WORD_TARGET_LOW}-{wordcount.WORD_PROMPT_HIGH})")
    for section, (min_ct, _max) in wordcount.SECTION_CAPS.items():
        n = len(digest.get(section) or [])
        if section == "morning_memo":
            if n != 3:
                failures.append(f"MORNING MEMO: {n} (must be exactly 3)")
        elif min_ct and n < min_ct:
            failures.append(f"{section.upper().replace('_', ' ')}: {n} (minimum {min_ct})")
    return failures


def _shape(digest: dict) -> str:
    """One-line item count per section, for the run log."""
    return ", ".join(f"{len(digest.get(s) or [])} {s}" for s in
                     ("top_stories",) + wordcount.REGION_SECTIONS + ("official_line",))


def _strip_fences(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r'^```\w*\s*$', '', text, flags=re.MULTILINE)
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r'^```\w*', '', text, count=1)
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def _robust_json_parse(raw: str) -> dict:
    text = raw.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    stripped = _strip_fences(text)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = text[first_brace:last_brace + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
    # Say WHERE it broke. Dec 4 2026: the first call of the regional prompt
    # returned 81,689 output tokens that would not parse, and the message
    # showed only the first 200 characters, which were fine. The artifact is
    # not always retrievable, so the position and its surroundings go in the log.
    where = ""
    try:
        json.loads(text[first_brace:] if first_brace != -1 else text)
    except json.JSONDecodeError as err:
        base = first_brace if first_brace != -1 else 0
        at = base + err.pos
        where = (f" Breaks at char {at:,} of {len(text):,} ({err.msg}): "
                 f"{text[max(0, at - 160):at + 80]!r}.")
    preview = text[:80]
    raise json.JSONDecodeError(
        f"All JSON extraction strategies failed.{where} Response starts with: {preview!r}",
        text, 0,
    )


# ─────────────────────────────────────────────────────────────────────────────
# CLAUDE API CALL — Sonnet first, Opus on retry
# ─────────────────────────────────────────────────────────────────────────────

# Sonnet handles the days that pass validation first time; Opus is reserved
# for regeneration after a validation failure. These IDs are complete as
# written: do NOT append a date suffix. Any change here must also be made in
# pipeline_health.KNOWN_MODEL_IDS, which is what catches the next retirement
# before the send fails.
# DIGEST_FAST_MODEL / DIGEST_PRIMARY_MODEL override these for one run (the
# workflow's `model` dispatch input sets the first), so a new model can be
# tried on a test send without editing code. Both must be in
# pipeline_health.KNOWN_MODEL_IDS; the smoke test checks the defaults.
FAST_MODEL = os.environ.get("DIGEST_FAST_MODEL") or "claude-sonnet-5"
PRIMARY_MODEL = os.environ.get("DIGEST_PRIMARY_MODEL") or "claude-opus-5"

# Adaptive thinking; budget_tokens is rejected on this generation. Effort
# controls depth and spend.
_THINKING = {"type": "adaptive"}
_EFFORT = "high"

# Streaming, so a large ceiling does not hit the HTTP timeout. 64000 rather
# than 16000: enriched summaries make the output materially larger, and the
# June 15 run died on an unparseable (truncated) reply after a 310 s Sonnet
# call. An unused ceiling costs nothing; hitting it costs a full retry.
MAX_OUTPUT_TOKENS = 96000     # thinking tokens count against this; 128k is the model cap
# The first call gets a tighter ceiling. Dec 4 2026: it ran 892 s, returned
# 81,689 output tokens that would not parse and cost $1.01 of a $1.85 run. A
# good issue is about 15,000 output tokens, so 40,000 is ample and bounds a
# runaway at about $0.58.
FAST_MAX_OUTPUT_TOKENS = 40000

# NO ASSISTANT PREFILL. The previous code opened the reply with an assistant
# turn containing '{"' to force JSON. Claude 4.6+ and the 5-series reject that
# with 400 "This model does not support assistant message prefill", which is
# what killed every run from June 17 to August 17. The prompt asks for bare
# JSON and _robust_json_parse strips fences or a stray preamble.

# Per-call token ledger for metrics.jsonl / cost reporting.
TOKEN_LEDGER: list[dict] = []

# USD per million tokens. Update alongside FAST_MODEL / PRIMARY_MODEL.
MODEL_PRICING = {
    "claude-opus-5":     {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_read": 0.50},
    "claude-sonnet-5":   {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.20},
    "claude-opus-4-8":   {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_read": 0.50},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00, "cache_write": 3.75, "cache_read": 0.30},
}


def cost_of(entry: dict) -> float:
    p = MODEL_PRICING.get(entry.get("model", ""), {"input": 5.0, "output": 25.0,
                                                   "cache_write": 6.25, "cache_read": 0.5})
    return (entry.get("input", 0) * p["input"] + entry.get("output", 0) * p["output"]
            + entry.get("cache_write", 0) * p["cache_write"]
            + entry.get("cache_read", 0) * p["cache_read"]) / 1_000_000


def run_cost() -> float:
    return round(sum(cost_of(e) for e in TOKEN_LEDGER), 4)


# The SDK's HTTP backend changed under us: anthropic 1.x is built on httpx2,
# whose RemoteProtocolError is a different class from the httpx one. Catching
# the wrong module's names means the stream retry never fires. Resolve at
# import time and lean on anthropic's own APIConnectionError.
_http = httpx

_STREAM_ERRORS = (
    anthropic.APIConnectionError,
    getattr(_http, "HTTPError", Exception),
    getattr(_http, "StreamError", Exception),
)


def _stream_claude(client, messages: list, max_tokens: int = MAX_OUTPUT_TOKENS,
                   retries: int = 3, model: str | None = None) -> dict:
    """Stream a Claude call and return the parsed digest dict."""
    use_model = model or PRIMARY_MODEL
    model_label = use_model.split("-")[1] if "-" in use_model else use_model

    for attempt in range(retries):
        try:
            t0 = time.time()
            collected = []
            with client.messages.stream(
                model=use_model,
                max_tokens=max_tokens,
                thinking=_THINKING,
                output_config={"effort": _EFFORT},
                system=[{
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    # Frozen system prompt caches cleanly; everything volatile
                    # (date, articles, trackers) lives in the user prompt.
                    "cache_control": {"type": "ephemeral"},
                }],
                messages=messages,
            ) as stream:
                for text in stream.text_stream:
                    collected.append(text)
                response = stream.get_final_message()

            if response.stop_reason == "max_tokens":
                print(f"   ⚠ Response truncated ({response.usage.output_tokens} tokens)")
            if response.stop_reason == "refusal":
                detail = getattr(response, "stop_details", None)
                raise RuntimeError(
                    f"Claude declined the request (category: "
                    f"{getattr(detail, 'category', 'unknown')})")

            elapsed = time.time() - t0
            raw_text = "".join(collected)
            if not raw_text.strip():
                raise ValueError("Empty response from Claude API")

            cache_read = getattr(response.usage, 'cache_read_input_tokens', 0) or 0
            cache_create = getattr(response.usage, 'cache_creation_input_tokens', 0) or 0
            cache_info = ""
            if cache_read:
                cache_info = f" / {cache_read} cache-hit"
            elif cache_create:
                cache_info = f" / {cache_create} cache-write"
            entry = {
                "model": use_model,
                "input": response.usage.input_tokens,
                "output": response.usage.output_tokens,
                "cache_write": cache_create,
                "cache_read": cache_read,
                "seconds": round(elapsed),
            }
            TOKEN_LEDGER.append(entry)
            print(f"   ⏱ {model_label} call: {elapsed:.0f}s "
                  f"({response.usage.input_tokens} in / {response.usage.output_tokens} out"
                  f"{cache_info} / ${cost_of(entry):.3f})")

            return _robust_json_parse(raw_text)

        except _STREAM_ERRORS as e:
            if attempt < retries - 1:
                wait = 5 * (attempt + 1)
                print(f"   ⚠ Stream interrupted ({type(e).__name__}), retrying in {wait}s...")
                time.sleep(wait)
            else:
                raise
    raise RuntimeError("stream retries exhausted")


def _call_claude(client, user_prompt: str, max_tokens: int = MAX_OUTPUT_TOKENS,
                 model: str | None = None) -> dict:
    return _stream_claude(client, [{"role": "user", "content": user_prompt}],
                          max_tokens, model=model)


# ─────────────────────────────────────────────────────────────────────────────
# MAIN ENTRY
# ─────────────────────────────────────────────────────────────────────────────

def generate_digest(payload: dict, db_context: str = "") -> dict:
    """Call Claude and return structured digest JSON. Retries on failure and enforces content minimums."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Missing ANTHROPIC_API_KEY environment variable.")

    client = anthropic.Anthropic(api_key=api_key)
    date_str = datetime.now(ZoneInfo("America/New_York")).strftime("%A, %B %-d, %Y")
    user_prompt = build_user_prompt(payload, date_str, db_context=db_context)

    total_articles = len(corpus_articles(payload))
    shown = len(prompt_urls(payload))
    print(f"   {total_articles} articles collected, {shown} ranked into the prompt → Claude")

    MAX_ATTEMPTS = 4
    digest = None
    best_digest = None
    best_word_count = 0
    content_failures = []

    for attempt in range(MAX_ATTEMPTS):
        try:
            # One cheap retry after an unparseable reply before paying for the
            # stronger model: a malformed reply is usually a one-off, and the
            # stronger model costs about four times as much per issue.
            cheap = attempt == 0 or (attempt == 1 and digest is None)
            retry_model = FAST_MODEL if cheap else PRIMARY_MODEL

            if attempt == 0 or digest is None:
                digest = _call_claude(
                    client, user_prompt, model=retry_model,
                    max_tokens=FAST_MAX_OUTPUT_TOKENS if cheap else MAX_OUTPUT_TOKENS)
            else:
                word_deficit = max(0, wordcount.WORD_TARGET_LOW - _count_digest_words(digest))
                expansion_prompt = (
                    f"Your previous digest output failed content minimums:\n"
                    + "\n".join(f"  • {f}" for f in content_failures)
                    + f"\n\nYou are ~{word_deficit} words short of the "
                      f"{wordcount.WORD_TARGET_LOW:,}-word target.\n"
                    + "\nHere is your previous output:\n"
                    + json.dumps(digest, ensure_ascii=False)[:8000]
                    + "\n\nRevise and return a COMPLETE updated digest JSON that fixes ALL failures. "
                      "Add MORE items from the articles in BLOCK A and BLOCK B (the regional government "
                      "and press lists, India and Southeast Asia before a marginal Taiwan item) and from "
                      "BLOCK C for official_line. Do not inflate existing bodies, do not move an article "
                      "into a list its region and kind tags do not name, and do not invent an item to "
                      "fill a thin list: if the input has nothing more, say less. "
                      "Every URL must be copied from the input data. Return ONLY valid JSON."
                )
                # One copy of the previous output, inside the feedback where it
                # is labelled. The old code also echoed it as a truncated
                # assistant turn, handing the model malformed JSON as its own
                # prior message.
                messages = [
                    {"role": "user", "content": user_prompt},
                    {"role": "user", "content": expansion_prompt},
                ]
                digest = _stream_claude(client, messages, model=retry_model)

            # Preserve market data
            if payload.get("market_indicators") and not digest.get("market_indicators"):
                digest["market_indicators"] = payload["market_indicators"]

            # Track best across attempts
            word_count = _count_digest_words(digest)
            if word_count > best_word_count:
                best_digest = json.loads(json.dumps(digest))
                best_word_count = word_count

            content_failures = _check_content_minimums(digest)

            if content_failures and attempt < MAX_ATTEMPTS - 1:
                print(f"   ⚠ Attempt {attempt + 1}: ~{word_count} words "
                      f"({_shape(digest)}), retrying")
                time.sleep(2)
                continue

            if content_failures:
                if best_digest and best_word_count > word_count:
                    print(f"   ⚠ Using best attempt (~{best_word_count} words)")
                    digest = best_digest
                    word_count = best_word_count
                else:
                    print(f"   ⚠ All attempts below minimums (~{word_count} words)")
            else:
                print(f"   ✓ ~{word_count} words ({_shape(digest)})")

            return digest

        except anthropic.BadRequestError:
            # A 400 is a programming error (bad parameter, unsupported feature),
            # not a transient fault. Retrying it four times, as the old loop
            # did for two months of prefill 400s, only delays the failure.
            raise
        except (json.JSONDecodeError, ValueError) as e:
            # June 15-16: the reply came back unparseable and the run crashed
            # with no retry. A malformed reply is exactly what a second attempt
            # (on Opus) is for.
            digest = None
            if attempt < MAX_ATTEMPTS - 1:
                print(f"   ⚠ Unparseable reply ({str(e)[:700]}), retrying")
                time.sleep(2)
            elif best_digest:
                print("   ⚠ Final attempt unparseable — using best earlier attempt")
                return best_digest
            else:
                raise
        except _STREAM_ERRORS + (anthropic.APIStatusError,) as e:
            if attempt < MAX_ATTEMPTS - 1:
                wait = 5 * (attempt + 1)
                print(f"   ⚠ API error (retrying in {wait}s): {e}")
                time.sleep(wait)
            else:
                raise

    return digest or best_digest or {}


def regenerate_digest(payload: dict, previous_digest: dict, warnings: list[str],
                      attempt: int = 0, db_context: str = "") -> dict:
    """Re-generate with validator feedback.

    The first retry stays on FAST_MODEL; the second escalates to PRIMARY_MODEL.
    Most validation failures are a list under its minimum or items whose URL
    is not in the input, which the fast model fixes when told exactly what
    broke.
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Missing ANTHROPIC_API_KEY environment variable.")
    client = anthropic.Anthropic(api_key=api_key)
    date_str = datetime.now(ZoneInfo("America/New_York")).strftime("%A, %B %-d, %Y")
    user_prompt = build_user_prompt(payload, date_str, db_context=db_context)

    feedback = (
        "Your previous digest failed pre-send validation:\n"
        + "\n".join(f"  - {w}" for w in warnings)
        + "\n\nHere is your previous output:\n"
        + json.dumps(previous_digest, ensure_ascii=False)[:9000]
        + "\n\nReturn a COMPLETE corrected digest JSON that fixes every failure above.\n"
        "Reminders that are easy to break while fixing something else:\n"
        "- Section caps are hard limits in both directions; morning_memo is exactly 3.\n"
        "- Every url must be copied character-for-character from the input data; "
        "items with URLs not in the input are deleted before sending.\n"
        "- No url twice; no outlet more than twice in one press list.\n"
        "- Every item stays in the list its article's region and kind tags name; never fill a "
        "thin list with another region's articles, a wire, or anything not in the input.\n"
        "- Vernacular items keep lang and the verbatim original_headline.\n"
        "- Zero emojis. Quotes verbatim only. No generalizing about what a country's media thinks.\n"
        "Return ONLY valid JSON. Begin with { and end with }."
    )
    messages = [
        {"role": "user", "content": user_prompt},
        {"role": "user", "content": feedback},
    ]
    model = FAST_MODEL if attempt == 0 else PRIMARY_MODEL
    print(f"   ↻ Regenerating on {model} with {len(warnings)} validator finding(s)")
    return _stream_claude(client, messages, model=model)
