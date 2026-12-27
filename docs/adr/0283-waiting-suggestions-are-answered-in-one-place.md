# 0283 — Waiting suggestions are answered in one place

Date: 2026-12-27 · Status: **Accepted** (owner, 27.12.2026: «Yes it needs to be accessible to all but just in haldus»).
**Additive migration** `ai_helpers/0013`.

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
3. **One class per kind** (`KINDS`): Koja ettepanekud, Valdkond ja menetlusliik, Saatja ja valdkond, Küsimustikud. A
   further kind is one more class. A kind whose helper is switched off is left out. What needs its own page (register
   documents, letters, invitations) is a count with a link.
4. **«Kinnita valitud» takes one page at most, each row answered as suggested and with its own history entry.** The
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

## Consequences

- Loading the «Vaata üle» marks is a command with `--dry-run`, run separately by the owner's word.
- Answers given many at once are as final in Statistika as single ones; the history says who gave each.
- Without JavaScript a row can be answered singly; «Muuda» and ticking need it.

## Tests

`tests/test_haldus_waiting.py`; the route is also in `tests/test_business_write_boundary.py` and
`tests/test_idor_sweep_restricted_world.py`.
