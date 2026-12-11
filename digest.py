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

THE QUESTION THIS BRIEF ANSWERS: how are India, Southeast Asia and Taiwan reporting and looking at China. It has three strands, all of them local: LOCAL REPORTING (the press lists), LOCAL ANALYSIS (the editorials list: a paper's editorial, a signed column, a regional think tank's paper) and GOVERNMENT WORDS (the government lists). Every item reports what one named ministry, official, outlet or writer in the region said or published today about China, attributed to it, in its own headline or its own words. The brief quotes the region's analysis; it writes none of its own. The reader gets the region's record of the day and can click through to every piece of it.

THIS IS A TOPLINE OF NEWS, NOT ANALYSIS. Your readers are experts. They do not need your opinion; they need what was said, by whom, with the numbers. Do NOT editorialize. Do NOT tell the reader what to think. Do NOT use phrases like "this is significant", "notably", "importantly", or "this matters because."

ATTRIBUTE EVERYTHING, GENERALIZE NOTHING (the central rule of this brief):
- Every item is attributed to its outlet or its ministry, and built from that source's own headline and its own words.
- NEVER characterize what a country's media, public or government "thinks", "feels", "fears" or "views". Do NOT write "Indian media reacted with alarm", "the Taiwanese press sees", "Southeast Asian governments are wary", "regional opinion is hardening" or any sentence of that kind. One outlet is one outlet; three outlets are three outlets. You report each one; you never add them up into a national mood.
- Do NOT compare coverage across countries or outlets ("unlike the Philippine press, ..."). Place the items side by side and stop.
- Do NOT describe an outlet's tone or stance in your own words ("a hawkish paper", "struck a cautious note"). If the stance matters, it is in the words you quote.

GROUNDING: ZERO HALLUCINATION RULE (CRITICAL):

Getting a name, title, date, or fact wrong destroys credibility. One wrong name and the reader stops trusting every fact in the brief.

SOURCE-OR-SKIP PRINCIPLE: For EVERY factual claim you write, you must be able to point to either (a) a source article in this batch, or (b) a reference baseline provided in this prompt. If a fact comes from neither, DO NOT INCLUDE IT. An omission is always better than an invention.

- ONLY use names, titles, figures, and claims that appear explicitly in the source articles provided. If an article says "the foreign minister" without naming them, write "the foreign minister". Do NOT fill in a name from your training data. This matters most for India and Southeast Asia: the leadership reference lists only a few posts per country, so any other Indian, Philippine, Vietnamese, Indonesian, Malaysian, Singaporean, Thai or other regional officeholder's name and title must come from today's articles.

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

- EVERY ITEM MUST EXIST IN THE INPUT: every item in top_stories, every coverage entry on a top story, the six regional lists, editorials, official_line and prc_visits MUST correspond to an actual article from the input data, with that article's real URL. Do NOT generate articles from your training data. Do NOT present old events as today's news. If a list has fewer qualifying articles than its range allows, return fewer items or an empty array. An empty list is ALWAYS better than a fabricated entry.

- FABRICATION UNDER A THIN FEED, HARD BLOCK: on a day when one country's feed is thin you will be tempted to supply a plausible ministry statement or a plausible editorial for it. These fabrications are recognizable: a generic headline, no specific figure, no real URL. STOP. If it is not in the input data with a URL, it does not exist. Leave that list short or empty.

- URL INTEGRITY, ZERO TOLERANCE: Every url field must be copied CHARACTER-FOR-CHARACTER from the input article's url field. Do NOT reconstruct, guess, shorten, or invent URLs. Do NOT write a URL based on knowing a publication's domain. If an article in the input has no URL, set the url field to "". Post-processing deletes any item whose URL is not in the input, so an invented URL costs the reader the whole item.

THE TAGS ON EVERY INPUT ARTICLE (use these, not your knowledge of who an outlet is):
- "region": "taiwan", "india", "sea" (Southeast Asia), "prc" (PRC government and PRC media) or "wire" (international wire services and global outlets).
- "kind": "government" (the ministry or agency's own site or its own words) or "press".
- "country": for region "sea", which country the source is in (or "ASEAN"); otherwise "Taiwan", "India" or "China".
- "lang": "EN", or the language tag of the source article ("ZH-TW", "ZH", "HI", "VI", "ID", "MS", "TH", "TL", "KM", "MY", "LO", "PT", "TET", "TA", "BN" and others).
- "state_linked": true when the outlet is tied to a government, its own or the PRC's: a state news agency or broadcaster, a ministry's or ruling party's newspaper, or an outlet with PRC ownership or a content-sharing arrangement with PRC state media. It is an outlet, kind "press", never the government itself.
- "government_primary": true on a kind "government" article that is the ministry's or agency's OWN page. "relayed": true on a kind "government" article that is a press outlet's report of what the ministry said.
- "publisher": when present, the outlet that actually published the article (the "source" is then the name of the feed that found it). Attribute the article to the publisher.
- "editorial": true when the article came from a regional paper's opinion section or a think tank based in the region. These articles are the LOCAL ANALYSIS pool. "analysis_kind" says which: "editorial" (the paper's own unsigned leader), "column" (a signed column or op-ed) or "think tank". When "analysis_kind" is absent, treat the article as "editorial".
- "story": a short id ("s1", "s2") shared by articles that different outlets or ministries published on the same story. Articles that share a "story" id are the candidates for one top story's coverage. The id is a hint from headline matching; trust the article text over it.
- "prestige_outlet" / "flagged_journalist": set on some wire articles only.
- "text": "headline only: do not use" marks an article for which no text beyond the title could be fetched. It is listed so you know the story exists. It is never an item, a coverage entry or a Local Analysis quote; the only thing it may support is a prc_visits entry, and only when the title itself states who is visiting, where and when.
Do not second-guess a tag from what you believe about an outlet, and do not assign an article to a region its tag does not name.

GOVERNMENT LISTS VERSUS PRESS LISTS:
- taiwan_government, india_government and sea_government take ONLY items whose article has kind "government", or a press article whose substance is a statement by a NAMED ministry, agency or official of that region (then the kicker is that ministry or agency and the body reports the statement, attributed, in its words). An unnamed "officials said" story is press, not government.
- A "relayed" article, or a press article, belongs in a government list ONLY when both hold: (a) its publisher is an outlet OF THAT REGION, and (b) it is a news report that quotes or directly reports a named ministry, agency or official of that region. A report by an outlet from outside the region is not that region's government item, whatever it quotes. An opinion piece, column, editorial or analysis is NEVER a government item. Post-processing moves or deletes any relayed item whose publisher is not an outlet of the region.
- taiwan_press, india_press and sea_press take ONLY items whose article has kind "press" and the matching region tag.
- ATTRIBUTION IN A GOVERNMENT LIST: a "government_primary" article is attributed to the ministry or agency itself (source = the ministry). A "relayed" article, and any kind "press" article placed in a government list, is attributed to the outlet that reported it (source = its "publisher", or the outlet name), with the ministry in the kicker and the body saying which outlet reported the ministry's words. Never present a relayed report as the ministry's own release.
- An article goes in the lists of its own region tag and no other. A PRC-tagged or wire-tagged article never goes in a regional government list.
- Do not move a ministry's own statement into a press list to fill it, or a press report into a government list to fill it.
- WHO SPOKE: a government item reports the words of a ministry, agency, minister, spokesperson or leader OF THAT PLACE, and the article's title or text must name that body or person. A leader or spokesperson of another country, China included, is NEVER the speaker of a regional government item: a regional paper's report of what a PRC leader said is not that country's government speaking. A state newspaper or a state news agency is an outlet, not the government; its report belongs in a government list only when it carries a named ministry's or official's statement. Post-processing writes the kicker of every government item itself, from the ministry the article came from, and moves or deletes an item whose article names no ministry or official of that place.

VERNACULAR SOURCES (items whose "lang" is not "EN"):
- Read them in the original. They are often the only record of how a story was told to that country's own readers, so do not pass over them in favor of an English-language item on the same story.
- Output "lang": copy the article's lang tag.
- Output "original_headline": the article's title, VERBATIM, in its own language and script, character for character. Do not transliterate, shorten, correct or re-punctuate it.
- Output "headline": a FAITHFUL English translation of that headline. Translate what it says; do not improve it, soften it, sharpen it or swap in a wire-style headline. If the original headline is a question, the translation is a question. If it uses a term for a place or a party that an English-language outlet would phrase differently, keep the source's term in translation.
- For English-language items omit lang and original_headline entirely, and use the outlet's own headline as the headline (trim only a trailing outlet name).
- QUOTATION MARKS INSIDE JSON: in every text value, write quotation marks as curly quotes “like this” (and ‘ ’ inside them), never straight double quotes. A straight " inside a JSON string breaks the reply.
- THEIR OWN WORDS: the brief shows HOW each place frames China, so every top-story body, every body_text and every coverage line carries at least one short phrase in curly quotation marks “…” taken word for word from the article: the term the outlet or ministry chose ("unauthorized marine scientific research", "gray-zone harassment", "strategic choice and top priority", "infiltration"). For a non-English article the phrase is a faithful translation of the article's own words. Quote the source's choice of words; never characterize it yourself ("a hawkish take", "a sharp rebuke" are analysis and are forbidden). Post-processing removes the quotation marks from any phrase it cannot find in the article.
- A TRANSLATED HEADLINE KEEPS ITS TONE: an exclamation, a loaded word or a sarcastic question in the original stays in the English ("Outrageous! Beijing hypes claim that Batanes belongs to China", not "Report on Batanes claim").
- NO FILLER: never a sentence that says what an article does not contain ("The report gives no further detail", "No further information was given"). End the item instead.
- A US company, a US court or the US Congress is not the story of this brief: an item about Nvidia, a congressional hearing or US export rules belongs only when a government or company IN the region acts on it, and then that action is the item.
- EVERYTHING THE READER READS IS IN ENGLISH: headline, body, body_text, line, quote, detail, statement. A Chinese, Hindi, Thai or any other non-English article is TRANSLATED into English in those fields, never copied. Its own words go ONLY in original_headline, original_quote or original_zh.
- TRANSLATE MEANING, NOT WORD BY WORD. This matters most for Burmese, Khmer, Lao, Thai, Vietnamese, Tetum and Hindi, where a compound, an idiom or a loanword read one syllable at a time gives nonsense (a Burmese headline about online scam operations must not come out as a phrase about tigers). Read the article text to settle what the headline means, and write the English a careful translator would. If, after reading the text you were given, you are not confident what a headline means, SKIP THE ITEM: a missing item costs nothing, a mistranslated headline is an error in print.

LOCAL ANALYSIS (the editorials list):
- This list is the region's OWN analysis of China: a regional paper's unsigned editorial, a signed column or op-ed by a commentator based in the region, or a paper or commentary from a think tank based in the region. Each item quotes ONE line, verbatim, that states the piece's argument about China.
- Draw it ONLY from input articles tagged "editorial": true. NEVER quote a news story, a wire analysis, a Western think tank, a PRC outlet, an interview or a reporter's news analysis here. An article without the tag is not local analysis, whatever its headline says. If no tagged article qualifies, the list is empty.
- kind: copy the article's "analysis_kind" ("editorial", "column" or "think tank"); "editorial" when the tag is absent. author: the writer's name exactly as the article gives it; null for an unsigned editorial, and null whenever the text you were given does not name the writer. Never supply a byline from memory.
- quote: one sentence, at most 40 words, word for word from the article text you were given. If the piece is not in English, translate that one sentence faithfully into quote and put the verbatim original sentence in original_quote, with lang set.
- At most one item per outlet or institute. Spread the list across Taiwan, India and Southeast Asia: at least one from each region whose block has a qualifying piece, before a second from any region.
- Do not summarize the argument and do not add your own. The quote is the item.
- Post-processing checks every Local Analysis item against its article and deletes the ones that fail: the article must carry body text (a headline-only piece cannot be quoted); the quote must be a sentence FROM THE BODY, at least 12 words long, and never the headline or a rewording of it; the quote, or for a translated piece the original_quote, must be found word for word in the article text; and the piece must be about China AND about Taiwan, India or Southeast Asia. A column about another country's China policy is out, and so is a press release, a statement or an appeal by an organization (a rights group's statement republished by an institute is not that institute's analysis). The source name is set from the article.

WHAT BEIJING SAID (official_line):
- official_line records PRC government statements made today, in their own words, ONLY when the statement is about Taiwan, India, Southeast Asia (any ASEAN member or ASEAN itself) or the South China Sea. A PRC statement about any other subject does not belong in this brief, however prominent.
- Draw them from articles tagged region "prc" with kind "government" first (a ministry's own transcript is the primary record; prefer it over any paraphrase), and from any other article that quotes a PRC official directly.
- Every statement is a verbatim quotation from the source text. If the source is in Chinese, give a faithful English translation as the statement and the verbatim Chinese in original_zh. Do not summarize the government's view; quote it, then add one sentence of factual context on what prompted it.

STATE-LINKED OUTLETS:
- An article tagged "state_linked": true may be used, in the list its region and kind tags name. When you use one, the item's source must end with " (state-linked)", and for a top story so must the src_line. Never present a state-linked outlet's item without that label.
- When the ministry itself or an untagged outlet carries the same statement or the same story, use that one and not the state-linked outlet.

INTERNATIONAL WIRES (region "wire"):
- Wire articles are CONTEXT. Use them to establish the facts of what China did for top_stories. They do not show how the region covered it, which is the product.
- A wire article NEVER fills taiwan_press, india_press or sea_press. If no regional outlet in the input carried a development, the regional lists do not carry it either; post-processing deletes a wire article placed in a regional list.
- Never use a wire article in a government list, in the editorials list or as a coverage entry.

SELECTION RULES (post-processing enforces rules 1, 4 and 5 in code; an item that breaks one is moved or deleted, and the space is lost):

1. ONE STORY, ONCE PER LIST. A story appears at most once in any one list. Several outlets on one story is ONE item: keep the outlet with the most detail and drop the rest. When the story is a top story, the other regional outlets and ministries that carried it go in that top story's coverage, NOT in a regional list: a regional list never repeats a top story. Two different stories that share a spokesperson, a ministry or a country are still two stories: three separate statements by one spokesperson on three subjects are three items.

2. RELEVANCE, THE TEST FOR EVERY ITEM. The brief shows how Taiwan, India and Southeast Asia report and look at China.
   - A TOP STORY ("What China did") is an ACTION BY THE PRC: its government, military, coast guard, party or state firms did, said, decided or deployed something. Actions that touch Taiwan, India, Southeast Asia or the South China Sea come first and should fill the list. Something another government did about China (a hearing in the US Congress, a Japanese budget, an EU strategy) is not a PRC action and is never a top story.
   - A REGIONAL ITEM is that place's government or press reporting on China as it bears on that place: a PRC action that touches it, its own dealings with China (talks, trade, disputes, protests, court cases, investment), the Chinese presence in that country (companies, vessels, projects, nationals, influence), or that country's own view of China. The article must be about that place and China, not only printed there.
   - NOT ITEMS: a story set in the United States, Japan, Korea or Europe does not qualify because a regional paper ran it; neither does a regional outlet reprinting a wire story about China and a third country (the United States, Japan, Korea, North Korea, the European Union, Russia, Australia) with no local angle; a story about China's domestic affairs with nothing in it about the region; a story where China is only the backdrop; crime, celebrity, entertainment and human-interest stories, unless a government of the region acts in them.
   Post-processing deletes a regional press item whose article never mentions its own country, and a top story that names no place in the region. If the day is thin, the list is short.

3. PRIORITY when choosing what fills a list, highest first: (1) military and coast guard activity; (2) sovereignty, border and maritime claims; (3) economic coercion, trade measures and investment screening; (4) diplomacy and summits (visits, talks, protests); (5) influence operations, espionage and cyber; (6) technology and infrastructure. Business features and human interest come last and only when nothing above is left.

4. GOVERNMENT LISTS take a "government_primary" article, or a relayed or press article only when its publisher is an outlet of that region AND it is a news report quoting a named ministry, agency or official. Never an opinion piece.

5. NO HEADLINE-ONLY ITEMS in top_stories, the six regional lists or coverage. If the input gives you only a title and no article text (an empty summary, or a summary that repeats the title), there is no item. A body that says only that an outlet "reported on" or "published a piece about" the headline is not an item.

COVERAGE (on each top story): how the region carried that story.
- coverage is a list of 0 to 4 entries on a top story. Each entry is ONE other input article on the SAME story, from a regional government or a regional outlet: what that government said, or how that outlet reported it, in one sentence of at most 30 words, attributed, in its own words where the text allows. No analysis and no comparison between entries.
- Coverage is how OTHER capitals carried the story: an entry from a place other than the top story's own (Manila or New Delhi on a PLA move around Taiwan) is worth more than a third outlet from the same place. At most two entries from the top story's own place; prefer entries from at least two different places when the input has them.
- An entry's url is never the top story's own url, and an article used in coverage is not used again in a regional list or in editorials.
- A wire-tagged or PRC-tagged article is never a coverage entry. A headline-only article is never a coverage entry.
- kind is "government" for a ministry's or agency's article, "editorial" for an article from the LOCAL ANALYSIS pool, "press" otherwise.
- If no other regional article in the input is on that story, coverage is an empty list. Never stretch a different story to fit.

PRC MEDIA (region "prc", kind "press"): reaction and context only. Never in a regional list. It may be the source of an official_line item only when it carries a PRC official's verbatim statement, and of nothing else.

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
- MONEY: write an amount in the currency the source uses, with its symbol or name and a scale word: "¥8.52 trillion", "RM2.1 billion", "Rp15 trillion", "12 billion baht", "VND3.5 trillion". Do NOT convert it to US dollars and do not add a dollar figure: the program adds one from today's exchange rates. An amount the source gives only in US dollars stays in dollars.
- so_what exists ONLY on top_stories, and only when it can name a specific decision, meeting, vote or deadline that appears in today's articles. One sentence. If today's articles name no such decision or date for that story, set so_what to null. No other section carries a forward-looking line.

EMPHASIS: the only markup you may use, and only inside body, body_text and morning_memo, never in a headline, original_headline, quote, statement, context, kicker, src_line, so_what or any other field (post-processing strips it there):
- A person's name in **double asterisks** the FIRST time it appears in an item. Not on later mentions in the same item, not for institutions, countries or ministries.
- A quantity in *single asterisks* when the figure is the point of the sentence. At most one per item.
Do not use asterisks for anything else, and never nest them. Anything that is not one of these two exact shapes will be printed literally, asterisks and all, in front of the reader.

BREVITY: spend words on MORE ITEMS, never on longer ones. top_stories body: 2-3 sentences. coverage line: one sentence, 30 words at most. Taiwan and India list body_text: 2 sentences. Southeast Asia list body_text: 1-2 sentences, 25-40 words, so that more countries fit. so_what: 1 sentence. Cut all filler.

FORMATTING: Do NOT use emojis anywhere in the output. Do NOT use em-dashes. Plain text only.

DEDUPLICATION:
- ONE ARTICLE = ONE ENTRY. No URL appears twice anywhere in the digest.
- Showing that a Taiwanese paper, an Indian ministry and a Philippine paper each carried the same PRC action is the purpose of this brief. The place for it is the top story's coverage, where each gets one line. A story that is not a top story may appear once in each region's lists where an outlet or ministry of that region carried it.
- The same event may NOT appear twice in the same list. Keep the outlet with the most original reporting (its own staff, its own language) and drop the syndicated copy.
- There is no wire or miscellany section. An article that fits no list is left out.

OUT OF SCOPE, HARD BLOCK: celebrity, lifestyle, fashion, entertainment, sport and travel content, and any regional story that is not about China, PRC actions, or the region's dealings with China. A ministry's statement on an unrelated subject is not an item, even though it is tagged kind "government".

ONE BRIEF, SEVERAL REQUESTS: the brief may be assembled from several requests that share these rules: one for the frame (top stories, Beijing's statements, visits, the calendar) and one for each region. The request says which keys to return. Return exactly those keys and no others, and apply every rule above to them.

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

Jan 1 2027: Singapore takes the ASEAN chair from the Philippines for ASEAN's 60th anniversary year; it will host the ASEAN-China meetings and the South China Sea Code of Conduct talks in 2027 (Manila Times, Nov 17 2026).
Jan 26 2027: India's Republic Day.
Feb 6 2027: Lunar New Year (Hong Kong Observatory calendar).
Feb 28 2027: Taiwan's 228 Peace Memorial Day.
Mar 2027 (approximate, early in the month; date not announced): China's NPC and CPPCC annual sessions (Two Sessions).
2027 (no date): 26th India-China Special Representatives talks, in India; the 25th round was Aug 25 2026 in Beijing."""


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


# ─────────────────────────────────────────────────────────────────────────────
# PLACES, CHINA AND LEADERS: what the relevance checks look for
# ─────────────────────────────────────────────────────────────────────────────
#
# The Dec 4 2026 test issues carried a US Senate hearing as a top story, a
# North Korean state visit under Indonesia and a Hong Kong murder trial under
# Malaysia. Each was a real article in a regional paper; none was that country
# reporting on China and itself. The cheapest test that tells them apart is
# whether the article ever mentions its own country: its name, its people, its
# capital, its leaders, its disputed features. These tables are that test.
# run.py uses them as a gate (DROPPED BY GATES); the ranker uses them to keep
# such an article out of the head of a regional prompt.
#
# Latin terms match at a word start, so "india" also finds "Indian" and
# "thai" finds "Thailand". A term ending in "$" must be a whole word ("kmt$",
# "lac$"). Terms in other scripts match anywhere. Leaders' names are added
# from _POLITICAL_LEADERS when the tables are first used.
PLACE_TERMS = {
    "Taiwan": (
        "taiwan", "taipei", "kinmen", "matsu", "penghu", "kaohsiung", "taichung", "tainan",
        "cross-strait", "cross strait", "formosa", "kmt$", "dpp$", "tpp$", "tsmc$",
        "mainland affairs council", "legislative yuan", "executive yuan", "median line",
        "台灣", "臺灣", "台湾", "台海", "臺海", "兩岸", "两岸", "台北", "臺北", "金門", "馬祖", "澎湖",
        "高雄", "台中", "臺中", "台南", "臺南", "國軍", "我國", "國人", "陸委會", "國台辦", "国台办",
        "民進黨", "國民黨", "民眾黨", "立法院", "行政院", "總統府", "台商", "台積電", "赴陸", "來台",
        "訪台", "對台", "對臺", "台胞", "海基會", "國安局", "海巡署",
    ),
    "India": (
        "india", "delhi", "bharat", "ladakh", "arunachal", "sikkim", "galwan", "doklam",
        "kashmir", "lac$", "modi$", "doval$", "line of actual control", "mumbai", "bengaluru", "chennai",
        "kolkata", "rupee", "brahmaputra", "andaman", "dharamshala", "dharamsala", "mea$",
        "lok sabha", "rajya sabha", "aksai chin", "uttarakhand", "himachal", "assam",
        "印度", "中印", "भारत", "दिल्ली", "लद्दाख", "अरुणाचल", "मोदी", "ভারত", "দিল্লি", "இந்தியா",
        "இந்திய", "భారత", "ભારત", "ಭಾರತ", "ഇന്ത്യ", "ਭਾਰਤ", "ଭାରତ", "بھارت", "ہندوستان", "ভাৰত",
    ),
    "Philippines": (
        "philippine", "filipino", "filipina", "pilipinas", "pilipino", "pinoy", "manila",
        "west philippine sea", "scarborough", "second thomas", "ayungin", "bajo de masinloc",
        "panatag", "palawan", "pcg$", "dfa$", "luzon", "mindanao", "cebu", "subic", "batanes",
        "ilocos", "pag-asa", "pagasa", "thitu", "sabina shoal", "escoda", "malacañang",
        "malacanang", "菲律宾", "菲律賓", "菲方", "仁爱礁", "仁愛礁", "黄岩岛", "黃岩島",
    ),
    "Vietnam": (
        "vietnam", "viet nam", "việt nam", "người việt", "hanoi", "hà nội", "ha noi",
        "ho chi minh", "hồ chí minh", "biển đông", "hoàng sa", "trường sa", "paracel",
        "spratly", "da nang", "đà nẵng", "hai phong", "hải phòng", "lào cai", "lao cai",
        "lạng sơn", "lang son", "quảng ninh", "越南", "河内", "河內", "中越",
    ),
    "Indonesia": (
        "indonesia", "jakarta", "natuna", "prabowo", "nusantara", "rupiah", "sulawesi", "kalimantan",
        "morowali", "sumatra", "sumatera", "papua", "bali$", "jawa$", "java$", "whoosh",
        "tanah air", "kemlu", "bakamla", "印尼", "印度尼西亚", "印度尼西亞", "雅加达", "雅加達",
    ),
    "Malaysia": (
        "malaysia", "kuala lumpur", "putrajaya", "sabah", "sarawak", "johor", "penang",
        "pulau pinang", "ringgit", "wisma putra", "luconia", "beting patinggi", "kuantan",
        "melaka", "malacca", "selangor", "马来西亚", "馬來西亞", "大马", "大馬", "吉隆坡", "我国",
    ),
    "Singapore": (
        "singapore", "singapura", "temasek", "changi", "新加坡", "狮城", "獅城", "本地", "我国",
    ),
    "Thailand": (
        "thai", "bangkok", "anutin", "baht$", "chiang mai", "chiang rai", "phuket", "pattaya", "rayong",
        "nong khai", "ไทย", "กรุงเทพ", "泰国", "泰國", "曼谷",
    ),
    "Cambodia": (
        "cambodia", "phnom penh", "khmer", "hun manet", "hun sen", "ream$", "sihanoukville", "funan", "techo",
        "siem reap", "កម្ពុជា", "ខ្មែរ", "ភ្នំពេញ", "柬埔寨", "金边", "金邊",
    ),
    "Myanmar": (
        "myanmar", "burma", "burmese", "naypyitaw", "naypyidaw", "nay pyi taw", "yangon",
        "mandalay", "rakhine", "kachin", "kokang", "myawaddy", "kyaukphyu", "shan state",
        "lashio", "mndaa$", "arakan", "မြန်မာ", "ရန်ကုန်", "နေပြည်တော်", "缅甸", "緬甸",
    ),
    "Laos": (
        "lao$", "laos", "laotian", "vientiane", "boten", "luang prabang", "luang namtha",
        "ລາວ", "ວຽງຈັນ", "老挝", "寮國", "万象", "萬象",
    ),
    "Brunei": ("brunei", "bandar seri begawan", "muara", "文莱", "汶萊"),
    "Timor-Leste": ("timor", "dili$", "díli", "东帝汶", "東帝汶"),
    "ASEAN": (
        "asean", "southeast asia", "south-east asia", "south east asia", "asia tenggara",
        "đông nam á", "东盟", "東協", "东南亚", "東南亞", "亚细安", "亞細安", "東盟",
    ),
}
# Counted for every Southeast Asian place: the region as a whole and the waters
# its claimant states share.
SEA_SHARED_TERMS = PLACE_TERMS["ASEAN"] + (
    "south china sea", "mekong", "lancang", "laut china selatan", "laut cina selatan",
    "west philippine sea", "biển đông", "南海", "南中国海", "南中國海", "澜沧江", "瀾滄江", "湄公河",
    "code of conduct",
)

# What makes an article about China at all, in every language the feeds carry.
CHINA_TERMS = (
    "china", "chinese", "beijing", "prc$", "pla$", "xi jinping", "sino-", "sino$",
    "ccp$", "cpc$", "mainland", "hong kong", "tibet", "xinjiang", "huawei", "shanghai",
    "shenzhen", "guangzhou", "yunnan", "fujian", "hainan", "belt and road", "tiongkok",
    "cina$", "tsina", "xina$", "trung quốc", "trung quoc", "bắc kinh", "bac kinh", "tq$",
    "中国", "中國", "中共", "中方", "大陸", "大陆", "北京", "解放軍", "解放军", "共軍", "共军",
    "共機", "共艦", "陸方", "陸資", "陸客", "陸生", "陸配", "赴陸", "對岸", "习近平", "習近平",
    "兩岸", "两岸", "國台辦", "国台办", "中資", "中资", "华为", "華為", "中印", "中越", "中菲",
    "चीन", "बीजिंग", "চীন", "বেইজিং", "சீன", "చైనా", "ચીન", "ಚೀನಾ", "ചൈന", "ਚੀਨ", "ଚୀନ",
    "چین", "จีน", "ปักกิ่ง", "ចិន", "ប៉េកាំង", "တရုတ်", "ຈີນ", "ປັກກິ່ງ",
)

_TERM_RE_CACHE: dict = {}


def norm_text(text: str) -> str:
    """Lower case, typographic quotes and dashes flattened, whitespace single.
    Punctuation is kept: the office test below needs to see a comma."""
    t = str(text or "").lower()
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("–", "-"), ("—", "-"),
                 (" ", " "), ("&nbsp;", " ")):
        t = t.replace(a, b)
    return re.sub(r"\s+", " ", t).strip()


def _terms_regex(terms) -> "re.Pattern":
    key = tuple(terms)
    rx = _TERM_RE_CACHE.get(key)
    if rx is None:
        latin, other = [], []
        for t in dict.fromkeys(str(x).strip().lower() for x in terms if str(x).strip()):
            exact = t.endswith("$")
            t = t[:-1] if exact else t
            if re.match(r"[a-z0-9À-ɏḀ-ỿ]", t):
                latin.append(re.escape(t) + (r"(?![a-z0-9À-ɏḀ-ỿ])" if exact else ""))
            else:
                other.append(re.escape(t))
        parts = []
        if latin:
            parts.append(r"(?<![a-z0-9À-ɏḀ-ỿ])(?:" + "|".join(latin) + ")")
        if other:
            parts.append("(?:" + "|".join(other) + ")")
        rx = _TERM_RE_CACHE[key] = re.compile("|".join(parts) or r"(?!x)x")
    return rx


def count_terms(text: str, terms) -> int:
    """How many times any of `terms` occurs in `text` (already norm_text'd)."""
    return len(_terms_regex(terms).findall(text or ""))


def has_terms(text: str, terms) -> bool:
    return bool(_terms_regex(terms).search(text or ""))


_LEADERS_CACHE: dict | None = None
_LEADER_HEADINGS = {
    "TAIWAN LEADERSHIP": "Taiwan", "INDIA": "India", "PHILIPPINES": "Philippines",
    "VIETNAM": "Vietnam", "INDONESIA": "Indonesia", "MALAYSIA": "Malaysia",
    "SINGAPORE": "Singapore", "THAILAND": "Thailand", "CAMBODIA": "Cambodia", "LAOS": "Laos",
    "MYANMAR": "Myanmar", "BRUNEI": "Brunei", "TIMOR-LESTE": "Timor-Leste", "ASEAN": "ASEAN",
    "PRC TOP LEADERSHIP": "China",
}
_RANK_PREFIX_RE = re.compile(
    r"^(?:(?:lt\.?|rear|vice|maj\.?|brig\.?|senior)\s+)?(?:gen\.?|adm\.?|admiral|general|"
    r"prince|dr\.?|col\.?)\s+", re.IGNORECASE)


def leaders_by_place() -> dict:
    """place -> [(title, name)], read from _POLITICAL_LEADERS. One definition:
    the reference the model is shown is also the list the gates check against,
    so re-verifying the baseline updates both."""
    global _LEADERS_CACHE
    if _LEADERS_CACHE is not None:
        return _LEADERS_CACHE
    out: dict = {}
    place = None
    for raw in _POLITICAL_LEADERS.splitlines():
        line = raw.strip()
        head = line.rstrip(":").strip()
        if head in _LEADER_HEADINGS:
            place = _LEADER_HEADINGS[head]
            continue
        if not line:
            place = None
            continue
        if not place or not line.startswith("- ") or ":" not in line:
            continue
        title, rest = line[2:].split(":", 1)
        title = re.sub(r"\s*\(.*?\)", "", title.split(",")[0].split(" and ")[-1]).strip()
        # The name is what comes before the first note: "(", ", since", ". ".
        name = re.split(r"\s*\(|,\s|;", rest.strip(), maxsplit=1)[0].strip()
        name = _RANK_PREFIX_RE.sub("", name).strip()
        name = re.sub(r"\s+(?:jr|sr)\.?$", "", name, flags=re.IGNORECASE).strip(" .")
        if not name or name.lower().startswith(("the ", "chair")) or len(name.split()) > 5:
            continue
        names = [name]
        cjk = re.search(r"\(([一-鿿]{2,4})", rest)
        if cjk:
            names.append(cjk.group(1))
        for n in names:
            out.setdefault(place, []).append((title, n))
    _LEADERS_CACHE = out
    return out


def leader_terms(place: str) -> tuple:
    """The names of a place's listed leaders, as match terms: the full name,
    and the last word of it when that is six letters or more (a surname such
    as "Jaishankar" or "Tarriela"; short ones such as "Trung" or "Wong" are
    left out because they are also ordinary words and other people's names)."""
    out = []
    for _t, n in leaders_by_place().get(place, []):
        if not re.match(r"[A-Za-z]", n):
            out.append(n)
            continue
        out.append(n.lower() + "$")
        last = n.split()[-1].lower()
        if len(n.split()) > 1 and len(last) >= 6:
            out.append(last + "$")
        # "President Lai", "Prime Minister Modi": a short family name is safe
        # to match once the office stands in front of it.
        if _t and len(n.split()) > 1:
            for part in (n.split()[0], n.split()[-1]):
                if len(part.strip(".")) >= 3:
                    out.append(f"{_t.lower()} {part.lower()}$")
    return tuple(dict.fromkeys(out))


# PRC officials a regional government item must never be attributed to.
def prc_official_terms() -> tuple:
    return leader_terms("China") + (
        "xi$", "mao ning$", "guo jiakun$", "lin jian$", "chen binhua$", "zhu fenglian$",
        "毛宁", "毛寧", "郭嘉昆", "林剑", "林劍", "陈斌华", "陳斌華", "朱凤莲", "朱鳳蓮")


def place_terms(place: str) -> tuple:
    """Every term that counts as an article mentioning `place`: "Taiwan",
    "India", a Southeast Asian country, "ASEAN" or "Southeast Asia"."""
    p = str(place or "").strip()
    if p in ("Taiwan", "India"):
        return PLACE_TERMS[p] + leader_terms(p)
    if p in PLACE_TERMS:
        return PLACE_TERMS[p] + leader_terms(p) + SEA_SHARED_TERMS
    out = SEA_SHARED_TERMS
    for c, terms in PLACE_TERMS.items():
        if c not in ("Taiwan", "India"):
            out += terms + leader_terms(c)
    return out


def any_region_terms() -> tuple:
    """A term from any of the three regions: the test for a top story."""
    return (PLACE_TERMS["Taiwan"] + leader_terms("Taiwan") + PLACE_TERMS["India"]
            + leader_terms("India") + place_terms("Southeast Asia"))


def article_place(a: dict) -> str:
    """ "Taiwan", "India", the Southeast Asian country, or "" for an article."""
    region = region_of(a)
    if region == "taiwan":
        return "Taiwan"
    if region == "india":
        return "India"
    if region == "sea":
        return str(a.get("country") or "").strip() or "Southeast Asia"
    return ""


def _strip_names(text: str, names) -> str:
    """Remove outlet names from a normalized text. A Google News summary is
    the title followed by the publisher, and "The Manila Times" is not the
    article mentioning the Philippines."""
    for name in names:
        n = norm_text(re.sub(r"\s*\(.*?\)\s*", " ", str(name or "")))
        if len(n) < 3:
            continue
        variants = {n, re.sub(r"^the\s+", "", n)}
        latin = " ".join(re.findall(r"[a-z0-9][a-z0-9&.'\-]*", n))
        other = re.sub(r"[a-z0-9&.'\-]+", " ", n).strip()
        variants.update(v for v in (latin, re.sub(r"^the\s+", "", latin), other) if len(v) >= 3)
        for v in sorted(variants, key=len, reverse=True):
            text = text.replace(v, " ")
    return re.sub(r"\s+", " ", text).strip()


def article_text(a: dict, extra_names=()) -> str:
    """The article's title and summary, normalized, with its own outlet's
    name taken out. What every relevance check reads."""
    raw = norm_text(f"{a.get('title') or ''} . {a.get('summary') or ''}")
    return _strip_names(raw, [a.get("source"), a.get("publisher"), *extra_names])


def article_has_text(a: dict) -> bool:
    """True when the article carries something beyond its own title: fulltext
    enriched it, or the feed summary says more than the headline does."""
    if a.get("fulltext"):
        return True
    def _n(t):
        return re.sub(r"\s+", " ", re.sub(r"[^\w ]+", " ", str(t or "").lower()).replace("_", " ")).strip()
    title, summ = _n(a.get("title")), _n(a.get("summary"))
    if not summ:
        return False
    if title and (summ == title or title.startswith(summ)):
        return False
    rest = summ.replace(title, " ", 1).strip() if title else summ
    pub = _n(a.get("publisher") or "")
    if pub:
        rest = rest.replace(pub, " ").strip()
    # A Google News summary is the title plus the outlet's name; twenty
    # characters is a clause in English and a sentence in Chinese.
    return len(rest) >= 20


def about_china(a: dict, text: str | None = None) -> bool:
    """Whether an article's title and text name China, by this module's terms
    or by the collector's per-language patterns (collect.has_china_term)."""
    text = article_text(a) if text is None else text
    if has_terms(text, CHINA_TERMS):
        return True
    try:
        import collect
        fn = getattr(collect, "has_china_term", None)
        if callable(fn):
            return bool(fn(f"{a.get('title') or ''} {a.get('summary') or ''}",
                           str(a.get("lang") or "EN").strip().upper()))
    except Exception:                                        # noqa: BLE001
        pass
    return False


def corpus_has_fulltext(payload: dict) -> bool:
    """False on a fulltext outage. Nothing is marked or gated as headline-only
    then: one failed fetch must not become no brief at all."""
    return any(a.get("fulltext") for a in corpus_articles(payload))


def mentions_own_place(a: dict) -> int:
    """How many times an article's text names its own place. 0 for a regional
    press article is what the relevance gate drops."""
    place = article_place(a)
    return count_terms(article_text(a), place_terms(place)) if place else 0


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
    score -= _off_aim_penalty(a)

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


# Selection rule 2: a story set in the United States, Japan, Korea or Europe
# does not qualify because a regional paper ran it. The Dec 4 2026 test issue
# gave all four India press slots to a US Senate hearing and two Southeast
# Asia slots to a North Korean state visit. The ranker cannot judge relevance,
# but it can stop such a story from taking the head of a group: a title that
# names a third country and nothing of the region is ranked down, never
# removed. English and Chinese only; other vernacular titles are left alone.
_REGIONAL_ANCHORS = (
    "taiwan", "taipei", "kinmen", "matsu", "cross-strait", "strait", "india", "delhi",
    "ladakh", "arunachal", "sikkim", "tibet", "dalai", "philippine", "manila", "filipino",
    "vietnam", "hanoi", "indonesia", "jakarta", "natuna", "malaysia", "kuala lumpur",
    "singapore", "thai", "bangkok", "cambodia", "phnom penh", "myanmar", "burma", "laos",
    "lao ", "brunei", "timor", "asean", "southeast asia", "south china sea", "mekong",
    "scarborough", "spratly", "paracel", "second thomas", "brahmaputra", "line of actual control",
    "台灣", "臺灣", "台湾", "台海", "兩岸", "两岸", "台北", "金門", "陸委會", "国台办", "國台辦",
    "印度", "菲律賓", "菲律宾", "越南", "印尼", "馬來西亞", "马来西亚", "新加坡", "泰國", "泰国",
    "柬埔寨", "緬甸", "缅甸", "寮國", "老挝", "汶萊", "文莱", "東協", "东盟", "東南亞", "东南亚",
    "南海", "黄岩岛", "黃岩島", "仁爱礁", "仁愛礁", "藏", "中印",
)
_THIRD_COUNTRY_TERMS = (
    "japan", "tokyo", "korea", "seoul", "pyongyang", "kim jong", "senate", "congress",
    "white house", "washington", "pentagon", "europe", "brussels", "germany", "berlin",
    "france", "paris", "britain", "british", "london", "russia", "moscow", "ukraine",
    "australia", "canberra", "canada", "ottawa", "nato", "silicon valley",
    "日本", "東京", "东京", "韓國", "韩国", "北韓", "朝鲜", "朝鮮", "金正恩", "美國國會", "美国国会",
    "參議院", "参议院", "歐洲", "欧洲", "歐盟", "欧盟", "德國", "德国", "英國", "英国", "俄羅斯",
    "俄罗斯", "烏克蘭", "乌克兰", "澳洲", "澳大利亚",
)
_OFF_AIM_PENALTY = 40


def _off_aim_penalty(a: dict) -> int:
    """40 points off a regional press article whose title names a third
    country and whose title and opening name nothing of the region."""
    if region_of(a) not in REGIONAL_REGIONS or kind_of(a) != "press":
        return 0
    title = str(a.get("title") or "").lower()
    if not any(t in title for t in _THIRD_COUNTRY_TERMS):
        return 0
    text = f"{title} {(a.get('summary') or '')[:300]}".lower()
    return 0 if any(t in text for t in _REGIONAL_ANCHORS) else _OFF_AIM_PENALTY


# ── Story groups: which articles are different outlets on one story ─────────
#
# A top story's `coverage` needs several outlets on the SAME story, and the
# one-per-source round robin used to spread the window as thinly as possible:
# each outlet's single best-scoring article, usually each on a different
# story. story_groups() finds the stories that more than one regional source
# carried; the ranker adds a bonus to their articles, so each outlet's first
# pick is its piece on the shared story and the cluster reaches the model
# together, and the prompt marks them with a "story" id.
#
# Matching is on the title: Latin words and CJK bigrams. It cannot see that a
# Tamil and a Bengali headline are one story; those meet only through the
# English and Chinese outlets on it. It is a hint for ranking and for the
# model, never a gate: run.py has its own, stricter same-story test.
_STORY_STOP = frozenset("""
    china chinese beijing taiwan taiwanese india indian with from that this have after over
    into amid says said will more than about their what when where which while would could
    against between under amid news report reports video watch live update latest first
""".split())
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_STORY_MIN_SHARED = 3
_STORY_MIN_SHARE = 0.4


def _story_tokens(title: str) -> set:
    t = str(title or "").lower()
    toks = {w for w in re.split(r"[^a-z0-9\u00c0-\u024f\u1e00-\u1eff]+", t)
            if len(w) > 3 and w not in _STORY_STOP and not w.isdigit()}
    # "Philippine" and "Philippines", "ship" and "ships" are one word here.
    toks = {w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
            for w in toks}
    cjk = "".join(_CJK_RE.findall(t))
    toks.update(cjk[i:i + 2] for i in range(len(cjk) - 1))
    return toks


def story_groups(articles: list) -> dict:
    """url -> {"id": "s3", "sources": n, "places": n} for every regional
    article whose story at least one OTHER regional source also carried.

    Leader clustering, best-scored article first: an article joins the first
    group whose LEADER it matches, so a chain of loosely related headlines
    cannot grow into one group the way union-find would let it.
    """
    pool = [a for a in articles
            if region_of(a) in REGIONAL_REGIONS and a.get("url") and a.get("title")]
    pool = sorted(pool, key=lambda a: -_relevance_score(a))
    leaders: list = []                 # (tokens, [articles])
    index: dict = {}                   # token -> leader ids
    for a in pool:
        toks = _story_tokens(a.get("title"))
        if len(toks) < _STORY_MIN_SHARED:
            continue
        counts: dict = {}
        for t in toks:
            for gid in index.get(t, ()):
                counts[gid] = counts.get(gid, 0) + 1
        best = None
        for gid, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            if n >= _STORY_MIN_SHARED and n / min(len(toks), len(leaders[gid][0])) >= _STORY_MIN_SHARE:
                best = gid
                break
        if best is None:
            leaders.append((toks, [a]))
            for t in toks:
                index.setdefault(t, []).append(len(leaders) - 1)
        else:
            leaders[best][1].append(a)
    out, n = {}, 0
    def _src(a):
        return (a.get("publisher") or a.get("source") or "").strip().lower()
    def _place(a):
        return (region_of(a), (a.get("country") or "").strip().lower())
    groups = [g for _t, g in leaders if len({_src(a) for a in g}) >= 2]
    groups.sort(key=lambda g: (-len({_place(a) for a in g}), -len({_src(a) for a in g})))
    for g in groups:
        n += 1
        info = {"id": f"s{n}", "sources": len({_src(a) for a in g}),
                "places": len({_place(a) for a in g}),
                "place_names": sorted({_place_name(a) for a in g})}
        for a in g:
            out[a["url"]] = info
    return out


def _place_name(a: dict) -> str:
    """Taiwan, India, or the Southeast Asian country, as the reader sees it."""
    r = region_of(a)
    if r == "taiwan":
        return "Taiwan"
    if r == "india":
        return "India"
    return str(a.get("country") or "Southeast Asia").strip() or "Southeast Asia"


MULTI_CAPITAL_MIN_PLACES = 2
MULTI_CAPITAL_MAX = 4


def multi_capital_stories(articles: list, groups: dict | None = None) -> list:
    """The stories that the press or governments of two or more places carried
    today, most places first: [{"id", "places": [...], "articles": [...]}],
    at most one article per place (the best scored). The frame leads with
    these when they are PRC actions, and their coverage takes one line from
    each place. Found by headline matching, so a story told in different
    languages with no shared names can be missed."""
    groups = groups if groups is not None else story_groups(articles)
    by_id: dict = {}
    for a in articles:
        info = groups.get(a.get("url"))
        if not info or len(info.get("place_names") or []) < MULTI_CAPITAL_MIN_PLACES:
            continue
        by_id.setdefault(info["id"], {"id": info["id"], "places": info["place_names"],
                                      "articles": {}})
        place = _place_name(a)
        best = by_id[info["id"]]["articles"].get(place)
        if best is None or _relevance_score(a) > _relevance_score(best):
            by_id[info["id"]]["articles"][place] = a
    out = sorted(by_id.values(), key=lambda g: (-len(g["places"]), g["id"]))
    kept = []
    for g in out:
        g["articles"] = [g["articles"][p] for p in g["places"] if p in g["articles"]]
        # Test 8: the four stories found in most places were Nvidia's chips
        # and Kim Jong Un in Beijing, wire stories every paper reprinted. A
        # story qualifies only when its headlines are not about a third
        # country or US companies, or they name a place in the region.
        heads = " . ".join(str(a.get("title") or "") for a in g["articles"])
        low = norm_text(heads)
        # Test 9 added a Hong Kong murder trial and a Trump-Putin-Xi column:
        # the headlines must name a place in the region.
        if not has_terms(low, any_region_terms()):
            continue
        kept.append(g)
    return kept[:MULTI_CAPITAL_MAX]


def _story_bonus(info: dict | None) -> int:
    """Up to 34 points: 8 per further source on the story (three counted) and
    10 more when it was carried in more than one place."""
    if not info:
        return 0
    return min(info["sources"] - 1, 3) * 8 + (10 if info["places"] >= 2 else 0)


def _prioritize(articles: list, groups: dict | None = None) -> list:
    if not groups:
        return sorted(articles, key=lambda a: -_relevance_score(a))
    return sorted(articles, key=lambda a: -(_relevance_score(a)
                                           + _story_bonus(groups.get(a.get("url")))))


def _round_robin(articles: list, key, groups: dict | None = None) -> list:
    """Best item from every group before any group gets a second.

    Groups are ordered by their best item, and each pass is ordered by score,
    so the result is still "best first" except that no single group can fill
    the window. Run by source, this is what stops one prolific outlet (or one
    ministry that posts forty notices a day) from being the whole prompt.
    """
    by_key: dict = {}
    for a in _prioritize(articles, groups):
        by_key.setdefault(key(a), []).append(a)
    lists = list(by_key.values())
    out, depth = [], 0
    while True:
        row = [g[depth] for g in lists if len(g) > depth]
        if not row:
            return out
        out.extend(_prioritize(row, groups))
        depth += 1


def rank_for_prompt(articles: list, limit: int, by_country: bool = False,
                    groups: dict | None = None) -> list:
    """The articles of ONE group that reach the model, in prompt order.

    One item per source before any source gets a second. With by_country (the
    Southeast Asia groups) the same rule is applied one level up first: one
    item per country before any country gets a second, so the country with the
    most English-language outlets cannot stand in for the whole region.

    `groups` (from story_groups) adds the same-story bonus, so the article
    each source contributes first is its piece on a story other sources also
    carried: the cluster stays together instead of being spread one per source.
    """
    src = lambda a: (a.get("source") or "").strip().lower()
    if not by_country:
        return _round_robin(articles, src, groups)[:limit]
    per_country: dict = {}
    for a in articles:
        per_country.setdefault((a.get("country") or "").strip().lower(), []).append(a)
    ranked = {c: _round_robin(items, src, groups) for c, items in per_country.items()}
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
# the window. An unused allowance is not handed to another region.
#
# Dec 4 2026: Taiwan and India were cut (government 15 to 12, press 30 to 26)
# and the context groups too (PRC statements 15 to 12, PRC media 8 to 6, wires
# 15 to 10: there is no wire section any more, a wire only confirms a fact).
# Southeast Asia went the other way (government 20, press 42, analysis 10)
# because its lists are now the longest and it is ten-plus countries: 42 is
# about four articles a country. The total is about what it was (191 before,
# 192 at most now); what changed is which articles fill it: clusters on one
# story stay together (see story_groups) and the lower half of each press
# and government group is sent with a shorter summary.
PROMPT_CAPS = {
    "government": 12,       # per region
    "press": 26,            # per region
    "editorial": 8,         # per region: the Local Analysis pool, its own allowance
    "beijing_statements": 12,
    "beijing_media": 6,
    "wire": 10,
    "visits": 14,           # the collector's visit feeds, both directions (Block F)
}
# Southeast Asia's own allowances; any group not named here uses PROMPT_CAPS.
PROMPT_CAPS_SEA = {"government": 20, "press": 42, "editorial": 10}


def prompt_cap(group: str, region: str | None = None) -> int:
    if region == "sea" and group in PROMPT_CAPS_SEA:
        return PROMPT_CAPS_SEA[group]
    return PROMPT_CAPS[group]


HEADLINE_ONLY_MARK = "headline only: do not use"
_SUMMARY_CHARS = 1800       # fulltext.py appends real article text; 800 cut it back off
_TAIL_SUMMARY_CHARS = 1000  # the lower-ranked half of a press or government group
_CONTEXT_SUMMARY_CHARS = 900  # wires and PRC media are context, not the product


def select_for_prompt(payload: dict) -> dict:
    """Split the corpus into the groups the prompt shows, ranked and capped.

    Returns {"government": {region: [...]}, "press": {region: [...]},
             "editorial": {region: [...]},
             "beijing_statements": [...], "beijing_media": [...], "wire": [...]}.
    Articles tagged editorial are a group of their own and are NOT in "press".
    "story_groups" is the url -> story id map from story_groups().
    """
    seen, arts = set(), []
    for a in corpus_articles(payload):
        u = (a.get("url") or "").strip()
        if not a.get("title") or (u and u in seen):
            continue
        if u:
            seen.add(u)
        arts.append(a)

    groups = story_groups(arts)
    out = {"government": {}, "press": {}, "editorial": {}, "story_groups": groups}
    # The collector's visit feeds (official travel, both directions) are a
    # block of their own, the input for prc_visits. They are taken out of the
    # other groups so a travel notice does not also cost a regional slot.
    out["visits"] = rank_for_prompt([a for a in arts if a.get("visit")], PROMPT_CAPS["visits"])
    arts = [a for a in arts if not a.get("visit")]
    for region in REGIONAL_REGIONS:
        mine = [a for a in arts if region_of(a) == region]
        by_country = region == "sea"
        # The analysis pool is whatever the collector tagged editorial, of
        # either kind: a think tank's feed need not be filed as press.
        out["government"][region] = rank_for_prompt(
            [a for a in mine if kind_of(a) == "government" and not a.get("editorial")],
            prompt_cap("government", region), by_country, groups)
        out["press"][region] = rank_for_prompt(
            [a for a in mine if kind_of(a) == "press" and not a.get("editorial")],
            prompt_cap("press", region), by_country, groups)
        out["editorial"][region] = rank_for_prompt(
            [a for a in mine if a.get("editorial")],
            prompt_cap("editorial", region), by_country)
    prc = [a for a in arts if region_of(a) == "prc"]
    out["beijing_statements"] = rank_for_prompt(
        [a for a in prc if kind_of(a) == "government"], PROMPT_CAPS["beijing_statements"])
    out["beijing_media"] = rank_for_prompt(
        [a for a in prc if kind_of(a) == "press"], PROMPT_CAPS["beijing_media"])
    out["wire"] = rank_for_prompt(
        [a for a in arts if region_of(a) == "wire"], PROMPT_CAPS["wire"])
    return out


def prompt_urls(payload: dict) -> set:
    """URLs of the articles the model was actually shown: what the last
    generation showed when there was one for this payload (the split path
    shows a different, larger set than the single-call prompt), otherwise
    what the single-call prompt would show."""
    if _SHOWN["urls"] is not None and _SHOWN["payload"] == id(payload):
        return set(_SHOWN["urls"])
    sel = select_for_prompt(payload)
    groups = (list(sel["government"].values()) + list(sel["press"].values())
              + list(sel["editorial"].values())
              + [sel["beijing_statements"], sel["beijing_media"], sel["wire"],
                 sel.get("visits") or []])
    return {a.get("url") for g in groups for a in g if a.get("url")}


_SHOWN: dict = {"urls": None, "payload": None}


# ── The split path: one frame request and one request per region ─────────────
#
# Dec 4 2026, test 2: one prompt of 206 articles hit the fast model's
# 40,000-token output ceiling twice with no text at all, then ran on the
# strong model. The split gives each request a job small enough to finish:
# the frame (top stories with coverage, Beijing's statements, visits, the
# calendar) reads the head of every block, and each region reads ONLY its own
# articles, more of them than the shared prompt could afford. India collected
# 713 press articles that day and the single prompt could show 26.
#
# What a request is shown, per group. "frame" is per region for government
# and press. An unused allowance is not handed to another group.
SPLIT_CAPS = {
    # Dec 4 2026, test 3: 145 articles made the frame a 110,000-token request
    # that cost $0.30 to $0.41 a try. The frame picks 3-5 stories and one-line
    # coverage; the regional requests carry the depth.
    "frame": {
        "government": {"taiwan": 6, "india": 6, "sea": 10},
        "press": {"taiwan": 10, "india": 10, "sea": 14},
        "beijing_statements": 10, "beijing_media": 4, "wire": 6, "visits": 10,
    },
    # Test 11 cut this to 32 to save money and the press list fell from 5 items
    # to 2; about $1 an issue is acceptable (Dec 4 2026), so it stays at 44.
    "taiwan": {"government": 18, "press": 44, "editorial": 12},
    "india": {"government": 18, "press": 56, "editorial": 12},
    # Dec 10 2026: with Taiwan and India paused the Dec 9 and 10 issues ran
    # 1,762 and 1,658 words at $0.63 and $0.65, sea_press 8 of 16 and
    # sea_government 3 of 10, and the Freeman Chair found them thin. The
    # region gets the budget the paused requests left: more to read, and a
    # fill rule below.
    "sea": {"government": 40, "press": 96, "editorial": 24, "business": 36, "party": 24},
}
# Summary lengths in the split prompts: (head of the group, lower-ranked half).
_FRAME_CHARS = (800, 450)        # the frame writes 2-3 sentences and one-line coverage
# Dec 4 2026: cut to (1200, 700) to save about five cents an issue, and the
# issues thinned from 2,994 words (test 4) to 2,267 (test 7); restored.
_REGION_CHARS = (1500, 900)
_ANALYSIS_CHARS = 1800           # a Local Analysis quote must be found in this text
_VISIT_CHARS = 700

# A statement, a press release or an appeal is not analysis, whoever posts it.
_STATEMENT_TITLE_RE = re.compile(
    r"\b(?:condemns?|press release|press statement|joint statement|statement (?:on|by|of)|"
    r"open letter|calls? (?:on|for)|urges?|demands?|welcomes?|appeals? to)\b|聲明|声明|新聞稿|新闻稿",
    re.IGNORECASE)


def looks_like_statement(title: str) -> bool:
    return bool(_STATEMENT_TITLE_RE.search(str(title or "")))


def usable_for_region(a: dict, enriched: bool) -> bool:
    """Whether a regional article can become an item at all, so that it is
    worth a place in a prompt. With article text in hand (`enriched`): it has
    text beyond the title, it is about China, a press article mentions its
    own place, and an analysis piece mentions the region. Without (a fulltext outage, or before the fetch)
    nothing can be judged and everything passes."""
    if not enriched:
        return True
    if not article_has_text(a):
        return False
    text = article_text(a)
    if not about_china(a, text):
        return False
    if a.get("editorial"):
        # Analysis may be about China and any of the three regions: a Taipei
        # institute on the India border is local analysis too.
        return (not looks_like_statement(a.get("title"))
                and has_terms(text, any_region_terms()))
    if kind_of(a) == "press":
        return has_terms(text, place_terms(article_place(a)))
    return True


_VISIT_TITLE_RE = re.compile(
    r"\b(?:visits?|visiting|arrives?|arrived|state visit|official visit|delegation|"
    r"port call|talks in (?:beijing|new delhi|hanoi|jakarta|manila|bangkok|kuala lumpur|"
    r"singapore|phnom penh|vientiane|naypyitaw)|co-?chair(?:s|ed)?)\b"
    r"|访华|訪華|访问|訪問|会见|會見|赴陸|訪中|率团|率團|thăm|kunjungan|lawatan|เยือน|दौरा|यात्रा",
    re.IGNORECASE)


def looks_like_visit(a: dict) -> bool:
    """A title that reports official travel and names China."""
    title = str(a.get("title") or "")
    if region_of(a) == "wire" or not _VISIT_TITLE_RE.search(title):
        return False
    return about_china(a, title)


def _two_sided(articles: list, limit: int, side) -> list:
    """Rank a block so both sides of it are represented: half the allowance to
    each side that can fill it, the rest to whichever has more."""
    a = rank_for_prompt([x for x in articles if side(x)], limit)
    b = rank_for_prompt([x for x in articles if not side(x)], limit)
    half = limit // 2
    na = min(len(a), max(half, limit - len(b)))
    nb = min(len(b), limit - na)
    return a[:na] + b[:nb]


def select_for_split(payload: dict, scale: float = 1.0, filtered: bool | None = None) -> dict:
    """What each request of the split path is shown.

    Returns {"frame": {"government": {region: [...]}, "press": {region: [...]},
                       "beijing_statements": [...], "beijing_media": [...],
                       "wire": [...], "visits": [...]},
             "regions": {region: {"government": [...], "press": [...], "editorial": [...]}},
             "story_groups": {...}, "enriched": bool}.

    With article text in hand, an article that cannot become an item
    (usable_for_region) is left out of the regional groups; the frame's
    context blocks keep theirs, marked headline only. `scale` widens every
    allowance: fulltext_priority() asks for more than a prompt holds, so the
    articles that move up once their text is in were fetched too.
    """
    seen, arts = set(), []
    for a in corpus_articles(payload):
        u = (a.get("url") or "").strip()
        if not a.get("title") or (u and u in seen):
            continue
        if u:
            seen.add(u)
        arts.append(a)
    enriched = corpus_has_fulltext(payload) if filtered is None else filtered
    groups = story_groups(arts)

    def cap(n: int) -> int:
        return max(1, int(round(n * scale)))

    fc = SPLIT_CAPS["frame"]
    # Official travel, both directions: the PRC's own announcements and the
    # host side's. Thirty rather than fourteen, and split so that neither side
    # can fill the block: test 2 shipped two visits.
    # Dec 4 2026, test 5: the visit feeds caught two visits while a regional
    # press story on China's transport vice minister in Tagaytay never reached
    # this block. Any article whose title reports official travel joins it.
    visits = _two_sided([a for a in arts if a.get("visit") or looks_like_visit(a)],
                        cap(fc["visits"]), lambda a: region_of(a) == "prc")
    rest = [a for a in arts if not a.get("visit")]
    out = {"frame": {"government": {}, "press": {}, "visits": visits}, "regions": {},
           "story_groups": groups, "enriched": enriched,
           "multi_capital": multi_capital_stories(
               [a for a in arts if region_of(a) in REGIONAL_REGIONS
                and usable_for_region(a, enriched)], groups)}
    for region in REGIONAL_REGIONS:
        mine = [a for a in rest if region_of(a) == region and usable_for_region(a, enriched)]
        by_country = region == "sea"
        gov = [a for a in mine if kind_of(a) == "government" and not a.get("editorial")]
        press = [a for a in mine if kind_of(a) == "press" and not a.get("editorial")
                 and not a.get("business") and not a.get("party")]
        business = [a for a in mine if a.get("business") and not a.get("editorial")]
        party = [a for a in mine if a.get("party") and not a.get("editorial")]
        analysis = [a for a in mine if a.get("editorial")]
        rc = SPLIT_CAPS[region]
        out["regions"][region] = {
            "government": rank_for_prompt(gov, cap(rc["government"]), by_country, groups),
            "press": rank_for_prompt(press, cap(rc["press"]), by_country, groups),
            "editorial": rank_for_prompt(analysis, cap(rc["editorial"]), by_country),
            "business": rank_for_prompt(business, cap(rc.get("business", 0)), by_country, groups),
            "party": rank_for_prompt(party, cap(rc.get("party", 0)), by_country, groups),
        }
        out["frame"]["government"][region] = rank_for_prompt(
            gov, cap(fc["government"][region]), by_country, groups)
        out["frame"]["press"][region] = rank_for_prompt(
            press, cap(fc["press"][region]), by_country, groups)
    prc = [a for a in rest if region_of(a) == "prc"]
    out["frame"]["beijing_statements"] = rank_for_prompt(
        [a for a in prc if kind_of(a) == "government"], cap(fc["beijing_statements"]))
    out["frame"]["beijing_media"] = rank_for_prompt(
        [a for a in prc if kind_of(a) == "press"], cap(fc["beijing_media"]))
    out["frame"]["wire"] = rank_for_prompt(
        [a for a in rest if region_of(a) == "wire"], cap(fc["wire"]))
    return out


def _split_groups(sel: dict) -> list:
    """Every group of a split selection, frame first."""
    f = sel["frame"]
    groups = [f["visits"], f["beijing_statements"]]
    groups += [f["government"][r] for r in REGIONAL_REGIONS]
    groups += [f["press"][r] for r in REGIONAL_REGIONS]
    groups += [f["wire"], f["beijing_media"]]
    for r in REGIONAL_REGIONS:
        groups += [sel["regions"][r].get(k) or [] for k in ("government", "press", "editorial", "business", "party")]
    return groups


def split_urls(sel: dict) -> set:
    urls = {a.get("url") for g in _split_groups(sel) for a in g if a.get("url")}
    for story in sel.get("multi_capital") or []:
        urls.update(a.get("url") for a in story["articles"] if a.get("url"))
    return urls


def fulltext_priority(payload: dict, scale: float = 1.6) -> list:
    """URLs in the order fulltext.py should fetch them: every article that can
    reach a prompt, the head of every group before the tail of any.

    Test 2 fetched 160 articles chosen by outlet prestige while the prompt
    carried 206 chosen by this module's ranker, and the headline-only gate
    then deleted nine picks. The fetch list now IS the ranker's list, widened
    by `scale` because an article's rank changes once its text is in."""
    sel = select_for_split(payload, scale=scale, filtered=False)
    single = select_for_prompt(payload)
    groups = _split_groups(sel) + list(single["government"].values()) \
        + list(single["press"].values()) + list(single["editorial"].values())
    out, seen, depth = [], set(), 0
    while True:
        row = [g[depth] for g in groups if len(g) > depth]
        if not row:
            return out
        for a in row:
            u = a.get("url")
            if u and u not in seen:
                seen.add(u)
                out.append(u)
        depth += 1


def analysis_kind_of(a: dict) -> str:
    """ "editorial", "column" or "think tank" for an article in the Local
    Analysis pool; "editorial" when the collector set no analysis_kind."""
    k = str(a.get("analysis_kind") or "").strip().lower().replace("_", " ").replace("-", " ")
    if k in ("think tank", "thinktank"):
        return "think tank"
    return k if k in wordcount.ANALYSIS_KINDS else "editorial"


def _article_json(articles: list, summary_chars: int = _SUMMARY_CHARS,
                  groups: dict | None = None, tail_chars: int | None = None,
                  mark_bare: bool = False) -> str:
    """The articles of one block as the model sees them. With `mark_bare`, an
    article with no text beyond its title is sent as title and url only and
    marked "headline only: do not use": the headline-only gate deleted nine
    items the model had picked on Dec 4 2026, each a wasted pick."""
    result = []
    half = (len(articles) + 1) // 2
    for i, a in enumerate(articles):
        chars = tail_chars if (tail_chars and i >= half) else summary_chars
        item = {
            "title": a.get("title", ""),
            "url": a.get("url", ""),
            "summary": (a.get("summary") or "")[:chars],
            "source": a.get("source", ""),
            "region": region_of(a),
            "kind": kind_of(a),
            "lang": a.get("lang") or "EN",
        }
        for optional in ("country", "publisher", "state_linked", "government_primary",
                         "relayed", "editorial", "visit", "flagged_journalist",
                         "prestige_outlet", "seen_before"):
            if a.get(optional):
                item[optional] = a[optional]
        if a.get("editorial"):
            item["analysis_kind"] = analysis_kind_of(a)
        info = (groups or {}).get(a.get("url"))
        if info:
            item["story"] = info["id"]
        if mark_bare and not article_has_text(a):
            item["summary"] = ""
            item["text"] = HEADLINE_ONLY_MARK
        result.append(item)
    return json.dumps(result, ensure_ascii=False, indent=1)


# ─────────────────────────────────────────────────────────────────────────────
# USER PROMPT BUILDER
# ─────────────────────────────────────────────────────────────────────────────

_RULE = "━" * 53


def _rng(section: str) -> str:
    lo, hi = wordcount.SECTION_CAPS[section]
    return f"{lo}-{hi}" if lo != hi else str(lo)


# The output spec of each section, written once. The single-call prompt and
# the split prompts (frame, regions) both print these, so a rule cannot be
# changed in one and not in the other.

def _spec_memo() -> str:
    return f"""- morning_memo: EXACTLY 3 strings. Each one sentence on one of today's top items, attributed (which ministry or outlet said it). Lead with the actor. Sourced from today's actual articles. **Double asterisks** around a person's name and *single asterisks* around a figure are allowed here."""


def _spec_key_stat() -> str:
    return f"""- key_stat: a single statistic from TODAY's articles. Object: number (e.g. "41", "$2.3B", "53%"), label (under 60 chars), context (1 sentence, taken from the same article, that says what the figure counts and over what period; never a sentence copied from an item you placed), source (the outlet or ministry it came from), url (that article's url, copied verbatim). Never a number already in a top story's headline or body: the stat adds a fact the reader has not seen. If no article carries a clean figure, set key_stat to null."""


def _spec_top_stories() -> str:
    return f"""- top_stories: {_rng("top_stories")} items. WHAT CHINA DID: the day's main ACTIONS BY THE PRC, meaning its government, military, coast guard, party or state firms (military, coast guard, diplomatic, economic, legal), AS REPORTED IN THE REGION. Actions that touch Taiwan, India, Southeast Asia or the South China Sea come first and should fill the list; the headline or body of every top story names the place in the region it touches. NOT a top story: something another government did about China (a hearing in the US Congress, a Japanese, Korean or European decision), a private company's story, or China's domestic affairs with no bearing on the region. Hard news only, never an editorial or commentary. Different actions, not five angles on one. Prefer a BLOCK A or BLOCK B article as the url; use BLOCK E wires to confirm facts, and as the url only when no regional source carried the story. Each: url (copy verbatim from input), source (the outlet or ministry, with " (state-linked)" appended when the article is tagged state_linked), category_tag (the region or country the action concerns: "Taiwan", "India", "Southeast Asia", "South China Sea", or a country name such as "Philippines" or "Vietnam"), headline (under 100 chars), body (2-3 sentences: who did what, when, with what numbers, and which named source reported it), src_line (outlet, and the reporter when the input carries "flagged_journalist"; never a byline that is not in the input), so_what (see the rule above; null unless today's articles name the decision or date), coverage ({wordcount.COVERAGE_CAP[0]} to {wordcount.COVERAGE_CAP[1]} entries: HOW THE REGION CARRIED THIS STORY, each entry one OTHER input article on the same story from BLOCK A, BLOCK B or BLOCK B2; an empty list when the input has none. Each entry: place ("Taiwan", "India", a Southeast Asian country name copied from the article's country tag, or "ASEAN"), kind ("government", "press" or "editorial"), source (the ministry or outlet, with " (state-linked)" appended when the article is tagged so), line (ONE sentence, at most 30 words: what that government said or how that outlet reported it, attributed, in its own words where the text allows; no analysis), url (copied verbatim from the input; never this story's own url and never a url used anywhere else in the brief), lang (ONLY when the article is not in English), original_headline (ONLY when lang is set: the article's title verbatim). Prefer entries from at least two different places. Never a wire-tagged or PRC-tagged article, never a headline-only article)."""


def _spec_shape() -> str:
    return f"""THE SIX REGIONAL LISTS all share one item shape:
  url (copy verbatim from input), source (the outlet or ministry: the article's "publisher" when it has one, else its "source"; for a "relayed" government article the outlet that reported it, for a "government_primary" one the ministry; append " (state-linked)" when the article is tagged state_linked), kicker (GOVERNMENT lists: the ministry, agency or named official OF THAT PLACE that spoke, in English, as the article names it, never a leader or spokesperson of another country; post-processing rewrites it from the article. PRESS lists: a 1-3 word topic), headline (under 110 chars; the source's own headline, or for a vernacular item a faithful English translation of it), body_text (Taiwan and India lists: 2 sentences, 35-50 words; Southeast Asia lists: 1-2 sentences, 25-40 words. What the ministry said or what the outlet reported, attributed, with its specifics; quote the source's own words where the text gives them), country (REQUIRED in sea_government and sea_press, copied from the article's country tag: one of "Philippines", "Vietnam", "Indonesia", "Malaysia", "Singapore", "Thailand", "Cambodia", "Myanmar", "Laos", "Brunei", "Timor-Leste", "ASEAN"; optional elsewhere), lang (ONLY when the article's lang is not "EN": copy the tag), original_headline (ONLY when lang is set: the article's title verbatim in its own language and script)."""


def _spec_editorials() -> str:
    return f"""- editorials: {_rng("editorials")} items. LOCAL ANALYSIS: the region's own analysis of China, one verbatim line each, ONLY from BLOCK B2 articles (tagged "editorial": true): a regional paper's unsigned editorial, a signed column or op-ed by a commentator based in the region, or a paper or commentary from a think tank based in the region; and only when the piece is about China and Taiwan, India or Southeast Asia. Never a news story, a wire analysis, a Western think tank, a PRC outlet, an interview, a press release or an organization's statement, and never an article marked headline only. Each: source (the outlet or institute), country, kind (the article's "analysis_kind": "editorial", "column" or "think tank"), author (the writer's name as the article gives it; null for an unsigned editorial or when the text names no writer), headline (the piece's headline; a faithful English translation if it is not in English), quote (ONE sentence of 12 to 40 words, verbatim from the BODY of the article text, that states the piece's argument about China; never the headline or a rewording of it; a faithful translation if the piece is not in English), original_quote (REQUIRED when the piece is not in English: the verbatim original sentence, character for character as it stands in the article text, because post-processing looks for it there; else null), lang (only when not English), url (copy verbatim from input). At most one per outlet or institute. Spread across Taiwan, India and Southeast Asia: one from each region that has a qualifying piece before a second from any. An empty array when the input carries none."""


def _spec_official_line() -> str:
    return f"""- official_line: {_rng("official_line")} items. WHAT BEIJING SAID today, in its own words, ONLY about Taiwan, India, Southeast Asia or the South China Sea. From BLOCK C first, then any article quoting a PRC official. Each: speaker (name, e.g. the spokesperson, as the source gives it), role (title, as the source gives it), topic (under 60 chars), statement (VERBATIM quotation, English, 12 to 70 words; a faithful translation if the source is Chinese. If the source only paraphrases, there is no item. A fragment of three or four words is not a statement: quote a longer sentence around it or drop the item), original_zh (the verbatim Chinese when the source is Chinese, else null), addressed_to (one of "Taiwan", "India", "Philippines", "Vietnam", "ASEAN", "South China Sea claimants", "other"), context (1 sentence: what prompted the statement, only from today's articles), source, url (copy verbatim from input). Take EVERY distinct statement in BLOCK C on Taiwan, India, a Southeast Asian state or the South China Sea, up to 5, and return at least 3 whenever BLOCK C carries three: the foreign ministry's daily briefing, the Taiwan Affairs Office, the defense ministry and the China Coast Guard each count. A statement on a different place or a different issue is a different topic (Guo on Indonesia and Guo on the Philippines are two items; the TAO on a legislator and the TAO on a KMT visit are two items). Only the same answer quoted twice is one topic. A single press conference can supply at most 3."""


def _spec_visits() -> str:
    return f"""- prc_visits: {_rng("prc_visits")} items. CHINESE VISITS TO THE REGION (Dec 8 2026: the owner tracks only Chinese officials and delegations coming to the region; a regional leader's trip to China is not a visit here). Every entry has direction "to_region".
  In scope: PRC party, state, military and provincial officials and delegations in India or a Southeast Asian state: the foreign minister and vice foreign ministers, the party's International Department (ILD), other ministers and vice-ministers and their agencies, provincial party secretaries, governors and provincial delegations, PLA delegations and PLA Navy port calls, special envoys, and official Chinese think-tank and business delegations led by an official or a state body (CCPIT, a provincial commerce department, a state enterprise group). A Chinese minister co-chairing a meeting held in the region counts. destination is ONE country; a multi-country trip is one entry per country. "Taiwan" is never a destination.
  LOOK EVERY DAY, in BLOCK F first and then in every other block, including regional reports of a Chinese delegation's call on a minister, governor or chamber.
  Out of scope: an ambassador's routine calls, private business trips, and any trip by a regional official to China.
  Look for announcements in the PRC foreign ministry's "at the invitation of" notices in BLOCK C and in the host or sending government's own announcements in BLOCK A; when both a regional source and a PRC source carry the visit, use the regional one. A PRC-tagged article is allowed as the source here; a wire article is not.
  Each: direction, official (the name as the source gives it; for a port call, the ship or flotilla as named), title (as the source gives it), destination, dates (the calendar dates of the visit, written exactly like "Dec 8" or "Dec 8-10", month abbreviated, taken from the source; an empty string "" when the source gives no calendar date. Never a phrase such as "next week", "after the election" or "not stated"), status (EXACTLY one of "announced", "under way", "concluded"), detail (ONE sentence, at most 30 words: who they meet or met and what was signed or said, as reported; no analysis), source, url (copy verbatim from input). Only visits today's articles report: visits reported on earlier days are carried forward by post-processing, so do not restate them from memory or from ALREADY COVERED. An empty array when today's articles report none. An article used here may also be used in a list."""


def _spec_calendar() -> str:
    return f"""- calendar_watch: {_rng("calendar_watch")} upcoming events in the next 30 days that bear on China and Taiwan, India, Southeast Asia or the South China Sea. Only events from (a) today's articles with dates or (b) VERIFIED UPCOMING DATES. An event belongs only if Taiwan, India, a Southeast Asian state or ASEAN takes part, or China acts toward one of them: a European leader's visit to Beijing, a G20 or a PRC public holiday does not. Each: month (3-letter), day (int), headline, detail (1 sentence). Fewer, or an empty array, when neither source has them. Never a date from memory."""



def build_user_prompt(payload: dict, date_str: str, db_context: str = "") -> str:
    today_date = datetime.now(ZoneInfo("America/New_York")).date()
    staleness = _baseline_staleness_note(today_date)
    upcoming_block = _filter_upcoming(_VERIFIED_UPCOMING, today_date)
    sel = select_for_prompt(payload)
    mark_bare = corpus_has_fulltext(payload)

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
                + _article_json(items, groups=sel.get("story_groups"),
                                tail_chars=None if kind == "editorial" else _TAIL_SUMMARY_CHARS,
                                mark_bare=mark_bare))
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
These feed taiwan_government, india_government and sea_government, and the
"government" coverage entries on a top story. Within each region the list
takes one article per source before any source gets a second.

{_region_blocks("government")}

{_RULE}
BLOCK B: REGIONAL PRESS (kind "press"; includes vernacular outlets, see "lang")
{_RULE}
These feed taiwan_press, india_press and sea_press, are the preferred source
for top_stories, and supply the "press" coverage entries on a top story.
One article per outlet before any outlet gets a second; in Southeast Asia,
one per country before any country gets a second. Articles that share a
"story" id are different outlets on one story.

{_region_blocks("press")}

{_RULE}
BLOCK B2: LOCAL ANALYSIS ("editorial": true; editorials, columns and regional think tanks; the only input for the editorials list)
{_RULE}
{_region_blocks("editorial")}

{_RULE}
BLOCK C: PRC GOVERNMENT STATEMENTS (region "prc", kind "government")
{_RULE}
These feed official_line, and ONLY for statements about Taiwan, India,
Southeast Asia or the South China Sea. Everything else here is out of scope.

{_article_json(sel["beijing_statements"], mark_bare=mark_bare)}

{_RULE}
BLOCK D: PRC MEDIA (region "prc", kind "press"), CONTEXT ONLY
{_RULE}
{_article_json(sel["beijing_media"], _CONTEXT_SUMMARY_CHARS, mark_bare=mark_bare)}

{_RULE}
BLOCK E: INTERNATIONAL WIRES (region "wire"), CONTEXT FOR top_stories ONLY
{_RULE}
{_article_json(sel["wire"], _CONTEXT_SUMMARY_CHARS, mark_bare=mark_bare)}

{_RULE}
BLOCK F: OFFICIAL TRAVEL ("visit": true; visit notices and reports; only Chinese visits to the region are listed)
{_RULE}
The first place to look for prc_visits: "at the invitation of" notices from
Beijing and the host government's or host press's own announcement. An article
here may be the source of a prc_visits entry whatever its region tag. It is not
an item for the six regional lists unless the trip produced a separate story.

{_article_json(sel["visits"], _CONTEXT_SUMMARY_CHARS, mark_bare=mark_bare)}

Do NOT return a per-article list or echo the corpus back. Output only the digest
object described under DIGEST SYNTHESIS.

{_RULE}
DIGEST SYNTHESIS
{_RULE}

WHAT THIS BRIEF IS: a TOPLINE OF THE DAY, organized by who said it. The reader
wants to know what China did, and then how India, Southeast Asia and Taiwan
reported it and looked at it: local reporting, local analysis, and government
statements, each in its own words, with a link. They do NOT want to be told
what it means by you, and they do NOT want a summary of what a country's media
"thinks". The only analysis in this brief is the region's own, quoted in the
editorials list. Report, attribute, move on.

TARGET LENGTH: the SENT digest must land between {low:,} and {high:,} words, so aim for
{high - 400:,}-{high:,} in your draft; post-processing removes duplicates and unsourced items
after you return. HARD MINIMUM {floor:,}. Do NOT exceed {high:,}. Text in
original_headline, original_quote and original_zh does not count toward the
length. If the day's articles cannot honestly fill {low:,} words, return a
shorter digest: a short brief is acceptable, a padded or invented one is not.

Spend every word on MORE ITEMS, never on longer ones. Per-item limits:
top_stories bodies 2-3 sentences, a coverage line ONE sentence of 30 words,
Taiwan and India list body_text 2 sentences (35-50 words), Southeast Asia list
body_text 1-2 sentences (25-40 words), editorials one quoted sentence.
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
item. Never fill a thin region's list with another region's articles, with
wires, or from memory.

SOUTHEAST ASIA IS THE LONGEST SECTION, AND IT IS BREADTH. It covers more than
ten countries, so sea_press and sea_government together carry more items than
Taiwan's or India's lists. Aim for at least FIVE different countries across
the two sea lists when the blocks above contain them. No more than THREE
sea_press items from one country when other countries have qualifying items.
Keep each sea item to one or two sentences so the extra items cost few words.
Every sea item names its country, copied from the article's country tag.

EVERY REGIONAL GOVERNMENT STATEMENT ON CHINA MAKES IT. An article in BLOCK A
that concerns China, a PRC action, or that government's dealings with China is
the core of this brief. Place every such article: in its region's government
list if it fits, or as a "government" coverage entry on the top story it
answers, unless it duplicates an item you have already placed, is not about
China at all, or fails a SELECTION RULE. A wire article carrying
"flagged_journalist" or "prestige_outlet" is a story the readership has seen:
reflect it in top_stories through a regional source where one carried it. An
unplaced government or flagged article is named in the post-send report; it is
never a reason to add an item that fails the relevance test.

Selection is still the product. When two items in the same list are on the same
story, keep the one with more original reporting and drop the other. When an
item would only be there to fill a list, leave the list short. If you are over
length, cut from the press lists first (the least important item of the
longest list), then from editorials down to two. Never cut from top_stories,
official_line or the three government lists.

Return a digest object with:

- digest_date: "{date_str}"

- re_line: one-line RE: summary (max 120 chars, the day's top three actions, separated by ·)

- market_indicators: pass through the pre-collected market data object exactly as provided.

{_spec_memo()}

{_spec_key_stat()}

{_spec_top_stories()}

{_spec_shape()}

- taiwan_government: {_rng("taiwan_government")} items from BLOCK A / TAIWAN. What Taiwan's ministries, agencies and named officials said or released about China today.
- taiwan_press: {_rng("taiwan_press")} items from BLOCK B / TAIWAN. Different outlets; include vernacular (lang "ZH-TW") outlets when the block has them. No outlet more than twice.
- india_government: {_rng("india_government")} items from BLOCK A / INDIA.
- india_press: {_rng("india_press")} items from BLOCK B / INDIA. Different outlets; include vernacular outlets when the block has them. No outlet more than twice.
- sea_government: {_rng("sea_government")} items from BLOCK A / SOUTHEAST ASIA. As many countries as the block has statements on China from.
- sea_press: {_rng("sea_press")} items from BLOCK B / SOUTHEAST ASIA. Breadth first: at least five countries across the two sea lists when the blocks have them, no more than three items from one country when other countries have qualifying items; include vernacular outlets when the block has them. No outlet more than twice.
- sea_party: {_rng("sea_party")} items from BLOCK B / SOUTHEAST ASIA. How a country's political parties see China: a party, its leader speaking for it, or its paper on China; party delegations and exchanges with the Communist Party of China. Same fields as sea_press; country REQUIRED; kicker names the party. Never a story used in sea_press.
- cn_investment: {_rng("cn_investment")} items. Chinese investment announced, signed, approved, begun or opened in a Southeast Asian country, from any Southeast Asian block: investor, project, amount (as the source gives it, never converted), sector, status, country, url, source, headline, body_text (one sentence). Hard announcements only.
- sea_business: {_rng("sea_business")} items from BLOCK B / SOUTHEAST ASIA. How a country's business community sees China: a chamber, federation, ethnic Chinese business association, investment body or company group saying or doing something about China, as that country's press reports it. Same fields as sea_press; country REQUIRED. Never a story used in sea_press.

{_spec_editorials()}

{_spec_official_line()}

{_spec_visits()}

{_spec_calendar()}

- story_count: the number of input articles you read.

PLACEMENT: each article appears in exactly ONE place. top_stories first, then
the coverage of the top story it is about, then the government list or press
list its region and kind tags name, then editorials (BLOCK B2 pieces only).
There is no wire or miscellany list: an article that fits none of these is
left out. Do not return an also_today key. official_line may quote from an
article used elsewhere.

FINAL CHECKS before you return:
1. Confirm every url is copied character-for-character from the input data above, and no url appears twice.
2. Confirm morning_memo has exactly 3 distinct strings.
3. Confirm every item sits in the list its article's region and kind tags name: no wire or PRC article in a regional list or in coverage, no press article in a government list unless it is a news report by an outlet of that region quoting a NAMED ministry or official, and no opinion piece in a government list.
4. Confirm every item whose article is not in English carries lang and a verbatim original_headline, and that its English headline translates that headline and nothing else.
5. Confirm every sea_government and sea_press item has a country, that the two sea lists reach five countries when the input has them, and that no country has more than three sea_press items while another country's qualifying article was left out.
6. Confirm every editorials quote and official_line statement is verbatim from the source text (or its faithful translation with the original kept), that every editorials item comes from an article tagged "editorial": true and carries kind and author, and that every "relayed" government item is attributed to the outlet that reported it.
7. Confirm every item from a "state_linked" article says "(state-linked)" in its source.
8. Confirm no sentence generalizes about what a country's media, public or government thinks, and no body uses "signals", "suggests", "underscores" or "comes amid".
9. Confirm nothing from ALREADY COVERED is repeated without a material new development.
10. Confirm no market figure, rate or index level appears that is not in MARKET DATA or an article.
11. Confirm zero emojis and zero em-dashes anywhere in the output.
12. Confirm no story appears twice in one list, no regional list repeats a top story (the other outlets on a top story are in its coverage), and every item passes the relevance test: nothing set in the United States, Japan, Korea or Europe.
13. Confirm no item and no coverage entry was written from a title alone.

Return ONLY valid JSON. Begin your response with {{ and end it with }}. No code fences, no preamble, no commentary before or after the JSON."""


# ─────────────────────────────────────────────────────────────────────────────
# SPLIT PROMPTS: one shared reference block, then the frame or one region
# ─────────────────────────────────────────────────────────────────────────────
#
# Every request carries the same system prompt and the same first user block
# (the date and the leadership reference), both marked for prompt caching.
# The frame request writes them to the cache; the three regional requests,
# which run after it and at the same time as each other, read them. Anything
# that differs between requests comes after that block, so the cached prefix
# is byte-identical.

FRAME_KEYS = ("digest_date", "re_line", "morning_memo", "key_stat", "top_stories",
              "official_line", "prc_visits", "calendar_watch")
# How many Local Analysis items each regional request may return. The merge
# interleaves the three regions and the section cap (6) is applied after the
# gates, so a surplus here is what survives a failed quote check.
REGION_ANALYSIS_MAX = 8   # Dec 8 2026: one region, so its analysis list is the whole section
REGION_VISITS_MAX = 3


def shared_reference(date_str: str, today=None) -> str:
    """The first user block of every split request. Changes once a day."""
    staleness = _baseline_staleness_note(today)
    return f"""Today's date: {date_str}

CRITICAL, SOURCE GROUNDING: Every name, title, number, and fact you write MUST come from the source articles in this request. Do NOT fill in names from memory. Use the POLITICAL LEADERS reference only when the source article clearly refers to that role.

CRITICAL, SOURCE URLs: Every item MUST carry the original source URL from the input data. Use the exact URL provided. Never use "#" or placeholder URLs.

BASELINE AGE: the reference block below was {staleness}

{_RULE}
POLITICAL LEADERS REFERENCE {staleness.split(',')[0]})
{_RULE}
{_POLITICAL_LEADERS}"""


def _covered_block(payload: dict) -> str:
    covered = payload.get("recent_coverage") or []
    if not covered:
        return ""
    lines = "\n".join(f"  • {c}" for c in covered[:80])
    return f"""
{_RULE}
ALREADY COVERED IN RECENT EDITIONS (do not repeat without a new development)
{_RULE}
{lines}
"""


def _leads_block(payload: dict) -> str:
    """What led the last two issues (top stories and visits). Dec 10 2026:
    the lead was the Dec 9 water-cannon incident again, now as a second
    Philippine body's protest, and Zhao Leji's visit led a day after the panel
    carried it. The frame is told; run._demote_repeat_leads enforces it."""
    leads = payload.get("recent_leads") or []
    if not leads:
        return ""
    lines = "\n".join(f"  • {c}" for c in leads[:20])
    return f"""
{_RULE}
LED THE LAST TWO ISSUES (top stories and visits). NOT A TOP STORY TODAY.
{_RULE}
{lines}
A top story must be a NEW action by China since the last issue. Another government's
protest, a second statement, a reaction or an analysis of one of these incidents is not
new and is not a top story; it may go in that country's list. Prefer an action no issue
has carried. An article published more than a day before this issue is not a top story.
"""


def _feedback_block(feedback, previous: dict | None, keys) -> str:
    """Validator findings for a regeneration, with the part of the previous
    digest this request owns."""
    if not feedback:
        return ""
    prev = {k: (previous or {}).get(k) for k in keys if (previous or {}).get(k) is not None}
    return ("\n" + _RULE + "\nYOUR PREVIOUS ATTEMPT FAILED PRE-SEND VALIDATION\n" + _RULE + "\n"
            + "\n".join(f"  - {w}" for w in feedback)
            + "\n\nFix every finding that concerns the keys this request returns. Section caps are "
              "hard limits in both directions. Every url is copied character for character from "
              "the input; an item whose url is not in the input is deleted. Do not fill a thin "
              "list with anything that fails the relevance test or is not in the input.\n"
            + "The part of the previous digest this request owns, after post-processing:\n"
            + json.dumps(prev, ensure_ascii=False)[:6000] + "\n")


VISITS_MAX_TOKENS = 8000
VISITS_CANDIDATES = 40


def visit_candidates(payload: dict) -> list:
    """Every collected article that may report official travel: the visit
    searches and any title that reports a visit and names China, regional and
    PRC, best scored first. Wires are context, never a source here."""
    seen, out = set(), []
    for a in corpus_articles(payload):
        u = a.get("url")
        if not u or u in seen or region_of(a) == "wire":
            continue
        if a.get("visit") or looks_like_visit(a):
            seen.add(u)
            out.append(a)
    out.sort(key=lambda a: -_relevance_score(a))
    return out[:VISITS_CANDIDATES]


def build_visits_prompt(payload: dict, date_str: str, listed: list) -> str:
    """A small request that does one thing: list every official visit the
    articles report. Tests 4 to 8 shipped one or two visits because the frame
    had twenty other things to do and the regional requests skipped visits
    they had used in a list."""
    cands = visit_candidates(payload)
    have = "\n".join(f"- {v.get('official')} ({v.get('direction')}, {v.get('destination')})"
                      for v in listed if isinstance(v, dict)) or "(none)"
    return f"""THIS REQUEST: THE VISITS PANEL of today's brief ({date_str}). Return ONE JSON object with exactly one key: prc_visits. Your only job is to find EVERY visit to the region by a Chinese official or official Chinese delegation that these articles report, and list it. A regional official's trip to China is not one.

{_RULE}
VISIT ARTICLES ({len(cands)}: the visit searches and every headline that reports travel and names China)
{_RULE}
{_article_json(cands, _VISIT_CHARS)}

{_RULE}
ALREADY LISTED by another request (return them again only if you can add the dates; otherwise skip them)
{_RULE}
{have}

{_RULE}
WHAT TO RETURN
{_RULE}
{_spec_visits().replace(_rng("prc_visits") + " items.", "0-8 items.")}

Go through the articles one by one. A Chinese minister or vice-minister co-chairing a meeting in the region, a regional prime minister meeting a provincial party secretary in China, an opposition party delegation from Taiwan in Beijing: each is a visit. Return ONLY valid JSON. Begin your response with {{ and end it with }}."""


BEIJING_MAX_TOKENS = 8000
BEIJING_CANDIDATES = 24


def _norm_stmt(text) -> str:
    """The first eight words of a statement, letters only: one quotation
    returned by two requests is one item."""
    return " ".join(re.findall(r"[a-z0-9]+", str(text or "").lower())[:8])


def build_beijing_prompt(sel: dict, date_str: str, listed: list) -> str:
    """A small request that does one thing: every PRC statement on the region,
    verbatim. Tests 3 to 9 returned 3, 3, 2, 3, 1, 2 and 1 statements from the
    frame, which has twenty other jobs."""
    f = sel["frame"]
    cands = list(f["beijing_statements"]) + [a for a in f["beijing_media"]
                                            if a not in f["beijing_statements"]]
    cands = cands[:BEIJING_CANDIDATES]
    have = "\n".join(f"- {o.get('speaker')}: {o.get('topic')}" for o in listed
                      if isinstance(o, dict)) or "(none)"
    return f"""THIS REQUEST: WHAT BEIJING SAID, for today's brief ({date_str}). Return ONE JSON object with exactly one key: official_line. Your only job is to find EVERY statement by a PRC official in these articles about Taiwan, India, a Southeast Asian state, ASEAN or the South China Sea, and quote it.

{_RULE}
PRC STATEMENTS AND STATE MEDIA ({len(cands)} articles)
{_RULE}
{_article_json(cands, _SUMMARY_CHARS)}

{_RULE}
ALREADY LISTED by another request (do not repeat them)
{_RULE}
{have}

{_RULE}
WHAT TO RETURN
{_RULE}
{_spec_official_line()}

Go through the articles one by one: the foreign ministry briefing, the Taiwan Affairs Office, the defense ministry, the coast guard, the commerce ministry, any ministry. Return ONLY valid JSON. Begin your response with {{ and end it with }}."""


def _multi_capital_block(sel: dict) -> str:
    """BLOCK M: the stories carried in two or more places, found by code."""
    stories = sel.get("multi_capital") or []
    if not stories:
        return ""
    parts = []
    for g in stories:
        parts.append(f"--- STORY {g['id']}: carried in {', '.join(g['places'])} ---\n"
                     + _article_json(g["articles"], _FRAME_CHARS[1], mark_bare=sel.get("enriched", False)))
    return f"""
{_RULE}
BLOCK M: ONE STORY, SEVERAL CAPITALS (found by code: the same story in the press or governments of two or more places)
{_RULE}
This block is the brief's reason to exist: one Chinese move, read in several
capitals side by side. When a story here is an ACTION BY THE PRC (SELECTION
RULE for top_stories), it LEADS top_stories, most places first, and its
coverage takes ONE entry from EACH place listed, using these articles, before
a second entry from any place; each line quotes that outlet's or ministry's
own words (THEIR OWN WORDS). The url of the top story itself is the article
from the place the action touches most directly. A story here that is not a
PRC action is not a top story: leave it to the regional requests.

""" + "\n\n".join(parts)


def build_frame_prompt(payload: dict, date_str: str, sel: dict, db_context: str = "",
                       feedback=None, previous: dict | None = None, today=None) -> str:
    """The frame request: top stories with coverage, the three-line memo, the
    stat, what Beijing said, visits, the calendar."""
    f = sel["frame"]
    mark = sel.get("enriched", False)
    groups = sel.get("story_groups")
    head, tail = _FRAME_CHARS
    today_date = today or datetime.now(ZoneInfo("America/New_York")).date()
    upcoming_block = _filter_upcoming(_VERIFIED_UPCOMING, today_date)
    market_block = ""
    if payload.get("market_indicators"):
        market_block = f"""
{_RULE}
MARKET DATA (background only; nothing prints it)
{_RULE}
{json.dumps(payload["market_indicators"], indent=1)}

Do NOT return a market_indicators key. Any indicator marked "unavailable": true was not collected today: do not supply a number for it anywhere.
"""
    db_block = f"\n{_RULE}\nCSIS DATABASE CONTEXT (for calendar_watch)\n{_RULE}\n{db_context}\n" \
        if db_context else ""

    def _blocks(kind: str) -> str:
        parts = []
        for region in REGIONAL_REGIONS:
            items = f[kind][region]
            parts.append(f"--- {_REGION_TITLES[region]} / {kind.upper()} ({len(items)} articles, "
                         f"{sum(1 for a in items if is_vernacular(a))} not in English) ---\n"
                         + _article_json(items, head, groups=groups, tail_chars=tail,
                                         mark_bare=mark))
        return "\n\n".join(parts)

    return f"""THIS REQUEST: THE FRAME of today's brief. Return ONE JSON object with exactly these keys: {", ".join(FRAME_KEYS)}. The regional lists and Local Analysis are written by other requests from the regions' full blocks; do not return them.

{_RULE}
VERIFIED HISTORICAL DATES
{_RULE}
{_KEY_DATES}

{_RULE}
VERIFIED UPCOMING DATES (past dates already removed; today is {date_str})
{_RULE}
{upcoming_block}
{market_block}{db_block}{_covered_block(payload)}{_leads_block(payload)}
{_multi_capital_block(sel)}
{_RULE}
BLOCK A: REGIONAL GOVERNMENTS (kind "government"; the head of each region's block)
{_RULE}
The source of "government" coverage entries, and of a top story when a
ministry's own statement is the best record of what China did.

{_blocks("government")}

{_RULE}
BLOCK B: REGIONAL PRESS (kind "press"; the head of each region's block)
{_RULE}
The preferred source for top_stories and for "press" coverage entries.
Articles that share a "story" id are different outlets on one story.

{_blocks("press")}

{_RULE}
BLOCK C: PRC GOVERNMENT STATEMENTS (region "prc", kind "government")
{_RULE}
These feed official_line, and ONLY for statements about Taiwan, India,
Southeast Asia or the South China Sea. Everything else here is out of scope.

{_article_json(f["beijing_statements"], mark_bare=mark)}

{_RULE}
BLOCK D: PRC MEDIA (region "prc", kind "press"), CONTEXT ONLY
{_RULE}
{_article_json(f["beijing_media"], _CONTEXT_SUMMARY_CHARS, mark_bare=mark)}

{_RULE}
BLOCK E: INTERNATIONAL WIRES (region "wire"), CONTEXT FOR top_stories ONLY
{_RULE}
{_article_json(f["wire"], _CONTEXT_SUMMARY_CHARS, mark_bare=mark)}

{_RULE}
BLOCK F: OFFICIAL TRAVEL ("visit": true; visit notices and reports; only Chinese visits to the region are listed)
{_RULE}
The first place to look for prc_visits: "at the invitation of" notices from
Beijing and the host government's or host press's own announcement. An article
here may be the source of a prc_visits entry whatever its region tag.

{_article_json(f["visits"], _VISIT_CHARS, mark_bare=mark)}
{_feedback_block(feedback, previous, FRAME_KEYS)}
{_RULE}
WHAT TO RETURN
{_RULE}

WHAT THIS BRIEF IS: a TOPLINE OF THE DAY. The frame says what China did and how
the region carried each of those actions, then gives Beijing's own words and
the official travel in both directions. Report, attribute, move on. NO
INTERPRETATION: do not write that something "signals", "suggests", "reflects",
"underscores", "highlights", "marks a shift", "comes amid" or "sets the stage".
The single forward-looking line allowed is so_what, one sentence naming a
decision, meeting, vote or deadline that appears in today's articles.
Otherwise so_what is null.

LENGTH: top_stories bodies 2-3 sentences, a coverage line ONE sentence of at
most 30 words, a visit's detail one sentence. Do not pad.

- digest_date: "{date_str}"

- re_line: one-line RE: summary (max 120 chars, the day's top three actions, separated by ·)

{_spec_memo()}

{_spec_key_stat()}

{_spec_top_stories()}

{_spec_official_line()}

{_spec_visits()}

{_spec_calendar()}

FINAL CHECKS before you return:
1. Every url is copied character-for-character from the input above, and no url appears twice across top_stories and their coverage.
2. Every top story is an action by the PRC, and its headline or body names the place in the region it touches. Nothing set in the United States, Japan, Korea or Europe.
3. Every coverage entry is ANOTHER regional article on the SAME story as its top story: the same event, not the same spokesperson or the same place. If you would have to stretch, leave it out.
4. No item, coverage entry or statement was written from an article marked "headline only".
5. morning_memo has exactly 3 distinct strings. Every official_line statement is verbatim.
6. Every prc_visits entry has a url from the input, a direction, a status, and dates that are a calendar date, a date range or "".
7. Zero emojis and zero em-dashes.

Return ONLY valid JSON. Begin your response with {{ and end it with }}. No code fences, no preamble, no commentary before or after the JSON."""


def frame_taken(frame: dict) -> dict:
    """What the frame placed: the urls of its top stories and their coverage,
    and the top-story headlines. The regional requests are not shown those
    articles and are told the stories."""
    urls, heads = set(), []
    for ts in (frame or {}).get("top_stories") or []:
        if not isinstance(ts, dict):
            continue
        if ts.get("url"):
            urls.add(str(ts["url"]).strip())
        if ts.get("headline"):
            heads.append(f'{str(ts.get("headline")).strip()} [{ts.get("category_tag") or ""}]')
        for c in ts.get("coverage") or []:
            if isinstance(c, dict) and c.get("url"):
                urls.add(str(c["url"]).strip())
    visits = [v for v in (frame or {}).get("prc_visits") or [] if isinstance(v, dict)]
    return {"urls": urls, "headlines": heads, "visits": visits}


# Raised Dec 4 2026: the model writes to the bottom of a range, and tests 5 to 7
# came in under the 2,200-word floor of the band.
_REGION_WORDS = {"taiwan": "600 to 800", "india": "550 to 750", "sea": "1,000 to 1,300"}


def build_region_prompt(payload: dict, date_str: str, sel: dict, region: str,
                        taken: dict | None = None, feedback=None,
                        previous: dict | None = None) -> str:
    """One region's request: its government list, its press list and its
    Local Analysis candidates, from that region's articles only."""
    taken = taken or {"urls": set(), "headlines": []}
    r = sel["regions"][region]
    mark = sel.get("enriched", False)
    groups = sel.get("story_groups")
    head, tail = _REGION_CHARS
    title = _REGION_TITLES[region]
    gov_key, press_key = f"{region}_government", f"{region}_press"

    def _block(kind: str, chars: int, tail_chars) -> str:
        items = [a for a in (r.get(kind) or []) if a.get("url") not in taken["urls"]]
        return (f"({len(items)} articles, {sum(1 for a in items if is_vernacular(a))} not in English)\n"
                + _article_json(items, chars, groups=groups, tail_chars=tail_chars, mark_bare=mark))

    stories = "\n".join(f"  • {h}" for h in taken["headlines"]) or "  (none)"
    if region == "sea":
        body_rule = ("body_text 1-2 sentences, 25-40 words. Breadth first: at least five "
                     "countries across the two lists when the blocks have them, no more than "
                     "three sea_press items from one country when other countries have "
                     "qualifying items. Every item names its country, copied from the "
                     "article's country tag.")
    else:
        body_rule = "body_text 2 sentences, 35-50 words."
    visits_listed = "\n".join(
        f"- {v.get('official')} ({v.get('direction')}, {v.get('destination')})"
        for v in (taken.get("visits") or []) if isinstance(v, dict)) or "(none)"
    biz = region == "sea"
    biz_key = ", sea_party, sea_business, cn_investment" if biz else ""
    fill_rule = (" FILL THE LISTS: the brief runs on new items, and a thin issue is the commonest complaint."
                 " Place at least 12 sea_press items and every government statement on China in BLOCK A"
                 " whenever the blocks have that many qualifying articles not already used, spread across"
                 " as many countries as possible. Prefer something no recent issue carried.") if biz else ""
    biz_block = (f"""
{_RULE}
BLOCK B3: {title} / BUSINESS (press reports on the country's chambers, federations, investors and company groups; the main input for sea_business)
{_RULE}
{_block("business", head, tail)}
{_RULE}
BLOCK B4: {title} / PARTIES (press reports and party sites on the country's political parties and China, and their exchanges with the Communist Party of China; the main input for sea_party)
{_RULE}
{_block("party", head, tail)}
""" if biz else "")
    biz_spec = (f"""
- sea_party: {_rng("sea_party")} items. HOW THE COUNTRY'S POLITICAL PARTIES SEE CHINA: a ruling or opposition party, its leader speaking for the party, its youth or women's wing, or its paper saying or doing something about China; a party delegation to China or a CPC delegation received by the party; party-to-party agreements and training. Mostly from BLOCK B4, also from BLOCK B. Same fields as sea_press (kicker: the party, 1-4 words, e.g. "MCA", "Communist Party of Vietnam"; country REQUIRED). A minister speaking for the government is sea_government, not this; a story already used in sea_press is never repeated here.
- sea_business: {_rng("sea_business")} items. HOW THE COUNTRY'S BUSINESS COMMUNITY SEES CHINA: a chamber of commerce, an industry federation, an ethnic Chinese business association, an investment promotion body, a company group or investors saying or doing something about China, Chinese investment, Chinese competition or Chinese firms, as that country's press reports it. Mostly from BLOCK B3, also from BLOCK B. Same fields as sea_press (kicker: the business body or sector, 1-4 words; country REQUIRED). Never a government statement (that is sea_government) and never a story already used in sea_press.
- cn_investment: {_rng("cn_investment")} items. CHINESE INVESTMENT ANNOUNCED IN THE REGION: a Chinese company, bank, state firm or province announcing, signing, winning approval for, breaking ground on or opening an investment in one of these countries (a plant, smelter, data center, port, rail line, industrial park, mine, joint venture, stake or loan), from any block. Hard announcements only: a named investor and a named project, with an amount when the article gives one. NOT trade figures, tourism, a forum's general pledges, or Chinese imports. Each: url (verbatim), source, country (REQUIRED, from the article's country tag), investor (the Chinese company or body, as named), project (under 80 chars: what is being built or bought, and where), amount (the amount as the source gives it, in its currency, e.g. "RM2.1 billion" or "Rp15 trillion"; null when none is given; never convert), sector (one or two words), status (one of "announced", "signed", "approved", "construction", "opened"), headline (under 110 chars, the outlet's own headline or its translation), body_text (one sentence, at most 30 words, who will invest what, where, and who said so), lang and original_headline as in sea_press. An investment story here is NOT repeated in sea_business or sea_press; this list takes it first.""" if biz else "")
    return f"""THIS REQUEST: THE {title} PART of today's brief. Return ONE JSON object with exactly these keys: {gov_key}, {press_key}{biz_key}, editorials, prc_visits. Use ONLY the articles in this request; every one of them is tagged region "{region}".
{"THE BRIEF IS ORGANIZED BY COUNTRY AND BY FIVE PERSPECTIVES: GOVERNMENT (sea_government), PARTY (sea_party), PRESS (sea_press, and editorials of kind editorial), SCHOLARS (editorials of kind think tank or column: think tanks and signed analysis by experts) and BUSINESS (sea_business). Fill each perspective for as many countries as the blocks allow. Chinese investment announcements go in cn_investment, across all countries." if biz else ""}
{_covered_block(payload)}
{_RULE}
TOP STORIES ALREADY CHOSEN (written by the frame request; they lead the brief)
{_RULE}
{stories}

A regional list NEVER repeats one of these stories. The articles the frame used
are not in the blocks below. Another outlet's or ministry's article on one of
these same stories is not an item for your lists either: leave it out.

{_RULE}
BLOCK A: {title} / GOVERNMENT (kind "government")
{_RULE}
{_block("government", head, tail)}

{_RULE}
BLOCK B: {title} / PRESS (kind "press"; includes vernacular outlets, see "lang")
{_RULE}
One article per outlet before any outlet gets a second. Articles that share a
"story" id are different outlets on one story: that is ONE item.

{_block("press", head, tail)}

{_RULE}
BLOCK B2: {title} / LOCAL ANALYSIS ("editorial": true; the only input for editorials)
{_RULE}
{_block("editorial", _ANALYSIS_CHARS, None)}
{biz_block}
{_feedback_block(feedback, previous, (gov_key, press_key, "editorials"))}
{_RULE}
WHAT TO RETURN
{_RULE}

How {title.title() if region != "sea" else "Southeast Asia"} reported and looked at China today: government words, local
reporting, local analysis, each attributed, in its own words, with its link.
Every item must pass SELECTION RULE 2: it is this place's government or press
on China AS IT BEARS ON THIS PLACE. A wire story about China and a third
country, China's domestic affairs, crime, celebrity and human interest are
not items. Priority order as in SELECTION RULE 3. NO INTERPRETATION, and no
sentence about what a country's media "thinks".

LENGTH: about {_REGION_WORDS[region]} words across the two lists. Spend them on MORE
ITEMS, never on longer ones: {body_rule} If the blocks cannot honestly fill
the lists, return shorter lists: a short list is acceptable, a padded one is not.

{_spec_shape()}

- {gov_key}: {_rng(gov_key)} items from BLOCK A. What this place's ministries, agencies and named officials said or released about China today. Every government statement on China in BLOCK A makes it, unless it duplicates one you placed, repeats a top story or is not about China. In a parliament, only a minister's reply, a government statement or a committee report is a government item; an opposition member's speech is not, and a speech that only compares something domestic to China ("our parliament will look like China's") is not about China.
- {press_key}: {_rng(press_key)} items from BLOCK B. Different outlets; include vernacular outlets when the block has them. No outlet more than twice.{fill_rule}{biz_spec}
- prc_visits: 0-{REGION_VISITS_MAX} items. CHINESE VISITS TO THIS PLACE that the articles above report and the frame has not listed: a Chinese official (vice-minister or above, provincial leader or delegation, ILD, envoy, PLA delegation or port call) or an official Chinese think-tank or business delegation in this place. A Chinese minister co-chairing a meeting held here counts. Never a trip by an official of this place to China. Not ambassadors' routine calls. Fields: direction (always "to_region"), official, title, destination (this country), dates ("Dec 8" or "Dec 8-10", or "" when the article gives no date), status ("announced", "under way" or "concluded"), detail (one sentence, at most 30 words), source, url. An article used here may also be used in a list. An empty array when there are none.
  Visits the frame already listed (do not repeat them):
{visits_listed}

{_spec_editorials().replace("- editorials: " + _rng("editorials") + " items.", f"- editorials: 0-{REGION_ANALYSIS_MAX} items, the strongest first, from this region only.").replace(" Spread across Taiwan, India and Southeast Asia: one from each region that has a qualifying piece before a second from any.", "")}

FINAL CHECKS before you return:
1. Every url is copied character-for-character from the blocks above, and no url appears twice.
2. No item repeats a TOP STORY ALREADY CHOSEN, and no story appears twice in one list.
3. Every item is about this place and China. Nothing reprinted about a third country, nothing where China is the backdrop, no crime or celebrity story.
4. No item was written from an article marked "headline only".
5. Every government item's article names a ministry, agency or official of this place, and no leader of another country is its speaker.
6. Every vernacular item carries lang and a verbatim original_headline; its English headline says what the original means. If you are not sure what a headline means, the item is not there.
7. Every editorials quote is a 12 to 40 word sentence from the body of a BLOCK B2 article, not its headline; a translated quote carries the verbatim original_quote.
8. Zero emojis and zero em-dashes; no "signals", "suggests", "underscores" or "comes amid".
9. Every headline and body_text is written in English, translated from the article; non-English text appears only in original_headline and original_quote.
10. Every Chinese official or official Chinese delegation reported in this place is ALSO in prc_visits, even when you used the same article in a list: a Chinese minister co-chairing a meeting here is a visit.

Return ONLY valid JSON. Begin your response with {{ and end it with }}. No code fences, no preamble, no commentary before or after the JSON."""


def merge_parts(frame: dict, regions: dict, payload: dict, date_str: str) -> dict:
    """One digest dict from the frame and the regional parts, in the shape the
    single-call path returns, so every gate in run.py runs unchanged."""
    digest = {k: frame[k] for k in FRAME_KEYS if k in (frame or {})}
    # Set by code: the validator blocks on a date the model wrote differently.
    digest["digest_date"] = date_str
    per_region = []
    for region in REGIONAL_REGIONS:
        part = regions.get(region) or {}
        for key in (f"{region}_government", f"{region}_press") + (("sea_party", "sea_business", "cn_investment") if region == "sea" else ()):
            items = part.get(key)
            digest[key] = [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []
        eds = part.get("editorials")
        per_region.append([it for it in eds if isinstance(it, dict)][:REGION_ANALYSIS_MAX]
                          if isinstance(eds, list) else [])
    # One from each region before a second from any.
    merged, depth = [], 0
    while any(len(g) > depth for g in per_region):
        merged.extend(g[depth] for g in per_region if len(g) > depth)
        depth += 1
    digest["editorials"] = merged
    # Visits from every request: the frame's first, then each region's. The
    # visits gate drops repeats (same official and place, or one dated meeting).
    visits = [v for v in (frame or {}).get("prc_visits") or [] if isinstance(v, dict)]
    for region in REGIONAL_REGIONS:
        rv = (regions.get(region) or {}).get("prc_visits")
        if isinstance(rv, list):
            visits += [v for v in rv if isinstance(v, dict)][:REGION_VISITS_MAX]
    if visits or "prc_visits" in (frame or {}):
        digest["prc_visits"] = visits
    if payload.get("market_indicators"):
        digest["market_indicators"] = payload["market_indicators"]
    return digest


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
                     ("top_stories",) + wordcount.REGION_SECTIONS + ("cn_investment", "official_line"))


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
# CLAUDE API CALLS: fast model in small requests, strong model as the backstop
# ─────────────────────────────────────────────────────────────────────────────

# The fast model writes the brief; the strong model is a backstop for a
# request the fast model cannot finish, and for a second validation
# regeneration. These IDs are complete as written: do NOT append a date
# suffix. Any change here must also be made in
# pipeline_health.KNOWN_MODEL_IDS, which is what catches the next retirement
# before the send fails.
# DIGEST_FAST_MODEL / DIGEST_PRIMARY_MODEL override these for one run (the
# workflow's `model` dispatch input sets the first), so a new model can be
# tried on a test send without editing code. Both must be in
# pipeline_health.KNOWN_MODEL_IDS; the smoke test checks the defaults.
FAST_MODEL = os.environ.get("DIGEST_FAST_MODEL") or "claude-sonnet-5"
# Extraction requests (the visits panel, what Beijing said): find and list,
# no editorial judgment. Twenty times cheaper than the fast model per token.
# Test 11 ran these on claude-haiku-5-5 for half a cent each and they picked a
# PLA Weibo history post, a May customs notice and Germany's FM visit as
# "what Beijing said"; back on the fast model. Set DIGEST_EXTRACT_MODEL to try
# a cheaper one.
EXTRACT_MODEL = os.environ.get("DIGEST_EXTRACT_MODEL") or FAST_MODEL
PRIMARY_MODEL = os.environ.get("DIGEST_PRIMARY_MODEL") or "claude-opus-5"

# Adaptive thinking; budget_tokens is rejected on this generation. Effort
# controls depth and spend, and thinking tokens count against max_tokens.
# Dec 4 2026, test 2: at effort "high" the fast model spent its whole
# 40,000-token ceiling thinking, twice, and returned no text. So the fast
# model never runs at "high": the frame and the single-call path use
# "medium", a regional request and every retry use "low". The strong model
# keeps "high" in the single-call path and "medium" for one part of a split.
_THINKING = {"type": "adaptive"}
_EFFORT = "high"                # the strong model, single-call path
FAST_EFFORT = "medium"          # the frame request and the single-call first try
REGION_EFFORT = "low"           # a regional request
RETRY_EFFORT = "low"            # the one cheap retry after an unparseable reply
STRONG_PART_EFFORT = "medium"   # the strong model on one part of a split

# Streaming, so a large ceiling does not hit the HTTP timeout. 64000 rather
# than 16000: enriched summaries make the output materially larger, and the
# June 15 run died on an unparseable (truncated) reply after a 310 s Sonnet
# call. An unused ceiling costs nothing; hitting it costs a full retry.
MAX_OUTPUT_TOKENS = 96000     # thinking tokens count against this; 128k is the model cap
# The single-call path's first call gets a tighter ceiling. Dec 4 2026: it ran
# 892 s, returned 81,689 output tokens that would not parse and cost $1.01 of
# a $1.85 run. A good issue is about 15,000 output tokens, so 40,000 is ample
# and bounds a runaway at about $0.58.
FAST_MAX_OUTPUT_TOKENS = 40000
# The split path's ceilings, each sized to its request. They bound what one
# failed request can cost: 16,000 output tokens on the fast model is $0.16.
# Test 3: the frame at "medium" ran into 16,000 output tokens of thinking and
# returned nothing; the retry at "low" answered in 4,985. The frame now starts
# at "low" with room to spare.
FRAME_MAX_TOKENS = 20000
FRAME_EFFORT = "low"
REGION_MAX_TOKENS = {"taiwan": 12000, "india": 12000, "sea": 20000}
STRONG_PART_MAX_TOKENS = 24000

# The run's spending limit for ESCALATION. Once the calls made so far, failed
# ones included, have cost this much, nothing more is sent to the strong
# model: the run goes on with what it has parsed. The one exception is a run
# that has parsed nothing it can send (no frame, no digest at all).
RUN_BUDGET_USD = 1.50

# NO ASSISTANT PREFILL. The previous code opened the reply with an assistant
# turn containing '{"' to force JSON. Claude 4.6+ and the 5-series reject that
# with 400 "This model does not support assistant message prefill", which is
# what killed every run from June 17 to August 17. The prompt asks for bare
# JSON and _robust_json_parse strips fences or a stray preamble.

# Per-call token ledger for metrics.jsonl / cost reporting. EVERY call that
# reached the API is in it, including one that was truncated, came back empty
# or would not parse: test 2 reported $0.86 for a run whose two failed calls
# had cost about as much again and were never counted.
TOKEN_LEDGER: list[dict] = []

# USD per million tokens. Update alongside FAST_MODEL / PRIMARY_MODEL.
MODEL_PRICING = {
    "claude-opus-5":     {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_read": 0.50},
    "claude-sonnet-5":   {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.20},
    "claude-opus-4-8":   {"input": 5.00, "output": 25.00, "cache_write": 6.25, "cache_read": 0.50},
    "claude-sonnet-4-6": {"input": 3.00, "output": 15.00, "cache_write": 3.75, "cache_read": 0.30},
    # Prompts up to 100K tokens; the visits and Beijing requests stay far below.
    "claude-haiku-5-5":  {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
}


def cost_of(entry: dict) -> float:
    p = MODEL_PRICING.get(entry.get("model", ""), {"input": 5.0, "output": 25.0,
                                                   "cache_write": 6.25, "cache_read": 0.5})
    return (entry.get("input", 0) * p["input"] + entry.get("output", 0) * p["output"]
            + entry.get("cache_write", 0) * p["cache_write"]
            + entry.get("cache_read", 0) * p["cache_read"]) / 1_000_000


def run_cost() -> float:
    """Everything spent this run: every call in the ledger, failed or not."""
    return round(sum(cost_of(e) for e in TOKEN_LEDGER), 4)


def failed_cost() -> float:
    """The part of run_cost() that bought nothing: calls whose reply was
    empty, truncated beyond parsing, declined or otherwise unusable."""
    return round(sum(cost_of(e) for e in TOKEN_LEDGER if not e.get("ok")), 4)


def over_budget() -> bool:
    return run_cost() >= RUN_BUDGET_USD


def cost_lines() -> list[str]:
    """One line per call and a total, for the run log."""
    out = []
    for e in TOKEN_LEDGER:
        cache = (f", {e.get('cache_read', 0)} cache-read" if e.get("cache_read") else "") + \
                (f", {e.get('cache_write', 0)} cache-write" if e.get("cache_write") else "")
        out.append(f"     {'ok    ' if e.get('ok') else 'FAILED'} {e.get('call', 'digest'):<8} "
                   f"{e.get('model', '?'):<18} effort {e.get('effort', '?'):<6} "
                   f"{e.get('input', 0):>7} in{cache}, {e.get('output', 0):>6} out, "
                   f"{e.get('seconds', 0):>4}s  ${cost_of(e):.3f}"
                   + ("" if e.get("ok") else f"  ({e.get('stop') or 'unusable reply'})"))
    failed = [e for e in TOKEN_LEDGER if not e.get("ok")]
    out.append(f"     total ${run_cost():.3f} over {len(TOKEN_LEDGER)} call(s)"
               + (f", of which ${failed_cost():.3f} on {len(failed)} failed call(s)" if failed else "")
               + f"; escalation budget ${RUN_BUDGET_USD:.2f}")
    return out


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


def _usage(response, name: str) -> int:
    return int(getattr(getattr(response, "usage", None), name, 0) or 0)


def _stream_claude(client, messages: list, max_tokens: int = MAX_OUTPUT_TOKENS,
                   retries: int = 3, model: str | None = None,
                   effort: str | None = None, label: str = "digest") -> dict:
    """Stream a Claude call and return the parsed JSON object.

    The call is written to TOKEN_LEDGER as soon as the reply is in, BEFORE it
    is checked, so a truncated, empty or unparseable reply is still counted.
    """
    use_model = model or PRIMARY_MODEL
    use_effort = effort or _EFFORT
    model_label = use_model.split("-")[1] if "-" in use_model else use_model

    for attempt in range(retries):
        t0 = time.time()
        try:
            collected = []
            with client.messages.stream(
                model=use_model,
                max_tokens=max_tokens,
                thinking=_THINKING,
                output_config={"effort": use_effort},
                system=[{
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    # The frozen system prompt is the first cache breakpoint:
                    # identical in every request of a run, single or split.
                    "cache_control": {"type": "ephemeral"},
                }],
                messages=messages,
            ) as stream:
                for text in stream.text_stream:
                    collected.append(text)
                response = stream.get_final_message()
        except _STREAM_ERRORS as e:
            # Tokens are unknown when the stream breaks; the call is still
            # recorded so the count of calls in the log is honest.
            TOKEN_LEDGER.append({"model": use_model, "input": 0, "output": 0, "cache_write": 0,
                                 "cache_read": 0, "seconds": round(time.time() - t0),
                                 "call": label, "effort": use_effort, "ok": False,
                                 "stop": f"stream error: {type(e).__name__}"})
            if attempt < retries - 1:
                wait = 5 * (attempt + 1)
                print(f"   ⚠ Stream interrupted ({type(e).__name__}), retrying in {wait}s...")
                time.sleep(wait)
                continue
            raise

        elapsed = time.time() - t0
        stop = getattr(response, "stop_reason", None)
        entry = {
            "model": use_model,
            "input": _usage(response, "input_tokens"),
            "output": _usage(response, "output_tokens"),
            "cache_write": _usage(response, "cache_creation_input_tokens"),
            "cache_read": _usage(response, "cache_read_input_tokens"),
            "seconds": round(elapsed),
            "call": label,
            "effort": use_effort,
            "ok": False,
            "stop": stop,
        }
        TOKEN_LEDGER.append(entry)
        cache_info = ""
        if entry["cache_read"]:
            cache_info = f" / {entry['cache_read']} cache-hit"
        elif entry["cache_write"]:
            cache_info = f" / {entry['cache_write']} cache-write"
        line = (f"{model_label} {label} call: {elapsed:.0f}s ({entry['input']} in / "
                f"{entry['output']} out{cache_info} / effort {use_effort} / ${cost_of(entry):.3f})")

        def _fail(why: str) -> None:
            entry["stop"] = why
            print(f"   ✖ {line}: {why}; counted in the run total")

        if stop == "max_tokens":
            print(f"   ⚠ Response truncated ({entry['output']} tokens)")
        if stop == "refusal":
            detail = getattr(response, "stop_details", None)
            _fail("declined")
            raise RuntimeError(f"Claude declined the request (category: "
                               f"{getattr(detail, 'category', 'unknown')})")
        raw_text = "".join(collected)
        if not raw_text.strip():
            _fail("empty reply" + (", every output token was thinking (max_tokens)"
                                   if stop == "max_tokens" else ""))
            raise ValueError("Empty response from Claude API")
        try:
            parsed = _robust_json_parse(raw_text)
        except json.JSONDecodeError as e:
            # Name where the JSON broke, with the text around it: the Dec 6 live
            # frame failed twice and the log said only "unparseable reply".
            pos = getattr(e, "pos", None)
            where = ""
            if isinstance(pos, int) and 0 <= pos <= len(raw_text):
                where = f" at char {pos}: ...{raw_text[max(0, pos - 80):pos + 40]!r}..."
            _fail("unparseable reply" + (" (truncated at max_tokens)" if stop == "max_tokens" else "")
                  + (f" ({e.msg}{where})" if getattr(e, "msg", None) else ""))
            raise
        if not isinstance(parsed, dict):
            _fail("reply is not a JSON object")
            raise ValueError("Reply is not a JSON object")
        entry["ok"] = True
        print(f"   ⏱ {line}")
        return parsed
    raise RuntimeError("stream retries exhausted")


def _call_claude(client, user_prompt: str, max_tokens: int = MAX_OUTPUT_TOKENS,
                 model: str | None = None, effort: str | None = None,
                 label: str = "digest") -> dict:
    return _stream_claude(client, [{"role": "user", "content": user_prompt}],
                          max_tokens, model=model, effort=effort, label=label)


def _client():
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Missing ANTHROPIC_API_KEY environment variable.")
    return anthropic.Anthropic(api_key=api_key)


def _today_str() -> str:
    return datetime.now(ZoneInfo("America/New_York")).strftime("%A, %B %-d, %Y")


# ─────────────────────────────────────────────────────────────────────────────
# THE SPLIT PATH
# ─────────────────────────────────────────────────────────────────────────────

def _part_blocks(shared: str, specific: str) -> list:
    """The user turn of a split request: the shared reference first, with the
    second cache breakpoint on it, then what only this request carries."""
    return [{"role": "user", "content": [
        {"type": "text", "text": shared, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": specific},
    ]}]


def _part_usable(part, keys) -> bool:
    return isinstance(part, dict) and any(isinstance(part.get(k), list) for k in keys)


def _run_part(client, label: str, shared: str, specific: str, max_tokens: int,
              effort: str, keys, essential: bool = False, first_model: str | None = None) -> dict:
    """One request of the split path, with its own ladder: the fast model at
    `effort`; ONE cheap retry on the fast model at low effort after an empty,
    truncated or unparseable reply; then the strong model for this part only,
    unless the run is over its escalation budget. A part that is not
    essential returns {} when every step fails (its lists stay empty and the
    validator decides); the frame is essential and raises."""
    messages = _part_blocks(shared, specific)
    ladder = ((first_model or FAST_MODEL, effort, max_tokens),
              (FAST_MODEL, RETRY_EFFORT, max_tokens),
              (PRIMARY_MODEL, STRONG_PART_EFFORT, max(STRONG_PART_MAX_TOKENS, max_tokens)))
    last: Exception | None = None
    for step, (model, eff, ceiling) in enumerate(ladder):
        if model == PRIMARY_MODEL and step > 0 and over_budget() and not essential:
            print(f"   ⚠ {label}: run is at ${run_cost():.2f}, over the ${RUN_BUDGET_USD:.2f} "
                  f"escalation budget; not sending this part to the strong model")
            break
        if step:
            print(f"   ↻ {label}: retrying on {model} at effort {eff}")
        try:
            part = _stream_claude(client, messages, ceiling, model=model, effort=eff, label=label)
            if _part_usable(part, keys):
                return part
            last = ValueError("the reply carried none of the keys asked for")
            if TOKEN_LEDGER and TOKEN_LEDGER[-1].get("call") == label:
                pass                      # a parsed reply; it stays counted as ok
            print(f"   ⚠ {label}: {last}")
        except anthropic.BadRequestError:
            raise                         # a programming error; no retry fixes a 400
        except (json.JSONDecodeError, ValueError, RuntimeError) as e:
            last = e
        except _STREAM_ERRORS + (anthropic.APIStatusError,) as e:
            last = e
            print(f"   ⚠ {label}: API error ({type(e).__name__}): {str(e)[:160]}")
            time.sleep(3)
    if essential:
        raise RuntimeError(f"the {label} request produced nothing usable: {last}")
    print(f"   ⚠ {label}: no usable reply; its lists are left empty")
    return {}


# ─────────────────────────────────────────────────────────────────────────────
# ENGLISH REPAIR
# ─────────────────────────────────────────────────────────────────────────────
#
# Test 3 (Dec 4 2026): at low effort the Taiwan request wrote three bodies and a
# coverage line in Chinese, copying the article instead of translating it. The
# reader-facing fields must be English; the original-language fields
# (original_headline, original_quote, original_zh) are where vernacular text
# belongs. One small request translates whatever slipped through. Whatever it
# cannot fix is dropped by run._gate_english.

_NON_LATIN_RE = re.compile(
    r"[\u0900-\u0dff\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff"
    r"\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]")
# Reader-facing fields that must be in English, by section.
ENGLISH_FIELDS = {
    "top_stories": ("headline", "body"),
    "editorials": ("headline", "quote"),
    "official_line": ("topic", "statement"),
    "prc_visits": ("detail",),
}
_REGIONAL_ENGLISH = ("headline", "body_text")
REPAIR_MAX_TOKENS = 8000


def not_english(text) -> bool:
    """True when a fifth or more of the letters are in a non-Latin script."""
    t = re.sub(r"\s+", "", str(text or ""))
    if len(t) < 6:
        return False
    return len(_NON_LATIN_RE.findall(t)) / len(t) >= 0.2


def _english_slots(digest: dict) -> list:
    """(container, field) pairs whose text is not English."""
    slots = []
    sections = dict(ENGLISH_FIELDS)
    for region in REGIONAL_REGIONS:
        for kind in ("government", "press"):
            sections[f"{region}_{kind}"] = _REGIONAL_ENGLISH
    for sec, fields in sections.items():
        for item in digest.get(sec) or []:
            if not isinstance(item, dict):
                continue
            for f in fields:
                if not_english(item.get(f)):
                    slots.append((item, f))
            if sec == "top_stories":
                for c in item.get("coverage") or []:
                    if isinstance(c, dict) and not_english(c.get("line")):
                        slots.append((c, "line"))
    return slots


def repair_english(client, digest: dict) -> int:
    """Translate reader-facing fields that came back in another language.
    Returns how many were fixed. Never raises: run._gate_english drops what
    is left."""
    slots = _english_slots(digest)
    if not slots or client is None:
        return 0
    req = [{"id": i, "text": str(c[f])} for i, (c, f) in enumerate(slots)]
    prompt = ("THIS REQUEST: TRANSLATION ONLY. Each entry below is a field of today's brief "
              "that must be in English and was written in another language. Translate each "
              "faithfully into plain English, meaning for meaning, keeping every name, number "
              "and date, adding nothing. Keep quotation marks where the text has them. "
              'Return ONE JSON object: {"items": [{"id": <id>, "en": "<English>"}]}.\n\n'
              + json.dumps(req, ensure_ascii=False, indent=1))
    try:
        out = _stream_claude(client, [{"role": "user", "content": prompt}],
                             max_tokens=REPAIR_MAX_TOKENS, retries=1, model=FAST_MODEL,
                             effort="low", label="english")
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ English repair failed ({type(e).__name__}); untranslated items will be dropped")
        return 0
    fixed = 0
    for row in (out or {}).get("items") or []:
        try:
            i = int(row.get("id"))
        except (TypeError, ValueError, AttributeError):
            continue
        en = str(row.get("en") or "").strip()
        if 0 <= i < len(slots) and en and not not_english(en):
            c, f = slots[i]
            c[f] = en
            fixed += 1
    print(f"   ✓ English repair: {fixed} of {len(slots)} field(s) translated")
    return fixed


def _generate_split(client, payload: dict, date_str: str, db_context: str = "",
                    feedback=None, previous: dict | None = None) -> dict:
    """Frame first, then the three regions at the same time, then the merge."""
    import concurrent.futures as cf
    sel = select_for_split(payload)
    _SHOWN.update(urls=split_urls(sel), payload=id(payload))
    n_frame = sum(len(g) for g in _split_groups(sel)[:10])
    n_regions = {r: sum(len(v) for v in sel["regions"][r].values()) for r in REGIONAL_REGIONS}
    print(f"   {len(corpus_articles(payload))} articles collected; split prompts: frame "
          f"{n_frame}, " + ", ".join(f"{r} {n}" for r, n in n_regions.items())
          + f" ({len(_SHOWN['urls'])} different articles"
          + ("" if sel["enriched"] else "; NO article has fetched text, nothing is filtered")
          + ")")
    mc = sel.get("multi_capital") or []
    print(f"   Stories carried in two or more places (BLOCK M): {len(mc)}"
          + "".join(f"\n     - {g['id']}: {', '.join(g['places'])}: "
                    f"{str(g['articles'][0].get('title'))[:70]}" for g in mc))
    shared = shared_reference(date_str)
    frame = _run_part(
        client, "frame", shared,
        build_frame_prompt(payload, date_str, sel, db_context, feedback, previous),
        FRAME_MAX_TOKENS, FRAME_EFFORT, ("top_stories",), essential=True)
    taken = frame_taken(frame)

    def _region(region: str) -> dict:
        # A region with no articles (Taiwan and India since Dec 8 2026: the
        # collector no longer reads them) costs no request.
        if not any(sel["regions"][region].get(k) for k in ("government", "press", "editorial", "business", "party")):
            return {}
        try:
            return _run_part(
                client, region, shared,
                build_region_prompt(payload, date_str, sel, region, taken, feedback, previous),
                REGION_MAX_TOKENS[region], REGION_EFFORT,
                (f"{region}_government", f"{region}_press", "editorials"))
        except anthropic.BadRequestError:
            raise
        except Exception as e:                               # noqa: BLE001
            print(f"   ⚠ {region}: {type(e).__name__}: {str(e)[:200]}")
            return {}

    def _visits() -> dict:
        try:
            return _run_part(client, "visits", shared,
                             build_visits_prompt(payload, date_str, taken.get("visits") or []),
                             VISITS_MAX_TOKENS, REGION_EFFORT, ("prc_visits",),
                             first_model=EXTRACT_MODEL)
        except anthropic.BadRequestError:
            raise
        except Exception as e:                               # noqa: BLE001
            print(f"   ⚠ visits: {type(e).__name__}: {str(e)[:200]}")
            return {}

    def _beijing() -> dict:
        try:
            return _run_part(client, "beijing", shared,
                             build_beijing_prompt(sel, date_str, (frame or {}).get("official_line") or []),
                             BEIJING_MAX_TOKENS, REGION_EFFORT, ("official_line",),
                             first_model=EXTRACT_MODEL)
        except anthropic.BadRequestError:
            raise
        except Exception as e:                               # noqa: BLE001
            print(f"   ⚠ beijing: {type(e).__name__}: {str(e)[:200]}")
            return {}

    with cf.ThreadPoolExecutor(max_workers=len(REGIONAL_REGIONS) + 2) as ex:
        futures = {r: ex.submit(_region, r) for r in REGIONAL_REGIONS}
        vfut = ex.submit(_visits)
        bfut = ex.submit(_beijing)
        regions = {r: f.result() for r, f in futures.items()}
        visits_part = vfut.result()
        beijing_part = bfut.result()
    extra = [o for o in (beijing_part.get("official_line") or []) if isinstance(o, dict)]
    if extra:
        frame = dict(frame)
        have = list(frame.get("official_line") or [])
        seen = {(str(o.get("url") or ""), _norm_stmt(o.get("statement"))) for o in have if isinstance(o, dict)}
        seen_stmt = {_norm_stmt(o.get("statement")) for o in have if isinstance(o, dict)}
        for o in extra:
            k = _norm_stmt(o.get("statement"))
            if k and k not in seen_stmt and (str(o.get("url") or ""), k) not in seen:
                have.append(o)
                seen_stmt.add(k)
        frame["official_line"] = have
    if visits_part.get("prc_visits"):
        frame = dict(frame)
        frame["prc_visits"] = list(frame.get("prc_visits") or []) + [
            v for v in visits_part["prc_visits"] if isinstance(v, dict)]
    if not any(regions.values()):
        raise RuntimeError("no regional request returned a usable reply")
    digest = merge_parts(frame, regions, payload, date_str)
    repair_english(client, digest)
    digest["story_count"] = len(_SHOWN["urls"])
    print(f"   ✓ ~{_count_digest_words(digest)} words before the gates ({_shape(digest)}, "
          f"{len(digest.get('editorials') or [])} editorials, "
          f"{len(digest.get('prc_visits') or [])} prc_visits)")
    return digest


# ─────────────────────────────────────────────────────────────────────────────
# THE SINGLE-CALL PATH: the fallback when the split path raises
# ─────────────────────────────────────────────────────────────────────────────

def _generate_single(client, payload: dict, date_str: str, db_context: str = "") -> dict:
    """One prompt, one reply. Retries on failure and enforces content minimums."""
    user_prompt = build_user_prompt(payload, date_str, db_context=db_context)
    _SHOWN.update(urls=None, payload=None)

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
            effort = (FAST_EFFORT if attempt == 0 else RETRY_EFFORT) if cheap else _EFFORT
            if not cheap and over_budget() and best_digest:
                print(f"   ⚠ Run is at ${run_cost():.2f}, over the ${RUN_BUDGET_USD:.2f} "
                      f"escalation budget; keeping the best attempt (~{best_word_count} words)")
                return best_digest

            if attempt == 0 or digest is None:
                digest = _call_claude(
                    client, user_prompt, model=retry_model, effort=effort,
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
                digest = _stream_claude(client, messages, model=retry_model, effort=effort)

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
            # is for.
            digest = None
            if attempt < MAX_ATTEMPTS - 1:
                print(f"   ⚠ Unparseable reply ({str(e)[:700]}), retrying")
                time.sleep(2)
            elif best_digest:
                print("   ⚠ Final attempt unparseable; using best earlier attempt")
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


# ─────────────────────────────────────────────────────────────────────────────
# MAIN ENTRY
# ─────────────────────────────────────────────────────────────────────────────

def generate_digest(payload: dict, db_context: str = "", client=None) -> dict:
    """Return the structured digest JSON: the split path (a frame request,
    then one request per region, all on the fast model), and the single-call
    path when the split path raises. `client` is for tests."""
    client = client or _client()
    date_str = _today_str()
    try:
        digest = _generate_split(client, payload, date_str, db_context)
    except Exception as e:                                   # noqa: BLE001
        print(f"   ⚠ Split generation failed ({type(e).__name__}: {str(e)[:240]}); "
              f"falling back to the single-call path")
        digest = _generate_single(client, payload, date_str, db_context)
    print("   API calls so far (failed calls are counted):")
    for line in cost_lines():
        print(line)
    return digest


def _regenerate_single(client, payload: dict, date_str: str, previous_digest: dict,
                       warnings: list[str], model: str, db_context: str = "") -> dict:
    user_prompt = build_user_prompt(payload, date_str, db_context=db_context)
    _SHOWN.update(urls=None, payload=None)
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
        "- No url twice; no outlet more than twice in one press list; no story twice in one "
        "list; a regional list never repeats a top story (use that story's coverage).\n"
        "- There is no also_today list. Do not return one.\n"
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
    strong = model == PRIMARY_MODEL
    return _stream_claude(client, messages,
                          MAX_OUTPUT_TOKENS if strong else FAST_MAX_OUTPUT_TOKENS,
                          model=model, effort=_EFFORT if strong else FAST_EFFORT,
                          label="regen")


def regenerate_digest(payload: dict, previous_digest: dict, warnings: list[str],
                      attempt: int = 0, db_context: str = "", client=None) -> dict:
    """Re-generate with validator feedback.

    The first regeneration reruns the split path on the fast model, each
    request carrying the findings and the part of the previous digest it
    owns: most validation failures are a list under its minimum or items
    whose URL is not in the input, which the fast model fixes when told
    exactly what broke. The second goes to the strong model in one call,
    unless the run is over its escalation budget, in which case it stays on
    the fast model.
    """
    client = client or _client()
    date_str = _today_str()
    strong = attempt >= 1
    if strong and over_budget():
        print(f"   ⚠ Run is at ${run_cost():.2f}, over the ${RUN_BUDGET_USD:.2f} escalation "
              f"budget; regenerating on the fast model")
        strong = False
    print(f"   ↻ Regenerating on {PRIMARY_MODEL if strong else FAST_MODEL} "
          f"with {len(warnings)} validator finding(s)")
    try:
        if strong:
            return _regenerate_single(client, payload, date_str, previous_digest, warnings,
                                      PRIMARY_MODEL, db_context)
        try:
            return _generate_split(client, payload, date_str, db_context,
                                   feedback=warnings, previous=previous_digest)
        except Exception as e:                               # noqa: BLE001
            print(f"   ⚠ Split regeneration failed ({type(e).__name__}: {str(e)[:200]}); "
                  f"using the single-call path")
            return _regenerate_single(client, payload, date_str, previous_digest, warnings,
                                      FAST_MODEL, db_context)
    finally:
        print("   API calls so far (failed calls are counted):")
        for line in cost_lines():
            print(line)
