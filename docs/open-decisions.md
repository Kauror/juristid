# Open business decisions

These belong to named people, not to the development agent. Stage 0 has been
built so that each one lands cheaply when it is made; where a decision was
needed to make progress, the placeholder is marked as provisional in the code
and named here.

## Blocking or shaping the product

Every numbered stage through 2A–2I is merged, so these are no longer "Stage 1"
decisions; a heading that names a stage is a heading that goes stale, and this
one had. A row struck through is one the repository can show is settled — the
code is cited beside it — and it stays visible rather than being deleted,
because a decision register people trust is one that shows its own history.

| Decision | Owner | Why it matters now | Where it lands |
| --- | --- | --- | --- |
| ~~Official CVI package, permitted web fonts, dark-mode interpretation~~ | Communications/CVI | **Decided and deployed, both halves.** The colours are CVI-mapped, not provisional — Chamber blue `#009FDA` and the graphite-derived dark ramp come from the supplied CVI usage, and that ramp is the one already validated for colour-blind legibility. The typeface question is closed too, and closed *away* from the CVI face: Barlow is the typeface rather than a fallback for FF DIN Pro, because the application shipped no `@font-face` for FF DIN Pro and it therefore resolved only on machines holding the desktop licence — two renderings of one design. Nothing is being waited on. | Done — `static/css/tokens.css`, ADR 0009 and ADR 0058 |
| ~~Final `Hetkeseis` vocabulary, help text, track applicability and closure mapping~~ | Department head + lawyers | **Decided and deployed.** The workbook's eleven authoritative labels were transcribed from the live file, not reconstructed, and seeded by `workflow/0004_seed_stage_vocabulary`. Ten became procedural stages; the eleventh, *rohkem pole tegevusi plaanis*, is a closure reason rather than a stage, because it says Koda stopped working on the file. `jõustunud` stayed a stage — an act entering into force does not finish Koda's file. Both `StageVocabulary` and `LegacyStatusMapping` are seeded. | Done — `app/workflow/migrations/0004_seed_stage_vocabulary.py` |
| Matter numbering and successor reference rules | Department head | `YYYY_N` is implemented as the default. Allocation is isolated in `allocate_matter_reference()`. | One function |
| Submission kinds, recipients, and what counts as a reportable written opinion | Department head + reporting owner | Drives `submission_sent_count` in the export contract and the Stage-1 Submission model. | ADR 0007 + Stage-1 schema |
| Controlled Tag seed, taxonomy owner | Department head + lawyers | **The PolicyArea half is decided and deployed** — the nine areas Koda publishes, seeded by `taxonomy/0002` and recorded in ADR 0029. `Tag` still ships empty on purpose and its authoritative vocabulary is unreviewed; the dev seed uses only the tag concepts the specification itself names. | ADR 0029 for the areas; a reviewed data migration for the tags |
| DashKoda export format and consumer owner | DashKoda owner | The v1 contract is drafted and awaiting agreement. | `docs/data-contracts/dashkoda-export-v1.md` |

## Required before the Secure Pilot Gate

| Decision | Owner |
| --- | --- |
| Restricted-content business roles and break-glass policy | Department head + privacy/security |
| Retention, legal hold, raw email and contact-person treatment | Privacy/legal |
| SharePoint working-document permission rules for restricted Matters | Department + IT/security |
| Production Azure subscription, resource ownership and billing | Management/IT |
| Internet-facing versus internal/VPN, and Conditional Access | IT/security |

## Later

| Decision | Owner | Needed by |
| --- | --- | --- |
| Submission/opinion approval and the role of juhatus | Department leadership | Before any structured approval feature |
| `Töövõit` threshold, evidence and approver | Management + communications/legal | Phase 2 |
| Independent backup destination and key custodians | Management/IT | Before production go-live |
| Backup schedule, retention period and what is allowed to delete a set | Management/IT | **Schedule in place since 04.11.2026:** the host's `juristid.cron` takes a set daily at 20:45 UTC (`deploy/unraid-main/RECOVERY.md`, "Has a backup been taken lately?"). **Retention decided 23.12.2026 (KO):** every set for a week, then the newest verified one of each week up to 30 days; release folders one week. `scripts/deploy/juristid-retention.sh` deletes the rest after the nightly set (`docs/adr/0267`). |
| RPO — how much work the Chamber is willing to lose | Department head + management | The installed schedule checks set age against **24 h**; its header reads «Approved RPO: 24 h» (04.11.2026). |
| RTO — how long the system may take to come back | Department head + management | Before production go-live |
| Whether `/mnt/user/juristid-main/source` is the only copy of the import corpus | IT | **Answered by the host, 2026-10-29:** it is not — the nightly USB snapshot copies the share (`deploy/unraid-main/RECOVERY.md`, "Host-level copies"). Still same host, same room. |
| Alert recipient: an Unraid notification agent, and who receives CRIT/WARN | Management/IT | **Now — nothing reaches a person until one exists** (`docs/alerts.md`; review 2026-10-29) |
| Secrets escrow: which values of `juristid.env`, the MCP env files, `lovable-sync.env` and the tunnel credentials are kept where, and whether the plaintext USB copies may stay | Management/IT + privacy/security | Before production go-live (DR1-C; review 2026-10-29) |
| Container hardening that recreates `db` and `tunnel`: memory limits, a read-only root for `web`, the application's own PostgreSQL role split from the cluster superuser (`juristid.W059`), an egress-free data network | IT/security | Next maintenance window (review 2026-10-29, D-01/D-02/D-04) |
| Support/absence cover and second administrator | Management | Before production go-live — **still open.** Status 2026-10-25: production runs with one usable full administrator by the owner's deliberate decision, and the resulting single point of failure (that administrator's recovery is host-only, through shell access held by the same person) is **accepted by the owner for now**; the two-administrator guard is unchanged and keeps showing its setup-phase notice (ADR 0186, status update 2026-10-25). A leftover stored capability on one non-administrator account is pending an owner decision; it matters because, while it stays, `bootstrap_account_admin` refuses (`BOOTSTRAP_ALREADY_DONE`) to appoint a new first administrator if the current one is lost or switched off. |
| Metric catalogue owner and coverage thresholds | Department head + reporting owner | Stage 4 |
| Whether multi-year objectives justify a PolicyThread UI | Department + pilot evidence | Phase 2 |

### Why these five are not decided in the repository

The backups that exist today are a **local recovery copy**: they protect against
a bad deployment, a mistaken command and a failed migration, and they sit on the
same physical disk as the data they protect, so they protect against nothing
that happens to that disk. `deploy/unraid-main/RECOVERY.md` states the contract
an off-host copy has to satisfy and deliberately does not pick a destination.

The schedule and the retention period were decided by the owner (04.11.2026 and
23.12.2026: daily, kept a week, then one a week for a month, `docs/adr/0267`). The period decides how far back
the Chamber can go after discovering a problem late, so changing it is again the
owner's decision, never an engineer's edit to the script.

RPO and RTO are the same decision asked twice: how much work may be lost, and
how long recovery may take. Both are business answers. What the repository can
say is what is technically achievable, and that is written in RECOVERY.md.

The RPO now has a place to be *entered* rather than merely agreed:
`scripts/deploy/juristid-check-backup-age.sh --max-age-hours N`. The flag is
required and has no default, which is the same refusal in executable form —
the check can be wired into a schedule the day the number exists, and until
then it refuses to pretend one does. Since 04.11.2026 it is: the host's
`juristid.cron` runs the nightly set with `--rpo-hours 24`.

Two further items were added by the 2026-09-01 backup/DR audit and are open for
the same reason:

* **A set-consistent recovery fingerprint.** `recovery_fingerprint` proves a
  round trip — before an operation, after it — and the verifier proves a set is
  an intact file. The current backup transaction model still cannot produce a
  fingerprint that *describes a set* on demand: the dump has its own snapshot,
  and the evidence and page-XML halves read a filesystem that has none.
  RECOVERY.md states this rather than papering over it with a file named
  `latest`. **Partly answered on 03.09.2026:** a rehearsal against the real
  production set `20260902T182850Z` restored it into a disposable PostgreSQL 18
  stack, `deployment_readiness` passed on the deployed image, every evidence
  object the restored database refers to was deep-hash verified, and the
  restored fingerprint matched live production exactly. That comparison was
  only available because nothing had been written between the dump and the
  comparison — luck, not design. What remains open is **how often** such a
  rehearsal is run; nothing schedules one.
* **The weekly Unraid *Appdata Backup*.** A host plugin (cron `00 01 * * 1`,
  Monday 01:00 UTC, 03:00 in Tallinn in winter). Until 30.11.2026 it stopped
  five Juristid containers — `db`, `web`, `tunnel`, `batch-parser`,
  `intake-parser` — because none of them had its own entry in the plugin's
  settings: on 30.11.2026 `db`
  for 26 s and `web` for 76 s (the 41 minutes recorded here before was the
  31.08.2026 measurement), followed by 2.5 hours of `intake-sweeper` errors and
  a Monday `WARN errors` from the daily monitor (23.11 and 30.11). Everything it
  archives for Juristid is also in the daily sets, the host's 23:00 dump or the
  nightly USB snapshot; it never archived `config/*.env` (only the tunnel
  credential, which the USB snapshot also holds), so it is not the copy of the
  configuration this note once called it. Its only unique product is a weekly
  stopped-PGDATA tar that nothing restores from. **Decided and applied
  30.11.2026:** the investigation's recommendation, `skip: yes` for the five
  containers, is set in the plugin (previous settings kept as
  `config.json.bak-20261130-juristid`), so the plugin no longer stops or
  archives them. To confirm on the host after Monday 07.12.2026 01:00 UTC: no
  «Stopping juristid-main» line in that run's log.
  `deploy/unraid-main/RECOVERY.md` ("Host-level copies") carries the detail.

Four more were measured by the 03.09.2026 real-set restore rehearsal. They are
recorded and deliberately not implemented — each is an operations decision or a
host change, and a repository that implements those quietly acquires policy
nobody agreed to. `deploy/unraid-main/RECOVERY.md`,
[What is not yet fixed](../deploy/unraid-main/RECOVERY.md#what-is-not-yet-fixed),
carries the operational detail.

* **DR0 — one physical disk holds the data, the backups and the source
  corpus.** Not merely one host. Array parity, if the array still has it
  (operations notes say it was removed on 10.09.2026; re-verify on the host),
  covers that disk failing and nothing else: not a deletion, not the loss of
  the host or the room. This
  outranks everything else on this page, and the off-host destination is the
  decision that would close it.
* **DR1-A — nothing takes a backup *after* a deploy,** so the newest set always
  describes the previous release and the running revision has no recovery point
  of its own. Survivable only while the release in between carries no
  migration. It is the same scheduling decision as the first item above, asked
  from the other end.
* **DR1-B — every operator SSH key has to live in the Unraid GUI key store.**
  The WebGUI regenerates `authorized_keys` from `/boot/config/ssh/root.pubkeys`
  by replacement, so any hand-appended key is erased the next time anybody
  touches that screen. It happened mid-rehearsal and revoked two working keys.
  A host setting, not a code change — but a recovery procedure whose access
  channel can vanish silently is worth writing down.
* **DR1-C — where the production secrets and the tunnel credential are backed
  up is not recorded, and no copy was found on the host.** A restore that
  recovers the database, the evidence and the page XML still cannot bring the
  deployment back without them. Naming the destination is a custody decision.

## Decisions taken by the development agent in Stage 0

Recorded so they can be challenged rather than inherited silently:

1. Python 3.13 + Django 5.2 LTS, `uv` for locking, `ruff` + `mypy` + `pytest`
   (ADR 0001).
2. UUIDv7 primary keys generated in Python; `display_reference` derived rather
   than stored (ADR 0002).
3. Child visibility is derived at query time and never stored, so no write path
   can leave a stale value that reads as less restrictive than the truth
   (ADR 0005).
4. Tailwind and HTMX deferred to Stage 1; Stage 0 ships plain CSS custom
   properties (ADR 0009).
5. `DocumentDerivative` and `SearchDocument` deferred to Stage 2, because both
   are rebuildable and their shape depends on models that do not exist yet
   (ADR 0003, ADR 0006).
6. A closed **archive** Matter is not required to carry a closure reason, so
   that the import never invents one. Closed **full** Matters are.

## Raised during Stage 1

| Decision | Owner | Needed by | Why it is open |
| --- | --- | --- | --- |
| Final `Hetkeseis` wording, help text and track applicability | Department head + lawyers | Stage 3 pilot | The ten canonical stages now match the live workbook's raw values and are seeded by a reviewed migration, but every row is still flagged `is_provisional`. The list is right; the phrasing and which stages apply to which track have not been confirmed in a workshop. |
| Which submission kinds count as a reportable written opinion | Department head + reporting owner | Stage 4 | `Submission.kind` has six values. Which of them the annual opinion count includes is a reporting decision, and the export contract cannot be finalised without it. |
| Whether `Saabunud` should hold machine intake | Department + IT | Stage 2 or later | Stage 1 makes it a triage entry point over unassigned Matters. `IntakeItem` was deliberately not built, because a queue model with no feed to consume would be a guess about a workflow nobody has run yet. |
| Whether the composer needs a formatting toolbar | Pilot users | After Stage 3 | The editor is a plain textarea with server-side sanitising. Pasted Word and Outlook content survives correctly; typing bold and lists by hand does not. Pilot evidence should decide whether that friction is real before a client-side editor is introduced. |
| Response-deadline attention rule | Department head | Stage 3 pilot | Minu töö flags an open Matter whose response deadline has passed with no submission sent. Whether that is always meaningful — some matters legitimately conclude with monitoring only — needs a lawyer's judgement before it becomes a managed metric. |
| A second round's official response deadline | Department head + lawyers | Before the lawyer pilot | `Matter.response_deadline` is one date per Matter, and any sent `Koja arvamus` discharges it with no date compared (`work_items._discharge_exists`). On a living dossier — a VTK answered, then a bill on its own coordination round in the same Matter — a second deadline typed into that box after the first opinion went out is born discharged: no Minu asjad row, no Tähtajad row, no «N p üle». Until this is decided the honest route is a `+ Märge · Oluline tähtaeg` for rounds after the first, cancelled once the opinion is sent. A per-round record, or a date-aware discharge, is a model decision deliberately not taken in docs/adr/0127 or 0128 (JUR-CASE-17). |

## Raised during Stage 2A

Every one of these came out of reading the live workbook. They are business
questions the importer deliberately refuses to answer for itself, and each one
has a place already built for the answer to land.

| Decision | Owner | Needed by | Why it is open |
| --- | --- | --- | --- |
| Business sign-off on the sixteen era contracts | Department head + lawyers | Before the first real import | Every column of every year sheet was verified against the supplied snapshot and the parser rules are settled, but nobody in the department has confirmed the *meanings*. `reviewed_by` in each `.toml` says as much. This is a reading session, not a workshop. |
| What the five free-text `HETKESEIS` variants mean | Lawyers | Before the first real import | The rows use `Riigikogus 2. lugemisel`, `riigikogus 2. lugemisel`, `kinnitatud`, `rohkem tegevusi pole` and `rohkem tegevusi pole plaanis`, none of which are in the controlled eleven. The last two sit one word from the controlled `rohkem pole tegevusi plaanis`. **The importer will not decide they are the same value.** Each answer becomes one reviewed `LegacyStatusMapping` row. |
| What the unlabelled 2022 column K holds | Whoever kept the 2022 sheet | Before the first real import | 27 non-blank values, no header, no established semantics. Preserved raw and flagged. Assigning it a meaning without evidence is exactly what the era contracts exist to prevent. |
| Whether `VÄLJA` (the sent date) should become a Submission | Department head + reporting owner | Stage 2B | The register records when an opinion went out. Juristid's canonical outbound record is `Submission`, whose `SENT` state requires both a timestamp and an immutable final evidence document. Importing a bare date would create a sent opinion with no evidence and break a Stage-1 invariant, so the value is preserved raw and no Submission is created. The alternative — a `SENT_HISTORICAL` state that does not require evidence — is a real option and a real weakening, and it is not the coding agent's call. |
| ~~Whether `ÕIGUSAKT` (instrument type) becomes a canonical field~~ — **resolved by ADR 0070** | Department head + reporting owner | Decided 2026-09-10 | **It does, and it is multi-select.** `Matter.legal_instruments` points at a reviewed `LegalInstrumentType` vocabulary of seventeen rows, derived from a read-only survey of all sixteen year sheets — 2418 non-empty cells in 58 distinct spellings — and it is not a Track and not a stage, exactly as this row said. The mapping across eras the row asked for exists as one seam, `canonical_legal_instrument_keys`, with every spelling covered by test and two of them (`EL`, `sisendi küsimine VTK ettevalmistamiseks`) deliberately left unmapped rather than filed as `Muu`. The raw value is preserved unchanged, and the era contracts moved from `deferred` to a new `mapped` authority that says the reading exists and the importer does not apply it. **What is still open is narrower and named below**: whether a source value may overwrite a person's canonical selection during the recurring register refresh. No historical backfill has been run. | Done — `app/taxonomy/legal_instruments.py`, `taxonomy/0005`–`0006`, `matters/0015`, ADR 0070 |
| ~~Who attests the active set, and how~~ — **resolved by ADR 0020** | Department head | Decided 2026-08-21 | The active set is the 2026 register year, activated wholesale by `promote_current_register`. Everything before it defaults to historical (`historical_cutover_state`), and an older Matter becomes current only through a per-Matter written attestation via `reactivate_historical_matter`. What remains open is narrower and listed below: who may record that attestation. |
| Whether pre-numbered references should become placeholder Matters | Department head | Before the first real import | The 2026 sheet is numbered to `2026_300` while 192 rows carry a matter. Stage 2A treats the other 108 as reserved numbers: no Matter, but the reference sequence is pushed past them so native creation cannot collide. The alternative — creating 108 empty Matters — was rejected as manufacturing records, but it is a defensible choice if the department wants the numbers visible in Teemad. |
| Whether the `JÄRGMISEKS` candidates should be applied at cutover | Department head + lawyers | Stage 2B or cutover | 159 cells are populated in the snapshot; 13 produce a deterministic candidate. The rest is prose that does not state its own meaning. Nothing is converted automatically. A reviewed candidate file could create the approved ones at cutover without anybody retyping them. |

## Decisions taken by the development agent in Stage 2A

Recorded so they can be challenged rather than inherited silently.

1. Five separated layers — parse, extract, plan, apply, report — with the plan
   object shared by the dry run and the apply, so what is approved is what runs
   (ADR 0012).
2. Contracts are TOML and validated on load against closed vocabularies; the
   Markdown overview is generated from them and CI fails if it drifts.
3. A header that does not match its contract is a review finding. The parser
   never shifts columns to make a sheet fit.
4. Exact matching or nothing for owners, organisations and statuses. Normalised
   comparison is allowed because it changes spelling, not identity; similarity
   scoring is not (ADR 0012).
5. Reserved reference numbers are their own outcome: no Matter, but the
   sequence is advanced past them.
6. Raw provenance immutability moved into the database as a trigger, because
   `QuerySet.update()` never called the model guard that was protecting it.
7. `SearchDocument` stores **no** visibility, departing from the conceptual
   field list in specification 11.3 for the reason ADR 0005 already established
   (ADR 0013).
8. Entry and Submission text is not indexed in Stage 2A; the authorization work
   it needs belongs with the stage that brings document text (ADR 0013).

## Decisions taken by the development agent in Stage 2B

Recorded so they can be challenged rather than inherited silently. Parser
choices are ADR material (ADR 0014); these are the ones with a product or
security edge.

1. Extracted text is **not** evidence, and the two are visibly separated
   everywhere they appear together. A preview that reads as the source of
   record is the provenance defect the whole stage is arranged to avoid.
2. OCR is decided per page, not per file, and never runs where the page has its
   own text. Where both exist the author's characters win, and every fragment
   records which of the two it is.
3. A DOCX match reports a section, a paragraph range or a table, and **never a
   page**, because the format does not contain page boundaries.
4. Email attachments become Documents with role `EMAIL_ATTACHMENT` and nothing
   more specific. Mail arrives from ministries, members, associations and
   colleagues alike, and a guessed role files half of them wrongly.
5. Inline resources — signature logos, tracking pixels — are counted and do not
   become Documents.
6. Raw email HTML is never rendered. It is sanitised to text, and the original
   message is one download away for anybody who needs the formatting.
7. Every resource limit refuses rather than truncates. A partially extracted
   legal document marked complete is worse than one marked failed.
8. `SearchDocument` still stores no visibility. Child restrictions are read from
   the live child row through a foreign key, which is what made Stage 2A's
   deferral (item 8 above) safe to close.
9. The OneNote tool ends at a neutral archive plus a reconciliation report.
   Title similarity is a review queue and can never become an automatic match.

## New decisions Stage 2B raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| Whether OCR text may be quoted in a submitted opinion, or must be checked against the original first | Department head | Before the Secure Pilot Gate | The system marks OCR text as OCR everywhere it appears. Whether that is a warning or a prohibition is a professional judgement, not a technical one. |
| Whether legacy `.doc` and `.xls` are worth a conversion stack | Department head | When the archive's real composition is known | They are stored and downloadable today, and their contents are not searchable. The answer depends on how many of them there actually are. |
| Whether a ZIP archive should ever be expanded into Documents | Department head + whoever owns security | Later | Stage 2B stores them whole and deliberately does not unpack. Expansion brings decompression limits, path handling and unclear business meaning, and nobody has yet asked for it. |
| Retention for derived content, if it differs from the evidence it came from | Privacy/legal | With the retention policy | Derivatives are deleted and rebuilt freely today. If extracted text of member correspondence is itself subject to a retention rule, that rule needs saying. |


## Decisions taken by the development agent in Stage 2E

| Decision | Why | Reversibility |
| --- | --- | --- |
| Metric definitions live in code, not in a table | A definition editable through the product is a definition nobody reviewed, and "who changed the population" becomes unanswerable exactly when somebody disputes a figure. `services.COMPUTERS` is asserted at import to cover the catalogue in both directions. | Low — it is the point of the design |
| A OneNote-only Matter has no *reporting* year | Its `reporting_year` is the page's own timestamp. The importer is right to record the only date it has; reporting is not entitled to call that a reporting year, so those Matters sit in **Teadmata aasta** and their page dates are analysed separately as source history. | Moderate — one tuple, `REGISTER_YEAR_ORIGINS` |
| Default period is the current year | The question a lawyer opens the page with is about now. Archive-wide metrics ignore the period and say *kogu korpus* on their own cards, so the default cannot hide the corpus. | High |
| A file occurrence is the headline material count | The same bytes on two pages are two occurrences, because the corpus contains the thing twice. Distinct SHA-256 is a separate metric shown beside it. | Moderate |
| Materialisation state is per occurrence, best state across visible links | The corpus-level question is whether a file has been brought across at all. A page shared between Matters can be materialised for one and not the other. | Moderate |
| CSV is semicolon-delimited UTF-8 with a byte-order mark | A comma-delimited UTF-8 file opens in Tallinn as one column of mojibake, and an export nobody can open is an export nobody uses. | High |
| No materialized views | None has been justified by a measurement, and adding one before measuring buys a refresh problem. | High |
| Six new register filters and a `puudub` sentinel | Every chart segment promises a list. Without them the promise could not be kept for the year axis, the origin bars, the *määramata* buckets or the next-action counts. | Moderate — other surfaces may come to depend on them |

## New decisions Stage 2E raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| Which `SubmissionKind` values count towards the annual report's "kirjalikud arvamused" | Department head + reporting owner | Before the first annual report drawn from this system | The Statistika page shows submissions by kind and deliberately does not add them into one headline figure. The kinds exist; which of them the Chamber counts is a business decision. |
| Whether the register's `VÄLJA` dates should ever appear in annual reporting | Department head | When the historical numbers are next quoted | They are outbound-date observations with no evidence behind them. They are not Submissions and must never be merged with `Submission.sent_at`. Making them queryable at all is work nobody has asked for yet. |
| What completeness threshold a duration metric would need | Department head + reporting owner | Before any median response time is published | The result infrastructure supports medians and percentiles. Nothing ships until start and end semantics are precise, the population is homogeneous and the sample is large enough — otherwise `INSUFFICIENT_DATA` is the correct answer. |
| Which Statistika figures the DashKoda export must reproduce, and to what tolerance | DashKoda owner + reporting owner | Stage 4 | ADR 0007's contract predates the metric catalogue. Now that definitions exist in code, the export can be specified against them rather than against a prose description. |
| Whether member-feedback counts are worth persisting as columns | Department head | If anyone asks for the number | Deferred in Stage 2E because recovering them means re-parsing raw spreadsheet cells. They would still never become a response rate: asked and answered are independent observations, and the register has rows where more answered than were asked. |
| Whether the period picker should offer date ranges rather than whole years | Department head + lawyers | After the pages have been used | Whole years match the register's own reporting identity. A day-precision filter over a year-precision fact invites false precision, so it was not built speculatively. |

## Decisions taken by the development agent in Stage 2E.1

| Decision | Why | Reversibility |
| --- | --- | --- |
| The register's live search reuses the search projection rather than growing one | A second full-text implementation over the same Matters would be a second opinion about what a word means, and the two would drift. `search.services.matching_matter_ids` returns a subquery, so a keystroke stays one statement. | Low — it is the point |
| `?q=` does not reorder the register | The list has its own sort control. Silently reordering by relevance the moment somebody types would move rows for reasons the column headers do not explain. | High |
| Selectable years come from the authorized register population | A year offered but empty is itself a disclosure, and a OneNote-only Matter's `reporting_year` is a page timestamp rather than a filing year. Both rules already existed; the picker inherits them. | Low — same tuple, `REGISTER_YEAR_ORIGINS` |
| `Asutus` is a query convenience over two columns that keep their meanings | `KELLELT` and `KELLELE` are different facts and the register changed which one its counterparty column meant in 2020. The convenience filter reads; it never writes, merges or rewrites either column. | High |
| Both ends of every date range are inclusive | 01.01–31.01 means January. The columns are `DateField`s, so there is no time component for an inclusive bound to lose — the reasoning that makes `Period.end_datetime` exclusive does not apply. | High |
| The organisation chooser is ordered by name and carries no counts | Ordering it by usage, or narrowing it to bodies that appear on visible Matters, would make the order or the membership of the list a statement about restricted work. | Moderate |
| Inline display requires the extension and the stored MIME type to agree | A MIME type is a claim by whoever uploaded the file. Requiring both to land on the same allow-list entry means one wrong value cannot open the door. Anything unrecognised downloads. | Low — it is a security boundary |
| `Nähtavus` leaves the creation form but not the model | Restricting a Matter is a rare, deliberate act; on the creation screen it was a field to skim past. New Matters are `NORMAL` decided server-side, never inferred from a field a caller could omit. | High — the control can come back |
| `policy_area_other` is free text and never becomes taxonomy | The governed PolicyArea list will never cover everything, and the alternative people reach for is inventing a row nobody reviewed. It is searchable as descriptive metadata and counted by no statistic. | Moderate |

## New decisions Stage 2E.1 raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| Whether recurring `Muu valdkond` values should become governed PolicyAreas | Department head | Once the field has been used for a while | The field is deliberately not self-promoting: nothing in the product turns free text into taxonomy. If the same words keep appearing, adding a reviewed PolicyArea is a decision for a person, and the existing rows can then be re-filed by hand. |
| Whether `Materjalid` should distinguish incoming material from Koda's own | Department head + lawyers | If the filter proves useful | It currently answers "does this file carry any document I may open". Splitting it by `DocumentRole` is easy and was not built speculatively. |

## Decisions taken by the development agent in Stage 2F

Recorded so they can be challenged rather than inherited silently.

| Decision | Why | Reversibility |
| --- | --- | --- |
| A lone given name resolves to a user when **exactly one** known person carries it | The register's `VASTUTAJA` column holds a first name and an account holds a full one. Comparing them for equality meant the commonest shape in the source matched nothing, and current matters imported ownerless while the register named somebody on almost every row. The rule stays deterministic: a mapping, an exact full name, or a unique given name. Nothing else. | Low — it is the fix |
| Ambiguity is judged against **all** known users, active and inactive | A departed `Kadri` makes a present-day `Kadri` unsafe. Looking at only the active half would turn an ambiguous match into a confident one and hand a former colleague's files to whoever shares their first name. | Low |
| Historical ownership may resolve to an **inactive** user | A 2014 file was owned by whoever owned it. Refusing to name them leaves part of the archive ownerless while the source says otherwise. They stay out of persona selection and out of ordinary owner choice. | Moderate |
| A deterministic answer standing beside an unidentified non-blank one is a **conflict**, not agreement | The unidentified cell may name the same person or somebody else, and there is no evidence which. Resolving in favour of the half we happen to understand would be an inference nobody could later distinguish from a fact. | Moderate — it is the strictest reading |
| Promotion sets `origin = PROMOTED_LEGACY` | The value has always been for exactly this, it stays inside `REGISTER_YEAR_ORIGINS` so no year statistic moves, and it makes "which records did the cutover activate" a query rather than a guess from a date. | High |
| A promoted Matter reaches **Tier 2**, never Tier 1 | Tier 1 means verified at cutover, and the specification is explicit that the active set is attested by people one lawyer's slice at a time (19.5, 19.6). A bulk operator command has not done that. | High — one line, once the attestation happens |
| `REVIEWED_CURRENT_YEARS` is a code constant, not a command flag | The decision that a register year represents current work belongs to the department. A flag is something a tired operator passes; a constant is a reviewed change with a diff and a reviewer. | High |
| `my_active_matters` filters to FULL records | It was the one current-work selector that did not, which was invisible while imported archive rows had no owner. Restoring the register's owners would otherwise fill every lawyer's Minu töö with a decade of archive records. | Low — archive is not a work queue |
| Osakonna töö reuses Ülevaade's selectors rather than restating them | A second definition of "overdue" written next door is how two screens start disagreeing about the same Matter, and the department head is exactly the person who would notice and stop believing both. | Low |
| Three matrix columns link to a **superset** and say so | The register cannot yet filter a deadline window or a combined WAIT/MONITOR review state. A superset link marked with `*` is honest; a subset link showing fewer rows than the number above it reads as a broken count. | High — the marks come off when the filters exist |

## New decisions Stage 2F raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| ~~Whether any **2025** matters should be promoted to current work~~ — **resolved by ADR 0020** | Department head | Decided 2026-08-21 | No. 2025 is historical by default like every pre-2026 year. The audit found no mechanical evidence of live 2025 work: 0 rows with a future deadline, and only 15 of 185 promotable rows carrying a `JÄRGMISEKS`. A specific 2025 Matter that is genuinely still live is reactivated individually, not by adding the year to `REVIEWED_CURRENT_YEARS`. |
| Who the unresolved **multi-person** owner cells actually refer to | Department head + the lawyers named | When the backfill is run on real data | A cell naming two people is a shared file. The system will not split it, and will not pick one. An operator mapping line settles each case; there is no bulk answer. |
| Whether a former colleague's **open** matters should be reassigned | Department head | Before go-live | The head's dashboard surfaces them rather than hiding them, and the resolver will keep naming the departed owner in history either way. Reassigning current work is a business decision about who picks it up. |
| Whether source `JÄRGMISEKS` should get an assisted human conversion flow | Department head + lawyers | After the pages have been used | The text survives verbatim and is deliberately not converted: the same column holds a thing to do, a thing to wait for and somebody else's expected timing. A reviewed one-at-a-time conversion is possible; a bulk one would destroy the distinction Stage 1 created. |
| Which current-register rows have **unclear closure semantics** | Department head | When the real dry run is read | The promotion respects an explicit closure label and treats everything else as current. Any row where that reading is wrong will show up as an unexpected `PROMOTE` or `EXPLICITLY_CLOSED` in the aggregate report. |
| Whether the register should gain a **deadline-window** filter | Department head + reporting owner | With the next Teemad work | Three department-head counts currently link to a wider list because the register cannot express "response deadline within seven days" or "WAIT and MONITOR review due". Not built here, to avoid two query languages beside Stage 2E.1's filters. |

## Decisions taken by the development agent in Stage 2G

Recorded so they can be challenged rather than inherited silently. The
architecture reasoning is in ADR 0018; these are the ones with a product edge.

| Decision | Why | Reversibility |
| --- | --- | --- |
| `Oluline tähtaeg`, `Jõustumine` and `Töövõit` are three models, not tags and not one generic event table | Each carries validation, review state, provenance and audit that a tag assignment cannot; and every constraint that keeps a fabricated commencement date out of the database would become conditional on a `kind` column in a merged table. | Low — it is the point of the design |
| A period is stored as its first day **and** its last, plus its precision | Ordering and "has this passed" both become plain SQL, and the second question needs the end: II poolaasta 2027 has not passed on 2 July 2027. | Moderate — two derived columns, one writer |
| Only a `KNOWN_DATE` commencement may carry a date, enforced by a CHECK constraint | The brief allows an `UNKNOWN` row to have a null date; this goes further and forbids it having one at all. A date stored against "kuupäev täpsustamisel" is indistinguishable from a real one on every page downstream. | High — one constraint |
| Year filtering only, for approximate periods | Every precision offered sits inside one calendar year, so the year is exact. A day-level range filter over a quarter-level fact would expose false precision. | High |
| The work-victory form requires an explicit period answer, including "Teadmata periood" | Neither a silently unknown period nor a pre-filled current year is a fact somebody stated. Choosing costs one click and the record then says what a person meant. | High |
| Writes go through full-page forms that redirect back to the Matter anchor, not HTMX fragment swaps | The Matter overview is rendered by `app.matters.matter_page_support` from its own context builders; swapping part of it from `app.intelligence` would couple the two apps for half a second of latency. | High |
| ~~`Jälgimine` is one navigation item with three tabs~~ — **reversed 2026-09-10 by ADR 0071** | The reasoning weighed *how many* links to add and was right about that. What it did not weigh is that each tab was a list of Matters selected by one property, and none of them could be intersected with the register — so «avatud teemad, millel on töövõit» was a question the product could not ask. The item and the three pages are gone; `Töövõit` and `Jõustumine` are register filters and an `Oluline tähtaeg` is its owner's own upcoming work. | High |
| Structured text is **not** yet in `SearchDocument` | A structured fact deserves its own `SearchSourceKind` row so a result can name what matched, which means new foreign keys and signal wiring in a module Stage 2E.1 is editing concurrently. The dedicated pages filter their own records meanwhile. | High — additive when 2E.1 has landed |

## New decisions Stage 2G raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| Whether a confirmed `Töövõit` must later carry a Proposal/Outcome/Attribution record | Department head + management | Before any work-victory figure is published outside the department | Today a confirmed victory means a person judged it one. The specification's eventual outcome model (6.6) is more demanding, and `MatterWorkVictory` is shaped so those rows can be referenced or migrated rather than discarded. Nothing in this stage computes influence. |
| Whether a specialist may confirm a work victory, or only the department head | Department head | Before the pilot | Implemented as department-head only, because it is the Chamber's own claim about its influence. Specialists create and edit candidates freely on any Matter they can reach. One frozen set in `app.core.authorization` if the answer differs. |
| ~~Whether `Jõustumine` should keep appearing inside the combined *Olulised tähtajad* view~~ — **moot since ADR 0071** | Department head + lawyers | Answered by retirement | The combined view is gone. The question it asked — should these two kinds be read together — is now the reader's, one filter at a time, on a register that can also cross them with everything else. No row was ever duplicated and none was touched. |
| The exact OneNote-list import and reconciliation procedure | Department head + whoever owns the archive | Before any import | Planned route: list entry → embedded OneNote page id → `LegacySourcePage` → `MatterSourcePage` → Matter → structured record with `legacy_source_page` and `source_text` set. Where a page relationship exists it is authoritative; where unique resolution fails the row goes to a review queue. **Title fuzzy-matching must never run automatically.** |
| How a legacy line that says only "2 töövõitu" should be reviewed | Department head + the lawyer who wrote it | With the import | The importer will create **one** candidate preserving the raw sentence in `source_text`, for a person to split. It will not invent two descriptions, and there is deliberately no quantity column to put a 2 in. |
| Whether these dates should eventually trigger reminders | Department head | After the pilot | Nothing schedules, mails or notifies in this stage. The structured dates make it possible; whether a deadline three weeks out should reach somebody's inbox is a working-practice decision, not a technical one. |
| Whether a confirmed work victory should require a period | Department head + reporting owner | Before the first annual figure | A candidate may honestly have no period. Whether confirming one should force the question is a reporting decision; the constraint would be one line. |

## Decisions taken by the development agent in Stage 2H

| Decision | Why | Reversibility |
| --- | --- | --- |
| Matching is a set of named evidence classes, never a score | A number can be tuned until it produces the coverage somebody wanted; a class can be argued with. Each candidate carries its individual signals and conflicts, and only `EXACT_BINARY_MATTER`, `EXCEL_ONENOTE_EXACT` and `STRICT_MULTI_SIGNAL` are applied without a person. | Low — it is the point of the design |
| Two exact signals are not identity; three are | The measured corpus contains a file whose date and ministry match a register row about an entirely different subject. Date + addressee picks a unique row 291 times and is wrong at least twice, so a third exact token — a Riigikogu proceeding number or a shared distinctive title word — is required. | Moderate — one function, `_third_signal` |
| A one-day date difference is a review signal, not a match | The register's `VÄLJA` falls on the letter's own date 326 times and the next day 227 times. Widening the window to one day would raise automatic matches from 291 to 462, and those extra 171 are exactly the ones a person should see. | Moderate |
| The archive's filename date is never a sent date | It is the letter's own date. Using it would put a confident wrong `sent_at` on roughly a third of the corpus. `SentDateBasis` also excludes file mtime, ZIP headers, import time and `created_at` by construction. | Low |
| Several archive files on one Matter on one day are **one** sent action | Measured: `2025_44` is a letter plus its `Lisa 1`, and `2024_139` is four earlier letters resent together. Filing those separately would overstate output by the number of attachments. Which file is the letter is a judgement, so the whole group goes to review. | Moderate |
| KodaDash binds to the archive by the producer's recorded SHA-256, or not at all | The producer workbook's `02_source_binding_audit` binds 759 of 759 rows exactly. The same data matched by (encoding-tolerant) filename produced three collisions and five wrong assignments. A workbook without hashes is refused rather than name-matched. | Low |
| KodaDash's normalised ministry never becomes a Juristid Organisation | The producer folds `Keskkonnaministeerium` into `Kliimaministeerium` in 52 rows and collapses comma-separated pairs to their first name. That is a defensible cross-era analytics bucket and an indefensible historical identity. Both are stored, under different names. | Low |
| The review queue records decisions; the importer executes them | A web request must not need a 105 MB archive mounted to write evidence bytes, and every byte-writing path should be one path. A reviewer's confirmation is stored on the candidate and consumed by the next `opinion_archive apply`. **Superseded 2026-12-27:** the importer is deleted, and the queue only links or sets aside (ADR 0019, amendment). | Moderate |
| `sent_at_precision` rather than a second date column | `sent_at` stays a `DateTimeField` so native timestamps keep their precision. A date-only historical value is stored at a midnight anchor that the UI never renders, because "00:00" is a fact no source supplied. | Moderate — one field and one template branch |
| Coverage is reported per year, never as one corpus average | The archive holds nothing before 2020 while the register begins in 2011. A single "38% matched" headline would let a reader believe the 2014 opinions were merely unmatched rather than absent. | Low |

## New decisions Stage 2H raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| What to do with a broad Chamber letter that genuinely concerns several Matters | Department head + lawyers | When the review queue surfaces one | `Submission` has one primary Matter. Four archive files currently sit in `EXACT_BINARY_MULTI_MATTER` for this reason and are not cloned across Matters. The options — a primary Matter plus a related-Matter relationship, an umbrella Matter, or something else — are a product decision, not a migration one. |
| The default `SubmissionKind` for the archive corpus | Department head | Before the reconstructed submissions are quoted | Every reconstructed record is `FORMAL_OPINION` unless the file's own title says `ühispöördumine`/`ühiskiri` (→ joint letter) or `täiendav arvamus` (→ supplementary). Nothing is inferred from the recipient, so an opinion sent to a Riigikogu committee is *not* automatically a parliamentary submission. If the Chamber wants that, it is a rule somebody has to state. |
| Whether an unmatched archive file may ever become an ARCHIVE Matter | Department head | When the 192 unmatched files are worked through | The queue offers reject / duplicate / not-an-opinion / defer, and deliberately does not offer "create a Matter from this file". Creating one would mean inventing an owner, a stage and a received date the source never had. |
| Whether a signed container or the PDF inside it is the sent evidence | Department head + whoever owns records management | If a container ever reaches this archive | The current corpus is 767 PDFs and no containers, so no rule was invented. ASiC-E bytes are already storable and are deliberately never unpacked. **Decided on 2026-10-01 for an opinion registered through `+ Koja arvamus`** (docs/adr/0125): the container that went out is the evidence, stored whole as `Saadetud fail`. Whether an archive file that is a container should be read the same way stays open here. |
| How cross-era ministry grouping should work in analytics | Reporting owner | When somebody asks for a ministry trend across a rename | `SubmissionRecipient` answers "who did Koda formally write to" using the historical organisation. A modern ministry-family view is a separate, explicitly-named dimension and must not be built by rewriting the historical recipient. |
| The earliest year historical submission statistics may be published for | Department head + reporting owner | Before the first published trend | Measured coverage begins in 2020 and is partial in every year. `SUBMISSIONS_SENT_BY_PERIOD` now declares 2020 as its earliest reliable period; whether a partial year is publishable at all is a business call. |
| Whether the reconstructed submissions should be reviewed before the archive's remaining two thirds are worked | Department head | Next | 244 of 767 files clear the automatic threshold. The other 523 carry their evidence in the queue and are not lost — but they are also not counted, and a reader of the statistics needs to know which of those two facts they are looking at. |

## Decisions taken by the development agent in Stage 2I

Recorded so they can be challenged rather than inherited silently. The
architecture reasoning is in ADR 0020.

| Decision | Why | Reversibility |
| --- | --- | --- |
| A pre-cutover register row defaults to **historical**, and the default moves `is_open` alone | Closure was never recorded before 2025 — fourteen straight years hold zero closed rows — so "not closed" carries no information there, and reading it as "still current" marks 2354 of 2455 Matters as live work. The default says only "nobody has said this is still live". | Moderate — it is a default, reversed per Matter |
| No disposition, `closed_at` or `closed_by` is written | Those facts exist in no source. Writing the cutover date would assert the file closed that day, and nobody afterwards could tell the invention from a record. ARCHIVE + closed + empty is what the constraint was built to allow. | Low — it is the point |
| A dedicated `MATTER_HISTORICAL_CUTOVER_CLOSED` event, kept out of the timeline | `MATTER_CLOSED` means a person closed live work today. The chronology renders event time, so echoing this one there would date the closure to the migration. | High |
| Rows with a real recorded closure, an activated FULL state, or an open `NextAction` are never touched by the default | Each is a decision somebody already made; a bulk normalisation is not entitled to overwrite it. The open-action rule changes no current number — production has none — and protects re-runs. | Low |
| The carry-over exception is per-Matter and requires a written attestation | No rule can separate a live 2019 file from a finished one, so only a person can. A bulk "promote old records" API would recreate exactly the problem the cutover solves. | Moderate |
| `REVIEWED_HISTORICAL_CUTOVER_YEARS` is a code constant | Same reason as `REVIEWED_CURRENT_YEARS`: an automatic moving-year window would retire a live file every January without anybody choosing to. | High |

## New decisions Stage 2I raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| Who may record a carry-over attestation, and where the reason is kept | Department head | Before the first reactivation | `reactivate_historical_matter` requires a written reason and stores it on the reopen and promotion events. Whether any specialist may do this or only the head is a role decision, not a technical one. |
| What the 2027 rollover does | Department head | Before January 2027 | Nothing happens automatically, deliberately. Moving the cutover means editing two reviewed constants and re-running both operations, each with its own dry-run. A calendar-driven rule was rejected. |
| Whether the ~2228 retired rows should ever get a real closure reason | Department head | If anyone asks | They cannot be derived. If the department wants dispositions on historical work, that is a manual pass over the archive, and the current state honestly records that the reason is unknown rather than guessing one. |

## Decisions taken by the development agent in Stage 2H.2

Recorded so they can be challenged rather than inherited silently. The
architecture reasoning is in ADR 0023.

| Decision | Why | Reversibility |
| --- | --- | --- |
| The archive gets its **own** search projection rather than a nullable `matter` on `SearchDocument` | Every authorization decision in the global search rests on each row naming the Matter that authorizes it. Making the column nullable to fit unfiled letters would remove that invariant from every other row at the same time. A fake holding Matter was refused for the same reason in reverse: it would put a row in the register nobody opened. | Low — the new table is derived and rebuildable |
| ~~Reading the archive is administrator-only, and refused behind the shared gate~~ — **superseded by ADR 0181**: every authorized internal user (SPECIALIST, DEPARTMENT_HEAD, READER, and a persona behind the gate) reads the archive, and an ADMINISTRATOR without a business role reads it only through a break-glass grant (`may_read_archive` → `may_read_business_content`). The original reasoning follows. | There is no Matter to inherit a restriction from, so the boundary is a property of the corpus. It is the reconciliation queue's rule, one step stricter: the queue shows filenames, this serves the letters, and an audit row naming a persona is not a record of who read real correspondence. | Moderate — one predicate, `may_read_archive` |
| All-or-nothing, including the coverage figures | A reader who may see the totals can infer the corpus, and one who may see titles but not text can already read a subject and a recipient. A partial view would look like protection without being any. | Low |
| ~~Extraction is `BLOCKED` where real data lives~~ — **closed, and replaced by a different constraint** | The scan gate that blocked it is gone (ADR 0072) and so is the thing it was blocking: corpus-wide extraction is an operator command rather than a running service, because performing it saturated production's storage. The archive stays fully searchable by metadata, as it always was; what is now a deliberate gap is content search over documents filed through `Uus teema`, which have no permanent text at all. | Medium — an operator run per batch, and the storage question underneath it is unresolved |
| Native PDF text only; no OCR | 767 files through a shared OCR engine is a real cost, and a scanned letter with no text layer is a fact worth recording rather than a gap worth filling at that price. `NO_TEXT_LAYER` is counted separately from failure and from refusal. | High |
| A reclassified proposal becomes `SUPERSEDED`, and only from `PENDING` | The stranded row cannot be APPLIED (it produced nothing), must not be REJECTED (nobody rejected it) and must not be deleted (it records what was believed). Restricting it to PENDING is what stops an importer rerun from overwriting a person's answer. | Low |
| An archive-to-Matter link is weaker than a Submission, and cannot unmake one | One letter can concern several Matters — the corpus has bundles of four resent opinions — and a candidate names only one. The link says the evidence concerns the Matter and nothing more. Withdrawing a link a Submission stands on is a different act with a different bar. | Moderate |
| The second pass's `CONTENT_MULTI_SIGNAL` is **not** an automatic class | ADR 0019 set the bar for a new automatic class as measured precision on the real corpus. Extraction is blocked wherever the real archive lives, so this pass has never run against it: its precision is unmeasured, not merely unproven. | High — one line, once somebody has the number |

## New decisions Stage 2H.2 raises for Koda

| Decision | Owner | When | Notes |
| --- | --- | --- | --- |
| Whether the opinions archive may be extracted under a narrow trusted-source exception | Whoever owns the Secure Pilot Gate + department head | Before the archive's bodies can be searched in production | These are the Chamber's own outgoing letters, pinned by SHA-256, parsed by a PDF-only parser with no network and no execution. That is a real argument for an exception and it is a policy decision, not an implementation detail. Without it the production archive is searchable by metadata only. |
| Whether to promote the second pass to an automatic class | Department head + whoever works the queue | After the first real run | The measurement that would justify it is written down in ADR 0023. Until somebody has that number the proposals go in front of a person, carrying their named signals. |
| Who may record an archive-to-Matter link | Department head | Before the archive is opened beyond migration work | Today it is an administrator, because the archive is migration work. If lawyers are to use the archive as a reference, the boundary and the audit story both need revisiting. |
| What the archive screen should become once the queue is worked through | Department head | When the backlog is finished | It is under `/haldus/` because several hundred unfiled letters do not belong in a lawyer's navigation. When they are filed, the useful surface may be a lawyer-facing one — that is a product decision. |

## Decisions taken by the development agent in the final quality pass

Recorded so they can be challenged rather than inherited silently. No ADR: these
are bug fixes and one operator-facing document, not architecture.

| Decision | Why | Reversibility |
| --- | --- | --- |
| Evidence selection asks the authorization chokepoint, not the Matter | A child override may restrict further than its Matter, so "can open the Matter" never implies "can open everything in it". The submission's evidence picker filtered by Matter alone; `check_evidence_is_usable` does not cover the gap because it refuses evidence *less* restricted than the submission, the other direction. | Low — one queryset |
| APPLIED and SUPERSEDED candidates are not re-decided | A canonical Submission names an APPLIED row as its justification, and SUPERSEDED is the record of a belief newer evidence replaced. The queue never offered the control, which is not the same as refusing it. Correcting one's own earlier answer stays possible. | Low |
| Withdrawing an archive link asks the register, not the link's basis | A reviewed link that a Submission is later filed from keeps its REVIEWED basis, because a person's decision is never downgraded to a derived one — so the basis check protected the derived links and missed the one the register actually rests on. | Low |
| Stale indexed text is reported rather than merely deferred | The signal layer deliberately does not fan out from an Organisation or Tag rename, and documents `rebuild_search_index` as the answer. Nothing told an operator the rebuild was owed, so a deferred cost was a silent one. The check recomputes a bounded sample through the indexer's own composition. | High — one command, one flag to skip |
| `docs/production-readiness.md` is a checklist, never a script | The sequence was assembleable only from four ADRs and a deployment README. Each gate stays a place a human decides; a single command that deployed, migrated, imported and applied would remove exactly the review points that make the operation safe. | — |

## Confirmed still open after the final quality pass

Checked against merged code rather than assumed. Everything else in the
sections above stands as written.

| Item | Status |
| --- | --- |
| Off-host disaster-recovery destination, retention, RPO and RTO | Genuinely open; `deploy/unraid-main/RECOVERY.md` states the contract and picks nothing, and `deploy/unraid-main/OFFHOST-BACKUP.md` is a prepared procedure that waits on the owner's choice of destination |
| Trusted-extraction policy for the real opinions archive | Genuinely open, and no longer blocked on a scanner — there is none (ADR 0072). What it is blocked on now is storage: the run is affordable when PostgreSQL is not behind a parity-protected USB disk. The archive is metadata-searchable meanwhile (ADR 0023) |
| Promotion criteria for `CONTENT_MULTI_SIGNAL` | Genuinely open; the measurement that would justify it is written down in ADR 0023 and has not been taken |
| Global-search behaviour at real corpus scale | **Resolved by ADR 0116 (ENG-010).** Was open because it could not be answered without EXPLAIN on a realistic corpus, and no index had been added on intuition. Measured on synthetic corpora of 17,000–147,000 rows: every search was a sequential scan of the projection, because the tiers were ORed with arms no index could serve. Each arm is now index-servable; a rare word at 147,000 rows went from 1.4 s to 0.14 s, while a word in half the corpus is still, correctly, one parallel pass. Re-measure on the host after the historical import |
| Whether final evidence may be more restricted than its submission | Newly surfaced, and a product question rather than a bug. `check_evidence_is_usable` permits it; a restricted document bound to a normal submission puts its filename on a card everyone can see. Nothing in this pass changed the rule |

## Surfaced by the pre-QA UI round

Two things the screenshots asked for that the domain model cannot currently
hold. Both are recorded here rather than implemented, because each needs a
schema decision and neither belongs in a parallel UI branch.

### A sender or addressee that is not in the institution catalogue

**The limitation, exactly.** `Matter.source_organisations` is a many-to-many
through `MatterSourceOrganisation` to `organisations.Organisation`, and
`Matter.addressee_organisation` is a `ForeignKey` to the same table. There is no
free-text column on either side. A body that is not in the catalogue can
therefore be recorded only by creating an `Organisation` row for it — which
would mean a matter form minting reference data, and a second spelling of a
ministry the first time somebody types one.

**What the UI round did instead.** The duplicate selector is gone: the
disclosure now lists only bodies that are not already offered as chips, and it
says on the page that an institution has to be added under the institution
surface first. Nothing is faked in front-end state, and nothing creates an
`Organisation`.

**Smallest follow-up that would work.** A nullable free-text column beside the
relation, exactly as `Matter.policy_area_other` sits beside
`Matter.policy_areas`: `source_organisation_other` and
`addressee_organisation_other`, both `CharField(blank=True)`, both displayed as
provenance and never matched, counted or reported as an institution. That keeps
the catalogue governed while letting the register record what it was told. It
needs one migration, one service argument and a decision from whoever owns the
institution vocabulary about whether such rows are later reconciled by hand.

| Decision | Owner | Needed by |
| --- | --- | --- |
| Whether an unlisted sender or addressee may be captured as free text, and who reconciles it | Department head + whoever owns the institution catalogue | Before the first real intake of a body outside the catalogue |

### A second, finer topic level below `Valdkond`

The marked-up screens list roughly eighteen working categories — Maksejõuetus,
Raamatupidamine, Intellektuaalomand, Toetusmeetmed, Koalitsioonilepped,
Tarbijakaitse, Digiteemad, Ehitus, Välistööjõud and the rest. Those are not the
nine reviewed `PolicyArea` values, and they should not become them: ADR 0029
settled that vocabulary and `taxonomy/0002` fails closed to protect it.

`taxonomy.Tag` is the model this belongs in and it is already governed —
aliases, deprecation, merge-into, a named owner. It ships empty on purpose, and
the row already in the table above ("Controlled Tag seed, taxonomy owner")
remains the decision. What is new is the evidence: the department is *already*
using a second level informally, and the list above is the closest thing to a
draft vocabulary anyone has produced.

Nothing was seeded, and the UI exposes no tag control, because a checkbox row
over an empty vocabulary teaches people the feature is broken. The follow-up is
a reviewed seed migration plus a control on the Matter form, in that order.

## Surfaced by the Uus teema redesign (2026-08-25)

Three product questions the redesign found and refused to answer for the
department. Each is recorded here rather than decided in code, and each is
named in ADR 0032.

| Decision | Owner | Needed by |
| --- | --- | --- |
| Whether a Matter may be answered to more than one body — `Matter.addressee_organisation` FK → M2M, mirroring what ADR 0025 did for senders | Department head | Before the first real matter that is answered to a ministry and a Riigikogu committee at once |
| Which of `ELi menetluses` and `muu` the duplicated Hetkeseis description belongs to | Whoever owns the Hetkeseis vocabulary | Before the explanations are shown to somebody learning the vocabulary from them |
| Where the supplied `rohkem pole tegevusi plaanis` description belongs, given that it is a closure reason and not a stage | Department head | Whenever the closure control is given an explanation of its own |

### Adressaat as a multi-select

The approved design draws Adressaat as a chip multi-select, on the argument
that a matter can be answered to a ministry and a committee at once, and offers
the single-value chip group as the version to ship if the migration is not
wanted yet. The single-value version shipped.

The layout is unaffected either way — the chips look identical and the long-tail
picker is the same — so this is a schema question and not a design one. ADR 0025
recorded the singular addressee as a *deliberate* decision, and reversing it
touches the edit form, the Teema header, the register, search and the
statistics. It is not something a form redesign may decide as a side effect.

### The two Hetkeseis texts that are not decidable in code

The business descriptions supplied for the ten stages were transcribed sentence
for sentence into `workflow/0006`. Two of them a migration cannot resolve:

- the text supplied for `muu` is word for word the text supplied for `ELi
  menetluses`. Both ship as given. Two stages explaining themselves identically
  is very likely a slip in the source document, but which of the two is wrong is
  a product decision;
- `rohkem pole tegevusi plaanis` came with a description alongside the ten stage
  texts, and it is not a stage: `workflow/0004` reads it as the
  `MONITORING_STOPPED` disposition, because it describes Koda stopping work
  rather than where the external process stands. Its text is recorded verbatim
  in ADR 0032 and is not shown anywhere yet.

The `idee` text as supplied carries an unbalanced parenthesis and is transcribed
as given. Closing it would be a guess about where the sentence was meant to end.

## Surfaced by the Õigusakt field (2026-09-10)

`ÕIGUSAKT` is a canonical Matter field now (ADR 0070), which closes the row in
*Raised during Stage 2A* and opens exactly one narrower question in its place.

### May a source value overwrite a person's Õigusakt?

`Matter.legal_instruments` can be answered two ways: a lawyer chooses it on
`Uus teema`, or the historical register says it and
`canonical_legal_instrument_keys` reads what it says. Both readings exist today.
Neither is applied to the other's records, because nobody has decided what
happens when they disagree — and the disagreement is not hypothetical: the
recurring current-register refresh (`refresh_matter_from_register`, ADR 0045)
runs against Matters people are working on.

Three answers are available and they are genuinely different:

- **the person always wins** — the source fills only an empty field, ever;
- **the source always wins** — the register is authoritative for this column the
  way it is for `Saabus`, and a lawyer's correction is overwritten on the next
  refresh;
- **the source proposes** — a disagreement becomes a review finding rather than
  a write, like the `JÄRGMISEKS` candidates.

Until it is answered: `legal_instruments` is deliberately **not** a keyword of
`refresh_matter_from_register`, so nothing picks it up by accident; no
historical backfill has been run, in any environment; and the era contracts say
`mapped` rather than `authoritative`, which is the contract vocabulary stating
exactly this gap.

**Owner:** department head + reporting owner. **Where it lands:** one keyword on
`refresh_matter_from_register`, one reviewed apply command, and a change of the
era-contract authority from `mapped` to whatever the answer makes true.

### The two spellings the mapping will not read

Seven of the register's 2418 `ÕIGUSAKT` cells carry a value that names no
instrument: six say `EL` and one says `sisendi küsimine VTK ettevalmistamiseks`.
They are preserved raw and given no canonical classification, because `Muu` is
an answer — *the kind is some other kind* — and neither of them gives one.

Nothing needs deciding for the product to work; what a reviewed backfill would
need is somebody saying whether those seven rows should be looked at by hand.
They are listed as data in `UNMAPPABLE_RAW_VALUES` and asserted by test, so they
cannot be lost track of.

### The header text on the 2011–2017 era contracts

Noticed while surveying the column and deliberately **not** changed here. Those
seven contracts declare `header = "ÕIGUSAKT"` for column C, and the sheets in
the department's own working copy head that column «Määrus/ seadus/ dok»,
«Määrus/ seadus/ direktiiv» and «SEADUS, MÄÄRUS, VTK, DIREKTIIV». The column,
its position and its meaning are the ones the contract describes — only the
transcribed heading differs, and it differs only for the years that predate the
`ÕIGUSAKT` spelling.

Whether the contracts should record the heading each sheet actually carries is a
question for whoever owns the era contracts, checked against the *approved
snapshot* rather than against a working copy. This branch changed only the
column's `authority` and `notes`.

## Surfaced by engineering-audit remediation Round 7 (2026-09-26)

### Does a new date chosen in `Muuda` turn a review into a plan? (ENG-021)

`Muuda` on a waiting step (`WAIT` / `MONITOR`) now keeps its kind and date
meaning, because a typo fix was turning «ootame ministeeriumi vastust» into a
late deadline. What the ADRs do not settle is the case where the lawyer
deliberately picks a **different date** in `Muuda`: ADR 0052 §3 says a step saved
from that form is a native `DO` / `DEADLINE`, while ADR 0052 §6 and ADR 0079 §9
say an edit does not re-classify what nobody touched.

Until it is answered the edit keeps what the step is, and the ordinary way to
move a waiting step on is `Vaatasin üle` beside it (ADR 0075, amendment of
2026-09-26). **Owner:** department head. **Where it lands:** one line in
`NextActionForm.as_service_kwargs`, and the test that pins today's behaviour
(`tests/test_wait_monitor_review_path.py`).

### When does an expectation come round for review? (ENG-040)

Every surface now reads one review rule (`app/workflow/lateness.py`): a review
date comes round on the first day of the period it names — *oktoober 2026* on
1 October, an exact date on its own day (ADR 0079 §6). A waiting step whose date
means *expected around* rather than *review on* («vastust oodatakse
III kvartalis») reads the same boundary, because §6 is stated of
`due_for_review`, which has never read the date meaning, and it rejects the
period-end alternative by name. An owner could still prefer that an expectation
come round only once its period is over.

**Owner:** department head. **Where it lands:** one branch in
`app/workflow/lateness.py`'s review rule, which every surface — Minu asjad,
Osakond, Kiirvaade, the register chip and the `REVIEW_DUE` statistic — reads.

## Surfaced by engineering-audit remediation Round 9 (2026-09-26)

### What does «Ava uuesti…» do to an archive Teema? (ENG-005)

**Today.** «Ava uuesti…» is offered on every closed Teema to anybody who may
write, and `reopen_matter` flips `is_open` without looking at `record_mode`. An
imported ARCHIVE row reopened this way is open and still ARCHIVE. The work
model counts only open FULL Matters (`app/matters/work_items.py`), so a step,
a deadline or a Kaasamine wait on it reaches no one's Minu asjad, Osakond or
person page. The register's «Avatud», Statistika's `open_actions` and
`?tegevus=` read `is_open` alone, so they do count it. `set_next_action`
accepts a step on it, because it refuses only a closed Matter.

**What the repository already settles, and what it does not.** ADR 0020 names
the way an archive file becomes live again: per Matter, by a person, through
`reactivate_historical_matter` (reopen and promote to FULL together, with a
written reason). It refuses a row carrying a real recorded closure and sends
that row to «the ordinary reopen route», which is the route that produces an
open ARCHIVE row. *Who* may record that written reason is itself still open
(the Stage 2I row above: «Who may record a carry-over attestation»). Neither
answer is the development agent's to choose.

**Option A — reopening an archive Teema makes it current work.** «Ava uuesti…»
on an ARCHIVE row goes through the attested reactivation: the reason typed
there is the attestation, and the Teema becomes FULL and open. It then appears
in Minu asjad, Osakond and every work count, and its steps are ordinary work.
Reporting: the register, Statistika and the work queues agree, because there is
no open ARCHIVE row any more. Import: every imported row carries the button,
so after the historical import roughly 5,000 files can each be made current
with one click, and each click is audited with its reason.

**Option B — an archive Teema may be reopened but not worked.** «Ava uuesti…»
keeps today's behaviour on an ARCHIVE row, but it accepts no new step, deadline
or wait until somebody promotes it deliberately (a separate, attested action).
Reporting: «Avatud» and `open_actions` must then say whether they include
archive rows, or narrow to open FULL. Import: nothing becomes current work by
accident. Reading an old file and adding a note to it stays possible, but
working on it takes a second, explicit step.

**Technical recommendation: A**, limited to rows without a real recorded
closure (which is exactly the set `reactivate_historical_matter` accepts). It
is ADR 0020's own exception path, it removes the "open but not current" state
rather than labelling it, and the work model, the register and Statistika then
need no second definition of "open". A row *with* a real recorded closure still
needs an answer under either option.

**Owner:** department head. **The one question:** when a lawyer presses
«Ava uuesti…» on an archive (register-imported) Teema, should it become
current work at once, with the reason recorded as the carry-over attestation
(A), or reopen only as an archive record that takes no new work until it is
separately promoted (B)?

**Where it lands:** `reopen_matter` / the `reopen` view and
`matter_banner.html`, `set_next_action`'s refusal, and — under B —
`app/reporting/selectors/activity.py::open_actions`, `?tegevus=` and the
register's «Avatud» label.

## Surfaced by the post-audit round (2026-11-12): fields Lovable owns (TL-01 = LS-04)

Since 11.11 the nightly synchronisation puts Lovable's value back over a local
edit (`lovable_sync.FIELD_POLICY`, reason `RESTORED`). So on a synchronised
Teema the source-owned fields are now read-only on every surface and refused by
the services (`app/matters/source_ownership.py`): title, Vastutaja, Hetkeseis,
the current step, Arvamuse tähtaeg, the Koja-algatus mark, Õigusakt, Saabus,
Lovable's own commencements, closing and reopening. Each exception below is
implemented in its **conservative** form unless the row says it was decided (refused, or kept exactly as before);
each is the owner's to change.

| # | Exception | Implemented now | If the owner wants it editable |
| --- | --- | --- | --- |
| E1 | A lawyer's own Järgmiseks where Lovable's `jargmiseks` is blank | Refused, with «Lovable'is pole järgmist tegevust märgitud; uue tegevuse saab määrata Lovable'is.» A dated planned action beside an existing step is still allowed. | The sync must stop cancelling a step it did not derive while `jargmiseks` stays blank (a sync rule change, re-rehearsed on the production copy). Otherwise the step is cancelled every night. |
| E2 | «✓ Tehtud» on Lovable's current step | Refused (the toolbar is not drawn). An opinion follow-up check is still finished as before. | The note is kept, but the night creates the same step again until Lovable changes. Lawyers would see the step come back after they finished it. |
| E3 | «Lõpeta teema» on a Teema Lovable still shows open (and «Jätkub teemas») | Refused. **TL-02 decided 12.11.2026** (docs/adr/0213 §10.13): while Lovable shows the Teema *closed* and the closure is held for Juristid-only work (`LOCAL_WORK_AT_CLOSURE`), the lawyer's own «Lõpeta teema» is allowed through E11 — the hold frees the closure — and the next night sets Lovable's reason. | The night reopens it and drops the successor. The follow-ups a closing ended are still not restored on a reopening; TL-02 makes that unnecessary for source closures (they hold instead of cancelling), not for a person's own. |
| E4 | «Ava uuesti» on a Teema Lovable shows closed | Refused. The banner says «Teema avatakse uuesti Lovable'is.» | The night closes it again. Only a change in Lovable reopens one. |
| E5 | Ending Lovable's opinion request in Juristid | **Allowed** as answered or declined, because the night holds that case and does not undo it (`ANSWERED_IN_JURISTID`). Withdrawing it is refused. Setting, moving or replacing the date is refused. | Confirm that answered and declined stay allowed. Withdrawal would be undone by the night. |
| E6 | `Uus hetkeseis` offered inside Juristid-only composers («✓ Tehtud», Koja arvamus, menetluse areng) | The composer is still drawn. Choosing another stage refuses the whole save with the Hetkeseis sentence. | Either hide the stage choice on synchronised Teemas (UI follow-up), or let the composers move the stage and accept the nightly restore. |
| E7 | Lists: the owner select on register/Osakond rows and «Nihuta kuupäeva» on Minu asjad | Still drawn. The server refuses, and the person sees the reason. | UI follow-up: hide them for synchronised rows. This costs one query per list (`lovable_sync_state` prefetch). |
| E8 | Õigusakt «Muu» text, and moving between non-initiative tracks | The «Muu» text is disabled with the instrument on «Muuda teemat». Moving between two non-initiative tracks stays editable, because Lovable states only *initiative or not*. | Nothing is needed unless the owner wants the «Muu» text editable on its own. |
| E9 | When the lock applies | **Decided by the owner (12.11): while the synchronisation follows Lovable, in COMPARE as well as APPLY** (`LovableSyncControl.mode`, `source_ownership.FOLLOWING_MODES`). Lovable is the source in both; an edit made in COMPARE would be put back on the first APPLY night, so it is refused now and the markers are drawn. This replaces the lead's APPLY-only choice of the same day. Final cutover (`cut_over`, always OFF) unlocks for good: Juristid is the source. **Exception, awaiting the owner's confirmation: OFF is unlocked.** OFF is the operator's pause (no night runs, `PAUSED`), and it is kept as the one lever that unlocks the Teemad: it unlocks **all** of them at once, whereas no setting unlocks a single one (E13). The cost, plainly: an edit made while OFF is put back on the first APPLY night after it. (A never-activated install locks nothing either way: the lock needs a `LovableSyncState`.) | Lock in OFF too, so only cutover unlocks; a paused sync then leaves every synchronised Teema read-only until it resumes or is cut over. |
| E10 | The closed historical register (`lovable-history`) | Covered: reopening and the other fields are refused, the same as on `is_authoritative`. | Exempt the archive. A reopened history Teema is closed again by the night. |
| E11 | A field the night holds with an open technical hold (`lovable_sync.TECHNICAL_HOLDS` on the latest reading: an unknown owner, an unmapped stage, a missing successor, a closure held for Juristid-only work (TL-02), …). A closure held for Juristid-only work frees the closing **and the stage (Hetkeseis)** while it stands; once the Teema is closed it frees nothing more, so «Ava uuesti» stays refused after a release or the lawyer's own closure. Under a stage hold in which Lovable itself closes the Teema (a held closure, «lõpetatud» with no reason, any successor hold), the lawyer's own «Lõpeta teema» also ends Lovable's current step with it, even though the step stays locked on its own (docs/adr/0213 §10.13). | **Editable**, because the night never restores over a hold. The page says why: «Lovable'i väärtus on ootel, seega saab siin praegu muuta: …». The lock returns when the hold clears, and Lovable's value then wins. | Lock it anyway. A held field would then be correctable only in Lovable. |
| E12 | A person's planned Tegevus when the current step ends (`promote_next_planned_action`) | **Not promoted** on a locked Teema. It stays planned, because the step is Lovable's and the night would cancel a promoted one. This was chosen over documenting the promotion, as the lower risk. | Promote as before, and accept that the night cancels it. |
| E13 | Removing a Teema from Lovable's authority | The only person path is **deletion** (`delete_matter`, with its cohort retirement, docs/adr/0165). No setting unlocks a single Teema. | A per-Teema «leave the register» decision, if the owner wants one. |
| E14 | UI follow-ups (not blocking) | The stage choice inside the Juristid-only composers (E6), and the list surfaces (E7), are still drawn and refused on save. | Hide them on locked Teemad. |

**Owner:** the owner (Kaur), with the department head for E1–E3. **The
question:** which of E1–E10 should change from the conservative default?
