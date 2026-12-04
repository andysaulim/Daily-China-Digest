# Build memo: the regional rebuild, Dec 4 2026

## What changed

- **Aim.** The brief now answers one question: how do the media and governments of
  Taiwan, India and Southeast Asia report what China is doing? It replaces the general
  China brief.
- **Sections.** What China Did, then Taiwan, India and Southeast Asia, each split into
  Government and Press, then Editorials, What Beijing Said, the wire and the calendar.
- **Feeds.** 341 feeds, 182 not in English, 22 languages. The first collection on CI
  (Dec 4) returned 2,106 articles from 272 sources: Taiwan 115 government and 270 press,
  India 129 and 521, Southeast Asia 164 and 502, plus 328 PRC items. 327 feeds returned
  something. The 14 that returned nothing are listed below.
- **Design.** The Korea brief's v2 email and web page, with every blue rotated to red on
  a `#7A0A12` ground. Masthead: CSIS Freeman Chair, China Daily Brief.
- **Audio.** Script built from the printed digest, same voice as the Korea brief, live
  runs only.
- **Code gates added.** Items are refiled or dropped when their list disagrees with the
  article's region and kind tags; wire reports never sit under a regional Press heading;
  no outlet appears more than twice in a press list; vernacular items carry the original
  headline from the feed, not from the model.
- **Tests.** The smoke suite was rewritten: 1,172 offline checks. CI is green on the branch.

## Second pass, same day

- **State-linked.** China Times, Commercial Times, CTi, the China Times editorial feed and
  Khmer Times are tagged, with the basis recorded in `collect.py`. For the Want Want
  titles the state is the PRC; for Khmer Times it is Cambodia.
- **Leadership baseline.** `_POLITICAL_LEADERS` now covers India, the Southeast Asian
  states and ASEAN, and the PRC and Taiwan entries were rechecked. The check was a web
  search read from result summaries; no person has reviewed it.
- **Korea code pruned.** `render.py` went from 5,541 to 3,341 lines with the rendered
  email, print and web output unchanged. The classic design branches stay because v2
  restyles their markup.
- **Audit rules in the suite.** Six checks cover wires in press lists, PRC items on the
  wire, verbatim-only Beijing statements and the state-linked tags.

## What did not change

- Source-or-skip, the fail-closed send, state written only on success, the once-a-day
  guard, the single word counter, market honesty, the Gmail size gate.
- Model IDs, pricing, the workflow schedule and the secrets, apart from the new
  `ELEVENLABS_API_KEY`.
- The code word ceiling (3,250, set Oct 15).

## Not yet run

- The new prompt has never been answered by a model. The first `test` dispatch is the
  real test of section fill, translation quality and length.
- No speech has been synthesized and no email sent.
- `test_render_visual.py` passed on CI; it was not run locally.

## Feeds that returned nothing on Dec 4

One day is not evidence of a dead feed, since a paper may simply have run no China story.
Recheck after a week of `feed_health.json`.

RTI English (Taiwan); Zee News Hindi, Prajavani, Vijay Karnataka, Siasat, Inquilab,
Sambad, Asomiya Pratidin (India); Balita, Sing Sian Yer Pao, Rasmei Kampuchea, Mizzima,
Myanmar Now Burmese, Pasaxon (Southeast Asia). Indian Express blocks the CI runner (403)
and Navbharat Times's RSS address is gone (404); both fall back to Google News.

## Open decisions

- Footer contact and the department line.
- A human read of the leadership baseline.
