# Build memo: the regional rebuild, Dec 4 2026

The brief answers one question: how do Taiwan, India and Southeast Asia report on and
read China, through local reporting, local analysis and their governments' own words.
It replaced the general China brief on Dec 4. Three rounds of work and three test sends
went into it on that day.

## Page, as it now stands

Today at a glance, What China did (each story followed by how capitals in the region
reported it), Stat of the day, Visits (a dark panel of Chinese officials going to the
region and regional officials going to China), Taiwan and India (Government, then
Press), Southeast Asia country by country, Local analysis, What Beijing said, Upcoming.
The market strip and the wire were dropped.

## Round 1: the port

- The Korea brief's v2 email and web page, recolored to a `#7A0A12` ground, masthead
  CSIS Freeman Chair, China Daily Brief. Korea-only code pruned (`render.py` 5,541 to
  3,341 lines).
- Audio script built from the printed digest, in the Korea brief's voice, live runs only.
- State-linked tags for the Want Want titles (the state is the PRC) and Khmer Times.
- `_POLITICAL_LEADERS` extended to India, the Southeast Asian states and ASEAN, checked
  by web search; no person has reviewed it.

## Round 2: after test 1

Test 1 cost $1.85: the first model call ran to 81,689 output tokens that would not
parse, and the stronger model was paid to redo it. The wordmark pointed at `main` and
did not load. The sender read CSIS China Programs. One Senate hearing filled all four
Indian press slots.

- Output ceiling on the first call, one cheap retry, sender CSIS Freeman Chair, wordmark
  served from the branch that sent it.
- Southeast Asia organized by country; the wire dropped; Visits added in both
  directions with `visits_tracker.json`; coverage lines under each top story; Local
  analysis from 122 opinion and think-tank feeds.
- Gates: list must match the article's tags, wire and PRC outlets never in a regional
  list, relayed government items only from that country's press, headline-only items
  dropped, one story once per list, no outlet more than twice.

## Round 3: after test 2

Test 2 reported $0.86, but the fast model had already spent its 40,000-token ceiling
thinking, twice, and returned nothing; counted honestly the issue cost about $2.60.
Nine picked items were dropped as headline-only because the text fetch covered 160 of
the 206 articles in the prompt. Off-aim items got through (a US Senate hearing as
something China did, Kim Jong Un in China, a Hong Kong murder trial, Japan's rare
earths in a Vietnamese paper). A Manila Times report of Xi Jinping's words sat under
Philippine government; a ministry newspaper and a state news agency were printed as
government. Coverage lines sat under the wrong story. Two Local analysis quotes were the
piece's own headline.

- **Generation is split** into a frame request and three regional requests on the fast
  model at medium and low effort, with 12,000 to 16,000-token ceilings, a cached shared
  prefix, one cheap retry per part and an escalation budget of $1.50. Every call is
  recorded, failed ones included.
- **Text fetch** covers every article ranked into a prompt, with a time budget and
  structured-data fallback; regional prompts leave out headline-only articles.
- **Relevance gate**: a top story must be a PRC action; a regional item must be that
  place reporting on China; a wire story about China and a third country reprinted
  without a local angle is dropped, as is crime or celebrity news unless a government
  acts. Drops stop at each section's floor and are logged.
- **Government lists**: the speaker is set by code from the feed's ministry; a relayed
  item must name that country's ministry, minister or leader; a foreign leader is never
  the speaker. Seven state agencies and ministry newspapers (Thế giới & Việt Nam, Báo
  Chính phủ and VGP News, AKP, KPL, Pelita Brunei, Taiwan Today) moved to press with
  `state_linked`. Another 19 regional state outlets gained the tag (PNA, VNA titles,
  Antara, Bernama, Tatoli, DD News and others). A government relay item must name China
  and the ministry in its headline.
- **Coverage gate**: a coverage line must be the same story as its top story, else it
  moves to its regional list or is dropped.
- **Local analysis gate**: body text required; the quote must be 12 words or more, not
  the headline or a rewording of it, and found in the article (the original sentence
  for a translated piece); the source name is set by code.
- **Visits**: dates are a date or range, else blank; outbound and inbound queries
  sharpened, five feeds added.
- **India**: eight subject searches (border, rivers and Tibet; trade and technology;
  neighborhood and sea; Hindi, Bengali, Tamil, Telugu, Marathi).
- **Dead feeds** counted in days in the collector too.
- Feeds: 532, of which 257 not in English. Smoke suite: 1,865 checks.

## Round 3b: after tests 3 and 4

Test 3 cost $1.22 with one failed call counted and took 10 minutes. Its faults: Taiwan
bodies and a coverage line in Chinese, Poland's and Germany's ministers on the Visits
panel, one Xiamen meeting listed twice, a paper labeled as a government in coverage,
and a 110,000-token frame request. Fixes: a small translation request plus an
English-only gate, a visits scope test and one-visit-per-meeting rule, relayed ministries
shown as "ministry, via paper", a smaller frame at low effort.

Test 4 cost $0.80 with no failed calls, took 6.4 minutes, ran about 3,000 words and
measured 83.5 KB. Its remaining faults, fixed after it and tested offline only: one
ministry twice under a story under two feed names, ABS-CBN and ABS-CBN News together,
a ministry page title as an original headline, President Marcos as the speaker of a
coast guard item, and Poland's prime minister and the G20 under Upcoming.

## Round 4 and 5: Dec 4 afternoon (tests 5 to 11)

- **Their own words.** Every item quotes the source's own phrase; unverifiable quotes in
  English articles lose their quotation marks. Translated headlines keep their tone.
- **Party lean.** Taiwan outlets tagged pan-green or pan-blue by code (nine outlets).
- **One story, several capitals.** Code finds stories carried in two or more places and
  the frame leads with them; wire reprints about the US, Nvidia or North Korea excluded.
- **Visits and Beijing** each got their own request after prompt changes failed to lift
  them (visits 1-2, Beijing statements 1-3 per issue); both run on Haiku.
- **Calendar** rebuilt around regional dates; PRC holidays (Nanjing) removed from the
  fixed list the renderer merges in.
- **Thinner issues.** Cutting regional article text to save five cents took the issue
  from 2,994 to 2,267 words (tests 4 to 7); restored.
- Test 9: 2,580 words, 6 visits, $0.94. Test 11 is the first with the cheaper
  extraction model.

## What did not change

Source-or-skip, the fail-closed send, state written only on success, the once-a-day
guard, the single word counter, market honesty, the Gmail size gate, the model IDs and
the workflow schedule.

## Not yet run

- No speech has been synthesized; the audio edition runs on live sends only.
- Outlook rendering is untested.
- The vernacular search terms and minister transliterations were written without a
  native reader, and the stricter relay filter's cost in recall is unmeasured.
- Many native feed URLs and think-tank domains are marked `# unverified`.

## Open decisions

- Whether Taiwan's state-funded CNA, Focus Taiwan and RTI carry "(state-linked)" beside
  the Want Want titles.
- A human read of the leadership baseline and a week of translations.
- `WORD_FLOOR_CRITICAL` back to 1,600 after a week of feed history.
