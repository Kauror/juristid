# ADR 0188 — A recorded commencement date asks its Vastutaja to check it

- Status: Proposed (owner's brief «Admin & Workflow R1», workstream C, 2026-10-23)
- Amends: 0051 (one sentence: «no bell and no counter anywhere else» — §6), 0158 §6 and
  0071 («a commencement is nobody's deadline … reaches Minu asjad» — §7)
- Related, unchanged: 0018 (structured facts, precision vocabulary), 0079 (dates at the
  precision they are known to; `INFERRED` behaves as a day), 0120 (informational
  milestones), 0180 (audit provenance), 0181 (one internal read policy)

## Context

`MatterEffectiveDate` records when an act, or part of it, commences. Nothing in
Juristid ever asked anybody whether that actually happened: the date passes, the
register moves the row to «Möödunud», and whether the act entered into force on
it — or was amended, postponed, never adopted — is checked only if a lawyer
remembers. The owner asked for a prompt to *check*, never an automatic legal
determination (brief §5).

## Decision

### 1. One small app, one model

`app.notifications` holds `CommencementReminder`: the source commencement, the
`source_date` it was generated for, the `stage`, `due_on`, `status`,
`deferred_until`, who answered and when, a dismissal reason and an obsolescence
reason. Unique on `(effective_date, source_date, stage)` among rows that are not
`OBSOLETE`, so a date edited away and restored (D1 → D2 → D1, EXACT → MONTH →
EXACT) is asked about again beside its retired history. No recipient column, no
copy of any title or description, no generic event table, no channel, no
preference, no frequency setting, no e-mail or push.

### 2. Which commencements are eligible

`KNOWN_DATE`, `ACTIVE`, not removed, on a Teema that is not a tombstone, at a
**day** precision — `EXACT`, or `INFERRED` (ADR 0079 §8). Never `GENERAL_ORDER`
or `UNKNOWN` (no date by constraint), never a month, quarter, half-year or year
(no day to remind on, and its first day is an anchor, not a fact). Open and
closed Teemad alike (ADR 0158 §2: commencements often land after closure).
Stated once, `services.eligibility_q`, and read by the generator and every list.

### 3. Draft and estimated commencements are left out

`Oluline tähtaeg` rows of kind `PLANNED_COMMENCEMENT` / `ESTIMATED_COMMENCEMENT`
get no reminder. ADR 0120 (amendments of 2026-10-19/20) made those milestones
*inform* — never the next step, never late. A reminder would be the first work
they generate, which is a product decision, not an implementation detail. If the
owner wants «Kontrolli kavandatud jõustumist» later it is additive: a nullable
second source column, a one-of check constraint and its own label.

### 4. Two stages on the Europe/Tallinn calendar

For a commencement on day *D*: `SEVEN_DAYS`, due *D − 7*, generated on any day
*D − 7 … D − 1*; `ON_DATE`, due *D*, generated *D … D + 7* only while nobody has
answered that date. The on-the-day row replaces an unanswered seven-day row
(`SUPERSEDED`, kept) and starts undeferred. The seven-day
catch-up makes a generator that was down over the day still ask, without the
first deployment prompting for every historical commencement. «Today» is
`timezone.localdate()` (Europe/Tallinn), never the UTC date.

An answer — `ACKNOWLEDGED` («Kontrollitud») or `DISMISSED` (with a reason) — is
about the *date*: it closes every open stage of that `(commencement, date)` and
no later stage is generated for it. A moved commencement is a new date and is
asked about again; the old rows become `OBSOLETE` (`DATE_CHANGED`), kept. A
cancelled, superseded or removed commencement, or one made approximate, retires
its open rows (`NOT_ACTIVE`, `REMOVED`, `NOT_EXACT`). Nothing is deleted except by
the permanent deletion of the whole Teema, which cascades.

Defer: hides an open prompt until a Tallinn date, at most 30 days ahead; it stays
`OPEN`. A seven-day prompt is deferred at most until *D* (a later date is capped),
so the on-the-day prompt is never swallowed.

### 5. Reminders follow current responsibility

The recipient is the Matter's *active* `owner`, resolved when a list is drawn.
Reassigning the Matter moves its open reminders on the next request, with no
write. No owner, or an inactive one: nobody is guessed; the prompt is listed for
holders of `department.view_management` (`/teavitused/#vastutajata`, the bell's
count, and `_department_block.html` in the Osakond rail).

Every list is also re-validated live (eligibility and `source_date = date_value`),
so a moved or cancelled commencement disappears at once, before the generator
retires it. Every population starts from `MatterEffectiveDate.objects.visible_to`.

### 6. Surfaces

- **Bell** (`{% commencement_bell %}`, `templates/notifications/_topbar_bell.html`):
  a link to `/teavitused/`. Its number is a second request (`notifications:bell`)
  fired `hx-trigger="load"`, so the bar adds **no query** to the render of any page.
  Nothing is shown for zero. This amends ADR 0051's «no bell and no counter
  anywhere else»: that sentence described «Uus asi», which stays as it is.
- **List** `/teavitused/` (namespace `notifications`): own prompts, own deferred
  prompts, and — for management — unowned prompts. Each row: «Kontrolli
  jõustumist», the Teema (link to `#joustumine`), what commences, «Kirjas olev
  jõustumise kuupäev», how far off, the official source link if recorded.
- **Minu asjad** (`{% commencement_reminders_block %}`): a rail block in the
  `is_self` branch only; absent when empty.
- Answers are POST forms (Kontrollitud / Lükka edasi / Sulge…), PRG to a fixed
  return map — never a caller-supplied URL.

No surface says the act entered into force. The past is «kirjas olev kuupäev on
möödunud».

### 7. Not a deadline

ADR 0158 §6 / 0071 said a commencement «reaches no Minu asjad». It now reaches
Minu asjad as a *check to do*, nothing more: no `NextAction`, not «üle aja», not
in any overdue or this-week figure, not in statistics.

### 8. Authorization and audit

Reading: `@login_required` (ADR 0181) — a persona-less gate session is sent to
choose a persona; an administrator without a business role reads empty lists.
Answering: `@business_write_required` — READER and ADMINISTRATOR get 404, like
every business write; any business writer who can read the Matter may answer
(collaborative maintenance, `may_write_business_content`), and the department
head can answer the unowned ones. Each answer writes a `ChangeEvent`
(`COMMENCEMENT_CHECK_ACKNOWLEDGED` / `_DEFERRED` / `_DISMISSED`) whose subject is
the `MatterEffectiveDate` — scoped with its family in `app.audit.visibility`,
absent from `Teema käik` (audit, not chronology), shown in «Kõik muudatused».
Provenance is ADR 0180's: under the shared gate the actor is the *chosen* persona
(`shared_gate` / `shared_secret`, no principal) — attributable, not verified.

### 9. Generation and concurrency

`reconcile_commencement_reminders(today=None, *, dry_run=False) -> ReconcileResult`
is pure and idempotent. It and every answer take one transaction-scoped advisory
lock (`24605, 1`); the unique constraint backs it. Two workers, a restart or a
person answering during a run serialise; the second finds the work done. An
answer on a seven-day row the generator just replaced answers the open
on-the-day row.

No lazy generation on page views: a GET never writes. The command
`generate_commencement_reminders` (one summary line; `--check` exits 1 when a run
is owed; `--loop` every 600 s) runs in a small `notifications` Compose service,
the same shape as `intake-sweeper` — no host cron (the Unraid cron is generated
from the flash drive), no broker. With the live re-validation of §5, the only
latency is for *new* prompts: at most one interval after midnight or after a
date is recorded.

## Consequences

- One additive table (`notifications/0001`), one AlterField on
  `ChangeEvent.event_type` choices (`audit/0039_r1_admin_reference_reminder_events`). No change to
  `app/matters` or `app/intelligence` schema.
- The bell costs one `COUNT` per page view in its own request; Minu asjad gains
  one or two statements.
- If the worker is not deployed nothing is generated, and nothing else breaks.
- Reversible: drop the service and the includes; the table is history only.

## Status update 2026-10-29 — merged and deployed

This section records what happened after the decision; it does not amend the decision, and the status is unchanged (no formal acceptance was recorded).

- **Merged** 2026-10-23 in #522 (merge `6e195631`, Admin & Workflow R1; migrations `notifications/0001`, `audit/0039`).
- **Deployed** as production `6e195631` (2026-10-23).
- **Activated**: the `notifications` worker is a service in `deploy/unraid-main/compose.yml` and was one of the five application services of that release.

## Amendment 2026-10-30 — «Kontrollitud» retired, a quieter row

Owner's review of 2026-10-30. The decision is otherwise unchanged.

- **«Kontrollitud» is retired.** The row offers two answers, «Lükka edasi» and «Sulge…» (with a reason). Its route `notifications:acknowledge` is removed rather than hidden, so a stale POST to `/teavitused/<pk>/kontrollitud/` is a 404 and writes nothing (the ENG-050A rule, tests/test_retired_write_doors.py). The `ACKNOWLEDGED` status and `COMMENCEMENT_CHECK_ACKNOWLEDGED` event stay, because past answers carry them. `services.acknowledge_reminder` stays, tested, so the answer can return without rebuilding the date-level closing it shares with the other two.
- **No bare «Jõustumine» under the title.** The label «Kontrolli jõustumist» already says what to do. A commencement row's own description is still shown when it has one.
- **A missing official source is not announced.** «Ametlik allikas on märkimata» is gone; a recorded source is still a link.

## Amendment 2026-10-30 — the seven-day stage is no longer generated; one inbox (ADR 0198)

Owner decision D1 of the notifications package (2026-10-30). Otherwise unchanged.

- **§4: no new `SEVEN_DAYS` row is generated.** The reminder ahead of the date is now a personal, configurable «Teadmiseks» notice — `DeadlineNotification` of category `COMMENCEMENT_CHECK`, seven days ahead by default, to the Matter's active owner (ADR 0198). `CommencementReminder` stays the on-the-day «Vajab tegevust» check with its date-level «Sulge…» / «Lükka edasi» semantics, its statuses and all its history. Existing open seven-day rows keep working as before (listed, answered, deferred at most until the date, superseded on the day). The stage stays in the vocabulary and the constraints, because history carries it. `DISMISSED` keeps its meaning; «Kontrollitud» stays retired.
- **§6: the surfaces are unified.** The bell is «Teavitused» and counts the whole inbox (ADR 0198 §6). The Minu asjad block «Kontrolli jõustumist» is one kind of item in the single «Teavitused» rail block, still only in the `is_self` branch, and `/teavitused/` lists it under «Vajab tegevust» (unowned ones still under «Vastutaja puudub» for management). The commencement answers and their `ChangeEvent`s are unchanged.

## Amendment 2026-11-02 — reading and postponing are personal; «Sulge…» retired; a two-line row

Owner's brief of 2026-11-02 (notifications/filters/exports/reports package). Proposed, not yet accepted; unmerged at the time of writing.

- **«Sulge…» is retired**, with its reason form. The route `notifications:dismiss` is removed rather than hidden, so a stale POST to `/teavitused/<pk>/sulge/` is a 404 and writes nothing (the ENG-050A rule). `DISMISSED`, `resolution_note` and `COMMENCEMENT_CHECK_DISMISSED` stay, because past answers carry them; `services.dismiss_reminder` stays, tested, like `acknowledge_reminder`. No migration rewrites or reopens a historical answer.
- **«Märgi loetuks» and «Lükka edasi» are the reader's own state, not answers.** A new additive table `CommencementReminderPersonalState` (`notifications/0003`, unique per reminder and account) holds `read_at` and `deferred_until` for one account. Reading takes the prompt out of *that* account's bell, Minu asjad block and `/teavitused/` list for good; postponing takes it out until the Tallinn date (same bounds as before: ahead of today, at most 30 days, a legacy seven-day prompt at most until its date), after which it returns. Neither changes anything else: the reminder stays `OPEN`, nobody is recorded as having checked, no `ChangeEvent` is written, the Teema is not touched. Reading is not verification and does not say the act entered into force.
  - Per account and per reminder row: a new owner has no state and is asked; one manager's reading or postponing of an unowned prompt leaves it in every other manager's list, and a colleague's state never hides the owner's prompt; a moved date is a new row and is asked afresh; a generator rerun or restart does not bring a read prompt back (it never writes a second live row for the same date).
  - Gate: presentation state like ADR 0198 §7 — `@login_required`, CSRF POST, and the prompt must be in the reader's own inbox population (their desk, or the unowned prompts for `department.view_management`). A colleague's prompt is a 404, so viewing a colleague's Minu asjad never lets anybody read or postpone what that person is shown. Because it is personal, a READER may postpone a prompt on their own desk; the business write gate no longer applies to it.
  - **Earlier global deferrals keep their meaning.** `CommencementReminder.deferred_until` values recorded before this amendment (with their `COMMENCEMENT_CHECK_DEFERRED` events) still hide the prompt for everybody until their date, and are listed under «Edasi lükatud» as before. Nothing is migrated or reinterpreted. `services.defer_reminder` stays, tested, but no page calls it.
  - Osakond's «Jõustumise kontroll — vastutaja puudub» summary is the department's open work and is **not** filtered by anybody's personal state.
- **`CommencementReminder.status = OPEN` is no longer a measure of unchecked commencements.** With «Kontrollitud» and «Sulge…» retired and reading/postponing personal, nothing closes a prompt in ordinary use, so open rows accumulate by design. No metric, count or statistic may be built on that status alone; the open-reminder population is meaningful only as each person's own inbox (live re-validation, personal state applied).
- **The row is two lines**: the Teema title (link to `#joustumine`) and «Jõustumise kuupäev 26.10.2026 · kuupäev on möödunud» (or «täna», «homme», «N päeva pärast»). The commencement's description, the official source link, the closed badge and the owner line are no longer repeated in the item; they are on the Teema page. The type label «Kontrolli jõustumist» stays because the list mixes kinds.

> **Amended by ADR 0284 (2026-12-30).** Where the reminder loop runs: a process of its own in the
> shared `worker` container, no longer a container of its own. What it does is unchanged.
