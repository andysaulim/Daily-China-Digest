# China Daily Brief: operating notes

Automated daily brief for the CSIS Freeman Chair in China Studies. The question it
answers every morning: how do the media and governments of Taiwan, India and
Southeast Asia report what China is doing? Sibling of the Korea, Japan and
Australia-Pacific briefs. It replaced the general China brief on Dec 4 2026.

## The Dec 2026 rebuild (read this first; it overrides older bullets below)

- **Aim and sections.** `top_stories` (3-5), then three regions, each split into
  Government and Press: `taiwan_government`/`taiwan_press`, `india_government`/
  `india_press`, `sea_government`/`sea_press`. Then `editorials` (a quoted line from a
  regional leader column, with `original_quote` in the source language), `official_line`
  ("What Beijing Said", verbatim with `original_zh`), `also_today` (the wire) and
  `calendar_watch`. Caps and the section list live in `wordcount.py` and nowhere else.
- **Gone:** `us_china`, `china_world`, `business_economy`, `overnight_items`,
  `social_statements`, `prc_government`, `npc_politburo`, `personnel_changes`, the expert
  watchlist, think-tank and journal feeds. Older bullets that name them are history.
- **Feeds.** 341 in `collect.FEEDS`, each tagged `region` (taiwan, india, sea, prc, wire),
  `kind` (government, press), `country`, `lang`, `state_linked`, `editorial`. 182 are not
  in English, across 22 languages. Native RSS first, Google News as fallback. 116 native
  URLs are marked `# unverified` in `collect.py` because the build container could not
  reach them; `feed_health.json` after the first CI runs says which are dead.
- **Vernacular items** carry `lang` and `original_headline`. The URL gate tries the
  original headline first. Original-language fields are not counted as words.
- **Government and press are never blended.** A ministry statement reported by a paper is
  a government item with `relayed: true` and `source` set to the paper. State-linked
  outlets are labeled "(state-linked)" in the source line.
- **No outlet more than twice in a press list** (`run.PRESS_SOURCE_CAP`); overflow moves
  to `also_today`. The lists exist to show the spread of outlets.
- **Length.** Prompt asks for 2,000-3,000; the code ceiling is 3,250 (`run.WORD_TARGET_HIGH`,
  set Oct 15). `WORD_FLOOR_CRITICAL` is 1,200 until the new feeds have a week of history;
  raise it back toward 1,600 after that. Trim order: `editorials` (floor 0), `also_today`
  (4), `sea_press` (2), `india_press` (1), `taiwan_press` (2), then the three government
  lists (0). `top_stories` and `official_line` are never trimmed.
- **Design is a port of the Korea brief, in red.** `render.py` and `web_page.py` were
  generated ONCE from the Korea repo by a script that rotated every blue to red (ground
  `#7A0A12`) and injected the regional sections. They are now edited here directly; do not
  expect them to track Korea. `DESIGN = "v2"`. The archive page is
  `web_page.build(digest, email_html, date_slug)` with the email HTML as fallback.
  `linkutil.py` stands in for Korea's `links.py`. The Korea-only code was pruned Dec 4
  (5,541 to 3,341 lines, output unchanged); the classic design branches stay because v2
  restyles their markup. Fonts and the wordmark are in `assets/` and are copied
  to `public/assets/` by the workflow. Red is both the brand color and the alarm color.
- **Emphasis.** `run._strip_style` removes `**` everywhere except `body`, `body_text` and
  `morning_memo`; the renderer converts it to the underline in those and in Beijing
  statements and editorial quotes.
- **Audio edition.** `podcast.py` assembles the script from the printed digest (no model
  pass, about 1,700 spoken words), synthesizes with ElevenLabs in the same voice as the
  Korea brief, and `podcast.attach` sets `audio_url`, `listen_url`, `audio_minutes` before
  `render_html`. Live runs only, after validation, never in a test send, and it never
  raises: no `ELEVENLABS_API_KEY` means a brief without audio. `listen.py` builds the
  listen page; `audio.yml` rebuilds audio on demand.
- **Baselines.** `_POLITICAL_LEADERS` covers the PRC, Taiwan, India, the Southeast Asian
  states and ASEAN, re-verified Dec 4 2026 by web search read from result summaries. No
  person has reviewed it. `_KEY_DATES` and `_VERIFIED_UPCOMING` were not rechecked.
- **State-linked tags** include the Want Want titles (China Times, Commercial Times, CTi;
  the state is the PRC) and Khmer Times (the state is Cambodia). Basis is in `collect.py`.
- **First test send, Dec 4 2026:** 2,791 words, every regional list filled, sent in 1,188 s
  for $1.85. The first model call returned 81,689 output tokens that would not parse
  ($1.01 lost) and the retry on the stronger model succeeded. One run is not a pattern;
  the parse error now logs where the reply broke. The email was 84,711 bytes, 83 percent
  of Gmail's clipping limit: vernacular originals cost three bytes a character, so watch
  `check_email_size` on heavy days.
- **The model prompt, the feeds and SMTP have now run.** Speech synthesis has not.

## Pipeline

```
collect.py  ->  resolve.py  ->  fulltext.py  ->  digest.py  ->  run.py post-process
341 feeds       Google News     article body     Sonnet 5,       URL gate, dedup,
(182 non-EN)    -> real URLs    for the model    Opus 5 retry    ledger, style
     -> validate (CRITICAL blocks) -> podcast.py (live only) -> render.py -> web_page.py archive -> send_email.py
                                                                       -> ledger, last_sent.txt, metrics.jsonl
```

`python smoke_test.py` runs offline before every workflow run and must pass before a commit.
`python list_sources.py` regenerates `SOURCES.md`; the smoke test fails if it is stale.

## Rules that the code enforces (do not weaken in an edit)

- **SOURCE-OR-SKIP in code.** `run._repair_and_gate_urls`: an article item whose URL is not
  in the collected corpus is repaired by exact-title or 60 percent headline-token match, or
  deleted. Four or more deletions is CRITICAL and triggers regeneration.
- **Fail-closed send.** `validate_digest` findings containing `CRITICAL` block the send.
  Up to two regenerations (Sonnet, then Opus) with the findings as feedback. If it still
  fails, `digest.html` is rendered for review, nothing is sent, exit code 2, alert email.
- **State is written only on success.** Trackers after validation; `published_ledger.json`
  and `last_sent.txt` only after SMTP succeeds. Test runs (`--send-to`) write none of them.
- **Once-a-day guard.** The workflow skips a run when `last_sent.txt` is today (ET). Six
  staggered crons cover GitHub's dropped slots, but they slip TOGETHER when the whole queue
  slips (Sep 7 2026: every slot deferred ~5.5 h; Sep 8: none fired through 13:30 UTC), so an
  external scheduler POSTs `workflow_dispatch` as an independent trigger (`EXTERNAL_CRON.md`).
  An unforced LIVE dispatch therefore obeys the same guard, which is what lets that cron fire
  every hour of the window and still send once; `force: true` is the manual escape hatch, and
  a recurring caller must never set it. Test and dry dispatches always run: they write no state.
- **No assistant prefill, no dated model IDs.** `FAST_MODEL`/`PRIMARY_MODEL` must be in
  `pipeline_health.KNOWN_MODEL_IDS`; the smoke test checks both.
- **Market honesty.** A figure that could not be fetched is `unavailable`, shown as a dash,
  and the prompt forbids inventing one. Never restore hard-coded fallback numbers.
- **Baselines expire.** `BASELINES_VERIFIED_AS_OF` in `digest.py` drives a staleness note in
  the prompt and a health alert at 60/120 days. Past dates in `_VERIFIED_UPCOMING` are
  filtered automatically. When you re-verify leaders, the tariff stack and the calendar,
  bump the date.
- **Chinese-language sources** are tagged `lang: ZH`, capped at 12 items per feed, exempt
  from the English keyword gate, and ranked up when they are a ministry's own words. The
  `official_line` section ("What Beijing Is Saying") quotes them verbatim with `original_zh`.
- **Length.** 2,000 to 3,000 words, spent on items not on prose; `WORD_FLOOR_CRITICAL` 1,600 blocks, 3,000 is the ceiling. The
  band moved up from 1,500-1,900 after run 118 hit 1,898 only because the trim deleted 17
  items, among them Xi's expected New Delhi visit and Japan's record defence budget. The
  extra words buy MORE ITEMS: section caps rose, per-item body limits did not. Cut from
  `also_today` first, then op-eds and social statements, never from `top_stories`, `us_china`,
  `china_world` or `official_line`.
- **The band moved to 2,000-3,000 on Sep 8 2026.** At maximum section caps and the
  prompt's own body limits the brief tops out near 3,771 words, so 3,000 is reachable
  and the trim is a genuine backstop rather than the binding constraint. Measured: a
  max-length issue renders at 69,923 bytes, 68 percent of Gmail's clipping limit, with
  26 KB of headroom. The Sep 7 issue was trimmed from 2,859 words by cutting 9 items to
  reach 2,500; under the new band those 9 items would have shipped.
- **`cost_report.py` reads `metrics.jsonl`.** Korea and Australia both had one; this
  pipeline recorded per-call tokens and a run total from the start and never read them
  back. It delegates to `digest.MODEL_PRICING` and `digest.cost_of` rather than carrying
  its own price table, because a second table drifts (see the four word counters).
  Currently $0.63 a live issue, about $19 a month.
- **Length is enforced in code, not by regeneration.** `run._enforce_section_caps` slices any
  section over its cap (a counting mistake, not an editorial one) and `run._trim_to_length`
  drops tail items until the digest is at or under `WORD_TARGET_HIGH` (3,000), cutting in
  `_TRIM_ORDER` and stopping at each section's floor. `top_stories` and `official_line` are
  never trimmed. Run 116 paid $0.80 for a regeneration triggered by 7 op-eds against a cap
  of 6, and still shipped 2,322 words.
- **One word counter.** `wordcount.count_words` is the only definition; `digest.py`,
  `run.py`, `render.py` and `update_readme.py` all delegate to it. They used to disagree by
  26 percent (run 114: 1,787 vs 2,253), so the model wrote to a target the gate did not
  measure. `update_readme.py` was the fifth counter and outlived the others: the Sep 7 2026
  issue was gated and archived at 2,420 words and published in the README table as ~1,312.
  It now quotes `metrics["word_count"]`, the number the gate actually used, rather than
  reloading `digest.json` and recounting. **The section list is one definition too**
  (`wordcount.ITEM_SECTIONS`): `update_readme._unique_sources` kept a hand-copied list that
  still named the long-removed `indo_pacific` and never gained `us_china`, `china_world` or
  `official_line`, so "sources cited" reported 8 for a 99-source issue.
- **Gmail clipping.** Gmail truncates a body over 102 KB. `run.check_email_size` warns at
  78 KB and BLOCKS the send at 96 KB, measured in encoded UTF-8 bytes (Chinese costs three
  bytes a character). A clipped brief is a broken brief.
- **Format order.** Header, The Bottom Line (`editor_note`), memo, top stories, US-China,
  China & the World, Economy & Business, THEN the data band, the BEIJING chapter, the WIRE,
  and What We Are Watching to close. News before numbers; the frame before the news. `editor_note`
  was generated and word-counted but never rendered until Sep 4 2026.
- **Three fields were generated and never rendered.** `editor_note` (fixed Sep 4 2026),
  `china_macro` and `xinhua_delta` (both fixed Sep 5 2026) were produced on every run, counted
  toward the word total, and dropped by the renderer. `render.py`'s own docstring had promised
  the Xinhua Delta panel since the file was written. Before adding a field to the prompt,
  check that something renders it; `wordcount.py` counting it is not the same thing.
- **Organised by relationship.** After the top stories: `us_china` (4-6, tagged by instrument),
  `china_world` (5-7, tagged by region, Cross-Strait guaranteed, Korea and Japan weighted for
  the readership), `business_economy`. Then the data band, the BEIJING chapter, the WIRE
  (`overnight_items` is the residual tier, `also_today` the one-liners), and the calendar to
  close. `indo_pacific`, `congressional_watch`, `academic_today`, `on_this_day` and the
  short-lived `korea_china` are gone; do not re-add a section without a renderer for it.
- **Every important story makes it.** The prompt requires every `prestige_outlet` /
  `flagged_journalist` input item to be placed somewhere (`also_today` at minimum) unless it
  duplicates a placed item; the post-send report names any left out. The length trim drops
  the LOWEST-ranked item in a section (collector relevance score by URL), never the last one.
- **No trackers.** The TRACKERS chapter (satellite/location watch, tariff table, entity-list
  table) was removed Sep 5 2026: it was standing furniture rebuilt from `_TRADE_BASELINES`
  and `bp_tracker.json` rather than from reporting, and it rendered 108-day-old baselines as
  current fact. `_TRADE_BASELINES` stays in the PROMPT as background. Ministry actions moved
  to "What Beijing Did", Congressional Watch to the wire, the calendar to the close.
- **The market strip renders only what resolved.** No dead tiles: an indicator with no value
  is omitted and named once in a footnote. Five of nine tiles were bare em dashes on run 118.
  `china_macro` (CPI, PPI, manufacturing PMI, retail sales) was collected on every run since
  the pipeline was built and never rendered anywhere; it now fills the strip.
- **Market parsers must name what they match.** Every headline-scraped figure (LPR, GDP, CPI,
  PPI, PMI, retail) is accepted only when the indicator names ITSELF first, no other percentage
  sits between the name and the number, the value is in a sane band, and the text is not a
  forecast. The old LPR parser took the first two decimals in a headline, so "LPR held at
  3.00% as growth slowed to 4.8%" would have published a 5-year LPR of 4.80%.
- **Experts and think tanks.** `EXPERT_WATCHLIST` (189 names, Chinese names included) tags
  items with `expert_flag`; Tier 2 carries US, allied and China-based institutes, the latter
  tagged `china_based`. The benchmark against the leading China newsletters is `BENCHMARK.md`.
- **Concurrent runs.** `feed_health.json`, `url_cache.json` and `metrics.jsonl` are
  regenerated by every run, so the workflow NEVER rebases them: it checks out the remote
  copies and merges this run's onto them with `merge_state.py`. A rebase there hits an
  add/add conflict, aborts, and the follow-up push reports success while the run's state
  is silently discarded (run 112, Sep 4 2026).
- **Archive.** Live runs write `public/<date>.html`, `<date>.pdf` (Playwright, best effort),
  `index.html` (latest) and `archive.html` (all issues), and push `public/` to `gh-pages`.
  Emails link to the online, PDF and archive pages. Test runs never touch the archive.

## What went wrong before (and the fix)

| Date | Failure | Cause | Fix |
| --- | --- | --- | --- |
| May 25 to Jun 14 | Every issue linked only SCMP and three static CSIS pages | Google News redirect resolution returned 0/300; the sanitiser blanked every unmatched URL; a domain-level allowlist let hallucinated paths through | `resolve.py` (base64 + batchexecute decode), exact-URL gate with headline repair, unresolved links kept |
| Jun 15-16 | Crash: "All JSON extraction strategies failed" | 16k output cap truncated the reply; parse failure was not retried | 64k cap, parse failures retried, best attempt kept |
| Jun 17 to Aug 17 | 64 consecutive failures, 400 "does not support assistant message prefill" | Model IDs were bumped to 4.6/4.8 but the `{"` prefill stayed | Prefill removed; BadRequestError no longer retried four times |
| Jun 17 to Sep 4 | Nobody noticed for 80 days | No failure alert, no health check, validation printed failures and sent anyway | Alert email on failure, `pipeline_health.py`, fail-closed send, `metrics.jsonl` |
| Aug 17 | Schedule silently disabled by GitHub | 60 days without a commit | Runs commit state daily; check Actions tab shows the schedule enabled after a long gap |
| Every run | Market strip showed 10Y CGB 1.75 percent, LPR 3.0/3.5, CDS 70 bps as data | Hard-coded fallbacks | Unavailable, shown as dash |
| Every run | Model wrote 3-sentence bodies from a headline | Google News feeds carry no summary | `fulltext.py` fetches article text; summaries sent at 1,800 chars |

- **No analysis. It is a topline of the day's news.** Removed Sep 7 2026: the Bottom
  Line (`editor_note`), Voices (`opeds_today` / `academic_today`), the Propaganda Delta
  (`xinhua_delta`) and `pattern_note` on every top story. That was 451 words, 16 percent
  of the Sep 7 edition, spent telling the reader what the news meant. The words went back
  into ITEMS: caps rose across every news section and a test issue now carries 55 items in
  2,478 words against 38 in 2,734. The prompt forbids "signals", "suggests", "underscores",
  "comes amid". The single surviving forward-looking line is `so_what`, on top stories only,
  and only when it names a decision or date that appears in today's articles.
- **What Beijing said and did stays.** `official_line` and `prc_government` are primary
  sources, not commentary: a ministry's own words are news. They were never the analysis.
- **The brief was centred for months.** The wrapper is `<td align="center">` so Outlook
  centres the container; that HTML attribute also centres every descendant that does not
  override it, so every headline and body rendered centred. `.container` now carries
  `text-align:left`, in the base rule and the mobile override both. A smoke check budgets
  centred elements to the chrome plus one per memo item.
- **The length trim cuts the EXPENSIVE items first.** An `also_today` one-liner costs ~22
  words and buys a whole story; a `china_world` item costs ~45. Cutting the wire first, as
  the order did until Sep 7, spent the most coverage per word saved and emptied the wire on
  a heavy day. Order is now social_statements, personnel, business, overnight, then the
  wire (floor 4), then the relationship sections.

## Recurring maintenance

- **Monthly:** run `python pipeline_health.py` on a fresh `collected.json`; reroute dead feeds
  (`feed_health.json` lists them); confirm the model IDs are still served.
- **Quarterly:** re-verify `_POLITICAL_LEADERS`, `_TRADE_BASELINES`, `_VERIFIED_UPCOMING`,
  `_KEY_DATES` and the correspondent list; bump `BASELINES_VERIFIED_AS_OF`.
- **After a model change:** update `FAST_MODEL`, `PRIMARY_MODEL`, `MODEL_PRICING`,
  `pipeline_health.KNOWN_MODEL_IDS`, run the smoke test, then a `test` dispatch to yourself.
  To TRY a model first, use the workflow's `model` dispatch input (sets `DIGEST_FAST_MODEL`
  for that run only); `cost_of` prices an unknown ID at Opus rates, so the estimate is an
  upper bound until `MODEL_PRICING` carries it.

## Running

```
python run.py                       # live: full send + archive
python run.py --send-to you@x.org   # test: full pipeline, email only you, no state writes
python run.py --dry-run             # collect + resolve + fulltext only
python run.py --from-cache --no-send
```

Workflow dispatch inputs: `mode` = `test` (default) / `live` / `dry`, `send_to` for a test.
Secrets: `ANTHROPIC_API_KEY`, `GMAIL_USER`, `GMAIL_APP_PASS`, `DIGEST_TO`, optional `ALERT_TO`, `GH_PAT`.
