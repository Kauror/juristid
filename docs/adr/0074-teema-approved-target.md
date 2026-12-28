# 0074 — The Teema detail page is the approved target

**Status:** accepted
**Date:** 2026-09-11
**Amended:** 2026-09-12 — §12.1, §12.2 and §12.3 replace §12's process-strip
source clauses. The strip is a sparse major-process projection, not a
chronological digest of every dated fact.
**Amended again:** 2026-09-12 — §12.4 narrows that amendment. The strip carries
two canonical *known future* milestones as well as the historical ones:
`Matter.response_deadline` as `Arvamuse tähtaeg`, and a canonical
`MatterEffectiveDate` as `Jõustumine`. The five sources are
`Alustatud`, `Koja arvamus`, `Arvamuse tähtaeg`, `Jõustumine`, `Lõpetatud`.
A generic `MatterImportantDate` and a `NextAction` remain excluded. Nothing else
in this ADR is affected.

**Amended a third time:** 2026-09-12 — §12.2's sentence «a future milestone is
drawn with the same dot, the same weight and the same date line as a past one»
is superseded by §12.5 below. Milestone membership, sources, ordering, labels
and dates are **unchanged**; only the drawing of them is. §9's «`+ Kaasamine`
asks three things» is likewise narrowed by §9.1: it asks those three, and two
optional provider pointers beside them.

**Supersedes the presentation clauses** of ADR 0027 (engagement vocabulary
constraints), ADR 0031 (`Kaasamine` is not in the composer), ADR 0043 (the
composer is collapsed by default), ADR 0065 (structured facts are added from a
standing panel on the Matter) and the 2026-09 Matter-page refinement
(PR #161). Every domain decision in those ADRs that is not a statement about
this page stands unchanged, and each is named below with what replaced it.

## Context

The 2026-09 refinement rebuilt this page against a specification that had by then
been superseded. The result was a coherent page — three zones, one left edge, one
label style — that was not the approved design. This ADR records the approved
design and the decisions taken to implement it.

The authority for this round is a design handoff, and it is unusually complete:

| File | Role |
|---|---|
| `TEEMA_TARGET.html` | The approved prototype, exported verbatim. Authoritative for DOM, copy, classes and states. |
| `TEEMA_TARGET_SPEC.md` | Authoritative for intent and behaviour. |
| `TEEMA_TARGET_{1440,1024,420}.png` | Visual verification of the same HTML. |

Where that handoff and this repository disagreed about **presentation**, the
handoff won. Where they disagreed about **domain, authorization or evidence**,
the repository won and the handoff was implemented within it. Two clauses of the
handoff were themselves overruled, and both are recorded below.

## Decision

### 1. Three zones, and nothing between them

    MATTER HEADER
    ├── JÄRGMISEKS          always visible
    ├── COMPOSER            open by default
    ├── AJAJOON
    │   ├── process strip   horizontal, derived
    │   └── chronology      two row kinds
    └── RAIL                four blocks

There is no standing facts panel between the composer and `Ajajoon`, no
standalone `Kaasamine` section, no `Jõustumine` section, no `Töövõit` section and
no `Olulised tähtajad` section. Those facts are entered through the composer and
read through the strip and the chronology.

### 2. `Saabus` is header metadata; `Tähtaeg` means `Arvamuse tähtaeg`

`Saabus` moves from the `Teema andmed` rail into the metaline at position 4,
immediately before `Tähtaeg`. Arrival and response deadline are read as a pair:
together they say how much time is left. Moved, not rebuilt — the same
`update_field` endpoint, the same field name, the same audit row.

The header's `Tähtaeg` is `Matter.response_deadline` and nothing else.
`selectors.active_deadline` — nearest future dated fact, else nearest past, over
the response deadline *and* every watched `MatterImportantDate` — still answers
the broader question for the work lists that want it, and is the wrong answer
here: beside `Saabus`, under an editor headed `Arvamuse tähtaeg`, a Riigikogu
reading in three weeks reads as a day Koda owes an opinion on.
`selectors.response_deadline_of` is the new, narrower reader.

### 3. The composer is open by default

`<details class="composer uxcomp" open>` on every initial GET for a writable
active Matter — not only after a refusal, not only after clicking the row.

This reverses ADR 0043. That decision was reasonable on its own terms: a Matter
is read far more often than written to, and an eight-line form standing open
pushed the file's content below the fold. What the target does instead is make
the form short enough to live open — a 60 px body, a one-row next step, and
everything else a chip. Recording what happened is the reason this product
exists, and it must not begin with a click.

Authorization and Matter state still decide whether a composer is rendered at
all. A reader gets none; a closed Matter gets none.

### 4. `MatterEngagement.title` answers `Keda kaasati`

One column, one meaning — the human-readable line that identifies this
engagement — and the question printed above it is the surface's to choose. A
title recorded through the old five-field form said what the outreach was; an
answer recorded through `+ Kaasamine` says who it reached. Both are that line.

A second `audience` column would have left every historical row with an empty new
field and every new row with an empty old one, and the chronology would then have
to choose which of the two to print.

### 5. `Vastuseid` is a real nullable column

`MatterEngagement.response_count`, `PositiveIntegerField(null=True)`. Faking it
with note text, title text or browser-only state would have been a number that
disappears on the next render.

**NULL, never 0, and no backfill.** «Nobody answered» and «nobody counted» are
different facts about a consultation, and a column that cannot tell them apart
reports the second as the first.

Nothing is derived from it: no response *rate*, no contacted count. This model is
a pointer to outreach that happened elsewhere, and a percentage computed from one
of its two halves would be a statistic about a denominator nobody stored.

### 6. The composer stops classifying what it takes

`Roll`, `Sissekande liik`, `Asutus` and `Toimus` are gone from the form, not
hidden on it — the same rule the retired next-step precision group follows, so a
crafted POST cannot reach a control the page does not have. A file dropped on the
composer is ordinary evidence on an ordinary work entry, recorded now.
`compose_update` still takes every one of those as a parameter and the archive
importer still supplies them.

`+ Manus` is gone as a disclosure. The file affordance is always visible at the
right end of the `Millal?` row.

### 7. `+ Jõustumine` is a composer panel

A composer door onto the existing `MatterEffectiveDate`, through
`add_effective_date`. Not an `Entry` pretending to be a commencement, and not a
second commencement model. Stored at `EXACT` precision because the panel asks for
a day; the approximate and general-order kinds the domain also carries are
unchanged on the rows that hold them.

The chip is rendered unconditionally. It used to appear only on a Matter that had
no commencement yet, because the second one was added from the standing facts
section — and that section is gone.

### 8. `+ Töövõit` is a composer panel, and does not require closing the file

Through `add_confirmed_work_victory`, the manual door that already existed. A win
is recorded when it happens, which is usually while the file is still open. The
record is created without a `period_date`: that column is a *reporting* period,
and borrowing today's date for it because the panel happened to be open would
file a win into a reporting year nobody chose.

### 9. `+ Kaasamine` is a composer panel — and `MEETING` is a real kind

This reverses ADR 0031's «one entry point, and it is the standalone section».
That decision was sound while the section existed: two controls for one act is
how one consultation gets recorded twice. The section is gone, so this is the one
entry point rather than the second one.

`EngagementKind.MEETING` is added, reversing the constraint ADR 0027 recorded.
The old reasoning — a meeting is authored chronology and `Entry` already records
it, so a second home would guarantee two records that disagree — held while
`Kaasamine` was filled in separately from the composer. The target folds both
into one save: one `Salvesta` writes the note *and* whichever engagement was
chosen, in one transaction.

The composer offers three kinds — `Küsitlus`, `Koosolek`, `Kirjade voor`.
`WEB_CALL` and `OTHER` remain valid stored values with no chip. A vocabulary the
write surface has stopped offering is not a vocabulary the database has stopped
accepting.

#### 9.1 And two optional provider pointers (amended 2026-09-12)

`Liik`, `Keda kaasati`, `Vastuseid` — and, beneath them, `Smaily link` and
`Alchemer link`. Both optional, both external, both inert.

The reason is the one thing a single `MatterEngagement.url` cannot express: one
consultation round routinely has a mailing *and* a questionnaire, so somebody had
to drop one of the two addresses or keep it in a note nobody can click. The
generic `url` is unchanged and means what it always meant; these sit beside it.
See ADR 0027, amended, for why two vendor-named columns are the smaller wrong
than a lost address.

Neither makes a `Kaasamine` valid on its own — `Keda kaasati` is still what
identifies the record — but a typed link **does** count as attempted work, so a
panel holding an address and no audience is refused with a message rather than
silently discarded. The larger «Alustasin arvamuste küsimist» / «Arvamused
saabusid» redesign is still a separate round and is still not begun.

The engagement's date is today, in Europe/Tallinn. The target deliberately does
not ask for one, and the application's convention for «this happened as part of
the work I am writing down now» is the clock `add_entry` stamps with.

### 10. Closing a Matter is not a claim that an opinion was sent

`+ Lõpeta teema` asks two questions: `Kuidas lõppes` and an optional `Lõppsõna`.

The section asked six. The four that went are not a simplification but a
correction of what closing *means*. Koda closes files it never wrote to anybody
about; it sends opinions on files that stay open for another year. Requiring the
sent PDF in order to finish a file made the commonest closure impossible to
record honestly, and made the rarer one — closing *because* the opinion went out
— look like the only shape a closure has.

**No canonical rule moved.** A `SENT` Submission still needs its exact final
evidence and still goes through `mark_submission_sent`. A `Töövõit` is still a
confirmed `MatterWorkVictory`, now recordable without closing anything. A
commencement is still a `MatterEffectiveDate`, now recordable the same way.
`_apply_closure` still accepts `final_opinion`, `work_victory` and
`effective_date`; the composer form no longer sends them, and
`tests/test_teema_closing_flow.py` proves every one of those invariants through
the service instead.

`Jõustus` / `Menetlus lõppes` / `Loobuti` are three chips over the existing
`Disposition` vocabulary — `COMPLETED`, `INITIATIVE_WITHDRAWN`,
`MONITORING_STOPPED`. Nothing was added to it and nothing retired from it.

**Amended on 2026-09-30 by docs/adr/0121 §8–§9:** a fourth chip, `Muu`, is the
stored `OTHER`; and an optional, unticked `Märgi töövõiduks` records the
ordinary `Töövõit` through `add_matter_work_victory` in the closure's own
transaction. Closing still infers nothing: without the tick no win is recorded.

### 11. `Täpsus` is three chips over one date box

`Täpne päev` / `Kuu` / `Kvartal`, and `_period_anchor` derives the year, month,
quarter and half from the day that was picked. `bounds_for` still normalises, so
a quarter entered here and a quarter entered on `Olulised tähtajad` produce the
same stored anchor. `HALF_YEAR` and `YEAR` remain stored precisions that read
correctly on the records carrying them; they are not worth a chip on a panel
whose point is that it fits on one row.

### 12. The process strip is derived, never stored

`app/matters/process_timeline.py`. There is no `ProcessTimeline` table and no
`Milestone` model: every column is read off a canonical record that exists for
its own reasons.

Only milestones that exist are drawn. `Loodud · Küsitlus · Arvamus välja ·
Valitsuses · I lugemine · Jõustub` is what the design's demonstration Matter
happened to hold, not a six-stage rail every file is measured against.

#### 12.1 The strip is a sparse major-process projection (amended 2026-09-12)

**The six-source clause above is superseded.** As first written, this section
drew a column from the Matter's creation, every `MatterEngagement`, every sent
`Submission`, the current `StageVocabulary`, every `MatterImportantDate` and
every `MatterEffectiveDate` — a chronological digest of every dated fact on the
file. That made the strip a second, shorter copy of the chronology with the
header's `Hetkeseis` pinned in the middle of it, and it produced sentences the
record does not support: a closed Matter whose last recorded stage was
`Riigikogus` read `Riigikogus · praegu`.

The strip is a **sparse procedural story**: only major business milestones. It
may derive a milestone from exactly five sources — three named here, and two
added by §12.4, which is where the current table lives.

| Milestone | Source | Rule |
|---|---|---|
| `Alustatud` | `Matter.created_at` | `MatterOrigin.NATIVE` only |
| `Koja arvamus` | a SENT `Submission` with a `sent_at` | one column per genuine send |
| `Lõpetatud` | `Matter.is_open` and `Matter.closed_at` | current state, never a historical event |

Reserved for later rounds, and **not** drawn today: `Arvamuste kogumine` and
`Pöördumine`. Both are real procedural acts and neither has a canonical source
the model can yet identify, so drawing them now would mean guessing — and a
guessed milestone is indistinguishable, on the page, from a recorded one.

Four clauses carry the reasoning:

* **`Hetkeseis` belongs in the header.** `Matter.stage` is where the file
  stands *now*. It is stated once, in the metaline, and no stage is
  whitelisted onto the strip — not `Idee`, not `Riigikogus`, not any other. No
  `StageVocabulary` row or schema changes; the strip simply stops reading it.
* **Important dates belong in the facts and the history.**
  `MatterImportantDate` stays canonical and stays visible in its own fact
  section, in the chronology once it has passed, and on every work surface
  under the existing rules. It draws no column, in either direction. With it
  goes the strip's whole future *grammar* — the `todo` state, the sixty-day
  horizon and the `N p` countdown; the countdown itself is untouched everywhere
  it still has a source. **`MatterEffectiveDate` was excluded by this clause
  and §12.4 puts it back**, as `Jõustumine`, with the grammar still gone: a
  known future commencement is drawn as a plain dated column, not as a muted
  one with a day count.
* **A generic `Kaasamine` is not automatically a process milestone.** A
  `MatterEngagement` is a canonical record, a chronology row and detail
  information. `Küsitlus`, `Koosolek`, `Kirjade voor`, a historical `WEB_CALL`
  and `OTHER` are not evidence of an identifiable consultation round, and
  treating every one of them as `Arvamuste kogumine` would assert a procedural
  act nobody recorded.
* **An imported `Saabus` is not `Alustatud`.** `received_date` is the day Koda
  received something; `Alustatud` is the day the work started. `created_at` on
  an imported row is the moment the importer wrote it. `Matter` holds no
  business-start date besides those, so an imported Matter — `LEGACY_IMPORT`,
  `LEGACY_ONENOTE`, `PROMOTED_LEGACY`, `OTHER` — gets no `Alustatud` at all.
  Honest absence over a fabricated milestone standing leftmost on the page.

`Lõpetatud` is the name of the step and stays the name of the step. The
`Disposition` — `Menetlus lõppes`, `Jõustus`, `Loobuti` — is *why* it ended, it
is secondary information, and it reads as the column's `title` rather than
replacing the label. Closure is read off the Matter's current state and never
by finding a `MATTER_CLOSED` event: a reopened Matter keeps that event forever,
and a strip that went looking for one would show a currently-open file as
finished.

**`MatterWorkVictory` remains excluded**, as it always has been: a win is a
chronology milestone, not a stage of the proceeding.

#### 12.2 No milestone is ever the current one

No column on the strip is marked as the one the Matter is standing on, so the
`praegu` suffix is gone and no domain state says `current`. The rail still has
a visible end because `:last-child` draws no connector — a statement about the
rail, not a claim about the Matter. `is-current` and `is-todo` go with the
sources that produced them; the dot size, typography and connector geometry are
untouched. This is a semantic simplification, not a visual redesign.

The `is-todo` half of that is load-bearing after §12.4. A future milestone is
drawn with the same dot, the same weight and the same date line as a past one:
muting it would make the destination the file is heading for the least legible
thing on the rail, and the strip's claim about a future column is only that the
date is recorded, which is as true of the deadline as of the closure.

> **Superseded 2026-09-12 by §12.5.** The first sentence of this paragraph no
> longer holds: a future milestone *is* muted. The rest of §12.2 stands — no
> column is marked as the one the Matter is standing on, `is-current` and
> `is-todo` remain retired, and `praegu` is still gone.

#### 12.3 Unchanged

`Loodud` is drawn for a Matter this system created and **not** for an imported
one — the rule survives the rename to `Alustatud`, and it survives §12.4
untouched: an imported Matter still gets no `Alustatud` from the moment the
importer wrote its row. What §12.4 changes is that such a Matter is no longer
guaranteed an empty strip. Its `response_deadline` and its commencements are
dates the *source* recorded rather than artefacts of a migration, so an imported
file may now read `Arvamuse tähtaeg` or `Jõustumine` with no `Alustatud` to
their left. That is the honest shape of an imported record and not a gap to be
filled.

The chronology is not touched by this amendment: it may still show stage changes,
important dates, effective dates, `Töövõit`, engagements, submissions, closure
and the associated files exactly as it does today, and it keeps its own wording
`Arvamus välja` for a send — that sentence is about an event, where the strip's
column names the thing itself. The same holds of `Jõustub`/`Jõustus`, which the
chronology keeps and the strip does not: a chronology row has a tense and a
strip column is a name.

#### 12.4 A known beginning and a known destination (amended 2026-09-12)

**§12.1's "historical only" rule is narrowed, not reversed.** A Matter created
this morning with an answer due on 20.09.2026 drew one dot. The file's first
phase already had a recorded destination and the strip withheld it, which made
the sparsest possible strip also the least informative thing on the page. The
correction is two canonical sources, not a return to the six:

| Milestone | Source | Rule |
|---|---|---|
| `Alustatud` | `Matter.created_at` | `MatterOrigin.NATIVE` only |
| `Koja arvamus` | a SENT `Submission` with a `sent_at` | one column per genuine send |
| `Arvamuse tähtaeg` | `Matter.response_deadline` | one Matter-level column when the field is set |
| `Jõustumine` | a `MatterEffectiveDate` that is `ACTIVE` and has a `date_value` | one column per record |
| `Lõpetatud` | `Matter.is_open` and `Matter.closed_at` | current state, never a historical event |

So a new Matter reads `Alustatud · Arvamuse tähtaeg 20.09.2026`, and a
long-running one can read `Alustatud · Arvamuse tähtaeg · Koja arvamus ·
Jõustumine`.

**A future column is not a claim that something happened.** The strip now holds
two kinds of truthful information — acts that have been performed, and canonical
dated points the file is known to be heading for. Both are read off a record
that exists; neither is a prediction. What a future column says is *this is the
next dated point in the process*, and the grammar says it by saying nothing
extra: no `praegu`, no `N p`, no muted state, no redesign (§12.2).

**`Arvamuse tähtaeg` is formal, and it is not `Järgmiseks`.** It comes from
`Matter.response_deadline`, which is a date somebody outside Koda set for the
answer, and it takes that field's own `verbose_name` as its label. A lawyer's
`NextAction.target_date` is a self-set work plan; it is `Plaanis` on the
surfaces that show a plan and it draws **no** process-strip column. Carrying a
date is not what makes a fact a procedural milestone — whose date it is, is. The
strip and the `Järgmiseks` wording are independent decisions on independent
sources and neither depends on the other landing.

**A passed deadline keeps its place.** It is drawn whether it is ahead of us or
behind us, at its own chronological position either way. A deadline that has
gone by was a real point in this file's course; dropping it on the day after
would rewrite the story, and pinning it to one end would misdate it.

**`Jõustumine` does not replace `Arvamuse tähtaeg`.** When a commencement date
becomes known the rightmost column naturally becomes `Jõustumine`, because its
date is later — not because the deadline was erased. Both were real.

**No primary commencement is invented.** `MatterEffectiveDate` is several per
Matter *by design*: one law commences in stages, and nothing in the domain
elects one of them — there is no `is_primary`, no flag and no selection rule to
follow. So each genuine record draws its own column at its own date, «mis
jõustub» reads as that column's `title`, and the strip stays sparse by the
narrowness of its five sources rather than by collapsing a table that means what
it says. `KNOWN_DATE` is the only kind a constraint lets carry a date, so
`date_value is not None` is the kind test; `CANCELLED` and `SUPERSEDED` records
keep their fact section and their chronology row and draw nothing, because two
contradicting commencement dates on one rail is not a sparser strip, it is a
wrong one.

**Ordering is by date, with the proceeding as the tie-break.** Milestones sort
on their own date. Two recorded on the same day fall back to a fixed place in
the procedure — `Alustatud`, `Koja arvamus`, `Arvamuse tähtaeg`, `Jõustumine`,
`Lõpetatud` — so that an opinion sent *on* the deadline day reads as sent by it,
and so that two renders of one unchanged Matter cannot disagree. Two of the same
kind on one day keep their source's own deterministic order: sent opinions are
read `(sent_at, pk)` rather than on the model's default `-sent_at, -created_at`,
which would have handed a same-day pair to the stable sort in reverse.

**Closing discharges nothing.** A Matter closed before its response deadline
still shows that deadline, which places it to the right of `Lõpetatud`. The date
was set and was never withdrawn; deciding here that a closure cancels an
external deadline would invent a discharge rule the domain has not recorded.
That is a separate product seam, and this clause records the scenario rather
than working around it.

#### 12.5 Reached, today and ahead (amended 2026-09-12)

**§12.2's «same dot, same weight» is superseded. Nothing else is.**

The reasoning for drawing a future column exactly like a past one was that
muting the destination would make it the least legible thing on the rail. In use
it cost more than it saved. A Matter created on 12.09, with an answer due on
30.09 and a commencement on 29.10, drew three identical filled dots joined by a
solid accent line — which reads as a file that has already been through all
three. The strip's own sparseness made it worse: there is nothing else on it to
correct the impression.

So the strip now says *where we are* by drawing, and it still says nothing extra
in words:

| state | test against the application's own today | drawn as |
|---|---|---|
| reached | `sort_on < today` | accent dot, accent rail behind it |
| today | `sort_on == today` | accent dot, ringed with `--accent-glow` |
| ahead | `sort_on > today` | muted dot, muted rail, quieter label |

**Narrowed on 2026-09-30 by docs/adr/0123 for a column recorded as a month, a
quarter or a year:** it is reached once its period has ended and is never
today, and a commencement sits at its period's last day. One function,
`process_timeline.dated_state`, reads every column and every step added to the
rail; a day reads exactly as in this table.

**The connector carries today's position.** Each segment of rail is a two-colour
gradient with one hard stop at `--tl-reach` — the fraction of *that segment's*
calendar days that have gone. The columns are evenly spaced rather than
time-scaled, so the rail is a proportion and not a scale; within one segment the
fraction is real days, which is the only honest thing a fixed-width column can
say about the time inside it. Two milestones on one day take the
whole-segment answer and never a division, because a `NaN` would reach the
stylesheet as an unparseable gradient stop and silently take the rail's colour
with it.

**This is presentation, and the word is load-bearing.** `state` and `reach` are
computed from the already-built, already-scoped step list, after it is sorted.
No milestone changes source, membership, order, label or date because of them,
and the AUTH-003 oracle of §13 covers them by construction: a restricted child a
reader may not see cannot move a state, a fill, or a byte of the strip.

**And it is not the retired grammar coming back.** §12.1 removed a *domain*
grammar — a step the file was standing on, a sixty-day horizon, an `N p`
countdown, `is-current`, `is-todo`, `praegu` — all read off sources the strip no
longer has. These three states are read off the calendar alone, nothing is named
as the current step, and every visible word on the strip is byte-for-byte what
it was.

**Colour is not the only signal.** A column dated today carries
`aria-current="date"`; one still ahead carries a visually hidden «Tulevikus».
A strip that distinguished reached from ahead by colour alone would read as
identical milestones to a screen reader, which is the same defect for the
readers least able to work around it.

**The mobile contract is unchanged.** The fill is the step's own `::before`, so
it moves with the column when the rail scrolls at narrow widths. No new grid
column, no viewport-relative geometry, and the 420px scroller behaves exactly as
§H requires.

**The response-deadline discharge question is untouched.** A Matter closed
before its deadline still shows that deadline to the right of `Lõpetatud`
(§12.4). What this amendment does is make it visibly *ahead*, which is what it
is; whether a closure should discharge it remains a separate product seam.

### 13. The strip and the chronology are scoped before they are derived

The strip reads two child tables through a scope: sent opinions through their
own `visible_to`, and commencements through the page's single
`matter_intelligence`, which is built once and handed to the strip and the
chronology alike (§12.1, §12.4). `Matter.response_deadline` is a column on the
Matter the reader has already been proven to hold, so it carries no scope of
its own.

Every source is read through its own `visible_to`, and `matter_intelligence` is
built once and passed to both. A restricted child must not change milestone
presence, connector count, spacing, ordering, current/future classification,
labels, dates, the row count or the `{n} kirjet` count. Deriving first and hiding
afterwards would leave exactly those observable traces (AUTH-003).

The test for it is the strong oracle: the page for an unauthorized reader, before
a RESTRICTED child is added and after, byte-for-byte identical with the rotating
CSRF token masked.

### 14. The chronology has two row kinds and no third

A 12 px accent dot for a milestone, a 6 px muted dot for a work entry. The folded
system run — «tegevusi 3 — näita ▸» — is retired: it was a third row style for
events that are now either milestones in their own right (`Teema loodud`,
`Hetkeseis: …`, `Arvamus välja`) or ordinary work. `collapse_system_runs` and
`latest_authored` remain as tested projection helpers; the Teema page stopped
calling them.

**Superseded on 2026-09-27 for which rows draw the 12 px accent dot — see the
amendment at the end of this document.** The dot now follows
`TimelineItem.is_primary`, the same decision as the headline weight: the three
outcomes Koda put out draw it, and every other row — milestones included — draws
the 6 px muted one.

**Amended again on 2026-09-27 for how much of a row is shown — see the
accordion amendment at the end of this document.** Every row now arrives closed
as its one line — the headline and the date, or the author and the time — and
its detail and controls are behind a toggle; one row is open at a time. The two
kinds, and what makes a row one or the other, are unchanged.

Milestone events take a row of their own even when they share a composer
operation with an entry. A save that wrote a note *and* changed the stage did two
separable things to the record.

`lisas olulise tähtaja` and `lisas kaasamise` left `_CLAUSES`. They were clauses
precisely because those facts had standing sections showing them; now that the
canonical records are projected into the chronology, the clause is the duplicate.

### 15. Structured facts are projected, never duplicated

`projected_milestones` reads `MatterWorkVictory`, `MatterImportantDate`,
`MatterEffectiveDate` and `MatterEngagement` and renders each as one row. No
`ChangeEvent` is written and none is read to do it: the canonical record already
carries the date, the wording and the visibility.

Only what has happened. A deadline in October is where the file is going, which
is the strip's question; the chronology answers what has already occurred.

This supersedes ADR 0065's presentation clause — structured facts were kept out
of the professional timeline because each had a standing section showing it. The
sections are gone, so the reasoning is gone with them: a fact nobody can see
anywhere is not a quieter chronology, it is a lost record.

### 16. The `Ajajoon` head is the label and the count

`AJAJOON` and `{n} kirjet`. The preview quote, the duplicated current step and
the `Kõik · Sissekanded · Sündmused` filter row are all gone from it. The
`?ajajoon=` query and `timeline_page` still honour the filter, so an existing
link still works.

### 17. The rail is four blocks

`TEEMA ANDMED` (`Teemaviide`, `Menetlusliik`, `Kellelt`, `Kellele`), `KOJA
ARVAMUS`, `SEOTUD MATERJALID`, `MÄRKMED`.

`Saabus` moved to the header. `Muu valdkond`, `Andmeklass` and `Märgi
testandmeteks` are retired **from this page only** — the columns, the values, the
endpoints and the audit rows are untouched, and `Muuda teemat` still edits what
it edited. The `TEST` badge still appears beside the title: what left a reading
surface is the ability to *change* what a record is.

The special-state rows — `Kirje liik`, `Suletud`, `Põhjus`, `Sulges` — and the
`Seotud` block (successor, predecessor, collaborators) render only when true, so
the normal Matter the target demonstrates carries exactly four blocks. They are
preserved for the same reason `matter_banner` is: they are required only in a
state the target does not show, not presentation the target supersedes.

`Õigusakt` is deliberately **not** added to this rail. The target does not place
it, and a later explicit design can decide where it belongs.

### 18. `Märkmed` autosaves and says so

No save button and no standing caption. The hint — `Salvestatud HH:mm` — is its
own swap target, so the textarea somebody is typing into is never replaced, and
because htmx swaps on 2xx alone a refused save leaves the previous time in place
rather than claiming one that did not happen. It renders nothing at all until
there is something true to say.

`save_note` answers 200 with that fragment instead of 204 and silence. A box that
saves silently and has no button is a box a person cannot tell has saved. The
note is still private, still one row per author, and still writes no
`ChangeEvent`.

### 19. The 420 px drop-zone overlap is fixed, not reproduced

`TEEMA_TARGET_420.png` shows `.cx-drop--corner` still absolutely positioned and
landing on top of the quick-date chips. `TEEMA_TARGET_SPEC.md` §H names this a
prototype defect. Below the 720 px breakpoint the drop area leaves the corner and
becomes a normal-flow full-width row directly under the chips. **Here the spec
overrules the screenshot.**

### 20. `Lükka edasi` leaves the Järgmiseks row

The target's row is the label, the text, the date, `✓ Tehtud` and `Muuda`. A
second disclosure holding four POST buttons and a date box does not belong in the
one row on the page that has to be readable at a glance. `matters:defer_action`,
`defer_choices` and `defer_base` are untouched and still reached from a work row
elsewhere.

**Superseded on 2026-09-26 for where deferring and reviewing are reached — see
the amendment at the end of this document.**

### 21. `Seotud materjalid` is one `Lisa` disclosure

The search and the suggestions were two controls that did not know about each
other. They are now one affordance holding the search and then the suggestions,
which is also the order somebody uses them in. The suggestions are still computed
only on the request that opens it, and the deterministic ranking and the
authorization behind them (ADR 0062) are untouched.

### 22. The stale prototype shell is **not** adopted

The export carries a `Tähtajad` navigation item, an old footer build string and
`Stage 2!`. Current main retired the separate `Tähtajad` destination (ADR 0071),
and the shell, the navigation and the release identity are not this design's to
change. The target governs the Matter header, the content column, the composer,
the strip, the chronology and the rail.

### 23. The approved target *is* the visual baseline, and a missing one fails

Eleven baselines were deleted when this page was rebuilt, because every one of
them photographed the superseded design. That was right while the new page was
being built and wrong as a merged state: `compare()` skipped a scenario whose
baseline was absent, so the visual job reported ten Teema scenarios green for a
page nothing was comparing.

So the candidates this branch's own CI produced are reviewed against
`TEEMA_TARGET_1440.png` and committed, and **a missing baseline is now a
failure**. The first run of a genuinely new scenario is therefore red by design:
it writes its candidate into the `test-report-visual` upload, somebody looks at
it, and it is committed on the next push. One round, in exchange for the
property that a green visual job means every scenario in it actually compared.

Three of the deleted eleven do not come back. `kaasamine-tyhi`,
`kaasamine-kirjed` and `kaasamine-lisa` clipped `#kaasamine`, and §9 retired that
section: a clipped baseline of an element the page does not render can only ever
skip. What they covered is covered — recording a consultation is the composer
panel `teema-koostaja` photographs, reading one is a chronology row inside
`teema-ulevaade`, and the behaviour is `e2e/test_engagement.py`'s. Two new ones
take their place, for the two surfaces this design adds: `teema-kaik` clips the
derived `.tl-strip` (§12) and `teema-ajajoon` clips the two-kind chronology
(§14).

**§19 gets a test rather than a baseline.** The corrected 420 px drop area is the
one place the implementation is deliberately unlike its own reference
screenshot, so there is no approved picture to compare against — only a rule, and
a rule is asserted:
`test_at_420_the_drop_area_leaves_the_corner_and_at_1440_it_keeps_it` measures
both halves, because a narrow-width rule at the wrong specificity takes the
desktop corner with it.

## Consequences

* One additive migration, `matters/0017`: `EngagementKind.MEETING`,
  `MatterEngagement.response_count`, and the CHECK constraint dropped and
  recreated to accept the widened vocabulary. No business-data migration, no
  backfill, no production migration.
* The intelligence fragment routes (`#teema-faktid`) and the engagement
  add/update routes remain, with their services, their authorization and their
  tests. They are no longer linked from the Teema page. A later round should give
  *correcting* a structured fact a surface; the target does not place one, and
  deleting the only path to a correction would be a functional regression.
* `INDEX_VERSION` is not bumped and no corpus rebuild is run. Adding a nullable
  column that nothing derives from does not change what search knows.
* `devtools/matter-refinement/` is renamed to `devtools/teema-target/` and its
  render guard rewritten against the approved target: it declared the old
  page approved, and leaving it in the repository would leave the repository
  asserting two different targets.

## Alternatives considered

**Keep the composer collapsed and open it from the row.** Rejected: it is the
decision the target explicitly reverses, and the row-click affordance is
*additional* to open-by-default in the handoff, not a substitute for it.

**Add an `audience` column beside `title`.** Rejected: see §4. It would have
split one concept across two columns by the date the row was written.

**Give the strip its own table.** Rejected: see §12. A second place for facts the
domain already holds is a second place for them to disagree.

**Write `ChangeEvent` rows for the structured facts so the existing timeline
renders them.** Rejected: duplicate business data, and an audit trail is worth
exactly as much as its worst entry.

**Keep the six-question closure and add the two-question one beside it.**
Rejected: two ways to close a file is how two people record the same closure
differently. The four retired questions have surfaces of their own —
`+ Töövõit`, `+ Jõustumine`, and Dokumendid for the sent opinion.

---

## Amendment, 2026-09-26 — no work row reaches `Lükka edasi`; the review is back beside the step

- Status: accepted, amending the last sentence of §20.
- Scope: engineering audit ENG-021. Where a waiting step's review is reached.
  §20's decision — `Lükka edasi` leaves the `Järgmiseks` row — stands.

### What was decided before

§20 took `Lükka edasi` off the row and said `matters:defer_action` was «still
reached from a work row elsewhere».

### Why it is superseded

It was not. No template posted to `defer_action` or `review_action` after this
decision shipped; Minu asjad's «Vaatasin üle…» landed on a zone offering only
`Muuda` and completion, and `Muuda` re-classified a waiting step as a late plan
(ENG-021, reproduced on `9df0da63`).

### What is decided now

The review half of what `Lükka edasi` did for a `WAIT` or `MONITOR` is reachable
again as `Vaatasin üle`, beside the step in `PRAEGUNE TEGEVUS` — ADR 0075, its
amendment of 2026-09-26. Deferring a plan by a day or a week has no control on
any page; a plan's date is changed through `Muuda`. `defer_action`,
`defer_choices` and `defer_base` remain as unreachable compatibility code.

### What this amendment does not change

The `Järgmiseks` row's contents, the approved target, every service, and every
stored row.

---

## Amendment, 2026-09-27 — one prominence hierarchy: the dot follows `is_primary`

- Status: accepted, amending the first sentence of §14.
- Scope: which rows of `Teema käik` draw the 12 px accent dot. §14's decision —
  two row kinds and no third — stands.

### What was decided before

§14: «A 12 px accent dot for a milestone, a 6 px muted dot for a work entry.»
The template read the dot off `TimelineItem.is_milestone`. On 2026-09-27 the
owner's Teema page cleanup added a second rule for the same rows: only the three
outcomes Koda itself put out — a sent `Koja arvamus` («Arvamus välja»), a
*published* `Ülevaade / uudis`, the closure — keep the semibold headline, and
every other row is set in the regular weight (`TimelineItem.is_primary`).

### Why it is superseded

Two rules drew one hierarchy. «Märge», «Meile saadetud tagasiside», «Teiste
arvamus» and «Teema loodud» are milestones and supporting rows at once, so on the
live page they drew the big accent dot beside a regular headline: the dot said
important and the type said supporting. Found in human UI acceptance on the
release of 2026-09-27.

### What is decided now

One semantic property decides both halves of a row's prominence:

    PRIMARY     `is_primary`      12 px accent dot + semibold headline
    SECONDARY   not `is_primary`   6 px muted dot  + regular headline

The dot's modifier is `uxtl__dot--primary` (it was `uxtl__dot--ms`) and is set by
the same test as the row's `uxtl__item--primary`. `is_milestone` still decides
what a row *says* — a date and no clock time, and a milestone's own correction
element — and no longer how loudly it is drawn. Primary stays exactly the three
outcomes above; this amendment does not widen it.

### What this amendment does not change

`is_primary` itself, `is_milestone` and what counts as a milestone; the
chronology's membership, order and pagination (`matter_timeline`); every row's
headline, date, links, files, `Juristi märkus`, `Muuda`, `Kustuta` and
`Lisa fail`; visibility and RESTRICTED filtering; the 6 px and 12 px sizes and
the two colours; `Menetluse kulg`; every service, and every stored row. No
migration, no search-index change.

---

## Amendment, 2026-09-27 — `Teema käik` is an accordion: one line per row until it is opened

- Status: accepted, amending how §14's rows are presented.
- Scope: the presentation and interaction of `Teema käik`'s rows. §14's two row
  kinds and the one hierarchy of the amendment above stand.

### What was decided before

Every row of `Teema käik` rendered in full, open, all the time: the headline and
the date, the sub-line, `Juristi märkus`, the links, the files, the next-step
and stage pills, a work entry's body, and the row's own `Muuda`, `+ Lisa fail`
and `Kustuta`. A secondary row's headline was set in the regular weight with
the primary ink unchanged («quieter, not faint»).

### Why it is superseded

Owner feedback on the release of 2026-09-27: the list was too tall and too noisy
to scan. A lawyer reading six months of a file looks down the chronology for
*what happened when*, and every row answering that question also printed its
detail and its controls, so the outcomes the hierarchy speaks up for were spread
over several screens of supporting text. The regular-weight secondary headline
still read almost as loud as the outcome beside it once every row was one line.

### What is decided now

**Each row is an accordion item, closed by default.** Closed, a row is its one
line — the dot, the headline and the date for a milestone, or the author, the
act and the time for a work entry — and a chevron. Nothing else: no body, no
file, no sub-line, no pill and no control. Open, it shows everything it showed
before, unchanged, and it is the only panel on the list.

**One row is open at a time.** Opening a row closes whichever was open, except a
row that holds a form — an open correction editor, a `+ Lisa fail` picker, an
open `Lõpeta kaasamine` — which is never closed by *another* row opening, so
nobody's unsaved words are put out of sight. The pressed row is held under the
pointer when a row above it closes.

**Closed rows have no box.** The row's border is there and transparent, so
opening it draws a panel without moving its line. The open panel carries the
neutral `--border-default` edge on a secondary row and the `--accent-border`
edge on a primary one: the only rows that may draw in the accent are the ones
whose dot already does.

**The hierarchy is sharper on the closed line.** Primary is unchanged — the
12 px accent dot and the semibold headline. A secondary headline and a work
entry's author are regular *and* one step down in ink, to `--text-secondary`
(body-copy contrast, not faint). No date is bold: `.uxtl__msdate` is regular and
muted, and only a primary row's date takes the step up to `--text-secondary`.

**The toggle is a button laid over the row's own line, not a `<details>`.** The
line a closed row shows is drawn inside four correction elements
(`engagement_row.html`, `external_position_row.html`, `development_row.html`,
`submission_row.html`) that `Muuda` swaps whole. A `<summary>` would have had to
hold half of a swap target, or print the headline a second time and go stale
when a correction renamed it. So the button is the first child of the row's
body, positioned over the line — the whole row while closed, the line alone
while open, so text in the panel stays selectable — and named by that line
through `aria-labelledby` (`kaik-<row key>-rida`, `TimelineItem.row_key`); a
corrected headline renames the toggle with no second copy to update. It carries
`aria-expanded`, a visible focus ring around the row, and a drawn chevron that
turns. The row's own controls are lifted above it.

**What a closed row hides is decided by the stylesheet, from what the row
holds.** Inside `@media screen and (scripting: enabled)`: every child of the
row's body except the toggle, the line and a correction element; inside a
correction element everything but its line; and the line's own controls. A row
holding nothing else — `Teema loodud` — draws no toggle. `(scripting: enabled)`
matches from the first paint, so the page never flashes open; with scripting off
every row reads open and no toggle is drawn, and a printed Teema is the whole
record.

**The script is small and owns the state.** `static/js/app.js` toggles the
row's `uxtl__item--open` and its button's `aria-expanded` together, one
delegated listener for the life of the page. Besides a press, three things open
a row: a link that points at it (`#sissekanne-…`, where a search hit lands); a
row holding a form after a swap (a refused `+ Lisa fail` re-renders the whole
column with the picker inside one row; a draft carried across a swap by
docs/adr/0107 arrives in a row drawn closed); and a row that was open when the
column was re-rendered around it, so a file just added is still in view.

### What this amendment does not change

`TimelineItem.is_primary`, `is_milestone` and what counts as either; the two row
kinds, the 6 px and 12 px dots and their two colours; the chronology's
membership, order and pagination (`matter_timeline`, «Näita varasemaid»), and
the rows «Näita varasemaid» brings, which arrive closed like the first page's;
every row's headline, date, sub-line, links, files, `Juristi märkus`, pills,
body, `Muuda`, `Kustuta` and `+ Lisa fail`, and who is offered each; every
correction element and its swap; visibility, RESTRICTED filtering and the count
in the section head; the section's own `<details>`, its hidden heading and the
`#ajajoon` anchor; `Menetluse kulg` and every other part of the Teema page;
every service, every audit event and every stored row. No migration, no
`INDEX_VERSION` change, no search rebuild.

## Amendment, 2026-10-03 — `compose_update` is gone (ENG-050A2)

The statement under §6 that `compose_update` still takes the retired composer
fields «and the archive importer still supplies them» no longer holds:
`compose_update` was retired with the composer (docs/adr/0075, amendment of
this date), and no importer called it — the archive writes its evidence
through `create_document` and `add_evidence_version` directly
(`app/legacy_import/opinion_apply.py`, `historical_apply.py`). The fields'
meaning is unchanged on the records that carry them.

## Amendment, 2026-12-18 — rows open independently, and a closed file row names its file

- Status: accepted (owner, 18.12.2026, on a clickable draft: «I love it. Do it.»),
  amending the accordion amendment of 2026-09-27.
- Scope: `Teema käik` rows only.

**Several rows may be open at once.** «One row is open at a time» is withdrawn:
opening a row no longer closes another. Comparing the files of several
«lisas dokumendi» rows meant opening them one by one while each press closed the
last. Every row still renders closed, and nothing is remembered between visits.
The pressed row's line is still held where it was.

**A closed row that carries files names the first one** after its verb, muted,
on the same line and cut to one line (the whole name in `title`), with
«+ N muud» when the row holds more. It steps aside while the row is open, where
the files are listed in full.

**An open row's files carry their type and size**, muted after the name
(«PDF · 173 kB»). The ordinal that tells apart two files of the same name and
size (QA-016) is kept after them.

**A non-entry row's «Kopeeri link» is on its line, after the date**, not on a
line of its own, so an open row is its line and its files. It sits beside the
line rather than inside it, so the line that names the row's toggle keeps its
own words, and it is hidden while the row is closed like every other line
control. Nothing about services, audit events or stored rows changes.

## Amendment, 2026-12-18 (2) — one row per day of filed documents

The owner, looking at 2026_241 after r159: «if they're added on the same day, we
put them under the same bullet point and just say, 4 files were added», and «if
it is a different thing … a news piece, … the kaasamine, … an opinion on the same
day, these each will have their own point».

- Every row whose whole act was filing documents (`_files_only`: no note, no
  record, no milestone, no closure, no import) is merged with the others of the
  same Tallinn day and the same `Hetkeseis` binding (`ChangeEvent.stage_episode`)
  into one row: «lisas N dokumenti», the first file on its closed line and every
  file under it (`timeline._one_row_per_day_of_files`).
- Whoever filed them. With more than one person the row names nobody, and no
  per-file adder is printed in its place (owner rule: no unapproved UI text).
- The merged row has no single `event`: nothing one upload or one e-mail
  recorded reads as the day's.
- The row keeps the key of its earliest member; the others' keys are
  `row_aliases`, drawn as anchors in the row and accepted by `locate_row`, so a
  link copied from a row before the merge still opens this one.
- Paging: what `matter_timeline` trusts is a prefix of the newest-first list,
  ending at the first row the bound cannot vouch for (a day's file row whose
  day began before the bound, or any older row), so offset paging neither
  repeats nor skips a row and a long one-day history costs no more to page.

## Amendment, 2026-12-22

**§14 a note's closed line carries its first words** (owner's plan, run 3): «Marko · 22.12.2026» alone said nothing. Open, the
line is the author and day again, above the note. A closed Teema's banner no longer repeats the work status its badge
says, and every button on the page is the same outlined one (`static/css/sizes.css`).

## Amendment, 2026-12-27: the fragment routes of the facts block are deleted

«Consequences» kept the `#teema-faktid` routes because they were then the only path to a correction. Corrections have
had their own places since: the chronology's rows, the rail and «Minu asjad» link to the edit and cancel pages. The
two add routes and the block are deleted (docs/adr/0065, the amendment of the same day).

## Amendment, 2026-12-28 — a closed «Arvamus välja» links the letter that went out

- Status: accepted (owner, 28.12.2026: «make so that the arvamus file link is in the closed version as well, so I could
  open it without additional click»), amending the accordion amendment of 2026-09-27.
- Scope: the closed state of a sent `Koja arvamus`'s row (`uxtl__item--opinion`). No other row changes.

**The sent files are linked on the closed line, after the date.** They are the open row's own links, kept on screen by
the stylesheet and lifted above the toggle, not a second copy: pressing one opens the file and leaves the row closed,
and pressing anywhere else on the line opens the row as before. A long name wraps; it is not cut short.

**The rest stays behind the toggle**: the ⓘ to the document's page, the label «Saadetud», and the working documents,
which are not what was sent (docs/adr/0129 §8). The open row is unchanged.
