# 0283 — Waiting suggestions are answered in one place

Date: 2026-12-27 · Status: **Accepted** (owner, 27.12.2026: «Yes it needs to be accessible to all but just in haldus»).
**Additive migrations** `ai_helpers/0014`, for §9 and §10 `0015` and `0016`, and for §14 `reporting/0011`,
`ai_helpers/0017` and `0018`, and for §15 `0019`.

## Context

What the helpers prepare waits for a person in four places: Koda's proposals and Valdkond on each Teema, senders on a
Statistika page, survey links on an administrator's page. Answering them meant opening each Teema. The owner asked for
one Haldus page that lists them again, with yes, no and not sure, many at once, and an edit where the prepared value
or wording is wrong.

## Decision

1. **Haldus → Ootab otsust** (`app/haldus/waiting.py`, `waiting_views.py`). A second door, not a second store: every
   answer goes through the service the Teema itself uses, so Statistika, history and the Teema say the same.
2. **Open to every business reader, linked from Haldus only.** Only who may write answers; a technical administrator
   without business content gets 404.
3. **One class per kind** (`KINDS`): Koja ettepanekud, Valdkond, Menetlusliik, Saatja (§15), Küsimustikud, Uudised ja
   ülevaated. A further kind is one more class. A kind whose helper is switched off is left out. What needs its own page (register
   documents, letters, invitations) is a count with a link.
4. **«Kinnita valitud» takes one page at most (25 rows, under Valdkond 100), each row answered as suggested and with its own history entry.** The
   server refuses, not only the page: a row marked «Vaata üle» (`KodaProposal.look_again`, set by `flag_proposals`), one
   whose sources disagree, and one somebody was unsure of are answered one at a time.
5. **An answer is bound to what the person saw.** Each row carries a digest of its content and state; if anything has
   changed or somebody answered, nothing is written and the row comes back as it is now.
6. **«Võta tagasi» restores the suggestion.** An acceptance records what it changed (`SuggestionChange`); taking it back
   is refused when the Teema has been changed since, and is not offered for acceptances made before that record existed.
   It is refused too while a `Töövõidu kandidaat` made from the answer stands (`ProposalAction.VICTORY`).
7. **«Muuda» changes the suggestion and answers nothing.** The row keeps waiting, marked as edited. The model's own
   wording and explanation are kept (`proposed_text`, `proposed_explanation`) and a later reading does not overwrite
   an edited explanation.
8. **«Pole kindel» is a mark beside the suggestion** (`UnsureMark`), not a verdict: it moves the row to its own filter,
   counts nowhere, and ends when anybody answers, on this page or on the Teema.
9. **Uudised** (owner, 27.12.2026: «Review page should get news aswell»). `NewsMatch` holds a koda.ee article and the
   Teemad it seems to be about; «Jah» files it there as an `Ülevaade / uudis`. With several Teemad the person ticks the
   right ones. An article already on any Teema is never suggested, and one a lawyer adds while the suggestion waits
   stops waiting by itself (owner: «if not added by lawyer»): the list leaves it out, nothing is written. The same page
   is recognised however its address was written. **A closed Teema takes the article too**, and gives it back: most
   articles are about finished Teemad, and the rule that a closed Teema takes no new content (ADR 0076) is about work,
   not about recording what was published then. A suggestion naming a Teema the reader may not open is not listed.
   The articles come from a file (`load_news_matches`) and from the nightly check.
10. **New articles are looked at each night** (`app/ai_helpers/news_watch.py`, a part of the maintenance step), off until
    `JURISTID_KODA_NEWS_CHECK` is set. It reads koda.ee's own list of pages and the articles changed in the last 14
    days that are neither filed nor suggested. One is suggested when a file on its page has the same name as a document
    received within 60 days of it, on at most three Teemad. No model is asked. A document marked «Piiratud» is never
    the reason. An article without such a file is looked at again until its 14 days are over, because the lawyer may
    add the document later. koda.ee not answering is noted, and fails the step only on the third night in a row.
    A name that only says what kind of document it is («Seletuskiri (18 lk).pdf») is no evidence: the trial for §13
    found such names tying five of 44 overviews to unrelated Teemad.

11. **Nothing is passed over while paging.** An answered row leaves the list, so the rest moves up. The page counts the
    rows answered on it and the links to the other pages carry that number (`nihe`); each page then starts so much
    earlier. A row may be shown twice, never skipped by one's own answers.
12. **A refused «Salvesta» keeps what was typed,** also when a colleague has answered the row meanwhile: the words
    then stay under the answered row, without «Salvesta». With several suggested Teemad «Muuda» keeps each one ticked
    until the person takes it off, and the field adds one more.
13. **Overviews are looked at too** (`app/ai_helpers/overview_watch.py`; owner, 28.12.2026: «we are not searching for
    matches in there? … this could be automatic»). The same switch, table, page and answers as the news; «Jah» files an
    `Ülevaade`, because the address says so. koda.ee's site map gives these pages no useful day, so the «Hetkel käsil»
    list and the newest page of its archive are read: a page leaves the list when its deadline passes. A shared file is
    enough, by the rule of §10. An overview often has none, so otherwise words, people and dates are counted: the
    titles (or, weaker, the overview's text) must share a word that says what it is about, and the lawyer named on the
    page, the ministry and a deadline, round or sent opinion near the day must bear it out. **Words alone never
    suggest, and neither does the lawyer.** At most three Teemad; when more are equally like, none. No model is asked,
    and the row says what was alike, not «AI:». The weights are constants, set by a read-only trial on 44 overviews
    of autumn 2026. No overview had been filed by hand, so right and wrong were read from the titles, not measured.
    koda.ee names the lawyer in full and Juristid mostly by the first name: the first name counts as the same person.
    A Teema closed in the old register has no closing day: it is compared by the day it began, within the same year
    (29.12.2026: without this about 340 Teemad of the last year were never compared).
14. **Valdkond is one list of its own** (owner, 29.12.2026: «valdkond has to be separate»; asked before that «why is it
    doubled?»: the AI helper and the title review each had a list that named a Valdkond). `ClassificationSuggestion`,
    one row a Teema, is the question for both: `classification.propose` puts the helper's areas there, as the only
    suggestion, as the same one, or as a second choice (`other_area_keys`), and then the person picks one and the row
    is answered alone. A Teema somebody has already answered about is asked again only when the helper names other
    areas; the earlier answer is kept in the history. «Jah» writes the Valdkond and nothing else.
    What is left of `ValdkondProposal` is asked elsewhere (§15). On the Teema «AI» tab the proposal is still one:
    refusing it there refuses its areas here, and areas answered here are not asked there. Migration `0018` moves what
    already waited; an earlier version reads the rows as they are.
15. **One list, one field: Menetlusliik and Saatja apart** (owner, 29.12.2026: «There are two different fields … there
    should be separate fields»). §14 had asked them in one row, so one «Jah» answered two questions, and a right
    Menetlusliik could not be confirmed beside a wrong sender. The two do not decide each other: the first reading of
    the waiting senders against the Teemad's letters found that the title often names the ministry a letter went to.
    The sender stays on `ValdkondProposal` with an answer of its own (`sender_status`, `sender_decided_by`,
    `sender_decided_at`) and a history of its own (`SuggestionKind.SOURCE`), so each is confirmed, changed, doubted and
    taken back alone. It is asked only while the Teema has no sender, also after the Menetlusliik is answered. A sender
    the title review names on a Teema without a proposed Menetlusliik is not asked here, only on the Statistika page.
    An answer given while they were joined is still taken back whole. Going back to the earlier version is code only.

## Consequences

- Loading the «Vaata üle» marks is a command with `--dry-run`, run separately by the owner's word.
- Answers given many at once are as final in Statistika as single ones; the history says who gave each.
- A news article is filed under its own publication date and notifies nobody, so confirming hundreds of old ones does
  not make their Teemad look active.
- Going back to the version before `NewsMatch`: its two tables stay unread. Deleting a Teema for good still works there,
  because the Teema's row stays as a tombstone, and leaves the suggestion's link to it behind. The page ignores a link
  to a deleted Teema; a suggestion left with no other Teema is not listed.
- Without JavaScript a row can be answered singly; «Muuda» and ticking need it.

## Tests

`tests/test_haldus_waiting.py`, `tests/test_haldus_waiting_news.py`, `tests/test_koda_news_watch.py`,
`tests/test_koda_overview_watch.py`; the route is also in `tests/test_business_write_boundary.py` and
`tests/test_idor_sweep_restricted_world.py`.
