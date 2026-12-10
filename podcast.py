"""The China Daily Brief, read aloud.

Turns a day's digest into a spoken script and, when a voice provider is
configured, into an MP3 published beside the issue with a podcast feed.
The voice, the pacing and the safeguards are shared with the sibling daily
briefs; the segments are this brief's own.

The script is assembled from the digest itself. No model rewrites it, and
that is a deliberate constraint rather than a shortcut: every sentence a
listener hears is a sentence the brief printed, reordered and cleaned up for
the ear. The audio therefore cannot assert anything the text did not, which is
what SOURCE-OR-SKIP requires and what a "rewrite it as a podcast" prompt would
quietly give up. The only words added are fixed cues ("What China did.",
"From Taiwan's press.", "From Taipei Times:") that carry no fact beyond a
field the brief already printed.

Nothing here can stop a send. Every entry point returns None or an empty
result on failure, and run.py treats the audio as a convenience: a missing
episode costs one day of listening, never the brief.

Configuration (all optional; with none set, the script is built and no audio
is made):
    ELEVENLABS_API_KEY   enables synthesis (voice: DEFAULT_ELEVEN_VOICE, or ELEVENLABS_VOICE_ID)
    ELEVENLABS_MODEL     pins one model instead of trying ELEVEN_MODELS in order
    OPENAI_API_KEY       not used unless TTS_PROVIDER=openai is set deliberately
    PODCAST_OP3          download counting via op3.dev on enclosures; on unless 0/false/off
    TTS_MODEL, TTS_VOICE, TTS_STYLE   the OpenAI path only
    TTS_PACE             pace applied after synthesis, pitch unchanged

Around each MP3, listen.py publishes chapters (JSON and ID3), a VTT
transcript, show notes and the player page the email's Listen bar opens.
"""
from __future__ import annotations

import html as _html
import json
import unicodedata
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape as _xml

SHOW = "China Daily Brief"
CHAIR = "CSIS Freeman Chair"
DEFAULT_WEB_BASE = "https://andysaulim.github.io/Daily-China-Digest"

SPOKEN_WPM = 155            # measured pace of the default voice, for estimates
CHUNK_CHARS = 800           # a short paragraph per request; see _chunks
MIN_COVERAGE = 0.8          # a request whose audio is shorter than this share
                            # of its expected length is redone: a voice speaking
                            # quickly lands near 0.9, a skipped passage well below.
                            # At 0.6 a request that lost a quarter of its words
                            # passed, and 17% of a test episode vanished unremarked.
PUBLISH_COVERAGE = 0.75     # after retries, below this the episode is withheld
FEED_EPISODES = 30          # what the feed advertises; the workflow prunes the rest
DEFAULT_MODEL = "gpt-4o-mini-tts"
DEFAULT_VOICE = "marin"          # OpenAI's recommended voice for quality narration
FALLBACK_VOICE = "ash"           # if the model ever refuses the default
SEGMENT = "---"                  # a line on its own: a segment break, voiced as a pause
# Pauses are exact: each request's own leading and trailing silence is
# trimmed in _master before these are put in. Before that trim, a voice's
# ~0.3 s of padding at each end turned a 1.5 s segment break into about two
# seconds of dead air, fifteen times an episode. Radio leaves about a second
# between stories when there is no music to fill it.
PAUSE_PARAGRAPH = 0.6            # seconds of silence between requests within a segment
PAUSE_SEGMENT = 1.2              # ... and between segments
EDGE_SILENCE = 0.08              # kept at each end of a request when trimming
SILENCE_LEVEL = 330              # |sample| below this (about -40 dBFS) counts as silence
PCM_RATE = 24000                 # OpenAI's native speech rate; everything is mixed at it
LAST_ERROR = ""              # why the most recent synthesis produced nothing
# How the voice reads, sent with every request to models that take it. The
# default is the conversational public-radio register rather than a newsreader:
# unhurried, warm and curious, the way a host talks to one listener. It is a
# description of a style, deliberately not of any particular person: cloning
# or imitating a real host's voice is outside what the providers permit and
# would let listeners mistake the brief for someone else's programme.
# Override per repo with the TTS_STYLE variable; no code change needed.
DELIVERY = ("You are the host of a daily news podcast for senior policymakers, talking "
            "to one listener you respect. Calm, warm and unhurried: a measured pace, "
            "slower than conversation, so every sentence lands. Take a breath between "
            "sentences. Slow down for names, numbers and quotes, and pause briefly "
            "before them. Never rush a list or the end of a sentence. Engaged and "
            "curious, never theatrical, never a newsreader's monotone. Pronounce "
            "Chinese, Taiwanese, Indian and Southeast Asian names carefully, "
            "family name first where the text gives it first.")
# ElevenLabs is the only voice in normal use (see synthesize). Models are tried
# in order until one is accepted.
ELEVEN_MODELS = ("eleven_v4", "eleven_v3", "eleven_multilingual_v2")
# A stock voice chosen by the editor from a
# voice audition: a calm, mature narrator with precise articulation, picked
# for a listener used to audiobooks. It is a library voice, not a clone of
# anyone. The ELEVENLABS_VOICE_ID variable overrides it.
DEFAULT_ELEVEN_VOICE = "68sMPAsdt7bCNPLgaEmA"
ELEVEN_CHUNK_CHARS = 2400        # stitched requests, so fewer, longer ones sound better
ELEVEN_SPEED = 0.95              # the voice's own pace setting; 1.0 is its natural pace
# The voice model's own pace is a suggestion it does not always take; this is
# applied after, pitch unchanged. 1.0 leaves it alone; TTS_PACE overrides.
DEFAULT_PACE = 0.92
# The AI disclosure. Printed in the feed and on the player page; the spoken
# form is a short phrase inside the fixed opening line, so a listener hears it
# in the first five seconds without a disclaimer read at them.
DISCLOSURE = (f"This is an AI-narrated edition of today's {SHOW} "
              f"from the {CHAIR}.")
SPOKEN_DISCLOSURE = "read by an AI voice"



def opening_line(when: str) -> str:
    """The fixed first line of every script: the show, the disclosure, the date."""
    return f"This is the {SHOW} from the {CHAIR}, {SPOKEN_DISCLOSURE}. It's {when}."


# ── Making text speakable ────────────────────────────────────────────────────
#
# The house rules for what a voice is sent. Everything here changes how a
# sentence is written, never what it says.
#
#   Numbers      digits, as printed; "%" is "percent"; "-7.6%" is "down 7.6 percent"
#   Money        "$84.7B" and "$84.7 billion" are "84.7 billion dollars"; "NT$" is
#                "New Taiwan dollars"; RMB and CNY are "yuan"; Rs and INR are
#                "rupees"; "~" is "about"
#   Dates        month names in full ("Dec 3" is "December 3"); ranges with "to"
#                ("Dec 13-15" is "December 13 to 15"); "Q3" is "the third quarter"
#   Acronyms     a listener decodes institution acronyms worse than a reader, so
#                they are expanded (PLA, MAC, MEA, TAO, EEZ, ADIZ, CCG, LAC...).
#                Those everyone in the field says as a word or as letters stay:
#                ASEAN as a word, KMT and DPP as letters (see for_voice), CSIS,
#                AI. "US" and "UN" gain their dots so no voice says "us" or "un".
#   Characters   no em dash, middle dot, arrow, bracket, slash, asterisk, URL or
#                handle reaches the voice or the transcript, and no Chinese,
#                Japanese, Korean, Indic, Thai, Lao, Khmer or Burmese script:
#                an English voice mangles it, and the brief prints the English
#                beside every original. The original-language FIELDS
#                (original_headline, original_zh, original_quote) are never read
#                at all, which is what keeps Vietnamese, Malay, Indonesian and
#                Tagalog originals (Latin script, so no filter catches them) off
#                the air.
#
# Pronunciation is handled by respelling in for_voice(), never by markup: the
# eleven_v3 family ignores SSML <phoneme> tags, and an unsupported tag is read
# aloud or dropped unpredictably. The transcript keeps the standard spelling.

# Scripts an English voice cannot read: Indic (Devanagari through Sinhala),
# Thai, Lao, Tibetan, Burmese, Hangul jamo, Khmer, CJK punctuation, kana,
# bopomofo, Hangul, CJK ideographs, compatibility forms and full-width forms.
_NON_LATIN = re.compile(
    "[ऀ-෿฀-໿ༀ-࿿က-႟ᄀ-ᇿក-៿"
    "᧠-᧿⺀-⿟　-ヿ㄀-㆏ㆠ-ㇿ㈀-鿿"
    "ꥠ-꥿ꩠ-ꩿ가-퟿豈-﫿︰-﹏＀-￯"
    "\U00020000-\U0003ffff]+")
# The fields that hold an outlet's or a ministry's words in the original
# language. Never spoken, whatever script they are in.
ORIGINAL_FIELDS = ("original_headline", "original_zh", "original_quote")

_URL = re.compile(r"https?://\S+|\bwww\.\S+")
_URL_POINTER = re.compile(
    r"(?:\b(?:[Rr]ead more|[Mm]ore|[Ss]ee|[Dd]etails|[Ss]ource|[Ll]ink|[Ff]ull text|[Aa]vailable)\b[^.!?]{0,24}?)?"
    r"(?:\b(?:at|here|via|on)\b\s*:?\s*)?(?:https?://\S+|\bwww\.\S+)")
_MONEY = re.compile(r"(?:US)?\$\s?(\d[\d,]*(?:\.\d+)?)\s?(tn|T|bn|B|mn|M|K|k|trillion|billion|million)\b")
_DOLLARS = re.compile(r"(?:US)?\$\s?(\d[\d,]*(?:\.\d+)?)(?![\d.,]*\s?(?:tn|T|bn|B|mn|M|K|k|trillion|billion|million)\b)")
_UNITS = {"tn": "trillion", "t": "trillion", "bn": "billion", "b": "billion",
          "mn": "million", "m": "million", "k": "thousand",
          "trillion": "trillion", "billion": "billion", "million": "million"}
# ROK / DPRK (they reach this brief through regional coverage) become the
# adjective form only before a noun known to follow them ("ROK soldiers", "DPRK territory"). Everything else gets the
# noun. The first version guessed the other way: adjective unless the next
# word was a known verb: and headlines are full of verbs no list anticipates:
# "DPRK rejects ROK mine investigation" came out as "North Korean rejects".
# Wrong in this direction is ungrammatical; wrong in the other is merely terse.
_ADJ_BEFORE = {
    "soldiers", "troops", "forces", "military", "army", "navy", "air",
    "territory", "waters", "border", "side", "statement", "statements",
    "officials", "official", "government", "authorities", "leader",
    "leadership", "delegation", "defense", "defence", "embassy", "envoy",
    "nationals", "citizens", "people", "regime", "media", "missile",
    "missiles", "nuclear", "economy", "president", "prime", "pm", "foreign",
    "unification", "intelligence", "coast", "state", "special", "joint",
    "national", "constitutional", "supreme", "ministry", "ministries",
    "counterpart", "counterparts", "workers", "companies", "firms", "exports",
    "imports", "warships", "drones", "hackers", "spy", "agents", "defector",
    "defectors", "fishing", "vessel", "vessels", "ship", "ships", "warplanes",
    # Added after reading five issues aloud: "South Korea sovereignty",
    # "the sixth North Korea weapons event", "North Korea soldier".
    "sovereignty", "territorial", "weapon", "weapons", "soldier", "testing",
    "provocation", "provocations",
    "response", "position", "policy", "officer", "officers", "diplomat",
    "diplomats", "lawmakers", "voters", "public", "nationals", "ambassador",
    "artillery", "submarine", "submarines", "torpedo", "cyber", "hacking",
    "laborers", "labourers", "restaurant", "refugees", "multilateral",
    "microsatellite", "satellite", "satellites", "economic", "business",
    "businesses", "industry", "industries", "shipbuilders", "shipyards",
    "chipmakers", "automakers", "investors", "investment", "stocks",
    "currency", "trade", "steel", "auto", "autos", "semiconductor",
}


_NOUN_NEXT = {"and", "or", "but", "has", "is", "was", "will", "would", "can", "could", "may",
              "must", "should", "did", "does", "do", "had", "have", "are", "were", "itself",
              "ties", "relations", "alone", "also", "first", "now", "again", "still", "says",
              "said", "say", "agree", "agreed", "sign", "signed", "hold", "held", "plans"}


def _country(text: str, abbr: str, noun: str, adjective: str) -> str:
    """ROK -> "South Korea" or "South Korean", by the word that follows.

    The adjective before a noun ("ROK sovereignty", "ROK Finance Minister"),
    the noun before a verb, a preposition or punctuation ("DPRK rejects",
    "ties with the ROK."). A third-person verb ends in -s or -ed; a plural
    noun that also does is listed in _ADJ_BEFORE.
    """
    def repl(m: re.Match) -> str:
        nxt = (m.group(1) or "").strip()
        w = nxt.lower().split("'")[0].split("’")[0]
        if not w:
            adj = False
        elif w in _ADJ_BEFORE:
            adj = True
        elif nxt[:1].isupper():
            adj = True                                          # "ROK Defense Ministry"
        elif w in _NOT_A_NOUN or w in _NOUN_NEXT or w.endswith("ed") or w.isdigit() \
                or (w.endswith("s") and not w.endswith("ss")):
            adj = False
        else:
            adj = True                                          # "ROK democratization movements"
        return (adjective if adj else noun) + (m.group(1) or "")
    return re.sub(rf"\b{abbr}\b(\s+[\w'’]+|(?=[^\w]|$))", repl, text)


_NOT_A_NOUN = {"in", "to", "of", "for", "and", "or", "a", "an", "the", "on",
               "over", "by", "from", "with", "per", "at", "as", "this", "last",
               "next", "is", "was", "will", "would", "through", "since", "into",
               "annually", "a", "each", "this", "that", "until", "by", "between"}
_DETERMINERS = {"a", "an", "the", "its", "their", "his", "her", "our", "this", "that",
                "each", "every", "another", "beijing's", "china's", "taipei's",
                "taiwan's", "delhi's", "india's", "manila's", "hanoi's", "jakarta's",
                "washington's", "tokyo's"}

_MONTH_NAMES = {"Jan": "January", "Feb": "February", "Mar": "March", "Apr": "April",
           "Jun": "June", "Jul": "July", "Aug": "August", "Sep": "September",
           "Oct": "October", "Nov": "November", "Dec": "December"}
_MONTH_ABBR = r"(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)"
_ORDINAL = {"1": "first", "2": "second", "3": "third", "4": "fourth"}
# Acronyms a reader decodes and a listener can't: (pattern, singular, plural).
# Applied after the institution expansions.
_SPOKEN_NAMES = (("EEZ", "exclusive economic zone", "exclusive economic zones"),
                 ("ADIZ", "air defense identification zone", "air defense identification zones"),
                 ("EAM", "External Affairs Minister", None),
                 ("IRBM", "intermediate-range missile", "intermediate-range missiles"),
                 ("ICBM", "intercontinental ballistic missile", "intercontinental ballistic missiles"),
                 ("SLBM", "submarine-launched ballistic missile", "submarine-launched ballistic missiles"),
                 ("SRBM", "short-range ballistic missile", "short-range ballistic missiles"),
                 ("HGV", "hypersonic glide vehicle", "hypersonic glide vehicles"),
                 ("LNG", "liquefied natural gas", None),
                 ("SOE", "state-owned enterprise", "state-owned enterprises"),
                 ("FDI", "foreign direct investment", None),
                 ("FTA", "free trade agreement", "free trade agreements"),
                 ("EV", "electric vehicle", "electric vehicles"),
                 ("COC", "code of conduct", None),
                 ("RMB", "renminbi", None),
                 ("FT", "the Financial Times", None), ("WSJ", "the Wall Street Journal", None),
                 ("NYT", "the New York Times", None), ("WaPo", "the Washington Post", None),
                 ("IT", "I.T.", None),
                 ("LOI", "letter of intent", "letters of intent"),
                 ("MOU", "memorandum of understanding", "memorandums of understanding"),
                 ("FY", "fiscal", None), ("YoY", "year on year", None), ("yoy", "year on year", None))
# Institutions: the expansion takes "the" where English needs it ("PLA said"
# is "the People's Liberation Army said"; "PLA drills" stays "People's
# Liberation Army drills"). Longest first where one is a prefix of another.
# CNA and AFP are left as letters on purpose: each names two different bodies
# in this brief (Taiwan's Central News Agency and Singapore's CNA; the French
# wire and the Armed Forces of the Philippines), and a wrong expansion is a
# wrong attribution.
_INSTITUTIONS = (("PLAAF", "People's Liberation Army Air Force", True),
                 ("PLAN", "People's Liberation Army Navy", True),
                 ("PLA", "People's Liberation Army", True),
                 ("MAC", "Mainland Affairs Council", True),
                 ("MEA", "Ministry of External Affairs", True),
                 ("TAO", "Taiwan Affairs Office", True),
                 ("CCG", "China Coast Guard", True),
                 ("PCG", "Philippine Coast Guard", True),
                 ("CGA", "Coast Guard Administration", True),
                 ("NSB", "National Security Bureau", True),
                 ("NSC", "National Security Council", True),
                 ("LAC", "Line of Actual Control", True),
                 ("BRI", "Belt and Road Initiative", True),
                 ("UNCLOS", "U.N. Convention on the Law of the Sea", True),
                 ("UNSC", "U.N. Security Council", True),
                 ("IAEA", "International Atomic Energy Agency", True),
                 ("CCP", "Chinese Communist Party", True),
                 ("CPC", "Communist Party of China", True),
                 ("DFA", "Department of Foreign Affairs", True),
                 ("PTI", "Press Trust of India", True),
                 ("SCMP", "South China Morning Post", True),
                 ("WPS", "West Philippine Sea", True),
                 ("SCS", "South China Sea", True),
                 ("MOFCOM", "Commerce Ministry", True),
                 ("MOFA", "Foreign Ministry", True), ("MFA", "Foreign Ministry", True),
                 ("MND", "Defense Ministry", True),
                 ("DOJ", "Justice Department", True),
                 ("USTR", "U.S. Trade Representative", True),
                 ("OFAC", "Treasury's sanctions office", False))
# Currencies written before the amount with a letter prefix on the dollar sign.
_PREFIXED_DOLLARS = {"NT": "New Taiwan dollars", "HK": "Hong Kong dollars", "S": "Singapore dollars"}
_AMOUNT = r"(\d[\d,]*(?:\.\d+)?(?:\s(?:lakh crore|crore|lakh|thousand|million|billion|trillion))?)"

_ARTICLE_BEFORE = re.compile(r"\b(?:the|a|an|its|their|his|her)\s+$", re.I)
_PREP_BEFORE = re.compile(r"\b(?:by|of|from|to|at|with|for|in|on|and|or|under|between|against|told|"
                          r"says|said|urged|asked|warned|that|as|via|before|after|toward|towards|"
                          r"within|across|without)\s+$", re.I)
_VERB_AFTER = re.compile(r"^(?:'s\s+)?\s*(?:[a-z]+ly\s+)?(?:is|was|has|had|have|are|were|will|would|said|says|could|can|"
                         r"may|must|should|did|does|[a-z]+ed)\b")
_TITLES = (("Lt. Gen.", "Lieutenant General"), ("Maj. Gen.", "Major General"),
           ("Brig. Gen.", "Brigadier General"), ("Gen.", "General"), ("Adm.", "Admiral"),
           ("Rep.", "Representative"), ("Sen.", "Senator"), ("Gov.", "Governor"),
           ("Amb.", "Ambassador"), ("Col.", "Colonel"), ("Lt.", "Lieutenant"))
_DAY_ABBR = {"Tue": "Tuesday", "Tues": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday",
             "Thur": "Thursday", "Thurs": "Thursday"}


def _institution(text: str, abbr: str, name: str, article: bool) -> str:
    def repl(m: re.Match) -> str:
        before, after = m.string[:m.start()], m.string[m.end():]
        if not article or _ARTICLE_BEFORE.search(before):
            return name
        if not before.strip() or before.rstrip()[-1] in ".!?\"“":
            return "The " + name
        if before.rstrip()[-1] in ":;":
            return "the " + name
        if _PREP_BEFORE.search(before) or _VERB_AFTER.match(after):
            return "the " + name
        return name
    return re.sub(rf"\b{abbr}\b", repl, text)


def _money(m: re.Match) -> str:
    """$22.3B -> "22.3 billion dollars", or "dollar" when it modifies a noun.

    It modifies a noun when a noun follows it: "a $350B
    pledge", "the $150B shipbuilding component", "extend $10B currency swap".
    Before a verb or a preposition it is an amount ("totaling $49.9B announced
    in October"), which the first version read as "49.9 billion dollar announced".
    """
    amount = m.group(1)
    unit = _UNITS[m.group(2).lower()] if m.lastindex and m.lastindex >= 2 and m.group(2) else ""
    before = [w.lower().strip(",") for w in m.string[:m.start()].split()[-3:]]
    nxt = re.match(r"\s+([A-Za-z][\w-]*)", m.string[m.end():])
    det = -1
    for i, w in enumerate(before):
        if w in _DETERMINERS or w.endswith(("'s", "’s")):
            det = i
    np_ok = det >= 0 and not any(w in _NOT_A_NOUN or w.endswith("ed") for w in before[det + 1:])
    word = nxt.group(1) if nxt else ""
    noun_next = (bool(word) and word.lower() not in _NOT_A_NOUN | {"up", "down", "last", "more", "less"}
                 and not word.endswith(("ed", "ing", "ly")))
    # A lower-case noun straight after the amount is what it modifies
    # ("extend $10B currency swap"); after a determiner a capitalised one too.
    as_adjective = noun_next and (word[:1].islower() or np_ok)
    if not unit and amount.replace(",", "") in ("1", "1.0", "1.00"):
        return "1 dollar"
    return f"{amount} {unit + ' ' if unit else ''}dollar{'' if as_adjective else 's'}"


_SENT_ABBR = re.compile(r"(?:\b(?:U\.S|U\.N|U\.K|N\.K|I\.T|a\.m|p\.m|Gen|Lt|Col|Adm|Rep|Sen|Gov|Amb|Dr|Mr|"
                        r"Ms|Mrs|St|No|Jr|Sr|vs|etc|Inc|Corp|Co|e\.g|i\.e|Jan|Feb|Mar|Apr|Jun|Jul|"
                        r"Aug|Sept?|Oct|Nov|Dec)\.|\b[A-Z]\.)$")


def _sentences(text: str) -> list[str]:
    """Split prose into sentences without breaking at "U.S." or "Gen."."""
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘])|(?<=[.!?][\"'”’])\s+", str(text or "").strip())
    out: list[str] = []
    for p in parts:
        if not p:
            continue
        if out and _SENT_ABBR.search(out[-1]):
            out[-1] += " " + p
        else:
            out.append(p)
    return out


def _clip(text: str, max_words: int) -> str:
    """Whole sentences from the start, up to max_words; always at least one.

    Nothing is reworded: a long item loses its later sentences, so whatever is
    read is still the brief's own text.
    """
    out, n = [], 0
    for s in _sentences(text):
        w = len(s.split())
        if out and n + w > max_words:
            break
        out.append(s)
        n += w
    return " ".join(out)


def speakable(text: str) -> str:
    """Rewrite a printed sentence so a speech engine says it the way a reader means it.

    Only presentation changes, never wording or facts. See the house rules
    above. Markdown emphasis goes, because the engine would read the
    asterisks; non-Latin script goes, because an English voice mangles it and
    every such term in the brief is already given in English beside it.
    """
    if not text:
        return ""
    t = _html.unescape(str(text))
    # A link goes, and so does the phrase that only pointed at it ("Read more
    # at https://..."), which would otherwise be read with nothing after it.
    t = _URL_POINTER.sub("", t)
    t = _URL.sub("", t)
    t = re.sub(r"\[([^\]]+)\]\(\s*\)", r"\1", t)               # a markdown link, its URL gone
    t = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", t)
    t = re.sub(r"(?<![\w])_{1,2}([^_]+)_{1,2}(?![\w])", r"\1", t)
    t = re.sub(r"^\s*#+\s+", "", t).replace("`", "")
    t = _NON_LATIN.sub("", t)
    # A translated quote prints as "<original> ['<English>']": keep the English.
    t = re.sub(r"\[\s*['\"‘“]?([^\[\]]*?)['\"’”]?\s*\]", r"\1", t)
    t = re.sub(r"\(\s*[,;/·]+\s*", "(", t)            # "(<original> / MAC)" -> "(MAC)"
    t = re.sub(r"\s*[,;/·]+\s*\)", ")", t)
    t = re.sub(r"\(\s*[,;/·.]*\s*\)", "", t)          # parentheses the original left empty
    t = re.sub(r"^[\s.,;:]+", "", t)                    # punctuation the original left leading
    t = re.sub(r"\s*·\s*", ", ", t)
    t = re.sub(r"\b(20\d\d)-(\d\d)-(\d\d)\b",                         # ISO dates
               lambda m: (f"{datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))):%B} "
                          f"{int(m.group(3))}, {m.group(1)}") if 1 <= int(m.group(2)) <= 12
               and 1 <= int(m.group(3)) <= 31 else m.group(0), t)
    t = re.sub(r"\b(\d)\+(\d)\b", r"\1-plus-\2", t)                   # "2+2 talks"
    t = re.sub(r"\b(\d[\d,.]*)\+(?=\s|$|[,.;])", r"more than \1", t)       # "268+ events"
    # Dashes: an em dash or a spaced en dash between words is a comma to the
    # ear; an unspaced en dash between numbers is a range ("Oct 3–5").
    t = re.sub(r"\s*[—―]\s*|\s+–\s+|\s+--\s+", ", ", t)
    t = re.sub(rf"\b{_MONTH_ABBR}\.?\s*[–-]\s*(?=[A-Z])",
               lambda m: _MONTH_NAMES[m.group(1)[:3]] + " to ", t)                   # "Sep–October"
    t = re.sub(r"(\d)\s*[–−-]\s*(\d)", r"\1 to \2", t)                       # "Oct 3–5"
    t = t.replace("–", "-")
    # Symbols a voice reads literally, or skips.
    t = re.sub(r"\s*(?:→|->|⇒|➔)\s*", " to ", t)
    t = re.sub(r"[▲↑]\s*", "up ", t)
    t = re.sub(r"[▼↓]\s*", "down ", t)
    t = re.sub(r"(\d)\s?MWe\b", r"\1-megawatt", t)
    t = re.sub(r"\s?°\s?C\b", " degrees Celsius", t)
    t = t.replace("°", " degrees").replace("²", "-squared").replace("³", "-cubed")
    t = re.sub(r"[•►▶◆■□●○✓✔#]", " ", t)
    t = re.sub(r"\s*&\s*", " and ", t)
    t = re.sub(r"[~≈]\s*(?=\$?\d)", "about ", t)
    t = re.sub(r"(?<![\w.])\+\s?(\d[\d.,]*)\s?%", r"up \1 percent", t)
    t = re.sub(r"(?<![\w.])[-−]\s?(\d[\d.,]*)\s?%", r"down \1 percent", t)
    t = re.sub(r"(\d)\s?%", r"\1 percent", t)
    t = re.sub(r"(\d)\s?(?:pp|ppt|%p)\b", r"\1 percentage points", t)
    t = re.sub(r"(\d)\s?bps?\b", r"\1 basis points", t)
    # Currencies other than the US dollar, before the dollar rules: "NT$" holds
    # a dollar sign that is not a US one.
    t = re.sub(r"\b(NT|HK|S)\$\s?(\d[\d,]*(?:\.\d+)?)(?:\s?(tn|bn|mn|trillion|billion|million)\b)?",
               lambda m: f"{m.group(2)} {_UNITS[m.group(3).lower()] + ' ' if m.group(3) else ''}"
                         f"{_PREFIXED_DOLLARS[m.group(1)]}", t)
    t = re.sub(r"(\d)\s?bn\b", r"\1 billion", t)
    t = re.sub(r"(\d)\s?mn\b", r"\1 million", t)
    t = re.sub(r"(\d)\s?tn\b", r"\1 trillion", t)
    t = re.sub(rf"(?:\bRMB|\bRmb|\bCNY|\bCNH)\s?{_AMOUNT}", r"\1 yuan", t)
    t = re.sub(rf"{_AMOUNT}\s?(?:RMB|CNY)\b", r"\1 yuan", t)
    t = re.sub(rf"(?:₹|\bRs\.?|\bINR)\s?{_AMOUNT}", r"\1 rupees", t)
    t = re.sub(rf"(?:₱|\bPHP|\bPhp)\s?{_AMOUNT}", r"\1 pesos", t)
    t = _MONEY.sub(_money, t)
    t = _DOLLARS.sub(_money, t)
    t = re.sub(r"(?:₩|\bKRW)\s?(\d[\d,.]*(?:\s(?:thousand|million|billion|trillion))?)", r"\1 won", t)
    t = re.sub(r"(\d[\d,.]*(?:\s(?:thousand|million|billion|trillion))?)\s?KRW\b", r"\1 won", t)
    t = re.sub(r"(\d)\s?(am|pm|a\.m\.|p\.m\.)(?=[\s,.;]|$)",
               lambda m: f"{m.group(1)} {m.group(2)[0].lower()}.m.", t, flags=re.I)
    for short, full in _TITLES:
        t = re.sub(rf"(?<![\w.]){re.escape(short)}\s+(?=[A-Z])", full + " ", t)
    # A gloss in brackets that only repeats the acronym: "Mainland Affairs
    # Council (MAC)", "exclusive economic zone (EEZ)". Read aloud it is the
    # same name twice.
    t = re.sub(r"\s*\((?:[A-Z]{2,7}s?|[A-Z][a-z]?[A-Z]{1,6})\)", "", t)
    t = re.sub(r"\bUS\b", "U.S.", t)
    t = re.sub(r"\bUN\b", "U.N.", t)
    t = re.sub(r"\bU\.S\.(?=[A-Za-z])", "U.S. ", t)
    t = _country(t, "DPRK", "North Korea", "North Korean")
    t = _country(t, "ROK", "South Korea", "South Korean")
    for abbr, name, article in _INSTITUTIONS:
        t = _institution(t, abbr, name, article)
    # "the DPRK said" is English; "the North Korea said" is not. Drop the
    # article before the noun form only: "the North Korean side" keeps it.
    t = re.sub(r"\b[Tt]he ((?:North|South) Korea)\b(?!n)", r"\1", t)
    t = re.sub(r"\bFMs\b", "foreign ministers", t)
    t = re.sub(r"\bFM\b", "Foreign Minister", t)
    t = re.sub(r"\bPM\b", "Prime Minister", t)
    t = re.sub(r"\s+/\s+", " and ", t)                            # "Taipei Times / CNA"
    t = re.sub(r"\bvs\.?(?=\s)", "versus", t)
    t = re.sub(r"\(?\b[A-Z]{3}\d{8,}\b\)?", "", t)                  # wire story IDs
    t = re.sub(r",?\s*@\w+\s*,?", " ", t)                              # social handles
    t = re.sub(rf"\b{_MONTH_ABBR}\.(?=\s+[A-Z])", lambda m: _MONTH_NAMES[m.group(1)[:3]] + ".", t)
    t = re.sub(rf"\b{_MONTH_ABBR}\.?(?=\s+\d|\s*[:;,]|\s*$|\s+20\d\d)",
               lambda m: _MONTH_NAMES[m.group(1)[:3]], t)
    # A weekday abbreviation only where it is one: before a date or a time of
    # day, or after "on". "Thu" alone is a Vietnamese given name (Pham Thu
    # Hang came out as "Pham Thursday Hang").
    t = re.sub(r"\b(Tues|Tue|Wed|Thurs|Thur|Thu)\b\.?(?=,?\s+(?:\d|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|"
               r"Oct|Nov|Dec|morning|afternoon|evening|night))|(?<=\bon )(Tues|Tue|Wed|Thurs|Thur|Thu)\b\.?"
               r"(?!\s+[A-Z])",
               lambda m: _DAY_ABBR[m.group(1) or m.group(2)], t)
    t = re.sub(r"\bQ([1-4])\s+(20\d\d)\b",
               lambda m: f"the {_ORDINAL[m.group(1)]} quarter of {m.group(2)}", t)
    def _quarter(m: re.Match) -> str:
        prev = (m.string[:m.start()].split() or [""])[-1].lower()
        nxt = re.match(r"\s([a-z]+)", m.string[m.end():])
        if nxt and nxt.group(1) not in _NOT_A_NOUN | {"up", "down", "when", "after", "before"}:
            return f"{_ORDINAL[m.group(1)]}-quarter"                 # "Q3 revenue"
        return ("" if prev == "the" else "the ") + f"{_ORDINAL[m.group(1)]} quarter"
    t = re.sub(r"\bQ([1-4])\b", _quarter, t)
    t = re.sub(r"\bthe the\b", "the", t)
    t = re.sub(r"\bFY\s?(20\d\d)\b", r"fiscal \1", t)
    t = re.sub(r"(\d)\s?km\b", r"\1 kilometers", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?)x\b", r"\1 times", t)
    for short, full, plural in _SPOKEN_NAMES:
        if plural:
            t = re.sub(rf"\b{short}s\b", plural, t)
        t = re.sub(rf"\b{short}\b", full, t)
    t = re.sub(r"(?<!\w)the the\b", "the", t, flags=re.I)
    t = re.sub(r"\b(of|from|to|by|at|in|with) [Tt]he (the Financial|the Wall|the New York|the Washington)", r"\1 \2", t)
    t = re.sub(r"\b([A-Za-z]+)/([A-Za-z]+)\b", r"\1 and \2", t)          # "Taiwan/Russia"
    t = t.replace("/", " ")
    t = re.sub(r"\s*\(([^()]{1,60})\)", r", \1,", t)                    # asides, not brackets
    t = re.sub(r"[()\[\]{}]", "", t)
    # Any symbol left (™, †, ★, emoji...) is dropped: a voice either names it
    # or stumbles. Currency signs were turned into words above.
    t = "".join(ch for ch in t if not unicodedata.category(ch).startswith("S") or ch in "'`^")
    t = re.sub(r",\s*([,.;:!?])", r"\1", t)
    # "..., per Xinhua via Reuters and The Star.": a chain of sources read
    # after the claim; the listener needs the first one, said plainly.
    t = re.sub(r",?\s+per ([A-Z][\w.'&-]*(?: (?:of |the )?[A-Z][\w.'&-]*)*)(?: via [^.;]+)?(?=[.;])",
               r", according to \1", t)
    t = re.sub(r",(['’\"]),", r"\1,", t)                  # "'sacred,'," -> "'sacred',"
    # An expanded ministry acronym at the start of a clause needs its article.
    t = re.sub(r"(^|[.:;]\s+)((?:Foreign|Commerce|Defense|Finance) Ministry)", r"\1The \2", t)
    # "South Korea 747 billion dollar energy transition" (from "ROK $747B ...")
    t = re.sub(r"\b((?:North|South) Korea) (\d[\d.,]* (?:thousand|million|billion|trillion) dollar)\b",
               r"\1's \2", t)
    # "an submarine-launched", "a intercontinental": articles fixed after expansion.
    t = re.sub(r"\b([Aa])n (?=(?:submarine|short-range|hypersonic|liquefied|state-owned|free|"
               r"foreign|memorandum|letter|People's|National|Mainland|Ministry|Taiwan|China|"
               r"Philippine|Coast|Line|Belt|Communist|Chinese|Department|Press|South|West|"
               r"Commerce|Foreign|Defense|Justice)\b)", r"\1 ", t)
    t = re.sub(r"\b([Aa]) (?=(?:intermediate|intercontinental|International|I\.T\.|exclusive|"
               r"air defense|External|electric)\b)", r"\1n ", t)
    t = re.sub(r"\b(up|down) \1\b", r"\1", t)
    t = re.sub(r"(^|[.!?]\s+)(the|an?) ", lambda m: m.group(1) + m.group(2).capitalize() + " ", t)
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    t = re.sub(r"([,;:])(?=[A-Za-z])", r"\1 ", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    t = re.sub(r"^[\s.,;:]+", "", t)                    # punctuation a removed original left leading
    t = t.rstrip(",;: ")
    if t and (t[-1] not in ".?!\"'”’" or (t[-1] in "\"'”’" and t[-2:-1] not in ".?!,")):
        t += "."
    return t


# What only the voice hears, applied to each request and never to the script,
# the transcript or the captions, which keep the standard spelling. Plain
# respelling rather than <phoneme> or alias tags, because eleven_v3 ignores
# those tags. All-caps words said as a word go in title case (ASEAN); party
# and state initials said as letters get their dots (KMT, DPP), so no voice
# tries to pronounce them as words. No personal name is respelled yet: none
# has been heard wrong in this brief, and a guessed respelling is worse than
# the voice model's own reading of pinyin.
_SAY_AS = (("ASEAN", "Asean"), ("KMT", "K.M.T."), ("DPP", "D.P.P."), ("TPP", "T.P.P."),
           ("BJP", "B.J.P."), ("PRC", "P.R.C."), ("ROC", "R.O.C."), ("TSMC", "T.S.M.C."),
           ("AFP", "A.F.P."), ("CNA", "C.N.A."), ("UNCLOS", "Unclos"))


def for_voice(text: str) -> str:
    """A request's text as the voice should receive it: respellings applied."""
    t = text
    for word, said in _SAY_AS:
        t = re.sub(rf"\b{re.escape(word)}\b", said, t)
    return t



# ── The script ───────────────────────────────────────────────────────────────

def _items(digest: dict, key: str) -> list[dict]:
    return [i for i in (digest.get(key) or []) if isinstance(i, dict) and not i.get("stand_in")]


def _issue_date(digest: dict):
    raw = str(digest.get("digest_date") or "").strip()
    for fmt, text in (("%Y-%m-%d", raw[:10]), ("%A, %B %d, %Y", raw), ("%B %d, %Y", raw)):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _spoken_date(digest: dict) -> str:
    d = _issue_date(digest)
    return d.strftime("%A, %B ") + str(d.day) if d else str(digest.get("digest_date") or "")


_STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "over",
         "after", "amid", "will", "would", "its", "their", "about", "says", "said"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 3 and w not in _STOP}


# Names in nearly every item of this brief. Sharing them says nothing about
# whether two items are the same story.
_COMMON_NAMES = {"china", "chinese", "beijing", "taiwan", "taiwanese", "taipei", "india",
                 "indian", "delhi", "philippines", "philippine", "manila", "vietnam",
                 "vietnamese", "hanoi", "indonesia", "indonesian", "jakarta", "malaysia",
                 "malaysian", "singapore", "thailand", "thai", "cambodia", "myanmar",
                 "laos", "asean", "southeast", "asia", "asian", "south", "sea", "strait",
                 "president", "minister", "ministry", "foreign", "defense", "affairs",
                 "the", "u.s", "united", "states", "washington", "japan", "japanese",
                 "people's", "liberation", "army", "coast", "guard", "national", "party",
                 "xi", "jinping", "office", "council", "government"}


def _names(text: str) -> set[str]:
    """Distinct capitalised words that are not the brief's everyday names."""
    return {w.lower().strip(".'") for w in re.findall(r"(?<![.!?]\s)\b[A-Z][a-zA-Z.'-]{2,}", text)
            if w.lower().strip(".'") not in _COMMON_NAMES}


def _story(item: dict, body_key: str = "body", words: int | None = None) -> str:
    """One item as spoken: the body alone when it already tells the headline.

    In print a headline then a body is how a page is scanned. Read aloud it is
    the same story twice in a row, because the body's first sentence usually
    restates the headline in full. Measured, not assumed: when most of the
    headline's content words recur in the body's opening, the headline is
    dropped. Otherwise (short wire items whose body is a fragment that leans
    on its headline) both are kept. Only the English headline is ever read;
    original_headline is not touched here or anywhere.
    """
    head = _drop_outlet_suffix(speakable(item.get("headline", "")), item.get("source", ""))
    body = speakable(item.get(body_key) or item.get("body_text") or item.get("body") or "")
    if not body:
        return head
    if not head:
        return body
    if words:
        # Room for the headline and the body's opening, or the body alone:
        # a print headline is no sentence to end on.
        both = _clip(f"{head} {body}", words)
        if len(both) <= len(head) + 1:
            return _clip(body, words)
    # The opening forty words, not the first "sentence": abbreviations such as
    # "Nov. 28" end a sentence for a splitter and not for a reader.
    # Compared on word stems ("resume" / "resumed"). A short body is a
    # fragment that leans on its headline ("The association announced the
    # appointment."), so it must repeat more of the headline to stand alone.
    first = " ".join(body.split()[:40])
    hw = {w[:5] for w in _words(head)}
    bw = {w[:5] for w in _words(first)}
    if hw and len(hw & bw) / len(hw) >= (0.4 if len(body.split()) >= 25 else 0.6):
        return _clip(body, words) if words else body
    return _clip(f"{head} {body}", words) if words else f"{head} {body}"


def happening_today(digest: dict) -> list[str]:
    """calendar_watch entries that fall on the issue date."""
    day = _issue_date(digest)
    if day is None:
        return []
    out = []
    for c in digest.get("calendar_watch") or []:
        if isinstance(c, dict) and _calendar_day(c, day.year) == (day.month, day.day) and c.get("headline"):
            out.append(str(c["headline"]))
    return out[:3]


_MONTH_NUM = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _calendar_day(c: dict, year: int) -> tuple[int, int] | None:
    """(month, day) of a calendar_watch entry, from month and day."""
    m = _MONTH_NUM.get(str(c.get("month") or "").strip().lower()[:3])
    try:
        d = int(str(c.get("day") or "").strip().split("-")[0].split("–")[0])
    except ValueError:
        return None
    return (m, d) if m and 1 <= d <= 31 else None


# The spoken cues that open each segment, shared with listen.py's chapter
# titles. A lead story opens with its number; every other segment with a short
# fixed phrase, so a listener always knows where they are. None carries a fact.
LEAD_CUES = ("First,", "Second,", "Third,", "Fourth,", "Fifth,")
CUE_MEMO = "The morning memo."
CUE_CHINA = "What China did."
CUE_NUMBER = "The number of the day."
CUE_TAIWAN_GOV = "From Taiwan's government."
CUE_TAIWAN_PRESS = "From Taiwan's press."
CUE_INDIA_GOV = "From India's government."
CUE_INDIA_PRESS = "From India's press."
CUE_VISITS = "Visits."
CUE_INVEST = "Chinese investment."
VISITS_TO_REGION = "Chinese officials in the region:"
VISITS_TO_CHINA = "Regional officials in China:"
# Southeast Asia is read country by country, each country's government
# first and then its press, as the page prints it: one segment, one cue.
CUE_SEA = "From Southeast Asia."
CUE_SEA_GOV = CUE_SEA_PRESS = CUE_SEA
CUE_ANALYSIS = "Local analysis."
CUE_EDITORIALS = CUE_ANALYSIS       # the list is still `editorials` in the digest
CUE_BEIJING = "What Beijing said."
CUE_AHEAD = "Coming up."
# Southeast Asia's countries in the order the page lists them.
SEA_ORDER = ("philippines", "vietnam", "indonesia", "malaysia", "singapore", "thailand", "cambodia",
             "myanmar", "laos", "brunei", "timor-leste", "asean")
CLOSE_LEAD = f"That's the {SHOW}"
# (section key, digest list, cue, is a government list, speaks the country)
REGION_SECTIONS = (("taiwan_gov", "taiwan_government", CUE_TAIWAN_GOV, True, False),
                   ("taiwan_press", "taiwan_press", CUE_TAIWAN_PRESS, False, False),
                   ("india_gov", "india_government", CUE_INDIA_GOV, True, False),
                   ("india_press", "india_press", CUE_INDIA_PRESS, False, False),
                   ("sea_gov", "sea_government", CUE_SEA_GOV, True, True),
                   ("sea_press", "sea_press", CUE_SEA_PRESS, False, True),
                   ("sea_party", "sea_party", CUE_SEA, False, True),
                   ("sea_biz", "sea_business", CUE_SEA, False, True))
# The order a country's lines are read in, as the page prints its four
# perspectives: government, party, press (with the editorials), scholars, business.
SEA_RANK = {"sea_gov": 0, "sea_party": 1, "sea_press": 2, "sea_eds": 3, "sea_biz": 4}

# The episode's length. About eleven minutes at the voice's pace: the leading
# daily briefs run ten to twelve, and past that a listener on a commute stops.
# This brief has up to five leads and then six regional lists that are its whole
# point, so the leads are told shorter (LEAD_WORDS) and the budget is a
# little longer, or a full issue would be five leads and one item a region.
# Every other item is cut to its opening sentences; then whole items are
# dropped, one at a time, in ROUNDUP_TRIM order until the script fits
# AUDIO_WORDS. The order follows the print trim (the press lists first, the
# government lists and local analysis last), in passes so no section is
# emptied while another is still full; Southeast Asia loses an item from
# whichever country has the most left, so no country is dropped while
# another still has two. The memo, the lead stories and What Beijing Said
# are never trimmed, as in print; a lead keeps at least one line of how it
# was reported. There is no wire and no market read-out: neither is printed.
AUDIO_WORDS = 1700
LEAD_WORDS = 120
ITEM_WORDS = 50
QUOTE_WORDS = 45
COVERAGE_LINES = 2          # how a lead was reported: at most this many lines a story
COVERAGE_WORDS = 32
VISIT_LINES = 4
# (section, keep at least): trimmed in this order, one item at a time.
ROUNDUP_TRIM = (
    ("invest", 3), ("ahead", 3), ("sea_press", 8), ("india_press", 4), ("taiwan_press", 4), ("editorials", 4),
    ("sea_gov", 4), ("india_gov", 3), ("taiwan_gov", 3), ("visits", 3),
    ("sea_press", 6), ("india_press", 3), ("taiwan_press", 3), ("editorials", 3), ("ahead", 2),
    ("sea_press", 4), ("india_press", 2), ("taiwan_press", 2), ("sea_gov", 3), ("india_gov", 2),
    ("taiwan_gov", 2), ("visits", 2), ("coverage", 1), ("editorials", 2),
    ("sea_press", 3), ("india_press", 1), ("sea_gov", 2), ("india_gov", 1), ("taiwan_gov", 1),
    ("ahead", 1), ("sea_press", 2), ("taiwan_press", 1), ("editorials", 1), ("visits", 1), ("invest", 1),
    ("sea_press", 1), ("sea_gov", 1))
# The business and analysis lines of a country go with the press lists.
ROUNDUP_TRIM = tuple(x for key, floor in ROUNDUP_TRIM
                     for x in (((key, floor), ("sea_biz", max(floor - 2, 0)),
                                ("sea_party", max(floor - 2, 0)))
                               if key == "sea_press" else
                               ((key, floor), ("sea_eds", floor)) if key == "editorials"
                               else ((key, floor),)))
_LOWER_FIRST = {"The", "A", "An", "This", "That", "These", "Those", "Its", "Their", "Any",
                "Each", "Both", "Despite", "While", "Without", "With", "Amid", "As", "After"}


def _lower_first(text: str) -> str:
    """"The patrol..." -> "the patrol..." after a spoken cue; names keep their capital."""
    first = text.split(" ", 1)[0]
    return text[0].lower() + text[1:] if first in _LOWER_FIRST else text


def _drop_outlet_suffix(headline: str, source: str) -> str:
    """"China patrols east of Taiwan, Reuters" -> "China patrols east of Taiwan"."""
    m = re.search(r"[,:]\s*(?:the )?([A-Z][\w.'&]*(?:\s+[A-Z][\w.'&]*){0,3})\.?$", headline)
    if not m or not source:
        return headline
    name = m.group(1).lower().replace(".", "")
    known = f"{source} {speakable(source)}".lower().replace(".", "")
    return headline[:m.start()].rstrip(" ,:") + "." if name in known else headline


def _label(text) -> str:
    """A printed name (an outlet, a ministry, a speaker) as a spoken label."""
    return re.sub(r"^The (?=[A-Z])", "the ", speakable(text).rstrip(".,;: ")) if text else ""


def _attribution(item: dict, story: str, government: bool) -> str:
    """Who is speaking, said before an item that does not already say so.

    The brief's aim is what an outlet or a ministry said, attributed. In
    print the source line and the kicker do that; a listener gets neither,
    so the ministry (a government list's kicker) or the outlet (a press
    list's source) is said first, unless the item's own opening already
    names it. Both are fields the brief printed; "From" is the only word
    added.
    """
    who = _label(item.get("kicker") if government else item.get("source"))
    if not who:
        return ""
    ww = _words(who)
    if ww and len(ww & _words(" ".join(story.split()[:40]))) / len(ww) >= 0.5:
        return ""
    return f"{who[0].upper() + who[1:]}: " if government else f"From {who}: "


def _country_cue(country: str) -> str:
    c = speakable(country).rstrip(".")
    if not c:
        return ""
    if c.upper() == "ASEAN":
        return "At ASEAN."
    return f"In the {c}." if c in ("Philippines", "Maldives") else f"In {c}."


def _bare_quote(text: str, words: int) -> str:
    """A printed quotation as it is said: whole sentences, no outer quote marks."""
    q = _clip(speakable(text), words).strip()
    q = re.sub(r"^[\"“‘']+|[\"”’']+$", "", q).strip()
    if q and q[-1] not in ".?!":
        q += "."
    return q.replace('"', "'").replace("“", "'").replace("”", "'")


def _place_cue(place: str) -> str:
    """"In Taiwan,", "In the Philippines,", "At ASEAN,": where a line of coverage comes from."""
    c = _country_cue(place)
    return c[:-1] + "," if c else ""


def _coverage_lines(item: dict) -> list[str]:
    """How a lead story was reported, as spoken: at most COVERAGE_LINES, from different places first.

    Each is the printed line with its place said before it, and the outlet or
    ministry when the line does not already name it. Nothing else is added.
    """
    rows = [c for c in (item.get("coverage") or []) if isinstance(c, dict) and str(c.get("line") or "").strip()]
    picked, places = [], set()
    for c in rows:                              # one from each place first
        p = str(c.get("place") or "").strip().lower()
        if p not in places and len(picked) < COVERAGE_LINES:
            picked.append(c)
            places.add(p)
    for c in rows:
        if c not in picked and len(picked) < COVERAGE_LINES:
            picked.append(c)
    out = []
    for c in picked:
        line = _clip(speakable(c["line"]), COVERAGE_WORDS)
        if not line:
            continue
        who = _label(c.get("source"))
        ww = _words(who)
        if who and ww and len(ww & _words(line)) / len(ww) < 0.5:
            line = f"{who}: {line}"
        else:
            line = _lower_first(line)
        cue = _place_cue(str(c.get("place") or ""))
        out.append(f"{cue} {line}" if cue else line[0].upper() + line[1:])
    return out


_VISIT_STATUS = {"under way": 0, "underway": 0, "announced": 1, "concluded": 2}


def _visit_lines(digest: dict) -> list[str]:
    """The visits card, spoken: each group under its lead-in, one sentence a visit, at most VISIT_LINES.

    The sentence is the printed detail. A visit printed without one is said
    from its fields: who, where, when.
    """
    rows = sorted(_items(digest, "prc_visits"),
                  key=lambda v: _VISIT_STATUS.get(str(v.get("status") or "").lower(), 1))[:VISIT_LINES]
    out = []
    for lead, to_china in ((VISITS_TO_REGION, False), (VISITS_TO_CHINA, True)):
        first = True
        for v in rows:
            if (str(v.get("direction") or "").lower() == "to_china") != to_china:
                continue
            line = _clip(speakable(v.get("detail") or ""), ITEM_WORDS)
            if not line:
                who = ", ".join(x for x in (_label(v.get("official")), _label(v.get("title"))) if x)
                where = _label(v.get("destination"))
                when = speakable(str(v.get("dates") or "")).rstrip(".")
                line = ", ".join(x for x in (who, where, when) if x)
                line = line + "." if line else ""
            if line:
                out.append(f"{lead} {line}" if first else line)
                first = False
    return out


def build_script(digest: dict) -> str:
    """The brief as a spoken script, about ten minutes, in the brief's own order.

    The open and the menu, the morning memo, what China did (the lead stories,
    by number, each with up to two lines of how the region reported it), the
    number of the day, visits in both directions, then Taiwan's government and
    press, India's, Southeast Asia country by country, local analysis, what
    Beijing said, what is coming and the close.

    Connective cues and attributions built from printed fields are the only
    words added, and none carries a fact. Long items lose their later
    sentences, never their wording. A story already told in an earlier
    section is not told again: a listener, unlike a reader, cannot skip the
    repeat. The original-language fields are never read.
    """
    when = _spoken_date(digest)
    told: list[tuple[set, set]] = []

    def fresh(text: str) -> bool:
        # The whole item and its opening are both compared: a paraphrase of
        # the same story shares its lead (who, with whom, about what) even
        # when its second sentence goes somewhere else. Four shared uncommon
        # names are the same story however differently two items word it.
        w, lead = _words(text), _words(" ".join(text.split()[:25]))
        names = _names(text)
        if not w:
            return False
        for t, tn in told:
            if len(w & t) / min(len(w), len(t)) >= 0.5 or len(names & tn) >= 4 or \
                    (len(lead) >= 5 and len(lead & t) / len(lead) >= 0.6):
                return False
        told.append((w, names))
        return True

    # ── Open: the show, the disclosure, the date, then the menu at once.
    open_lines = [opening_line(when)]
    parts = [speakable(x).rstrip(".,;: ") for x in str(digest.get("re_line") or "").split("·")]
    parts = [x if i == 0 else _lower_first(x) for i, x in enumerate(p for p in parts if p)]
    if len(parts) > 1:
        open_lines.append("In today's brief: " + "; ".join(parts[:-1]) + "; and " + parts[-1] + ".")
    elif parts:
        open_lines.append(f"In today's brief: {parts[0]}.")
    today_events = happening_today(digest)
    if today_events:
        open_lines.append("Happening today: " + "; ".join(speakable(e).rstrip(".") for e in today_events) + ".")
    segs: list[list[str]] = [[" ".join(open_lines)]]

    # ── The morning memo: its three lines as printed. Not registered as
    # told: it summarises the leads, which are still to come in full.
    memo = [speakable(m) for m in (digest.get("morning_memo") or []) if isinstance(m, str) and m.strip()]
    memo = [m for m in memo if m]
    if memo:
        segs.append([f"{CUE_MEMO} {memo[0]}", *memo[1:]])

    coverage: list[list[str]] = []
    # ── What China did: the lead stories, by number. The body is told alone
    # when it stands on its own; a print headline read straight before it is
    # the same story twice. so_what, where the brief printed one, closes it.
    for n, item in enumerate(_items(digest, "top_stories")[:len(LEAD_CUES)]):
        body = speakable(item.get("body") or item.get("body_text") or "")
        told_text = body if len(body.split()) >= 30 else _story(item)
        told_text = _clip(told_text, LEAD_WORDS)
        if not told_text:
            continue
        fresh(told_text)
        if item.get("so_what"):
            told_text += " " + _clip(speakable(item["so_what"]), 45)
        cue = f"{CUE_CHINA} {LEAD_CUES[n]}" if n == 0 else LEAD_CUES[n]
        # The story, then how it was reported, in one segment. The trim
        # below shortens this same list in place, never below the story.
        lead_seg = [f"{cue} {_lower_first(told_text)}", *_coverage_lines(item)]
        segs.append(lead_seg)
        if len(lead_seg) > 1:
            coverage.append(lead_seg)

    # ── The number of the day, unless it is a lead story's figure again.
    ks = digest.get("key_stat") or {}
    if isinstance(ks, dict) and ks.get("number"):
        stat = speakable(f'{ks["number"]}: {ks.get("label", "")}.').rstrip(".") + "."
        if ks.get("context"):
            stat += " " + _clip(speakable(ks["context"]), 45)
        if fresh(stat):
            segs.append([f"{CUE_NUMBER} {stat}"])

    # ── The sections after the leads. Each: its cue, then its items; the
    # trimmable ones are cut to the budget below.
    sections: list[tuple[str, str, list[str]]] = []

    visits = _visit_lines(digest)
    if visits:
        sections.append(("visits", CUE_VISITS, visits))

    # Chinese investment (Dec 10 2026): each deal's one sentence, which
    # already carries the dollar figure fx.py added. Trimmed with the press.
    invest = []
    for it in _items(digest, "cn_investment"):
        story = _story(it, "body_text", ITEM_WORDS)
        if story and fresh(story):
            country = speakable(it.get("country") or "").rstrip(".")
            where = (("the " if country == "Philippines" else "") + country) if country else ""
            invest.append((f"In {where}, " + _lower_first(story)) if where and country.lower() not in story.lower() else story)
    if invest:
        sections.append(("invest", CUE_INVEST, invest))

    sea: dict[str, list] = {"sea_gov": [], "sea_party": [], "sea_press": [], "sea_eds": [], "sea_biz": []}  # (country, spoken item)
    for key, name, cue, government, by_country in REGION_SECTIONS:
        kept = []
        for it in _items(digest, name):
            story = _story(it, "body_text", ITEM_WORDS)
            if not story or not fresh(story):
                continue
            lead = _attribution(it, story, government)
            if by_country:
                if str(it.get("country") or "").strip().upper() == "ASEAN":
                    continue            # the 11 member states only, as printed
                sea[key].append((str(it.get("country") or "").strip(), lead + story))
            else:
                kept.append(lead + story)
        if kept:
            sections.append((key, cue, kept))
    # Southeast Asia's two lists are trimmed apart and read together, by country.
    for key in ("sea_gov", "sea_party", "sea_press", "sea_biz"):
        sections.append((key, "", sea[key]))

    # Local analysis: one printed line each, in English, with who wrote it and
    # where it ran. original_quote is the paper's own language and is not read.
    eds = []
    for e in _items(digest, "editorials"):
        quote = _bare_quote(e.get("quote"), QUOTE_WORDS)
        src = _label(e.get("source"))
        if not quote or not src:
            continue
        kind = str(e.get("kind") or "editorial").strip().lower()
        author = _label(e.get("author"))
        country = speakable(e.get("country") or "").rstrip(".")
        where = (("the " if country in ("Philippines", "Maldives") else "") + country) if country else ""
        if author:
            who = f"{author} of {src} writes" if kind == "think tank" else f"{author} writes in {src}"
        elif kind == "editorial":
            who = f"{src} writes in an editorial"
        else:
            who = f"{src} writes"
        line = f'{who[0].upper() + who[1:]}: "{quote}"'
        if country.upper() == "ASEAN":
            continue                    # not printed, not read
        if country.lower() in SEA_ORDER:
            # Read inside its country, as the page prints it.
            sea["sea_eds"].append((country, line))
        elif where and country.lower() not in src.lower():
            eds.append(f'In {where}, {who}: "{quote}"')
        else:
            eds.append(line)
    sections.append(("sea_eds", "", sea["sea_eds"]))
    if eds:
        sections.append(("editorials", CUE_ANALYSIS, eds))

    # What Beijing said: the English statement only. original_zh, the Chinese
    # the brief prints beside it, is never read. A primary source, so it is
    # never trimmed and never dropped as a repeat of a lead.
    said, last_speaker = [], None
    for o in _items(digest, "official_line"):
        stmt = _bare_quote(o.get("statement"), QUOTE_WORDS)
        if not stmt:
            continue
        speaker, role = _label(o.get("speaker")), _label(o.get("role"))
        who = speaker or role
        if speaker and role and _words(role) - _words(speaker):
            who = f"{speaker}, {role},"
        if not who:
            who = "Beijing"
        if speaker and speaker == last_speaker:
            said.append(f'{speaker} also said: "{stmt}"')
        else:
            said.append(f'{who[0].upper() + who[1:]} said: "{stmt}"')
        last_speaker = speaker
    if said:
        sections.append(("beijing", CUE_BEIJING, said))

    day = _issue_date(digest)
    ahead = []
    for c in digest.get("calendar_watch") or []:
        if not isinstance(c, dict):
            continue
        if day and _calendar_day(c, day.year) == (day.month, day.day):
            continue                    # said in "Happening today"
        date = speakable(f'{c.get("month") or ""} {c.get("day") or ""}'.strip()).rstrip(".")
        event = _clip(speakable(c.get("headline") or c.get("event") or ""), 30)
        if event:
            ahead.append((f"{date}: " if date else "") + event)
    if ahead:
        sections.append(("ahead", CUE_AHEAD, ahead[:5]))

    close = [f"{CLOSE_LEAD} for {when}. The full text, with a "
             f"link to every source, is in today's email."]

    # ── Fit the budget: drop whole items, in ROUNDUP_TRIM order.
    def total() -> int:
        n = sum(len(" ".join(s).split()) for s in segs) + 25
        return n + sum(len(c.split()) + len(" ".join(x if isinstance(x, str) else x[1] for x in i).split())
                       for _, c, i in sections) + 4

    def drop(key: str, items: list) -> None:
        if key in sea:
            # From the country with the most left, its last item.
            count: dict[str, int] = {}
            for c, _ in (x for lst in sea.values() for x in lst):
                count[c] = count.get(c, 0) + 1
            worst = max((c for c, _ in items), key=lambda c: count[c])
            idx = max(i for i, (c, _) in enumerate(items) if c == worst)
            items.pop(idx)
        else:
            items.pop()

    for key, floor in ROUNDUP_TRIM:
        if key == "coverage":
            for cov in reversed(coverage):
                while len(cov) > 1 + floor and total() > AUDIO_WORDS:
                    cov.pop()
            continue
        for k, _, items in sections:
            while k == key and len(items) > floor and total() > AUDIO_WORDS:
                drop(k, items)

    def sea_segment() -> list[str]:
        both = [(c, t, SEA_RANK[k]) for k, lst in sea.items() for c, t in lst]
        names = []
        for c, _, _ in both:
            if c not in names:
                names.append(c)
        names.sort(key=lambda c: SEA_ORDER.index(c.lower()) if c.lower() in SEA_ORDER else len(SEA_ORDER) + (not c))
        out = []
        for c in names:
            mine = [t for cc, t, _ in sorted((x for x in both if x[0] == c), key=lambda x: x[2])]
            cue = _country_cue(c)
            out.append(f"{cue} {mine[0]}" if cue else mine[0])
            out.extend(mine[1:])
        return out

    done_sea = False
    for key, cue, items in sections:
        if key in sea:
            if not done_sea:
                done_sea = True
                spoken = sea_segment()
                if spoken:
                    segs.append([f"{CUE_SEA} {spoken[0]}", *spoken[1:]])
            continue
        if items:
            segs.append([f"{cue} {items[0]}", *items[1:]])
    segs.append(close)
    # A pause between segments; paragraphs within a segment run on.
    script = f"\n\n{SEGMENT}\n\n".join("\n\n".join(x.strip() for x in s if x and x.strip())
                                       for s in segs if any(x and x.strip() for x in s))
    return _latin_only(script)


def _latin_only(script: str) -> str:
    """The last line of defence: no URL and no non-Latin script reaches the voice.

    speakable() already removes both from every string it is given. This runs
    over the finished script, so a field that reached it by a path nobody
    anticipated still cannot put a link or an original-language string on air.
    """
    script = _URL.sub("", script)
    script = _NON_LATIN.sub("", script)
    return re.sub(r"[ \t]{2,}", " ", script)


def script_problems(script: str, digest: dict | None = None) -> list[str]:
    """What must never be in a script. An empty list is a clean script.

    Run by produce() before any synthesis; a script with a problem is not
    voiced. With the digest, also checks that no original-language field of
    the brief appears in the script, whatever its script.
    """
    out = []
    if _URL.search(script) or re.search(r"\b[\w-]+\.(?:com|org|net|gov|cn|tw|in)/", script):
        out.append("a URL is in the script")
    if _NON_LATIN.search(script):
        out.append("non-Latin script is in the script")
    if re.search(r"\*|\[[^\]]*\]\(|^#+\s|`", script, flags=re.M):
        out.append("markdown is in the script")
    if "—" in script:
        out.append("an em dash is in the script")

    def _originals(v):
        if isinstance(v, dict):
            # An "original" identical to the English beside it (an English
            # outlet's own headline) is not an original-language string.
            english = {str(x).strip() for k, x in v.items()
                       if k not in ORIGINAL_FIELDS and isinstance(x, str)}
            for k, x in v.items():
                if k in ORIGINAL_FIELDS and isinstance(x, str) and len(x.strip()) >= 8 \
                        and x.strip() not in english:
                    yield x.strip()
                else:
                    yield from _originals(x)
        elif isinstance(v, list):
            for x in v:
                yield from _originals(x)
    for orig in _originals(digest or {}):
        if orig in script:
            out.append(f"an original-language string is in the script: {orig[:40]!r}")
    return out

def estimate_minutes(script: str) -> float:
    return len(script.split()) / SPOKEN_WPM


# ── Synthesis ────────────────────────────────────────────────────────────────

_MP3_BITRATES = {True: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
                 False: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
_MP3_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def mp3_seconds(data: bytes) -> float:
    """Length of an MP3 in seconds, by walking its frames.

    The first episode was published as 5:36 when it held 3:31 of audio: the
    length came from a word-count estimate, because ffprobe was not on the
    runner. Counting frames needs nothing installed and cannot be fooled by a
    short file, which is the one thing this number is for.
    """
    i, secs, n = 0, 0.0, len(data)
    while i < n - 4:
        h = int.from_bytes(data[i:i + 4], "big")
        if (h >> 21) & 0x7FF == 0x7FF:
            ver, layer = (h >> 19) & 3, (h >> 17) & 3
            bri, sri, pad = (h >> 12) & 15, (h >> 10) & 3, (h >> 9) & 1
            if layer == 1 and ver != 1 and 0 < bri < 15 and sri < 3:
                mpeg1 = ver == 3
                sr = _MP3_RATES[ver][sri]
                br = _MP3_BITRATES[mpeg1][bri] * 1000
                secs += (1152 if mpeg1 else 576) / sr
                i += (144 if mpeg1 else 72) * br // sr + pad
                continue
        i += 1
    return secs


def _expected_seconds(text: str) -> float:
    return len(text.split()) / SPOKEN_WPM * 60


def _chunks(script: str, limit: int = CHUNK_CHARS) -> list[tuple[str, float]]:
    """Pack paragraphs into requests, kept small on purpose, each with the pause after it.

    The first live episode sent three requests of up to 3,500 characters and
    came back a third short: the voice model can stop early on a long passage
    and still return a well-formed file. Requests of about a paragraph each
    make a skip both less likely and, when it happens, cheap to redo.

    Breaks on paragraph boundaries first, then sentence boundaries for a
    paragraph too long alone, so no request ends mid-sentence. A request never
    spans a segment break (a line holding only ---): the pause there is
    silence the producer inserts, longer than the one between paragraphs.
    """
    return [(text, pause) for text, pause, _ in _chunks_indexed(script, limit)]


def segments(script: str) -> list[str]:
    """The script's non-empty segments, split exactly as _chunks splits them."""
    out = []
    for segment in re.split(rf"\n\s*{re.escape(SEGMENT)}\s*\n", "\n" + script.strip() + "\n"):
        paras = [x.strip() for x in segment.split("\n\n") if x.strip() and x.strip() != SEGMENT]
        if paras:
            out.append("\n\n".join(paras))
    return out


def _chunks_indexed(script: str, limit: int = CHUNK_CHARS) -> list[tuple[str, float, int]]:
    """_chunks, with the index (into segments()) of the segment each request belongs to.

    The index is what lets chapter times be measured rather than estimated:
    each request's audio is decoded and its exact length known, so a
    segment's start is the sum of everything voiced and paused before it.
    """
    out: list[tuple[str, float, int]] = []
    for n, segment in enumerate(segments(script)):
        cur = ""
        for para in segment.split("\n\n"):
            pieces = [para] if len(para) <= limit else re.split(r"(?<=[.!?])\s+", para)
            for piece in pieces:
                if len(cur) + len(piece) + 2 > limit and cur:
                    out.append((cur, PAUSE_PARAGRAPH, n))
                    cur = piece
                else:
                    cur = f"{cur}\n\n{piece}" if cur else piece
        if cur:
            out.append((cur, PAUSE_SEGMENT, n))
    return out


def spoken_text(script: str) -> str:
    """The script without segment markers: what the transcript shows."""
    return re.sub(rf"\n*^\s*{re.escape(SEGMENT)}\s*$\n*", "\n\n", script, flags=re.M).strip()


def _eleven_tts(text: str, key: str, voice_id: str, model: str,
                previous: list[str]) -> tuple[bytes, str]:
    """One ElevenLabs request. Returns (mp3, request id).

    previous_request_ids stitches this request to the audio of the ones before
    it, so tone and energy carry on instead of resetting every paragraph,
    the main thing OpenAI's stateless requests could not do.
    """
    import requests
    body = {"text": for_voice(text), "model_id": model,
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.2,
                               "use_speaker_boost": True, "speed": ELEVEN_SPEED}}
    if previous:
        body["previous_request_ids"] = previous[-3:]
    r = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                      params={"output_format": "mp3_44100_128"},
                      headers={"xi-api-key": key, "Content-Type": "application/json"},
                      json=body, timeout=300)
    if r.status_code >= 400:
        try:
            d = r.json().get("detail")
            detail = d.get("message", str(d)) if isinstance(d, dict) else str(d)
        except ValueError:
            detail = r.text[:300]
        raise RuntimeError(f"ElevenLabs returned {r.status_code}: {detail}".strip())
    return r.content, r.headers.get("request-id", "")


def _openai_tts(text: str, key: str, model: str, voice: str) -> bytes:
    import requests
    body = {"model": model, "voice": voice, "input": for_voice(text), "response_format": "mp3"}
    if model.startswith("gpt-4o"):
        body["instructions"] = (os.environ.get("TTS_STYLE") or "").strip() or DELIVERY
    r = requests.post("https://api.openai.com/v1/audio/speech",
                      headers={"Authorization": f"Bearer {key}"},
                      json=body, timeout=180)
    if r.status_code >= 400:
        # raise_for_status() gives "429 Client Error: Too Many Requests" and no
        # more; the body says which 429: rate limit or an account with no
        # credit: and that is the difference between waiting and paying.
        try:
            detail = (r.json().get("error") or {}).get("message", "")
        except ValueError:
            detail = r.text[:300]
        raise RuntimeError(f"OpenAI returned {r.status_code}: {detail}".strip())
    return r.content


def _sting(rate: int = PCM_RATE) -> "array":
    """A short, quiet signature for the open and close, synthesised here.

    Generated rather than downloaded so there is no licence to track: a soft
    D-major pad under two bell notes, about three and a half seconds. A file
    at assets/sting.mp3 (or STING_FILE) replaces it, a licensed track, if the
    show ever wants one.
    """
    import math
    from array import array
    n = int(3.6 * rate)
    pad = (146.83, 220.0, 293.66, 369.99, 329.63)        # D3 A3 D4 F#4 E4
    bells = ((0.00, 587.33), (0.32, 880.0))              # D5, then A5
    out = array("h", bytes(2 * n))
    for i in range(n):
        t = i / rate
        env = min(1.0, t / 0.5) * (1.0 if t < 2.2 else max(0.0, 1 - (t - 2.2) / 1.4))
        v = env * sum(math.sin(2 * math.pi * f * t) for f in pad) / len(pad) * 0.55
        for start, f in bells:
            if t >= start:
                d = t - start
                v += 0.35 * math.exp(-d * 2.2) * (math.sin(2 * math.pi * f * d)
                                                 + 0.3 * math.sin(4 * math.pi * f * d))
        out[i] = int(max(-1.0, min(1.0, v * 0.42)) * 32767)
    return out


def _ffmpeg() -> str | None:
    """ffmpeg on PATH, else the static build the imageio-ffmpeg wheel carries.

    The workflows install it from PyPI, not apt: apt-get on the runner hung
    for the job's whole 15 minutes on 7 October, twice. A wheel is one
    download from a cache that does not stall.
    """
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:                                           # noqa: BLE001
        return None


def _pcm(data: bytes | Path) -> bytes:
    """Any audio ffmpeg reads, as 16-bit mono PCM at PCM_RATE."""
    src = ["-i", str(data)] if isinstance(data, Path) else ["-i", "pipe:0"]
    r = subprocess.run([_ffmpeg(), "-loglevel", "error", *src, "-f", "s16le", "-ac", "1",
                        "-ar", str(PCM_RATE), "pipe:1"],
                       input=None if isinstance(data, Path) else data, capture_output=True)
    if r.returncode:
        raise RuntimeError(f"ffmpeg could not decode audio: {r.stderr.decode()[:200]}")
    return r.stdout


def _trim_silence(pcm: bytes, level: int = SILENCE_LEVEL, keep: float = EDGE_SILENCE) -> bytes:
    """16-bit mono PCM without the silence a voice pads each request with.

    Only the ends are touched, and EDGE_SILENCE is kept so no consonant is
    clipped. Audio that is all silence is returned unchanged: an empty
    request is a problem for the coverage check to report, not to hide.
    """
    from array import array
    a = array("h")
    a.frombytes(pcm[:len(pcm) - len(pcm) % 2])
    n = len(a)
    start = next((i for i in range(n) if abs(a[i]) >= level), None)
    if start is None:
        return pcm
    end = next(i for i in range(n - 1, -1, -1) if abs(a[i]) >= level) + 1
    pad = int(keep * PCM_RATE)
    return a[max(0, start - pad):min(n, end + pad)].tobytes()


def _pace(default: float) -> float:
    """TTS_PACE if set, else the voice's default, kept to a range that sounds natural."""
    try:
        pace = float((os.environ.get("TTS_PACE") or "").strip() or default)
    except ValueError:
        pace = default
    return min(1.2, max(0.75, pace))


def _pace_filter(pace: float = 1.0) -> str:
    """atempo for the pace: slower speech at the same pitch."""
    return "" if abs(pace - 1.0) < 0.005 else f"atempo={pace:g},"


def _master(parts: list[tuple[bytes, float]], out_path: Path,
            pace: float = 1.0) -> list[tuple[float, float]]:
    """The finished episode: sting, voice with real pauses, sting, at podcast loudness.

    Pauses are silence put in here, not asked of the voice: break tags are
    unreliable across voice models, and a request that ends a segment and the
    one that starts the next are separate calls anyway. The voice comes in
    over the tail of the opening sting. The whole mix is normalised to
    -16 LUFS, the level Apple Podcasts and most players expect, so the
    episode is neither quiet beside other shows nor uneven within itself.

    Without ffmpeg (a local run) the chunks are simply concatenated: MP3 is a
    stream of independent frames, so that plays everywhere.

    Returns where each part's speech starts and ends in the finished file, in
    seconds. Measured from the decoded samples, not estimated: the sting
    before the voice, every pause, and the pace change are all accounted for.
    These are the chapter and transcript times.
    """
    if not _ffmpeg():
        out_path.write_bytes(b"".join(p for p, _ in parts))
        spans, t = [], 0.0
        for p, _ in parts:
            d = mp3_seconds(p)
            spans.append((t, t + d))
            t += d
        return spans
    from array import array
    voice = array("h")
    at: list[tuple[int, int]] = []
    for i, (part, pause) in enumerate(parts):
        start = len(voice)
        voice.frombytes(_trim_silence(_pcm(part)))
        at.append((start, len(voice)))
        if i < len(parts) - 1:
            voice.frombytes(bytes(2 * int(pause * PCM_RATE)))
    custom = Path(os.environ.get("STING_FILE") or Path(__file__).with_name("assets") / "sting.mp3")
    sting = array("h", _pcm(custom)) if custom.exists() else _sting()
    # The voice enters as the sting fades: 1.2 s of overlap, mixed with clipping.
    overlap = min(int(1.2 * PCM_RATE), len(sting), len(voice))
    mix = array("h", sting[:len(sting) - overlap])
    for a, b in zip(sting[len(sting) - overlap:], voice[:overlap]):
        mix.append(max(-32768, min(32767, int(a * 0.6) + b)))
    mix.extend(voice[overlap:])
    mix.frombytes(bytes(2 * int(0.7 * PCM_RATE)))
    mix.extend(sting)
    r = subprocess.run(
        [_ffmpeg(), "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(PCM_RATE), "-ac", "1",
         "-i", "pipe:0", "-af", _pace_filter(pace) + "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "44100", "-ac", "1",
         "-b:a", "64k", str(out_path)],
        input=mix.tobytes(), capture_output=True)
    if r.returncode or not out_path.exists() or not out_path.stat().st_size:
        raise RuntimeError(f"ffmpeg could not master the episode: {r.stderr.decode()[:200]}")
    # The voice starts where the sting's un-overlapped part ends; atempo then
    # stretches the whole mix by 1/pace.
    lead = len(sting) - overlap
    return [((lead + a) / PCM_RATE / pace, (lead + b) / PCM_RATE / pace) for a, b in at]


def _duration_seconds(path: Path, script: str) -> int:
    if shutil.which("ffprobe"):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True)
        try:
            return int(float(r.stdout.strip()))
        except ValueError:
            pass
    return int(estimate_minutes(script) * 60)


def synthesize(script: str, out_path: Path) -> dict | None:
    """Render the script to MP3. Returns a small record, or None if no audio was made."""
    global LAST_ERROR
    if not script.strip():
        return None
    eleven_key = (os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    eleven_voice = (os.environ.get("ELEVENLABS_VOICE_ID") or "").strip() or DEFAULT_ELEVEN_VOICE
    # ElevenLabs only. The editor asked on 8 October that OpenAI never be
    # charged again: there is no automatic fallback, and the workflows no
    # longer pass OPENAI_API_KEY. If ElevenLabs fails, that day has no
    # episode and the email shows the RE line instead of the Listen bar.
    # OpenAI runs only if someone deliberately sets TTS_PROVIDER=openai.
    if (os.environ.get("TTS_PROVIDER") or "").strip().lower() != "openai":
        if not eleven_key:
            LAST_ERROR = "ELEVENLABS_API_KEY is empty in this run"
            print(f"::warning title=No audio::{LAST_ERROR}")
            return None
        return _synthesize_eleven(script, out_path, eleven_key, eleven_voice)
    key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not key:
        return None
    model = (os.environ.get("TTS_MODEL") or "").strip() or DEFAULT_MODEL
    voice = (os.environ.get("TTS_VOICE") or "").strip() or DEFAULT_VOICE

    def _tts(text: str) -> bytes:
        nonlocal voice
        try:
            return _openai_tts(text, key, model, voice)
        except RuntimeError as e:
            # A model that does not offer the default voice says so with a
            # 400; better the previous voice than no episode.
            if voice == DEFAULT_VOICE and "400" in str(e) and "voice" in str(e).lower():
                print(f"::warning title=Voice unavailable::{voice} refused; using {FALLBACK_VOICE}")
                voice = FALLBACK_VOICE
                return _openai_tts(text, key, model, voice)
            raise

    def _voiced(text: str) -> bytes:
        """One request, checked. Retried once, then sentence by sentence, if short."""
        want = _expected_seconds(text)
        audio = _tts(text)
        if want < 4 or mp3_seconds(audio) >= MIN_COVERAGE * want:
            return audio
        audio = _tts(text)
        if mp3_seconds(audio) >= MIN_COVERAGE * want:
            return audio
        sentences = [x for x in re.split(r"(?<=[.!?])\s+", text) if x.strip()]
        if len(sentences) < 2:
            return audio
        return b"".join(_tts(x) for x in sentences)

    try:
        chunks = _chunks_indexed(script)
        parts = [(_voiced(c), pause) for c, pause, _ in chunks]
        return _finish(parts, script, out_path,
                       {"tts_provider": "openai", "tts_model": model, "tts_voice": voice},
                       pace=_pace(default=DEFAULT_PACE), index=[(c, n) for c, _, n in chunks])
    except Exception as e:                                      # noqa: BLE001
        LAST_ERROR = str(e)
        # An annotation, not only a log line: GitHub serves job logs from a
        # separate host, while annotations are readable through the API, so
        # the reason a run produced no audio can be read back without the log.
        print(f"::warning title=Audio skipped::{e}")
        print(f"  ⚠  Audio skipped (non-fatal): {e}")
        return None


def _finish(parts: list[tuple[bytes, float]], script: str, out_path: Path,
            who: dict, pace: float, index: list[tuple[str, int]] | None = None) -> dict | None:
    """Master the voiced parts and check nothing went missing. Shared by both voices.

    index gives each part's text and segment number; with it the record
    carries "_chunks", the measured timeline produce() turns into chapters and
    a transcript. It is popped there, so it never reaches the metrics log.
    """
    global LAST_ERROR
    voiced_seconds = sum(mp3_seconds(p) for p, _ in parts)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    spans = _master(parts, out_path, pace)
    got = mp3_seconds(out_path.read_bytes())
    want = _expected_seconds(spoken_text(script))
    # Coverage is judged on the voice alone: the stings and pauses would
    # otherwise hide a quarter of the brief gone missing.
    if voiced_seconds < PUBLISH_COVERAGE * want:
        # A short episode is worse than none: it reads as the day's brief and
        # silently leaves part of it out. Not published, and the reason is
        # said where it can be read.
        LAST_ERROR = (f"the voice is {voiced_seconds:.0f} s but the script needs about "
                      f"{want:.0f} s, the voice skipped part of the brief, so "
                      f"the episode was not published")
        print(f"::warning title=Audio incomplete::{LAST_ERROR}")
        out_path.unlink(missing_ok=True)
        return None
    rec = {**who, "tts_chars": len(script), "audio_bytes": out_path.stat().st_size,
           "audio_seconds": int(got), "audio_expected_seconds": int(want)}
    if index and spans and len(index) == len(spans):
        rec["_chunks"] = [{"start": round(a, 2), "end": round(b, 2), "segment": seg, "text": text}
                          for (a, b), (text, seg) in zip(spans, index)]
    return rec


def _synthesize_eleven(script: str, out_path: Path, key: str, voice_id: str) -> dict | None:
    """The episode in an ElevenLabs voice, stitched request to request."""
    global LAST_ERROR
    wanted = (os.environ.get("ELEVENLABS_MODEL") or "").strip()
    models = [wanted] if wanted else list(ELEVEN_MODELS)
    previous: list[str] = []

    def _tts(text: str) -> bytes:
        nonlocal previous
        while True:
            try:
                audio, rid = _eleven_tts(text, key, voice_id, models[0], previous)
            except RuntimeError as e:
                msg = str(e).lower()
                # A model this account or voice can't use: try the next one.
                if len(models) > 1 and ("model" in msg) and ("400" in msg or "404" in msg or "422" in msg):
                    print(f"  ⚠  {models[0]} unavailable; trying {models[1]}")
                    models.pop(0)
                    previous = []
                    continue
                # A model that can't stitch: carry on without it.
                if previous and "previous" in msg:
                    previous = []
                    continue
                raise
            if rid:
                previous.append(rid)
            return audio

    def _voiced(text: str) -> bytes:
        want = _expected_seconds(text)
        audio = _tts(text)
        if want < 4 or mp3_seconds(audio) >= MIN_COVERAGE * want:
            return audio
        return _tts(text)

    try:
        chunks = _chunks_indexed(script, ELEVEN_CHUNK_CHARS)
        parts = [(_voiced(c), pause) for c, pause, _ in chunks]
        return _finish(parts, script, out_path,
                       {"tts_provider": "elevenlabs", "tts_model": models[0], "tts_voice": voice_id},
                       pace=_pace(default=1.0), index=[(c, n) for c, _, n in chunks])
    except Exception as e:                                      # noqa: BLE001
        LAST_ERROR = str(e)
        print(f"::warning title=ElevenLabs audio failed::{e}")
        return None



# ── The feed ─────────────────────────────────────────────────────────────────

def _read_from_branch(name: str, branch: str = "gh-pages") -> tuple[str | None, bool]:
    """Read a published file straight from the deploy branch. (text, reachable).

    The branch holds the file whether or not GitHub Pages is serving it, so a
    site that has been switched off does not read as an empty history.
    reachable is True when the branch could be fetched. A file missing from a
    reachable branch does not exist yet and is safe to start; an unreachable
    branch is no evidence either way, and the caller must not write.
    """
    try:
        f = subprocess.run(["git", "fetch", "-q", "--depth=1", "origin", branch],
                           capture_output=True, text=True, timeout=60)
        if f.returncode != 0:
            return None, False
        r = subprocess.run(["git", "show", f"FETCH_HEAD:{name}"],
                           capture_output=True, text=True, timeout=30)
        return (r.stdout, True) if r.returncode == 0 else (None, True)
    except Exception:                                           # noqa: BLE001
        return None, False


def _load_episodes(manifest: Path, web_base: str) -> tuple[list, bool]:
    """The published podcast.json: (episodes, trustworthy).

    Branch first, live site second. A caller that gets False must not write:
    a feed rebuilt without its history would drop every earlier episode from
    subscribers' apps. This is the archive.json rule in shared/published.py,
    applied to the one audio file that accumulates across runs.
    """
    text, reachable = _read_from_branch(manifest.name)
    if text is not None:
        try:
            data = json.loads(text)
            if isinstance(data, list):
                return data, True
        except ValueError:
            pass
        return [], False                # published but unreadable: do not overwrite
    if reachable:
        return [], True                 # the branch is there and the file is not: the first episode
    try:
        from shared.published import load
        return load(manifest, web_base, fallback=[])
    except Exception:                                           # noqa: BLE001
        return [], False


def _write_episodes(manifest: Path, episodes: list) -> bool:
    try:
        manifest.write_text(json.dumps(episodes, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except OSError as e:
        print(f"::warning title=Podcast feed not written::{e}")
        return False


def update_feed(public: Path, web_base: str, episode: dict) -> list[dict] | None:
    """Add today's episode to podcast.json and regenerate podcast.xml.

    The episode list accumulates across runs, so the published copy is read
    first and nothing at all is written if that read fails.
    """
    manifest = public / "podcast.json"
    episodes, ok = _load_episodes(manifest, web_base)
    if not ok:
        print("::warning title=Podcast feed not updated::the published podcast.json could not "
              "be read, so today's episode is not in the feed (the MP3 is still published)")
        return None
    episodes = [e for e in episodes if isinstance(e, dict) and e.get("date") != episode["date"]] + [episode]
    episodes.sort(key=lambda e: e.get("date", ""))
    episodes = episodes[-FEED_EPISODES:]
    if not _write_episodes(manifest, episodes):
        return None
    (public / "podcast.xml").write_text(_feed_xml(episodes, web_base), encoding="utf-8")
    return episodes

# OP3 (op3.dev) is an open podcast-download counter: the enclosure URL is
# prefixed, OP3 logs the request and redirects to the file. On by default;
# PODCAST_OP3=0 (or false/off/no) turns it off for the whole feed at the next
# run, since every item's enclosure is rebuilt from its file name each time.
OP3_PREFIX = "https://op3.dev/e/"


def op3_enabled() -> bool:
    return (os.environ.get("PODCAST_OP3") or "1").strip().lower() not in ("0", "false", "off", "no")


def measured(url: str) -> str:
    """An episode URL with the download-counting prefix, when it is on.

    OP3 takes the target with its https:// scheme dropped; a plain http://
    target is kept whole, as OP3 documents.
    """
    if not op3_enabled() or not url.startswith(("http://", "https://")) or url.startswith(OP3_PREFIX):
        return url
    return OP3_PREFIX + (url[len("https://"):] if url.startswith("https://") else url)



def issue_page(date_slug: str) -> str:
    """The published brief for a date, relative to the site root (run._archive_html)."""
    return f"{date_slug}.html"


def _item_description(e: dict, base: str) -> str:
    """Show notes for one episode, as the HTML podcast apps render.

    The day's summary, the lead stories linked to the articles the brief
    cited, a link to the brief itself, and the AI disclosure.
    """
    from html import escape as h
    parts = [f"<p>{h(e.get('summary', ''))}</p>"] if e.get("summary") else []
    notes = [n for n in (e.get("notes") or []) if isinstance(n, dict) and n.get("headline")]
    if notes:
        lis = "".join(
            "<li>" + (f'<a href="{h(n["url"])}">{h(n["headline"])}</a>' if n.get("url") else h(n["headline"]))
            + (f" ({h(n['source'])})" if n.get("source") else "") + "</li>" for n in notes)
        parts.append(f"<p>Lead stories:</p><ul>{lis}</ul>")
    links = [f'<a href="{h(base + "/" + issue_page(e["date"]))}">Read the full brief, with every source</a>']
    if e.get("page"):
        links.append(f'<a href="{h(base + "/" + e["page"])}">Chapters and transcript</a>')
    parts.append("<p>" + " · ".join(links) + "</p>")
    parts.append(f"<p>{h(DISCLOSURE)}</p>")
    return "".join(parts)


def _feed_xml(episodes: list[dict], web_base: str) -> str:
    base = (web_base or DEFAULT_WEB_BASE).rstrip("/")
    items = []
    for e in reversed(episodes):
        when = datetime.strptime(e["date"], "%Y-%m-%d").replace(hour=11, tzinfo=timezone.utc)
        secs = int(e.get("seconds") or 0)
        desc = _item_description(e, base)
        extra = ""
        if e.get("chapters"):
            extra += f'\n      <podcast:chapters url="{_xml(base + "/" + e["chapters"])}" type="application/json+chapters"/>'
        if e.get("transcript"):
            extra += f'\n      <podcast:transcript url="{_xml(base + "/" + e["transcript"])}" type="text/vtt" language="en"/>'
        if e.get("transcript_text"):
            extra += f'\n      <podcast:transcript url="{_xml(base + "/" + e["transcript_text"])}" type="text/plain" language="en"/>'
        items.append(f"""    <item>
      <title>{_xml(e["title"])}</title>
      <description>{_xml(desc)}</description>
      <content:encoded><![CDATA[{desc.replace("]]>", "]]&gt;")}]]></content:encoded>
      <enclosure url="{_xml(measured(base + "/" + e["file"]))}" length="{int(e.get("bytes") or 0)}" type="audio/mpeg"/>
      <guid isPermaLink="false">china-daily-brief-{e["date"]}</guid>
      <pubDate>{format_datetime(when)}</pubDate>
      <itunes:duration>{secs // 60}:{secs % 60:02d}</itunes:duration>
      <link>{_xml(base + "/" + (e.get("page") or issue_page(e["date"])))}</link>{extra}
    </item>""")
    # itunes:block keeps the feed out of podcast directories. The feed is for
    # subscribing by URL, the same audience that already reads the archive,
    # and not for public discovery.
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{_xml(SHOW)}</title>
    <link>{_xml(base + "/listen/index.html")}</link>
    <atom:link href="{_xml(base + "/podcast.xml")}" rel="self" type="application/rss+xml"/>
    <description>The {_xml(CHAIR)}'s daily brief on how the governments and press of Taiwan, India and Southeast Asia report what China is doing, read aloud by an AI voice. Every sentence is from the printed brief, which links its sources.</description>
    <language>en-us</language>
    <itunes:author>{_xml(CHAIR)}</itunes:author>
    <itunes:owner><itunes:name>{_xml(CHAIR)}</itunes:name></itunes:owner>
    <itunes:explicit>false</itunes:explicit>
    <itunes:block>Yes</itunes:block>
{chr(10).join(items)}
  </channel>
</rss>
"""


# ── One issue ────────────────────────────────────────────────────────────────

def produce(digest: dict, public: Path, web_base: str, date_slug: str) -> dict | None:
    """Script, audio and feed for one issue. Returns the metrics record, or None."""
    global LAST_ERROR
    script = build_script(digest)
    print(f"  🎙  Script: assembled, {len(script.split()):,} words, "
          f"~{estimate_minutes(script):.1f} min")
    problems = script_problems(script, digest)
    if problems:
        # Not voiced: the rules a script must meet are not advisory.
        LAST_ERROR = "; ".join(problems)
        print(f"::warning title=Audio skipped::the script failed its own checks: {LAST_ERROR}")
        return None
    public.mkdir(parents=True, exist_ok=True)
    (public / f"digest_{date_slug}.txt").write_text(spoken_text(script), encoding="utf-8")
    mp3 = public / f"digest_{date_slug}.mp3"
    rec = synthesize(script, mp3)
    if not rec:
        return None
    source = "assembled"
    rec["script_source"] = source
    rec["script_words"] = len(script.split())
    chunks = rec.pop("_chunks", None)
    extras = _episode_extras(digest, script, chunks, rec, public, date_slug, source)
    shutil.copyfile(mp3, public / "latest.mp3")
    episodes = None
    if web_base:
        episodes = update_feed(public, web_base, {
            "date": date_slug,
            "title": f"{SHOW} | {_spoken_date(digest)}",
            "summary": speakable(digest.get("re_line", "")),
            "file": mp3.name, "bytes": rec["audio_bytes"],
            "seconds": rec["audio_seconds"],
            "script": source,
            **{k: v for k, v in extras.items() if not k.startswith("_")},
        })
    # The player page the email links to. Written last, from the feed's
    # episode list when update_feed read it; a failure leaves the email's
    # Listen bar on the MP3.
    try:
        import listen
        rec["listen_page"] = listen.write_pages(
            public, date_slug=date_slug, digest=digest, web_base=web_base,
            minutes=max(1, round(rec["audio_seconds"] / 60)),
            chapters=extras.get("_chapter_list"), chunks=chunks, script=script,
            notes=extras.get("notes") or [], episodes=episodes)
        print(f"  🎧  Player page: {rec['listen_page']}")
        # Only now is it safe for the feed to point at the page. The list
        # is the one update_feed just read and wrote, so nothing is lost.
        if episodes:
            for e in episodes:
                if e.get("date") == date_slug:
                    e["page"] = rec["listen_page"]
            if _write_episodes(public / "podcast.json", episodes):
                (public / "podcast.xml").write_text(_feed_xml(episodes, web_base), encoding="utf-8")
    except Exception as e:                                      # noqa: BLE001
        print(f"::warning title=Player page skipped::{e}")
    try:
        prune_local(public)
    except Exception as e:                                      # noqa: BLE001
        print(f"  ⚠  Local audio prune skipped: {e}")
    return rec


def attach(digest: dict, public: Path, web_base: str, date_slug: str) -> dict | None:
    """run.py's one call: make the episode and set the digest's audio keys.

    Sets audio_url, audio_minutes and (when the player page was written)
    listen_url on the digest, only once an MP3 actually exists. Returns the
    metrics record, or None. NEVER raises: whatever goes wrong in here, the
    brief is unaffected.
    """
    try:
        rec = produce(digest, Path(public), web_base or "", date_slug)
        if not rec:
            return None
        base = (web_base or "").rstrip("/")
        if base:
            digest["audio_url"] = f"{base}/digest_{date_slug}.mp3"
            digest["audio_minutes"] = max(1, round(rec["audio_seconds"] / 60))
            if rec.get("listen_page"):
                try:
                    from listen import listen_url
                    digest["listen_url"] = listen_url(base, rec["listen_page"])
                except Exception as e:                          # noqa: BLE001
                    print(f"  ⚠  Listen link stays on the MP3: {e}")
        print(f"  🎧  Audio: {rec['audio_bytes']:,} bytes, ~{rec['audio_seconds'] // 60} min "
              f"({rec['tts_model']}, {rec['tts_voice']})")
        return rec
    except Exception as e:                                      # noqa: BLE001
        print(f"::warning title=Audio skipped::{e}")
        return None


def prune_local(public: Path, keep: int = FEED_EPISODES) -> list[str]:
    """Delete audio older than the `keep` newest episodes from a local public/.

    This repo commits public/ and deploys it with keep_files, so an old MP3
    left in the working tree would be published again on every run however
    often the gh-pages copy is pruned. Touches only an episode's own files
    (digest_DATE.mp3, .txt, .vtt, .chapters.json, listen/DATE.html); the
    issue pages and digest_DATE.json are never removed.
    """
    public = Path(public)
    old = sorted(public.glob("digest_*.mp3"))[:-keep] if keep > 0 else []
    removed = []
    for mp3 in old:
        stem = mp3.name[:-len(".mp3")]
        day = stem[len("digest_"):]
        for f in (mp3, public / f"{stem}.txt", public / f"{stem}.vtt",
                  public / f"{stem}.chapters.json", public / "listen" / f"{day}.html"):
            if f.exists():
                f.unlink()
                removed.append(f.name)
    return removed


def _episode_extras(digest: dict, script: str, chunks: list[dict] | None, rec: dict,
                    public: Path, date_slug: str, source: str) -> dict:
    """Chapters (JSON and ID3), transcript and show notes, each independently optional.

    Returns the fields update_feed records for the episode. Each file is
    written only when its step succeeds, and none of them can stop the
    episode: a failure is a warning and that field is left out.
    """
    out: dict = {"transcript_text": f"digest_{date_slug}.txt"}
    try:
        import listen
    except Exception as e:                                      # noqa: BLE001
        print(f"::warning title=Episode extras skipped::{e}")
        return out
    try:
        out["notes"] = listen.show_notes(digest)
    except Exception as e:                                      # noqa: BLE001
        print(f"  ⚠  Show notes skipped: {e}")
    if not chunks:
        print("  ⚠  No measured timeline (unmastered audio?); no chapters or VTT this episode")
        return out
    try:
        (public / f"digest_{date_slug}.vtt").write_text(listen.vtt(chunks), encoding="utf-8")
        out["transcript"] = f"digest_{date_slug}.vtt"
    except Exception as e:                                      # noqa: BLE001
        print(f"  ⚠  VTT transcript skipped: {e}")
    try:
        mp3 = public / f"digest_{date_slug}.mp3"
        chapters = listen.build_chapters(chunks, script, digest, source,
                                         mp3_seconds(mp3.read_bytes()) or rec["audio_seconds"])
        (public / f"digest_{date_slug}.chapters.json").write_text(
            listen.chapters_json(chapters), encoding="utf-8")
        out["chapters"] = f"digest_{date_slug}.chapters.json"
        out["_chapter_list"] = chapters
        if listen.embed_chapters(mp3, chapters, f"{SHOW} | {_spoken_date(digest)}"):
            rec["audio_bytes"] = mp3.stat().st_size
        print(f"  🎧  Chapters: {len(chapters)}")
    except Exception as e:                                      # noqa: BLE001
        print(f"  ⚠  Chapters skipped: {e}")
    return out


def produce_for_published_issue(date_slug: str, public: Path, web_base: str) -> int:
    """Make the audio for an issue that has already gone out. Sends nothing.

    Reads that day's digest JSON from the gh-pages branch, the issue exactly
    as published, so an episode can be made after the fact without running
    the pipeline again, which would collect fresh news, write a different
    brief, and mail the list a second time.

    Exits non-zero when no audio is produced, because this is run by hand to
    find out whether audio works, and a green run with no MP3 would say it did.
    """
    text, reachable = _read_from_branch(f"digest_{date_slug}.json")
    if text is None:
        print(f"✗ No published digest for {date_slug} on gh-pages"
              + ("" if reachable else " (branch unreachable)"))
        return 2
    try:
        digest = json.loads(text)
    except ValueError as e:
        print(f"✗ The published digest for {date_slug} is not valid JSON: {e}")
        return 2
    public.mkdir(parents=True, exist_ok=True)
    rec = produce(digest, public, web_base, date_slug)
    if not rec:
        if (os.environ.get("TTS_PROVIDER") or "").strip().lower() != "openai":
            why = LAST_ERROR or "ElevenLabs returned no audio."
            if "empty" in why:
                why += (". Add it as a REPOSITORY secret: Settings > Secrets and "
                        "variables > Actions > Repository secrets.")
            elif "401" in why:
                why += ". The ElevenLabs key is wrong or revoked; create a new one and replace the secret."
            elif "quota" in why.lower() or "credit" in why.lower():
                why += ". The ElevenLabs plan is out of credits: elevenlabs.io > Subscription."
        else:
            why = LAST_ERROR or "OpenAI returned no audio."
            if "quota" in why.lower() or "billing" in why.lower():
                why += (". The OpenAI account needs credit: "
                        "platform.openai.com/settings/organization/billing")
            elif "401" in why or "incorrect api key" in why.lower():
                why += ". The key is wrong or revoked; create a new one and replace the secret."
        print(f"::error title=No audio produced::{why}")
        print(f"✗ No audio produced: {why}")
        return 1
    url = f"{web_base.rstrip('/')}/digest_{date_slug}.mp3" if web_base else str(public)
    print(f"✓ {date_slug}: {rec['audio_bytes']:,} bytes, ~{rec['audio_seconds'] // 60} min "
          f"({rec['tts_model']}, {rec['tts_voice']}) -> {url}")
    return 0


if __name__ == "__main__":
    import argparse
    import sys
    ap = argparse.ArgumentParser(description=f"{SHOW} audio edition.")
    ap.add_argument("digest_json", nargs="?",
                    help="Print the spoken script for a local digest JSON file.")
    ap.add_argument("--issue", metavar="YYYY-MM-DD",
                    help="Make audio for an already-published issue (sends nothing). "
                         "Use 'today' for today's issue.")
    ap.add_argument("--out", default="public", help="Output directory (default: public)")
    a = ap.parse_args()
    if a.issue:
        from zoneinfo import ZoneInfo
        day = (datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
               if a.issue == "today" else a.issue)
        sys.exit(produce_for_published_issue(day, Path(a.out),
                                             os.environ.get("WEB_URL") or DEFAULT_WEB_BASE))
    if not a.digest_json:
        ap.error("give a digest JSON file, or --issue")
    d = json.load(open(a.digest_json, encoding="utf-8"))
    s = build_script(d)
    print(s)
    for p in script_problems(s, d):
        print(f"PROBLEM: {p}")
    print(f"\n{len(s.split()):,} words, ~{estimate_minutes(s):.1f} min, {len(s):,} chars")
