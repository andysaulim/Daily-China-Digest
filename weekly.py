"""
China Daily Brief: Week in Review
Synthesizes Saturday-through-Friday daily digests into a top-10 weekly edition.
Run: python weekly.py [--no-send]
Triggered Fridays at 9:00 AM ET via GitHub Actions, or manually.
"""
import json
import os
import time
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import anthropic


WEEKLY_SYSTEM_PROMPT = """You produce the China Daily Brief, Week in Review edition, for the CSIS Freeman Chair: a concise consolidation of what the governments and the press of Taiwan, India and Southeast Asia said this week about what China did.

Your readers received the daily briefs and want one weekend read of what mattered most. Be ruthlessly concise. Your job is CONDENSING what the daily briefs reported, attributed to the ministry or outlet that said it. It is not analysis.

RULES:
- SOURCE-OR-SKIP: Every claim (every date, place, name, number, and event) must appear explicitly in the daily digest data provided below. If a detail is not in the digests, it does not exist; omit it. An omission is always better than an invention. You have NO other knowledge; do not add anything from memory.
- ATTRIBUTE, NEVER GENERALIZE: every line names the ministry or outlet that said it. Never write what a country's media, public or government "thinks", "fears" or "views", and never compare coverage across countries.
- NO COMPOSITE FACTS: Do NOT merge separate developments into a single combined claim. State only the specific events each digest actually reported, exactly as reported.
- NO EXTRAPOLATION: Do not project, predict, or assume plans unless a daily digest explicitly reported that plan.
- NO INTERPRETATION: do not write that something "signals", "suggests", "underscores" or "comes amid". No "this is significant", "notably", "importantly".
- Quotes are verbatim from the digests' official_line statements and editorials quotes (the region's own analysis: editorials, columns and regional think tanks), or they are not used.
- Return ONLY valid JSON. No markdown fences, no preamble."""


WEEKLY_USER_PROMPT_TEMPLATE = """Today is {date_str} (Friday). Consolidate this week's daily digests (Saturday through Friday) into a Week in Review.

DAILY DIGESTS THIS WEEK:
{digests_json}

Return a JSON object with exactly these fields:

- week_label: string (e.g. "Sep 26 - Oct 2, 2026")
- re_line: 1-sentence statement of the week's most reported development (under 90 chars)
- top_10: array of up to 10 PRC actions or regional responses the week's digests carried, most covered first. Each item: rank (1-10), headline (concise factual string), body (2-3 sentences condensing the week's coverage, each fact attributed; every date, name, and figure must appear in the source digests), first_reported (date string "YYYY-MM-DD"), category (exactly one of: "Taiwan", "India", "Southeast Asia", "South China Sea", "Beijing"), sources (array of outlet or ministry names that carried it). If fewer than 10 occurred, return fewer items; do not pad.
- regions_weekly: array of exactly three objects, one each for region "Taiwan", "India" and "Southeast Asia". Each: region, government (array of up to 3 strings: what a named ministry or official said this week, with the date), press (array of up to 3 strings: what a named outlet reported or wrote this week, with the date). An empty array where the week's digests carried nothing; never a filler line.
- beijing_weekly: object with key_quotes (up to 3 verbatim PRC statements from the digests' official_line, each as a string naming the speaker and date) and summary (1-2 sentences listing the subjects Beijing made statements on this week, without characterizing them).
- market_weekly: object with sse_change_pct (string weekly SSE Composite move e.g. "+1.2%" or null if the digests do not carry both ends of the week), hsi_change_pct (string or null), usd_cny_change_pct (string or null), pboc_action (string or null), notes (string or null). Null is the right answer whenever the figure is not in the digests.
- calendar_next_week: array of 0-5 dated events in the coming 7 days taken from the digests' calendar_watch. Each: date (string), headline (string), detail (1-sentence string)
- bottom_line: 2 sentences restating the week's two most reported developments, attributed. No forecast and no judgment.
- story_count_total: integer total of story_count across all daily digests this week
"""


def _load_week_digests() -> list[dict]:
    """Load daily digest JSON files from Saturday through Friday (today)."""
    tz = ZoneInfo("America/New_York")
    today = datetime.now(tz).date()
    days_since_saturday = (today.weekday() - 5) % 7
    if days_since_saturday == 0:
        days_since_saturday = 7
    start_date = today - timedelta(days=days_since_saturday)

    digests = []
    d = start_date
    while d <= today:
        date_slug = d.strftime("%Y-%m-%d")
        for pattern in [
            f"public/digest_{date_slug}.json",
            f"digest_{date_slug}.json",
        ]:
            path = Path(pattern)
            if path.exists():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["_date"] = date_slug
                    digests.append(data)
                except (json.JSONDecodeError, IOError):
                    continue
                break
        d += timedelta(days=1)
    return digests


def _summarize_digest(d: dict) -> dict:
    """Extract key fields from a daily digest for the weekly prompt.

    The section list is wordcount's, so a section added to the daily brief is
    in the weekly's input the same day, and a removed one is gone from it.
    """
    import wordcount

    def _heads(items, n):
        out = []
        for s in (items or [])[:n]:
            if not isinstance(s, dict):
                continue
            row = {"headline": s.get("headline", ""), "source": s.get("source", "")}
            for f in ("kicker", "country", "category"):
                if s.get(f):
                    row[f] = s[f]
            out.append(row)
        return out

    mkt = d.get("market_indicators") or {}
    out = {
        "date": d.get("_date", d.get("digest_date", "unknown")),
        "re_line": d.get("re_line", ""),
        "top_stories": [
            {
                "headline": s.get("headline", ""),
                "category": s.get("category_tag", ""),
                "source": s.get("source", ""),
                "body": (s.get("body") or "")[:300],
                # How the region carried it: place and outlet of each coverage line.
                "coverage": [f"{c.get('place', '')}: {c.get('source', '')}"
                             for c in (s.get("coverage") or []) if isinstance(c, dict)],
            }
            for s in (d.get("top_stories") or []) if isinstance(s, dict)
        ],
    }
    for sec in wordcount.REGION_SECTIONS:
        out[sec] = _heads(d.get(sec), 4)
    out.update({
        "editorials": [
            {"source": s.get("source", ""), "country": s.get("country", ""),
             "kind": s.get("kind") or "editorial", "author": s.get("author"),
             "quote": (s.get("quote") or "")[:300]}
            for s in (d.get("editorials") or [])[:4] if isinstance(s, dict)
        ],
        "official_line": [
            {"speaker": s.get("speaker", ""), "role": s.get("role", ""),
             "topic": s.get("topic", ""), "addressed_to": s.get("addressed_to", ""),
             "statement": (s.get("statement") or "")[:300]}
            for s in (d.get("official_line") or [])[:4] if isinstance(s, dict)
        ],
        "prc_visits": [
            {k: v.get(k) for k in ("direction", "official", "title", "destination", "from",
                                   "dates", "status", "source") if v.get(k)}
            for v in (d.get("prc_visits") or [])[:8] if isinstance(v, dict)
        ],
        "market_indicators": {
            k: mkt.get(k) for k in ("sse_composite", "hang_seng", "usd_cny", "brent")
            if mkt.get(k) is not None
        },
        "calendar_watch": (d.get("calendar_watch") or [])[:4],
        "story_count": d.get("story_count", 0),
    })
    return out


def _weekly_model() -> str:
    """The daily brief's fast model. A second hard-coded ID here went stale
    once already; digest.py's is the one the smoke test and the health check
    hold to pipeline_health.KNOWN_MODEL_IDS."""
    import digest
    return os.environ.get("DIGEST_FAST_MODEL") or digest.FAST_MODEL


def generate_weekly(digests: list[dict]) -> dict:
    """Generate weekly summary via Claude API."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Missing ANTHROPIC_API_KEY")
    client = anthropic.Anthropic(api_key=api_key)

    summaries = [_summarize_digest(d) for d in digests]
    tz = ZoneInfo("America/New_York")
    date_str = datetime.now(tz).strftime("%A, %B %-d, %Y")

    user_prompt = WEEKLY_USER_PROMPT_TEMPLATE.format(
        date_str=date_str,
        digests_json=json.dumps(summaries, ensure_ascii=False, indent=1),
    )

    print(f"\n\U0001f916  Generating weekly summary ({len(digests)} daily digests)...")
    t0 = time.time()
    collected = []
    with client.messages.stream(
        model=_weekly_model(),
        max_tokens=6000,
        system=[{
            "type": "text",
            "text": WEEKLY_SYSTEM_PROMPT,
            "cache_control": {"type": "ephemeral"},
        }],
        messages=[{"role": "user", "content": user_prompt}],
    ) as stream:
        for text in stream.text_stream:
            collected.append(text)
    elapsed = time.time() - t0
    print(f"    ⏱  Weekly generation: {elapsed:.0f}s")

    text = "".join(collected).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return json.loads(text.strip())


def _esc(text) -> str:
    if not text:
        return ""
    return (str(text)
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def render_weekly(weekly: dict) -> str:
    """Render the Week in Review in the China Daily Brief house style."""
    BAND        = "#DE2910"   # China red — masthead band
    NAVY        = "#1B2A4A"
    INK         = "#1A222E"
    MUTE        = "#6B7280"
    BODY_INK    = "#4A5260"
    BLUE_ON_NAVY = "#7EB8F7"
    UP_GREEN    = "#27AE60"
    DOWN_RED    = "#C0392B"

    SERIF = "Georgia,'Times New Roman',serif"
    SANS  = "Arial,Helvetica,sans-serif"
    RULE  = "#E4E7EB"
    PANEL = "#F8F9FA"

    week_label  = _esc(weekly.get("week_label", ""))
    re_line     = _esc(weekly.get("re_line", ""))
    bottom_line = _esc(weekly.get("bottom_line", ""))

    def _sec(title: str, body: str) -> str:
        label = (f'<div style="font-size:10px;font-weight:700;text-transform:uppercase;'
                 f'letter-spacing:2px;color:{NAVY};font-family:{SANS};margin-bottom:14px;'
                 f'padding-bottom:8px;border-bottom:2px solid {NAVY};">{title}</div>')
        return (f'<div style="padding:20px 32px;border-bottom:1px solid {RULE};" class="sec">'
                f'{label}{body}</div>')

    # ── Top 10 ───────────────────────────────────────────────────────────
    CAT_COLORS = {
        "Taiwan": "#1B2A4A", "India": "#784212", "Southeast Asia": "#17798C",
        "South China Sea": "#1A5276", "Beijing": "#C0392B",
    }
    top_html = ""
    for item in (weekly.get("top_10") or []):
        rank     = int(item.get("rank", 0))
        headline = _esc(item.get("headline", ""))
        body     = _esc(item.get("body", ""))
        cat      = _esc(item.get("category", ""))
        srcs     = " &middot; ".join(_esc(s) for s in (item.get("sources") or [])[:3])
        date     = _esc(item.get("first_reported", ""))
        cat_col  = CAT_COLORS.get(item.get("category", ""), NAVY)
        top_html += f"""
<tr><td style="padding:10px 0 12px;border-bottom:1px solid {RULE};vertical-align:top;">
  <table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
    <td style="width:28px;vertical-align:top;padding-top:1px;">
      <div style="font-family:{SANS};font-size:18px;font-weight:700;color:#D0D5DC;line-height:1;">{rank}</div>
    </td>
    <td style="vertical-align:top;padding-left:8px;">
      <div style="margin-bottom:3px;">
        <span style="display:inline-block;padding:1px 7px;border-radius:3px;font-size:10px;
          font-weight:700;letter-spacing:0.5px;color:#fff;background:{cat_col};
          font-family:{SANS};">{cat}</span>
        {(f'<span style="font-family:{SANS};font-size:10px;color:{MUTE};margin-left:6px;">{date}</span>') if date else ""}
      </div>
      <div style="font-family:{SERIF};font-size:14px;font-weight:700;color:{NAVY};
        line-height:1.35;margin-bottom:4px;">{headline}</div>
      <div style="font-family:{SERIF};font-size:13px;color:{BODY_INK};line-height:1.55;
        margin-bottom:4px;">{body}</div>
      {(f'<div style="font-family:{SANS};font-size:10px;color:{MUTE};">{srcs}</div>') if srcs else ""}
    </td>
  </tr></table>
</td></tr>"""

    # ── The regions: what governments said, what the press carried ───────
    def _lines(rows, color):
        return "".join(
            f'<div style="padding:7px 12px;margin-bottom:5px;border-left:3px solid {color};'
            f'background:{PANEL};font-family:{SERIF};font-size:13px;color:{INK};'
            f'line-height:1.5;">{_esc(r)}</div>' for r in (rows or []) if r)

    regions_html = ""
    for reg in (weekly.get("regions_weekly") or []):
        if not isinstance(reg, dict):
            continue
        gov = _lines(reg.get("government"), NAVY)
        press = _lines(reg.get("press"), MUTE)
        if not gov and not press:
            continue
        _sub = (f'font-family:{SANS};font-size:10px;font-weight:700;text-transform:uppercase;'
                f'letter-spacing:1px;color:{MUTE};margin:8px 0 5px;')
        regions_html += (
            f'<div style="font-family:{SERIF};font-size:15px;font-weight:700;color:{NAVY};'
            f'margin:12px 0 2px;">{_esc(reg.get("region", ""))}</div>'
            + (f'<div style="{_sub}">Government</div>{gov}' if gov else "")
            + (f'<div style="{_sub}">Press</div>{press}' if press else ""))

    # ── What Beijing said ────────────────────────────────────────────────
    bj = weekly.get("beijing_weekly") or {}
    bj_quotes_html = ""
    for q in (bj.get("key_quotes") or []):
        bj_quotes_html += (f'<div style="padding:8px 12px;margin-bottom:6px;'
                           f'border-left:3px solid {BLUE_ON_NAVY};background:rgba(255,255,255,0.08);'
                           f'font-family:{SERIF};font-size:13px;font-style:italic;'
                           f'color:#E8E6E1;line-height:1.5;">{_esc(q)}</div>')
    bj_sum = _esc(bj.get("summary") or "")
    bj_band = ""
    if bj_sum or bj_quotes_html:
        bj_band = (f'<table width="100%" cellpadding="0" cellspacing="0" border="0" '
                   f'style="background:{NAVY};margin-bottom:0;">'
                   f'<tr><td style="padding:16px 20px;">'
                   f'<div style="font-family:{SANS};font-size:11px;font-weight:700;'
                   f'text-transform:uppercase;letter-spacing:2px;color:{BLUE_ON_NAVY};'
                   f'margin-bottom:10px;">What Beijing Said &middot; Week Summary</div>'
                   f'<div style="font-family:{SERIF};font-size:13px;color:#E8E6E1;'
                   f'line-height:1.55;margin-bottom:10px;">{bj_sum}</div>'
                   f'{bj_quotes_html}</td></tr></table>')

    # ── Markets ──────────────────────────────────────────────────────────
    mkt = weekly.get("market_weekly") or {}

    def _signed(raw):
        text = _esc(str(raw if raw not in (None, "") else "—"))
        s = text.lstrip()
        if s.startswith("+"):
            return text, UP_GREEN
        if s.startswith(("-", "−")):
            return text, DOWN_RED
        return text, INK

    sse_txt, sse_col = _signed(mkt.get("sse_change_pct"))
    hsi_txt, hsi_col = _signed(mkt.get("hsi_change_pct"))
    cny_txt, cny_col = _signed(mkt.get("usd_cny_change_pct"))
    pboc = _esc(mkt.get("pboc_action") or "No action")
    notes = _esc(mkt.get("notes") or "")
    _cell = (f'font-family:{SANS};font-size:10px;font-weight:700;'
             f'text-transform:uppercase;letter-spacing:1.5px;color:{MUTE};')
    mkt_html = f"""
<table width="100%" cellpadding="0" cellspacing="0" border="0" class="mkt-table" style="background:{PANEL};">
  <tr>
    <td style="padding:13px 16px;text-align:center;width:25%;">
      <div style="{_cell}">SSE</div>
      <div style="font-family:{SERIF};font-size:17px;font-weight:700;color:{sse_col};margin-top:3px;">{sse_txt}</div>
    </td>
    <td style="padding:13px 16px;text-align:center;width:25%;border-left:1px solid {RULE};">
      <div style="{_cell}">Hang Seng</div>
      <div style="font-family:{SERIF};font-size:17px;font-weight:700;color:{hsi_col};margin-top:3px;">{hsi_txt}</div>
    </td>
    <td style="padding:13px 16px;text-align:center;width:25%;border-left:1px solid {RULE};border-right:1px solid {RULE};">
      <div style="{_cell}">USD/CNY</div>
      <div style="font-family:{SERIF};font-size:17px;font-weight:700;color:{cny_col};margin-top:3px;">{cny_txt}</div>
    </td>
    <td style="padding:13px 16px;text-align:center;width:25%;">
      <div style="{_cell}">PBOC</div>
      <div style="font-family:{SERIF};font-size:12px;color:{INK};margin-top:4px;">{pboc}</div>
    </td>
  </tr>
</table>
{(f'<div style="font-family:{SERIF};font-size:12px;color:{MUTE};padding:8px 4px;">{notes}</div>') if notes else ""}"""

    # ── Calendar ─────────────────────────────────────────────────────────
    cal_html = ""
    for event in (weekly.get("calendar_next_week") or []):
        date    = _esc(event.get("date", ""))
        hl      = _esc(event.get("headline", ""))
        detail  = _esc(event.get("detail", ""))
        cal_html += (f'<tr><td style="padding:9px 0;border-bottom:1px solid {RULE};">'
                     f'<div style="font-family:{SERIF};font-size:14px;color:{INK};line-height:1.4;">'
                     f'<strong style="color:{NAVY};">{date}</strong> &mdash; {hl}</div>'
                     f'<div style="font-family:{SERIF};font-size:12px;color:{BODY_INK};'
                     f'margin-top:3px;line-height:1.5;">{detail}</div>'
                     f'</td></tr>')

    tz = ZoneInfo("America/New_York")
    gen_time    = datetime.now(tz).strftime("%-I:%M %p ET")
    story_count = _esc(str(weekly.get("story_count_total", 0)))

    _re_block = (
        f'<div style="margin-top:14px;padding-top:12px;'
        f'border-top:1px solid rgba(255,255,255,0.28);font-family:{SERIF};'
        f'font-size:13px;color:rgba(255,255,255,0.92);line-height:1.55;">'
        f'<strong style="color:#FFFFFF;font-size:11px;letter-spacing:1.5px;'
        f'font-family:{SANS};">RE:</strong>&nbsp; {re_line}</div>'
    ) if re_line else ""

    sections = "".join([
        _sec("Top 10 Stories of the Week",
             f'<table width="100%" cellpadding="0" cellspacing="0" border="0">{top_html}</table>'),
        _sec("Taiwan, India, Southeast Asia", regions_html) if regions_html else "",
        f'<div style="padding:0;border-bottom:1px solid {RULE};" class="sec">{bj_band}</div>'
        if bj_band else "",
        _sec("Markets", mkt_html) if mkt_html.strip() else "",
        _sec("Next Week",
             f'<table width="100%" cellpadding="0" cellspacing="0" border="0">{cal_html}</table>')
        if cal_html else "",
        _sec("Bottom Line",
             f'<div style="padding:16px;background:{PANEL};border-left:3px solid {NAVY};">'
             f'<div style="font-family:{SERIF};font-size:14px;color:{INK};'
             f'line-height:1.6;">{bottom_line}</div></div>')
        if bottom_line else "",
    ])

    return f"""<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="color-scheme" content="light dark">
<meta name="supported-color-schemes" content="light dark">
<title>China Week in Review &middot; {week_label}</title>
<style type="text/css">
body {{ margin:0;padding:0;background:#F0F0F0; }}
@media (prefers-color-scheme: dark) {{
  body {{ background:#121212 !important; }}
  .wrapper {{ background:#1a1a1a !important; }}
  .wrapper [style*="background:#FFFFFF"] {{ background-color:#262A30 !important; }}
  .wrapper [style*="background:#F8F9FA"] {{ background-color:#1A1D22 !important; }}
  .wrapper [style*="color:#1A222E"],
  .wrapper [style*="color:#1B2A4A"] {{ color:#E8E6E1 !important; }}
  .wrapper [style*="color:#4A5260"] {{ color:#C4C8CE !important; }}
  .wrapper [style*="color:#6B7280"] {{ color:#9AA3AE !important; }}
  .wrapper h1 {{ color:#FFFFFF !important; }}
}}
@media screen and (max-width: 600px) {{
    .wrapper {{ width:100% !important; max-width:680px !important; }}
    .sec {{ padding:16px 14px !important; }}
    .mkt-table td {{ padding:10px 6px !important; }}
  }}
</style>
</head>
<body style="margin:0;padding:0;background:#F0F0F0;">
<table width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#F0F0F0;">
<tr><td align="center" style="padding:20px 0;">
<table role="presentation" class="wrapper" width="680" cellpadding="0" cellspacing="0"
  border="0" align="center"
  style="width:680px;max-width:100%;margin:0 auto;background:#FFFFFF;
         font-family:{SANS};box-shadow:0 2px 20px rgba(0,0,0,0.08);">
<tr><td style="padding:0;">

  <div bgcolor="{BAND}" style="background-color:{BAND};color:#fff;padding:16px 32px;
    border-bottom:1px solid rgba(255,255,255,0.18);" class="sec mast-band">
    <table width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
      <td class="mast-main" style="vertical-align:top;">
        <div style="font-family:{SANS};font-size:11px;font-weight:700;letter-spacing:2px;
          text-transform:uppercase;color:rgba(255,255,255,0.78);margin-bottom:7px;">CSIS Freeman Chair</div>
        <h1 style="margin:0 0 4px 0;font-size:26px;font-weight:700;font-family:{SERIF};
          color:#fff;letter-spacing:0.5px;">Week in Review</h1>
        <div style="margin-top:2px;font-size:16px;font-weight:400;
          color:rgba(255,255,255,0.85);font-family:{SERIF};">{week_label}</div>
      </td>
      <td class="mast-meta" style="vertical-align:bottom;text-align:right;">
        <div style="font-family:{SANS};font-size:11px;letter-spacing:0.5px;
          color:rgba(255,255,255,0.72);white-space:nowrap;">{story_count} articles this week</div>
      </td>
    </tr></table>
    {_re_block}
  </div>

  {sections}

  <div class="footer" style="background:{NAVY};padding:22px 32px;text-align:center;">
    <div style="font-family:{SERIF};font-size:12px;line-height:1.6;color:rgba(255,255,255,0.80);">
      You are receiving the China Week in Review as a member of the CSIS Freeman Chair distribution list.
    </div>
    <div style="font-family:{SANS};font-size:10px;text-transform:uppercase;letter-spacing:2px;
      color:rgba(255,255,255,0.45);line-height:2;margin-top:10px;">
      CSIS Freeman Chair &nbsp;&middot;&nbsp; Week in Review &nbsp;&middot;&nbsp; Generated {gen_time}
    </div>
  </div>

</td></tr>
</table>
</td></tr></table>
</body></html>"""


def main():
    import argparse
    parser = argparse.ArgumentParser(description="China Daily Brief: Week in Review")
    parser.add_argument("--no-send", action="store_true", help="Render only, no email")
    parser.add_argument("--send-to", default="", help="Override recipients (comma-separated)")
    args = parser.parse_args()

    digests = _load_week_digests()
    if not digests:
        print("⚠  No daily digests found for this week. Run daily pipeline first.")
        return

    dates = [d.get("_date", "?") for d in digests]
    print(f"\U0001f4c5  Found {len(digests)} daily digests: {', '.join(dates)}")

    weekly = generate_weekly(digests)

    tz = ZoneInfo("America/New_York")
    date_slug = datetime.now(tz).strftime("%Y-%m-%d")
    json_path = Path(f"weekly_{date_slug}.json")
    json_path.write_text(json.dumps(weekly, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\U0001f4c4  Weekly JSON: {json_path}")

    html = render_weekly(weekly)
    html_path = Path(f"weekly_{date_slug}.html")
    html_path.write_text(html, encoding="utf-8")
    print(f"\U0001f4c4  Weekly HTML: {html_path}")

    if not args.no_send:
        recipients = args.send_to or os.environ.get("DIGEST_TO", "")
        if recipients:
            from send_email import send_digest
            week_label = weekly.get("week_label", date_slug)
            subject = f"China Week in Review | {week_label}"
            send_digest(html, subject=subject,
                        recipients=[r.strip() for r in recipients.split(",") if r.strip()])
            print("\U0001f4e7  Weekly email sent")
        else:
            print("⚠  DIGEST_TO not set — skipping email")
    else:
        print("  --no-send: skipping email")

    print("\n✅  Week in Review done.\n")


if __name__ == "__main__":
    main()
