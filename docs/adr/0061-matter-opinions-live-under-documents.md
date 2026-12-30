# 0061 — A Matter's opinions are documents, and the per-Matter Arvamused page is retired

**Status:** accepted
**Date:** 2026-09-05

## Context

One Matter showed the Chamber's opinion in four places.

The facts rail had `Koja arvamus` with the file in it. `Dokumendid` had the same
file in the file table, marked `★ Lõplik`. A separate per-Matter Arvamused page
at `/teemad/<pk>/seisukoht/` showed the file a third time, inside a card that
also printed the submission's checksum, its byte size, its version number and —
for the 312 opinions reconstructed from the historical register — the importer's
match reasoning as prose under every row. And the global Arvamused workspace at
`/arvamused/` listed it a fourth time, which is the one that is not a
duplication: that surface answers *find an opinion across our work*, which is a
different question from *show this teema's material*.

Three of the four are the same answer to the same question, and the third was
the worst of them:

* it repeated the rail's heading in the main column, so a reader who arrived
  from `Koja arvamus →` saw the words they had just clicked;
* it put `Võta tagasi` — an act that retracts a formal submission — as the most
  prominent control under every sent opinion, on a page people opened to read;
* it printed `Tõend · arvamus.pdf · v1 · 656,0 kB` and
  `Täpne saadetud fail · SHA-256 8f2a…` beside a file whose version and size the
  file table three metres away already had columns for;
* it printed `Taastatud arvamuste arhiivist · teema tuvastus mitu sõltumatut
  täpset signaali · kuupäeva alus registri välja kuupäev · saaja alus registri
  kellele` under restored opinions — four facts that belong to reconciliation
  and to nobody reading a Matter.

`★ Lõplik` was the same defect one word long. *Lõplik* names an internal
lifecycle property of a piece of evidence. It does not tell a lawyer what the
file is.

## Decision

**An opinion is a document, and `Dokumendid` is where a Matter's opinions live.**

The per-Matter Arvamused page is retired. `matters:matter_position` stays as a
compatibility route and redirects to that Matter's `Dokumendid` filtered to
`Arvamus`, after checking authorization, so an unauthorized caller still gets
404 rather than a redirect confirming the Matter exists.

**The user-facing label is `Arvamus`.** `★ Lõplik` and its tinted row are gone.
The badge is text rather than a colour, so it reads the same for somebody who
cannot see the tint.

**`DocumentRole.KODA_SUBMISSION_FINAL` is unchanged.** The stored value, every
stored row and the enum's own label all stay where they are; `Arvamus` is a
presentation mapping applied on `Dokumendid` — the badge, the Roll column, the
role filter and the upload panel's select. No schema migration, no data
migration, no backfill.

**What counts as an opinion is a union, and it has one implementation.**
`app/submissions/opinions.py` answers it for the rail, the badge, the filter and
the per-row metadata:

* a `Document` whose role is `KODA_SUBMISSION_FINAL`; **or**
* a `Document` one of whose versions is the `final_version` of a **SENT**
  `Submission` on this Matter,

deduplicated by document, both sides scoped by `visible_to`. The role alone was
never the answer: `select_final_evidence` and `attach_final_evidence` handed an
existing document bind the evidence and deliberately leave the classification
alone, so a Matter could show `Koja arvamused 1 · Saadetud` in one column and
`Arvamust ei ole lisatud` in the rail beside it (UX-005). SENT and not merely
bound, because badging a draft's evidence `Arvamus` would be the same defect
pointing the other way.

**`Submission` remains canonical for the send.** Recipient, sent date and its
precision, kind, channel, reference, joint submitters, exact final evidence,
sent/withdrawn state, reporting and audit are all exactly where they were. The
database still refuses a SENT submission without a timestamp and its exact
evidence. What changed is which page a lawyer reads them on.

**Several opinions per Matter is the normal case.** An initial opinion, a
supplementary letter and a later joint submission are three files and three
rows. There is no `Matter.final_opinion` and there will not be one — a
single-valued shortcut could only ever name one of the three.

**The right rail is read-only.** Filenames linking to the exact bytes, and
nothing else: no `+ Lisa arvamus` (the file list has the upload panel), no
`Arvamused →` (the page it pointed at is retired), no version, size, checksum or
badge. Its empty state is one quiet sentence and no call to action, because most
of the register is legitimately in that state.

**Management is secondary and lives on `Dokumendid`.** The send's details and
`Võta tagasi` are behind the row's `⋯`; drafts, `+ Uus arvamus` and
`+ Registreeri saatmine` are in a collapsed `Arvamused` block under the table,
which opens by itself when a draft is waiting. `Võta tagasi` is still a POST,
still behind the business-write boundary, still through `withdraw_submission`,
and still writes its `ChangeEvent`.

**Superseded on 2026-09-27 for the `Arvamused` block — see the amendment at the
end of this document.** The block, `+ Uus arvamus` and `+ Registreeri saatmine`
are retired as ways in; a new opinion is `Lisa teemale → Koja arvamus`
(docs/adr/0095). The row's `⋯`, its details and `Võta tagasi` are unchanged.

**`register_sent_opinion` composes rather than reimplements.** Recording that a
file already on the Matter went out used to mean creating an empty draft,
finding it again, binding it to that file and then sending it. It is one form
and one transaction now, and every rule it touches is still decided in
`create_submission`, `select_final_evidence` and `mark_submission_sent`.
Uploading a file as `Arvamus` still asserts only that Koda holds it; a person
still has to say it was sent.

**Linked archive letters keep a home.** `Seotud arhiivikirjad` moves to a
collapsed section on `Dokumendid` — title, date, recipient, linking through the
existing protected archive route, with no match provenance. `may_read_archive`
decides it exactly as before: a reader without the corpus gets no rows, no count
and no hint that any exist.

**The global Arvamused workspace is untouched.** ADR 0047 stands. `/arvamused/`
keeps its Saadetud/Arhiiv strip, its filters, its pager, its reporting semantics
and its archive gate. Its rows now link to the Matter's `Dokumendid` rather than
to a retired address that would only redirect there.

**Technical provenance leaves the reading surfaces and stays in the database.**
`OpinionSubmissionImport`, the match class, the sent-date and recipient bases,
`DocumentVersion.sha256` and its check constraint are all untouched and all
still reachable from the document's own evidence page, the integrity tooling and
the admin. They are simply not printed under every opinion a lawyer reads.

**No search rebuild.** `INDEX_VERSION` and `ARCHIVE_INDEX_VERSION` are unchanged
and the projection recipe is unchanged. Only the URL a Submission result points
at moved, and that is computed at render time from `result.matter`, not stored.

## Consequences

A Submission whose final evidence a reader may not open no longer appears on
that Matter at all. It used to render as a card naming the submission with the
file suppressed. An opinion is a document row now, so a document outside the
reader's scope produces no row — no name, no badge, no anchor and no placeholder
admitting one was hidden. That is a reduction in what such a reader is told, in
the safe direction, and the fact is not lost from the product: the global
Arvamused workspace still lists the Submission under its own visibility rules.

A search result for a Submission lands on the Matter's opinion-filtered
`Dokumendid` rather than on an anchor for that submission. Anchoring on the
opinion file itself would need a query and an authorization decision per result
row — a Submission a reader may find can point at a document restricted below it
— and the filtered list answers the same question without either.

`?roll=KODA_SUBMISSION_FINAL` on `Dokumendid` is read as the union. It returns a
strict superset of what it used to, and the menu now agrees with the URL instead
of showing «Roll — kõik» over an active filter.

`matters:update_position` still has no native UI, exactly as ADR 0030 left it,
and stays inside the business-write boundary. Its redirect target moved with the
page it used to return to. (Removed 2026-10-17 by owner decision D9: see
docs/adr/0143, amendment of that date. The two columns stay stored and indexed.)

## Alternatives considered

**Change the `DocumentRole` label globally to `Arvamus`.** Django writes an
`AlterField` migration for a changed `choices`, and this change is meant to have
none. Presentation mapping gets the same words on the screen with the stored
value, the stored label and the migration history all untouched.

**Add `?roll=arvamus` as a second option beside the stored role.** Two entries
on one menu that look like synonyms and are not: the role cannot express «…or
the exact file of a sent opinion», which is half of what an opinion is.

**Keep the page and merely quieten it.** The page's problem was not its styling.
It was a third destination for a file that already had two, and every round of
tidying it would have had to re-decide which of the four surfaces a given fact
belongs on.

**Rebuild the old page as a section at the bottom of `Dokumendid`.** That is the
same duplication with a shorter URL: the sent opinions would be rows in the
table *and* cards underneath it.

## Amendment, 2026-09-11 — «Registreeri saatmine» states the send, it does not infer it

**Status:** accepted

`register_sent_opinion` was given the shape of the operation beside it, and the
two operations are not the same act. QA filled in a title, left `Saadetud`,
`Adressaat` and `Kanal` empty, and pressed the button. A canonical SENT
Submission appeared; the empty date became `timezone.now()`; and the outbound
register and the process timeline then reported `Arvamus välja <today>` about a
letter whose send date nobody had supplied. The file was already the final
evidence of a DRAFT, so the same Matter read `1 koostamisel` beside a sent
opinion of the same bytes (R2-01).

### Two acts, and only one of them may mean *now*

| | asks | `sent_at` |
| --- | --- | --- |
| `Märgi saadetuks` | acting on a draft — this is going out now | `timezone.now()` is the truth |
| `Registreeri saatmine` | record a send that already happened | the person must say when |

`mark_submission_sent` keeps its default, because pressing send *is* a moment.
What was wrong was reaching that default from a form whose entire purpose is to
record something historical. Blank on that form is not an answer meaning *now*;
it is the absence of one, and the application has no source for it.

**Superseded on 2026-09-26 for where the addressee rule applies — see the
amendment at the end of this document.** The addressee half of the next
paragraph was stated for `Registreeri saatmine` alone; it now holds for every
new interactive send, `Märgi saadetuks` included. The date half is unchanged.

So `Saadetud` and at least one `Adressaat` are **required** on
`RegisterSentOpinionForm`, the help text that said blank meant now is gone, and
a successful registration always carries a supplied day at
`SentAtPrecision.DATE`. `register_sent_opinion` refuses `sent_at=None` and a
precision other than DATE itself, so the rule holds for a caller that never went
through the form. The existing "no future sending date" validation is unchanged.
`Kanal`, `Viide`, `Teadmiseks` and `Kaasesitajad` stay optional: each is a fact
that may genuinely not exist, which is different from one nobody was asked for.

### A draft's final evidence is already accounted for

A `DocumentVersion` bound as the final evidence of a DRAFT Submission is no
longer a registration candidate. The correct operation for those bytes is
`Märgi saadetuks` on the draft itself, which sends the record that already
exists; offering them here as well produced a second, parallel SENT Submission
for one file.

Stated twice, because hiding a candidate is half a rule:
`unregistered_opinion_documents` is the one read model behind the select and the
route's own resolution, and `register_sent_opinion` re-establishes the same fact
against the database under the Matter lock — the first step of the lock order in
`app/matters/locks.py`, so no new edge — before it writes anything.

**Narrow on DRAFT, deliberately.** `withdraw_submission` accepts only a SENT
submission, so a WITHDRAWN one was genuinely sent once and has no draft to open
instead; SUPERSEDED is likewise terminal. Blocking their evidence would remove
the only way to record a later send of the same bytes, which is a legitimate
historical act this amendment does not rule on. **The open question** is what a
deliberate resend or supersession of the same text should produce, and it is
left open rather than answered by the shape of a bug fix.

Nothing here changes the schema, the projection or `INDEX_VERSION`.

**Superseded on 2026-09-27 for withdrawn and superseded evidence — see the
amendment at the end of this document.** «Narrow on DRAFT» kept a withdrawn
send's file a registration candidate because `Registreeri saatmine` was the only
way to record a later send of the same bytes. It no longer is: a later send is
`Koja arvamus`, so only a file no Submission was ever bound to is a candidate.

---

## Amendment, 2026-09-26 — a new send names who it went to, on every door

- Status: accepted, amending the 2026-09-11 amendment above
- Scope: the interactive `Märgi saadetuks` on a draft row on `Dokumendid`, and
  the service it posts to. Drafts, archive-applied sends, the correction form and
  every stored row are untouched.

### What was decided before

The 2026-09-11 amendment made at least one addressee **required** on
`Registreeri saatmine`, in the form and in `register_sent_opinion` itself, and
`+ Koja arvamus` asks the same (docs/adr/0091 §6). It said nothing about
`Märgi saadetuks`, and `SubmissionCreateForm` deliberately leaves `Adressaadid`
optional, because who a draft goes to is still being worked out while it is
written.

### Why it is superseded

That left one door open. A draft created with no recipient could be given its
file and then pressed `Märgi saadetuks`, whose form asked only for a channel and
whose service — `mark_submission_sent_on_open_matter`, then
`mark_submission_sent` — asked nothing. The canonical record then said Koda's
opinion went to nobody, its `SUBMISSION_SENT` event carried `addressees: []`,
the `/arvamused/` cell read `—`, and `Muuda` on the `Arvamus välja` row refused
every save until somebody invented an addressee (ENG-041). The rule was right;
it lived in two of the three doors rather than in the act.

### What is decided now

- **Every new interactive send names at least one addressee.** The draft row's
  `Märgi saadetuks` asks `Adressaadid` with the same list box `+ Uus arvamus`
  and `Registreeri saatmine` use, opening on the addressees the draft already
  names, and marked `required` so the browser refuses an empty choice beside
  the control with the focus on it.
- **The service is the rule.** `mark_submission_sent_on_open_matter` takes the
  addressees, sets them on the draft (its `Teadmiseks` recipients carried
  through unchanged) and refuses the send when none remain — under the
  Submission's row lock, in the same transaction as the send, so a crafted POST
  cannot bypass it and a refusal leaves the draft a draft: no timestamp, no
  recipient change, no event. «Saadetuks märkimiseks on vaja vähemalt üht
  adressaati.»
- **One act, one event.** Choosing who a letter goes to at the moment of sending
  is part of sending it, so no separate `SUBMISSION_RECIPIENTS_CHANGED` is
  written; the `SUBMISSION_SENT` payload names the addressees it went to.
- **A draft is still free.** Creating a draft with no recipient and attaching
  its file both stay allowed.

### What this amendment does not change

- **Nothing retroactive.** `mark_submission_sent` itself does not carry the rule,
  because the archive apply composes it into records of letters really sent
  whose recipient could not be resolved (`app/legacy_import/opinion_apply.py`).
  Those SENT rows with no addressee remain legitimate history and still read on
  `Teema käik`, `Dokumendid`, `/arvamused/` and Statistika.
- **The correction form keeps its requirement.** `Muuda` on a recorded send
  still asks for an addressee, so correcting an archive send that has none
  still needs one to be named (docs/adr/0103). Whether such a correction may be
  saved without one is not decided here.
- The `Märgi saadetuks` send date is still *now*, and `Registreeri saatmine`
  still requires a supplied day; the table above stands.
- No schema change, no migration, no backfill, no search-projection change and
  no `INDEX_VERSION` change.

---

## Amendment, 2026-09-27 — `Dokumendid` reads opinions; `Koja arvamus` records them

- Status: accepted, amending «Management is secondary and lives on
  `Dokumendid`» in the Decision and «Narrow on DRAFT» in the 2026-09-11
  amendment
- Scope: the `Arvamused` block under the `Dokumendid` file table, the `Arvamus`
  choice on `Lae dokument`, and which files `Registreeri saatmine` offers. The
  `Submission` model, its services, every route, every stored row and the
  global `/arvamused/` workspace are untouched.

### What was decided before

`Dokumendid` ended in a collapsed `Arvamused` accordion — «Saatmise
registreerimine ja koostatavad arvamused» — holding the draft list,
`+ Uus arvamus` (start a draft with no file) and `+ Registreeri saatmine`
(record that an opinion file already on the Matter went out). `Lae dokument`
offered `Arvamus` as a role, which filed a `KODA_SUBMISSION_FINAL` document and
asserted nothing about a send; the registration was the step that finished it.
The 2026-09-11 amendment kept a withdrawn send's file a registration candidate,
because that registration was the only way to record a later send of the same
bytes.

### Why it is superseded

ADR 0091 §6 and ADR 0095 §1–§2 gave the Teema page `Lisa teemale → Koja
arvamus`: the exact file, the day it went out, the addressees and a summary, in
one transaction over `register_sent_opinion_on_open_matter` — the same service
the block's registration posts to. From then on there were two ways to record
the same fact, and the older one was the worse of them: three round trips
(upload, find it in a select, register), a draft state the lawyer had to come
back to, and an upload that left an opinion on the record that nobody had said
was sent. The owner asked for one way.

Production was checked before deciding what had to stay (2026-09-27, read-only,
counts only): 2 Submissions, both SENT, both bound to their evidence; 0 drafts;
2 `KODA_SUBMISSION_FINAL` documents, both the evidence of those sends; 0
opinion files no Submission accounts for.

### What is decided now

- **`Koja arvamus` on the Teema page is the one way a new Chamber opinion is
  recorded.** `Dokumendid` no longer renders the `Arvamused` accordion, its
  heading, «Saatmise registreerimine ja koostatavad arvamused»,
  `+ Uus arvamus` or `+ Registreeri saatmine`. A Matter with files and nothing
  unfinished ends at its file table and `Töödokumendid`, with no empty opinion
  section.
- **`Lae dokument` does not offer `Arvamus`, and refuses it.**
  `capture_evidence_on_open_matter` refuses `KODA_SUBMISSION_FINAL` before it
  locks or writes anything, naming `Lisa teemale → Koja arvamus`, so a browser
  holding the old menu cannot strand a new opinion either
  (`UPLOAD_REFUSED_ROLES`, `OPINION_UPLOAD_REFUSAL`). The role itself is
  untouched: stored rows keep it, the `Roll` filter still offers `Arvamus`,
  and `Koja arvamus` and the archive apply still write it — each together with
  the send it is the evidence of.
- **`Lõpetamata arvamused` replaces the block, and renders only when something
  is unfinished.** It lists the records an older workflow left half done and
  offers exactly the step each is waiting for:
  - a draft `Submission` — `Lisa fail`, then `Märgi saadetuks` with its
    `Adressaadid` (the 2026-09-26 amendment), and `Märksõnad ja seosed`;
  - a stranded opinion upload — `Registreeri saatmine`, for that file.

  It has no `+ Uus arvamus` and no way to create a record of either kind, and
  it is not rendered at all on a Matter with neither. Production has neither
  today; the block exists so that anything left elsewhere — another instance,
  a restored backup, a draft created in the minutes before this release — is
  finishable rather than stranded.
- **A registration candidate is a file no Submission was ever bound to.**
  `unregistered_opinion_documents` now excludes withdrawn and superseded
  evidence as well as sent and draft evidence, checked against every
  Submission on the Matter rather than the reader's visible ones — it only
  ever removes a candidate. A withdrawn opinion's file is a complete record,
  still an `Arvamus` row; offering to register it again would put the retired
  workflow back in front of it and would make a withdrawal conjure an
  unfinished block. The route resolves its choices from the same read model,
  so a crafted post of such a file records nothing. A later send of the same
  text is `Koja arvamus`, like any other send — which answers, for the
  interface, the resend question the 2026-09-11 amendment left open.
- **The row's hint follows the control.** An `Arvamus` row with no send says
  «Saatmist ei ole registreeritud.» as before, and points at `Lõpetamata
  arvamused` only where that block really offers its registration.

### What this amendment does not change

- **No route or service is removed.** `submissions:create`,
  `submissions:register_sent`, `attach_evidence`, `mark_sent`, `withdraw` and
  `metadata` all still resolve, still sit behind the business-write boundary
  and the Matter's row lock, and still refuse a closed Matter on their own.
  `create` simply has no caller in the interface; its removal would be a
  separate decision.
- **`Submission` stays canonical for a send**, with its exact final evidence,
  immutable `DocumentVersion`s, recipients, sent date and precision, kind,
  channel, reference, joint submitters, sent/withdrawn state, `ChangeEvent`s
  and reporting. Several opinions per Matter stay ordinary.
- **Every stored row is untouched.** No schema change, no migration, no
  backfill, no role rewritten, no draft completed or deleted, no search
  projection change and no `INDEX_VERSION` change.
- **Reading is unchanged.** A sent opinion is still an `Arvamus` row with its
  date and addressees, its `⋯` still holds the send's details, `Muuda`
  (docs/adr/0103), `Märksõnad ja seosed` and `Võta tagasi`, the facts rail
  still names the letter, and `/arvamused/` (ADR 0047) keeps its lists,
  filters, counts and archive gate. Osakond's «Arvamus koostamisel» still
  counts the drafts that exist.
- **Closed teema and authorization are unchanged.** On a closed Matter the
  drafts stay listed with the step each is waiting for and no control; a
  stranded upload on a closed Matter adds nothing to the block. A reader is
  offered no step anywhere.

## Amendment, 2026-10-03 — `submissions:create` is retired (ENG-050A)

The 2026-09-27 amendment left `submissions:create` resolving with no caller
and called its removal a separate decision. It is taken: the route,
`create_opinion_draft_on_open_matter` and the `arvamus` form prefix are gone, so
a stale `+ Uus arvamus` POST is a 404 and starts nothing. A new opinion is
`Lisa teemale → Koja arvamus`. **An existing draft keeps every door it had** —
`attach_evidence`, `mark_sent`, `metadata`, `withdraw` and `register_sent` are
untouched, `create_submission` stays the domain service, and no stored
`Submission` is changed. `SubmissionCreateForm` stays as the base of
`RegisterSentOpinionForm`.

## Amendment, 2026-12-30 — a link to an opinion opens the Teema

Search, «Küsi», the MCP server and the related materials linked an opinion to
Dokumendid filtered to `Arvamus`, and any other file to that document's own
page. The owner asked that nobody leaves the Teema to follow such a link.

- **An opinion opens the Teema at its «Koja arvamus» card**
  (`opinion_card_url`, `#koja-arvamus`). The card lists every opinion of the
  Matter with its day, addressee and file.
- **Any other file opens its own row on Dokumendid**
  (`app.search.links.document_path`, `?dokument=<id>#dokument-<id>`). A row
  past the first page of files is drawn because the address names it. The
  identifier is looked for in the reader's own scope, so one they may not see
  changes nothing on the page.
- **The place arrived at is marked for a moment**, by `:target` and no script.
- `opinions_url` stays the way back from a write on Dokumendid, and old
  addresses keep working. The document's own page is not changed here.
