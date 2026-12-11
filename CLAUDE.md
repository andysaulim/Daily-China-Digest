# China Daily Brief: operating notes

Automated daily brief for the CSIS Freeman Chair in China Studies. The question it
answers every morning: how do the media and governments of Taiwan, India and
Southeast Asia report what China is doing? Sibling of the Korea, Japan and
Australia-Pacific briefs. It replaced the general China brief on Dec 4 2026.

## The Dec 2026 rebuild (read this first; it overrides older bullets below)

Mission, in Andy's words: a daily newsletter showing how India, Southeast Asia and Taiwan
are reporting and looking at China, through local reporting, local analysis, and
government statements and words. The brief quotes local analysis; it writes none.

- **ASEAN only, four perspectives (Dec 8 2026).** Andy: "SE Asia first remove india,
  Taiwan for now." `collect.ACTIVE_REGIONS = ("sea", "wire")` stops collecting Taiwan and
  India; their feeds stay registered (publisher lookups need them) and their lists have a
  minimum of 0, so an empty Taiwan or India day blocks nothing and takes no space. To bring a
  region back, add it to `ACTIVE_REGIONS`. The Southeast Asia section renders each country
  under five labeled perspectives: Government (`sea_government`), Party (`sea_party`, 0-6,
  fed by `collect.SEA_PARTY_FEEDS` and party sites tagged `party`; a party, its paper or
  its exchanges with the CPC, never a minister speaking for the government), Press (`sea_press` plus
  editorials of kind editorial), Scholars (editorials of kind column or think tank) and
  Business (`sea_business`, 0-6, fed by `collect.SEA_BUSINESS_FEEDS`, articles tagged
  `business`). An empty perspective prints nothing. Editorials from outside ASEAN keep the
  old Local analysis block. The audio reads the same five perspectives country by country.
- **Dec 8 2026 sourcing pass.** Four research passes (scholars, business, parties,
  government and press gaps) added `SEA_PARTY_SITES`, `SEA_BUSINESS_SITES`,
  `SEA_SCHOLAR_FEEDS`, `SEA_GOV_EXTRA_FEEDS` and `SEA_PRESS_EXTRA_FEEDS` (a press outlet in a government group would read as the government speaking; the smoke test forbids it), plus the ILD site (`idcpc.org.cn`) on
  the PRC side. Each domain was confirmed only by a dated 2025-2026 page found through web
  search (an `# evidence:` line sits above each); nothing was fetched from the build
  container and no native feed was seen, so the first live runs are the real test. Rows the
  research marked low confidence were left out. The web-search budget ran out before the
  government and scholar passes reached the larger countries, and Laos still has no scholar
  source. Business papers are plain press; only chambers, associations and investment
  agencies are tagged `business`. Myanmar's National Unity Government is a party site, never
  Myanmar's government.
- **Dec 10 2026, from the Freeman Chair's feedback** (the lead and the visits repeated
  Dec 9; the issue felt thin; give dollar figures; add a number bar and Chinese investment):
  - **Number bar** (`render._v2_numbers`, ported from the Korea brief): STI, Hang Seng,
    Shanghai, TAIEX, KLCI, USD/CNY, after Today at a glance. `collect._collect_markets`
    fetches `^STI`, `^TWII`, `^KLSE` and the `FX_CURRENCIES` rates from Yahoo; a missing
    figure shows "No data".
  - **Dollar figures** (`fx.py`, `run._add_usd`): the model writes money as the source gives
    it and never converts; code adds "($X)" from the morning's rates, outside quotations
    only. The stat of the day carries it as `number_usd`.
  - **Chinese investment** (`cn_investment`, 0-6, its own card after Visits): investor,
    project, amount, sector, status, from the Southeast Asia request; fed by
    `collect.SEA_INVESTMENT_FEEDS`; `run._gate_investment` keeps only regional articles that
    name a Chinese investor. `_dedupe_within` gives it first claim over Business and Press.
  - **Repeat leads** (`run._demote_repeat_leads`): the ledger now records each entry's
    `section`; a top story that matches a lead or visit of the last two issues, or rests on
    an article over 36 hours old, goes to the back and is cut unless needed for the minimum
    of two (`top_stories` is 2-5 since Dec 10: in the test send a forced third story cost a
    $0.70 rewrite). The frame sees the same list (`digest._leads_block`).
  - **Visits carried forward** must pass the same tests as new ones (to the region, not
    concluded, one per person and place); an undated one is carried 4 days; carried visits
    print as one line under "Reported earlier".
  - **`run._ARTICLE_SECTIONS` is built from the schema.** `sea_party` and `sea_business` had
    been left out on Dec 8, so they skipped the URL gate, the cross-day check and the ledger.
  - **Fill.** The Southeast Asia request reads more (`SPLIT_CAPS["sea"]` raised) and is told
    to place at least 12 press items when the blocks have them: Dec 9 and 10 ran 1,762 and
    1,658 words with only five items dropped by gates, so the model, not the filter, was thin.
- **Page order.** Today at a glance, number bar, What China did, Stat of the day, Visits,
  Chinese investment, Southeast Asia by country, Local analysis, What Beijing said,
  Upcoming. No wire (`also_today` is stripped if a reply carries it).
- **What China did** (`top_stories`, 3-5). Each story carries `coverage` (0-4): one line
  per capital on how a government or outlet there reported the same action. Several
  outlets on ONE story live here, not in the regional lists.
- **Regions.** `taiwan_government` (0-4) / `taiwan_press` (1-5), `india_government` (0-4) /
  `india_press` (0-5), `sea_government` (0-8) / `sea_press` (2-14). Taiwan and India render
  as Government and Press. Southeast Asia renders BY COUNTRY: one block per country in a
  fixed order (Philippines, Vietnam, Indonesia, Malaysia, Singapore, Thailand, Cambodia,
  Myanmar, Laos, Brunei, Timor-Leste; since Dec 8 2026 no ASEAN block: `collect.INACTIVE_COUNTRIES` stops the ASEAN-tagged feeds except the two visit searches, and the renderer skips an item tagged ASEAN), government items first. The code takes each
  item's country from the article's feed tag, not from the model.
- **Visits** (`prc_visits`, 0-8), the one dark card, ported from the Korea brief's DPRK
  panel. Since Dec 8 2026 it lists ONLY Chinese officials and delegations coming to the
  region (`to_region`): ministries, the ILD, provinces, agencies, PLA, and official
  think-tank and business delegations. `_gate_visits` drops any `to_china` trip, but
  keeps it long enough to recognize a host (a provincial secretary meeting a visiting
  prime minister at home is not a visit to that country). `visits_tracker.json` carries an announced or
  under-way visit forward until it ends. A Chinese city delegation to Taiwan counts.
  `run._merge_one_meeting` keeps one entry per meeting (the head of government's) and
  drops a host listed as visiting the region. This is not the tracker chapter removed on
  Sep 5: every entry comes from a gated, sourced article, and the file is written only
  after a successful live send.
- **Local analysis** (`editorials`, 0-6, trim floor 2). A quoted sentence from an
  editorial, a signed column or a think tank BASED IN THE REGION, with `kind`, `author`
  and `original_quote`. Fed by 122 feeds tagged `editorial: true` with `analysis_kind`.
- **What Beijing said** (`official_line`, 1-5). Verbatim, with `original_zh`. A
  paraphrase is no item.
- **Feeds.** 791 in `collect.FEEDS`, tagged `region`, `kind`, `country`, `lang`,
  `state_linked`, `editorial`/`analysis_kind`, `visit`, `business`, `party`. 405 are not in English, among them 29 Chinese-language press feeds in eight ASEAN countries (`SEA_CHINESE_PRESS_FEEDS` plus the Malaysian, Singapore and Thai titles already in `SEA_PRESS_FEEDS`; Laos, Brunei and Timor-Leste have no native Chinese site). Native RSS
  first, Google News as fallback, about 700 Google News requests a run. State news agencies and ministry newspapers (`collect.STATE_MEDIA_HOSTS`) are press with `state_linked`, never government. A government relay item must name both China (`collect.CHINA_TERMS`, per language) and the ministry or minister in its headline. A ministry
  "relay" search is limited to that country's own papers; `collect.publisher_region`
  says which region an outlet belongs to. Many native URLs and several think-tank domains
  are marked `# unverified`: the build container could not reach them.
- **Gates in `run.py`, beyond source-or-skip.** An item sits only in the list its
  article's region and kind name. A wire or PRC article never fills a regional list. A
  relayed government item must come from an outlet of that region and must not be an
  opinion piece. A headline-only item is dropped. One story appears once per list: the
  same-story test merges on shared names and numbers and is unit-tested against the Dec 4
  headlines in both directions. No outlet more than twice in a press list. Whatever a
  gate drops is logged as DROPPED BY GATES and recorded in the metrics.
- **Length and size.** Prompt band 2,200-3,400 words, code ceiling 3,600,
  `WORD_FLOOR_CRITICAL` 1,200 until the feeds have a week of history. Trim order:
  `sea_press` (floor 4), `india_press` (1), `taiwan_press` (2), `editorials` (2),
  `sea_government` (1), India and Taiwan government (0), coverage last (floor 1 per
  story). `top_stories`, `official_line` and `prc_visits` are never trimmed. **Full caps
  do not fit an email**: a maximum issue measures 106,631 bytes against the 96 KB block,
  a normal full one 83,571. The same trim therefore also runs when the rendered email
  passes 90,000 bytes.
- **Cost and requests.** Generation is SPLIT into six requests (Dec 4 2026): the frame
  (top stories with coverage, stat, Beijing, calendar) first, then concurrently Taiwan,
  India, Southeast Asia (each with its own Local analysis candidates), the visits panel
  and What Beijing said. The two extraction requests run on `EXTRACT_MODEL`, which is
  `FAST_MODEL` by default (Haiku, tried in test 11, picked a PLA history post and a May
  customs notice as Beijing statements), all at low effort with 8,000 to 20,000-token ceilings and a
  cached shared prefix. An unparseable part gets one cheap retry, then the strong model
  for that part only, unless the run has passed `RUN_BUDGET_USD` ($1.50). Every call is
  in `TOKEN_LEDGER`, failed ones included. `repair_english` translates any reader-facing
  field that came back in another language; `_gate_english` drops what is still not
  English. About $0.90 an issue (tests 9 and 10), which the owner accepted on Dec 4
  2026. `run._gate_official_scope` drops a Beijing statement that names none of the region.
- **How the region frames China.** Every item quotes at least one phrase in the source's
  own words; `run._verify_inline_quotes` removes the quotation marks from a phrase not
  found in an English article. Taiwan outlets carry pan-green or pan-blue from
  `collect.TAIWAN_LEAN_HOSTS` (`run._label_lean`), a list that awaits the Freeman
  Chair's review. `digest.multi_capital_stories` finds stories carried in two or more
  places whose headlines name the region (BLOCK M); the frame leads with them.
- **Calendar.** `china_calendar.RECURRING` holds the region's fixed China dates, not PRC
  holidays; `run._drop_stale_calendar` keeps only entries that name the region.
- **Design is a port of the Korea brief, in red** (ground `#7A0A12`). `render.py` and
  `web_page.py` were generated once from the Korea repo and are edited here directly;
  Korea-only code was pruned. `DESIGN = "v2"`. The archive page is `web_page.build(...)`
  with the email HTML as fallback. Fonts and the wordmark are in `assets/`; a test send
  from a branch loads the wordmark from that branch. Red is both the brand color and the
  alarm color. Sender name: CSIS Freeman Chair.
- **Emphasis.** `run._strip_style` removes `**` everywhere except `body`, `body_text` and
  `morning_memo`; the renderer turns it into a 2px underline, never bold.
- **Audio edition.** `podcast.py` assembles the script from the printed digest (no model
  pass), in the same voice as the Korea brief, and reads Southeast Asia country by
  country. Live runs only, after validation, never in a test send, and it never raises:
  no `ELEVENLABS_API_KEY` means a brief without audio. Speech synthesis has not been run.
- **Baselines.** `_POLITICAL_LEADERS` covers the PRC, Taiwan, India, the Southeast Asian
  states and ASEAN, re-verified Dec 4 2026 by web search read from result summaries. No
  person has reviewed it. `_VERIFIED_UPCOMING` was rebuilt Dec 4 2026 around regional
  events (ASEAN chair, Lunar New Year, India-China talks); only three dates were
  confirmed to the day, so recheck it in late December (NPC date) and January (Singapore's
  ASEAN calendar). `_KEY_DATES` was not rechecked.
- **State-linked tags** include the Want Want titles (China Times, Commercial Times, CTi;
  the state is the PRC), Khmer Times and Kampuchea Thmey (the state is Cambodia). The
  basis for each is beside the feed in `collect.py`.
- **Dead feeds are counted in days**, not runs: several runs in one day once raised a
  false alert.

## Pipeline

```
collect.py  ->  resolve.py  ->  fulltext.py  ->  digest.py  ->  run.py post-process
791 feeds       Google News     article body     Sonnet 5,       URL gate, dedup,
(405 non-EN)    -> real URLs    for the model    Opus 5 retry    ledger, style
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
