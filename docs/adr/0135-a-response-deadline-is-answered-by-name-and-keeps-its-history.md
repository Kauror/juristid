# 0135 — A response deadline is answered by name and keeps its history

**Status:** accepted
**Date:** 2026-10-04

**`Arvamuse tähtaeg` is a request with a history, and only an answer that names
it ends it.** `Matter.response_deadline` holds the current deadline and nothing
else; every deadline that stops being current is kept in
`MatterResponseDeadline` with what happened to it. A `Koja arvamus` save may
name the deadline it answers, the rounds whose wait it ends and the plan step it
does — and nothing it does not name moves. A `LISA TEEMALE` record may be named
as a `Tööplaan` step's work.

**Four migrations:** `matters/0045` (`Matter.response_requested_at`, nullable;
the `MatterResponseDeadline` table), `matters/0046` (`MatterSaveOnce`),
`workflow/0012` (`MatterPlanStep.fulfilled_by_operation`, with a database
default `''`, and the nullable `fulfilled_by_record`, plus one check that every
existing row satisfies), `audit/0033` (`RESPONSE_DEADLINE_ENDED` on the event
choices, no SQL). Columns and tables are added; the running revision can go on
writing through the swap and after a code-only rollback. **No data migration
and no backfill.**

## Context

The historical replay of 2026-10-04 (findings F-005, F-006, UX-002, UX-005)
found:

* a replaced deadline vanished from every surface but the audit trail;
* an answered deadline read as owed, in the warning colour, in the header and
  the register — even on a closed, enacted file;
* any sent opinion, sent for any earlier request, discharged a later one
  (`work_items._discharge_exists` compared no dates and no requests);
* sending the opinion finished nothing it answered: the step, the round and the
  deadline were each closed by hand, and one was forgotten in two of five cases;
* `Tööplaan` never noticed work recorded from `LISA TEEMALE`, and a closed file
  kept offering its suggestions.

## Decision

### 1. One owner per fact

| fact | owner |
| --- | --- |
| the current deadline | `Matter.response_deadline` |
| when it was recorded as a request | `Matter.response_requested_at` |
| every deadline no longer current, and how it ended | `MatterResponseDeadline` |

A deadline ends with one of `ANSWERED` (naming a sent `Submission`, or with the
person's own explanation — creating no `Submission` and counting in no
statistic), `NOT_ANSWERING`, `SUPERSEDED`, `MOVED`, `CANCELLED`, or `CLOSED`
(left behind by a closed file at reopening). Ending it clears the current field,
or gives it its successor, in the same transaction
(`app/matters/response_deadlines.py`).

### 2. Asked, never inferred

* A date where there is none is a new request, recorded now.
* A different date on an existing deadline asks: **the same request moved**, or
  **a new request** — which ends the old one with an outcome the person chooses
  in the same form. A new request is never an answer to the old one.
* Emptying the field withdraws the deadline, unless an outcome is chosen.
* `Lõpeta tähtaeg` ends it as answered, declined or withdrawn.
* Reopening a closed file carries its deadline forward only when the person
  ticks `Arvamuse tähtaeg … kehtib edasi`; closing answered nothing.

Both doors — the header editor and `Muuda teemat` — ask the same questions from
one partial. A stale tab (the deadline's revision) is refused.

### 3. The legacy reading is kept

A deadline with `response_requested_at IS NULL` — every deadline from before this
release, and every one an importer writes — keeps ADR 0059's reading: any
visible sent opinion or the register's `VÄLJA` discharges it. A deadline recorded
as a request is discharged only by an answer that names it. Nothing is
backfilled: no request time, no answer and no link is invented for an old
deadline.

### 4. Settled is not owed

A deadline on a closed file, or a legacy deadline the old reading discharges, is
drawn without the warning colour and says why («teema suletud», «lõpetatud») in
the header and the register's Kuupäev cell. An ended deadline reads quietly in
the header when none is current, and every ended one is listed in the rail's
`Arvamuse tähtajad`. A linked opinion withdrawn since leaves the answer
«vajab ülevaatamist» — told only to a reader who may see that opinion; nothing
reopens automatically. Since 27.12.2026 the reminder also ends when an opinion
sent on or after the withdrawn one stands as sent: the corrected opinion has gone
out, so nothing is left to look at. A register refresh that moves a deadline recorded as a
request ends it as superseded («Registri värskendus asendas tähtaja») and the
register's date reads as a legacy deadline.

### 5. The opinion finishes what it names

The `Koja arvamus` form offers, all unticked: `Vastab arvamuse küsimisele`
(the current deadline, carrying its revision), `Märgi praegune tegevus tehtuks`
(unchanged, ADR 0126), one `Lõpeta kaasamise tagasiside ootamine` box per open
round, and `Tööplaani samm, mille see täidab`. Everything named is checked under
the Matter's lock before a byte is stored; any refusal refuses the whole save.
A round finished this way gets no invented summary. The history keeps one
«Arvamus välja» row with what it finished under it — read off the explicit
`MatterResponseDeadline.submission` link and the save's own operation id.

A drawn form carries a one-time token (`MatterSaveOnce`): a second press of the
same form is refused rather than recorded as a second opinion.
The nightly `maintenance` step deletes a used token after 90 days (owner's decision,
27.12.2026); no form drawn that long ago is still open.

### 6. The plan learns from recorded work, by name

A `Kaasamine`, a published `Ülevaade / uudis` or a `Koja arvamus` saved from
`LISA TEEMALE` may name one plan step of its kind still ahead (suggested or
planned, not current). That step becomes `COMPLETED` with
`fulfilled_by_operation` / `fulfilled_by_record` — read as «Tehtud salvestatud
tööga», distinguishable from a step started and finished. No `NextAction` is
created to be finished at once; no other action is touched; nothing is matched
by title. The current step is still finished only through its own action.

On a closed file the plan is folded into `Tööplaan teema sulgemise ajal`, with
no `Alusta` and no `Soovitatud järgmisena`; its steps keep their states.

## Not changed

`workflow_one_open_action_per_matter`; a deadline creates no `NextAction`
(ADR 0133 §8); a round's lifecycle (ADR 0132); evidence before `SENT`; the
register importers; `Teema käik` periods (ADR 0131); search.

## Out of scope (recorded, not built)

Relative or EIS-only deadlines; a candidate / not-realised work-win lifecycle;
WAIT/MONITOR steps; repeated procedural phases on the rail; historical event
times for periods, closure and documents.

## Reversibility

Unapplying the four migrations drops the column, the two tables, the two plan
columns and the event choice, losing only history recorded after this release.
Restoring the ungated `_discharge_exists` restores the old discharge reading.

## Amendment, 2026-10-06 — no plan step is named any more (docs/adr/0141)

`Tööplaani samm, mille see täidab` (`taidab_sammu`) is gone from `+ Koja
arvamus`, `+ Kaasamine` and `+ Ülevaade / uudis`, with `fulfils_plan_step_id`
behind it. Naming the deadline and the rounds an opinion answers is unchanged.

## Amendment of 2026-10-07 — a new request from `+ Lisa`

`+ Lisa → Arvamuse tähtaeg` records a **new request** on a Matter whose earlier one is no longer current. It goes through `request_response_deadline`:
- The new deadline gets a fresh `response_requested_at`.
- The earlier request stays in `MatterResponseDeadline`, with its answering opinion. That opinion never answers the new request; the next sent `Koja arvamus` may.

**It never overwrites a current request.** While one is current, the panel names it and sends the person to the header editor, where moved and replaced are told apart. A stale tab is refused by the deadline revision.

**Pre-tracking deadlines.** A deadline from before tracking, which a sent opinion or `VÄLJA` already discharged («lõpetatud» in the header), is not current. It is ended as answered, with a note and no inferred opinion link, before the new request starts.

`KOJA ARVAMUS` in the rail keeps showing the opinion; the new deadline is read in the header and the process surfaces (docs/adr/0142).

## Amendment of 2026-11-29 (r101) — no new or moved deadline on a closed Teema

Audit r99 FUNA-03 (HR-07). `request_response_deadline` and every MCP write already
refused a closed Teema; the header's own door (`change_response_deadline`, used by the
header editor, the inline field and `Muuda teemat`) did not. A request recorded on a shut
file was in no work list and raised no notice, and the default `Ava uuesti` then ended it
«lõppes teema sulgemisega» although it was made after the closure.

- **A person setting or moving the deadline of a closed Teema is refused** with the
  closed-Teema sentence (`CLOSED_MATTER_REFUSAL`): reopen first. An unchanged value is
  still accepted, so `Muuda teemat` saving other corrections is unaffected.
- **Ending the deadline the file closed with stays a correction** (`deadline=None` with an
  outcome), and the synchronisation (`provenance`) and the importers (no actor) record
  what their source says, as before.
- **The closed header draws the date without an editor** and offers no
  `+ Arvamuse tähtaeg`.

No migration, no data change. Whether the other header corrections on a closed Teema
should be refused too (MCP refuses all of them; the page allows them) is left to the
owner.

## Amendment of 2026-12-28 — the rail's card says what is ahead, not what ended

KO, on a Teema whose card read «11.12.2026 · vastatud · 12 p hiljem» with the opinion and
the Lovable note under it: «this does not have to say anything about sent stuff only
future». This replaces §4's «every ended one is listed in the rail's `Arvamuse tähtajad`».

- **The card shows the current deadline while it is still owed**, unless `KOJA ARVAMUS`
  just above already states it, which it does until an opinion is sent or filed: one day is
  said once, and always on one of the two. An overdue deadline nobody answered is still owed and stays. A settled one
  (closed Teema, or «lõpetatud» under §3) does not: the card reads the header's own
  `selectors.response_deadline_of`. «· praegune» is gone, with nothing left to tell it
  apart from.
- **No ended deadline is listed**, nor the opinion or note under it. The one exception is an
  answer that needs review (§4, «vajab ülevaatamist»): that is unfinished work.
- **With nothing to say there is no card.** A hidden, empty element keeps its id, so a save
  that redraws only a part of the page can take the card away or bring it back.
- **Ending or changing the deadline from the header on `Dokumendid`, `Registritest` or
  «AI»** now redraws `KOJA ARVAMUS` and this card too; it redrew the header alone, which
  would have left an ended deadline standing as open beside it.

The history is untouched: `MatterResponseDeadline`, `ended_deadlines`, the header's line for
the last ended deadline, work lists and statistics read what they did. An answered deadline
is read on its opinion's row in `Teema käik`; every ending, with its day and outcome, in
`Kõik muudatused`. **No longer readable on any page:** the person's own words on an ending
(`MatterResponseDeadline.note`), and, once a later deadline has taken the header's place,
how many days late an answer went and whether an answer without a document was written or
oral. They stay stored and in the data export.

No migration, no data change.
