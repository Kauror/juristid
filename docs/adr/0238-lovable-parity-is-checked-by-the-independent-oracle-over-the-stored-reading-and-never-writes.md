# 0238 — Lovable parity is checked by the independent oracle over the stored reading, and never writes

Date: 2026-11-28 · Status: Implemented (R98-12, R98-13) and **deployed with release 98** (`439b9b0c`,
29.11.2026, migration `legacy_import/0034` applied); amended by r99 (`681385f2`, deployed 29.11.2026) and
r101 (`17b66402`, deployed 30.11.2026), see the amendments below. The verifier is an operator command; no
schedule is added.

Builds on 0213 (Lovable is the source of truth for its owned fields) and the contract suite's oracle
(audit §D.2). The 210-field manual comparison of the readiness review becomes a repeatable capability.

## Decisions

1. **The oracle moved into the application** (`app/legacy_import/parity/oracle.py`, `vocabulary.py`), with
   import aliases left in `tests/lovable_contract/` so every existing test is unchanged. Its independence
   rule (I-6) is kept and now guards the new location: it may import only its own package, never
   `lovable_sync`/`lovable_reading`, and I-7 (synthetic data only) still scans both files.
2. **`verifier.py`** gives the oracle a source view built from the newest SCHEDULED `LovableSyncSnapshot` —
   evidence the nightly cycle already holds — so routine verification makes **no request to Lovable**. It
   names the oracle's verdicts in the brief's words: MATCH; EXPLAINED_DIFFERENCE (a value Juristid cannot
   represent by the approved contract); HELD (a closure held for Juristid-only work, recorded); MISMATCH;
   UNVERIFIED (not compared: parity over nothing is no evidence). «Clean» means no mismatch **and** no
   unverified Teema.
3. **`manage.py lovable_parity [--sample N --seed S] [--record]`**: whole cohort or a reproducible sample
   (a seeded hash ordering, same result on any machine). Exit 0 clean, 1 a mismatch/unverified, 2 no
   reading. `--record` keeps `LovableParityReport`: counts and **(reference, field) pairs only** — never a
   title, a name or a step. The verifier only reads (tested by capturing its SQL: no INSERT/UPDATE/DELETE).
4. **Haldus**: the overview carries one line for the latest report (none yet → unknown; a mismatch →
   attention). The run, hold and limit diagnostics of Haldus → Lovable already exist and are unchanged:
   ordinary limit 100, handover limit 150, no breaker is weakened, no hold is resolved.

## What this does not prove

* It compares Juristid with **the reading the cycle took**. A Teema edited in Lovable afterwards is not a
  failure of the previous night, and this command cannot see it; a fresh independent reading is a separate,
  operator-triggered step that is not built here (it would add Lovable traffic, which the brief forbids as a
  routine). The report carries the reading's timestamp and digest so the claim is exactly «as of that reading».
* Juristid-side changes after the run (a person editing a Lovable-owned field before the next APPLY) show as
  MISMATCH; the page cannot tell them from a failed write without the audit trail.
* The 2026_13 reopening/commencement-ordering anomaly is **not** assumed resolved: the first scheduled
  verification of r96 is read by the deployment agent, and any defect it confirms is a separate correction.

## Fresh-read mode and the Haldus panel (28.11.2026)

`manage.py lovable_parity --fresh [--sample N --seed S]` takes one new consistent reading of
Lovable through the synchronisation's own read-only access (`lovable_source`: GET only, fixed
tables and columns, bounded paging, index-cohort-index-cohort consistency check retried a bounded
number of times) and compares it with the independent oracle (`app/legacy_import/parity_fresh.py`;
the oracle and verifier import nothing from the planner). It is started only by an operator: no
page, schedule or hook calls it, and the page reads no source. Reports say whether they are
**snapshot** parity (the stored night reading) or **current-source** parity (a fresh reading), the
reading's time, the sample size and the eligible population, and the five counts. A fresh reading
is compared with the stored one, so a Teema edited in Lovable since the night is a **source
change** (changed, new, gone, reopened, closed → `CHANGED_SINCE_SYNC`), not a defect; with an
unchanged source a difference stays a MISMATCH. A reading that cannot be made consistent, a
refused source, a synchronisation running or moving Juristid during the comparison leave it
UNVERIFIED with a code and never green. A clean sample is not register parity; an empty
comparison is not a success; held and unverified differences are never green.

Not covered, said on the page and here: the oracle states the approved contract's Lovable-owned
fields and reports `KNOWN_DIVERGENCES` as explained, not matched; Juristid-side edits made by a
lawyer *during* a comparison are not detected (only synchronisation activity is); a field the
oracle does not compare (the source's notes) is not verified.

Haldus → Lovable shows, from the run ledger and the report rows: the latest attempt and the latest
successful APPLY, populations, changes, holds, conflicts, failures, read-back failures, the
ordinary, restore, handover, new-topic and closure-hold limits (used / allowed), the backup set and
its level-2 state, and both verifications apart, each with current / outdated / incomplete; every
listed discrepancy links to the existing differences page (and, for a hold, the release page) and
to the Teema only for a reader who may already open it. Nothing resolves itself and nothing is
written to Lovable.


## Amendment 2026-11-29 (r99): the oracle corrections from stored-snapshot report #1

Report #1 (29.11, reading `149451ef8905…`, 30,914 comparisons) listed 1,067 mismatches; the
diagnosis (`_worklogs/release-98/R98-PARITY-DIAGNOSIS.md`) found 1,065 to be the oracle's own and
2 genuine. Four corrections, each restated in the oracle (I-6 still holds: `oracle.py` imports
nothing outside `app.legacy_import.parity`):

1. **Owners (998).** The oracle matched only an active account with an equal casefolded display
   name, so a name the reviewed import pairs resolve read as unresolved and the former name was
   expected. It now resolves over the reviewed reference data itself (`oracle.OwnerReference`):
   a pinned `LovableOwnerAlias` (that person, if active), else the reviewed (source name, person)
   pairs carried in each synchronisation state's owner baseline (`applied["owner"]`; an
   operator's `resolved` choice and an `import_held` pairing are not reviews of who a name is),
   else exactly one active account whose display name folds to the same name — folding case,
   repeated spaces and õäöüšž only, as ADR 0220 §3 states. Two candidates is no answer; a person
   who may not hold current work (not a specialist or department head, staff, superuser) is no
   answer. The former owner's name is expected only when there is no answer.

   **Why this is not the planner's verdict.** The engine's `OwnerResolver` is *not* reused: the
   oracle reads the same reference tables (aliases, owner baselines, accounts) — the data people
   reviewed — and restates the rule over them. It never reads a decision, an outcome, a hold or
   the planner's answer, so an engine that resolves a name wrongly, or keeps a former name for a
   name that resolves, is still a difference (tested). Limitation, stated: an owner baseline is
   written by the import's reviewed people map and then by each applied night, so a pairing the
   engine itself applied becomes reference data for later readings; the oracle checks the
   current reading against it, not the history of how a pair arose.
2. **Stage links (63).** A link joins two Teemad, so the stored reading carries it in both
   bundles; `verifier.view_from_snapshot` read it twice and every successor looked like two.
   Identical (prev, next) pairs are now one link; a distinct second successor is still a second
   link and the lifecycle still a difference (tested).
3. **OneNote link (1).** Compared trimmed only (`str.strip()`, as the engine stores it); inner
   whitespace is part of a link, so a link whose inner spacing differs is still a difference.
4. **Commencements on a closed Teema (3).** By contract (ADR 0213 §10.6, as amended by §15 on
   29.11) commencements are not written on a Teema that is closed **before and after** the
   night. The oracle restates that from Juristid's rows: the Teema is closed now, and closed
   before the compared reading was taken (`closed_at` ≤ the reading's `taken_at` — in fresh mode
   the stored reading's — or no `closed_at`: closed since its import). A commencement
   difference there is the new verdict **`NOT_WRITTEN_CLOSED`** (verifier class
   **`NOT_WRITTEN_BY_CONTRACT`**): a permitted non-write, neither MATCH (nothing was verified)
   nor MISMATCH. A Teema reopened that night is open and compared — the two genuine
   differences (2025_205, 2026_105) stay MISMATCH until the corrected night writes them — and a
   Teema the night closed is compared too (its commencements are written before the closure).

**Verdicts are now five kinds kept apart:** verified MATCH; EXPLAINED_DIFFERENCE (not
representable) and UNVERIFIED (not compared); NOT_WRITTEN_BY_CONTRACT; HELD; MISMATCH.
`NOT_WRITTEN_BY_CONTRACT` is not a failure (`Report.clean` ignores it, as it ignores
EXPLAINED_DIFFERENCE) but it is never silent: the command prints each (reference, field) pair,
the Haldus → Lovable panel shows its count and an explanation, and a green headline names it.

**Storage: no migration.** `LovableParityReport` keeps verdict counts in its existing `counts`
JSON (no choices on any column), so the new class is one more key there; like
EXPLAINED_DIFFERENCE its pairs are printed, not stored. Reports recorded before r99 have no such
key and read as 0.

**Expected over report #1's reading** (the isolated diagnostic `parity-corrected-diag.py`,
reproduced in shape by `tests/lovable_contract/test_parity_oracle_r99.py`): MATCH 24,816,
EXPLAINED_DIFFERENCE 6,093, NOT_WRITTEN_BY_CONTRACT 3, MISMATCH 2 — the 2025_205 and 2026_105
commencements. Report #1 itself stays as recorded.

## Amendment 2026-11-30 (r101): what the oracle compares, and what it can confirm (audit r99, J-15)

The r99 audit (`JURISTID-AUDIT-R99-2026-11-29`, findings INTA-01..05, INTA-07, INTA-10, CODE-04,
CODE-05) showed the oracle calling some things matched that it could not confirm, leaving
uncompared some things the contract decides, and ending a whole run on one unreadable value.
Each correction is restated in the oracle; I-6 still holds (the oracle imports nothing outside
`app.legacy_import.parity`), the r99 corrections are kept, and nothing is written. No
migration: the verdict classes and the report columns are unchanged.

1. **An engine-written pairing is never proof (INTA-01).** r99 resolved an owner name over the
   (source name, person) pairs in the states' owner baselines (`applied["owner"]`). Those are
   seeded by the import and then rewritten by every applied night, so a wrong pairing the engine
   learnt would confirm itself (audit mutation M2: MATCH). The oracle now confirms a person only
   from data a person wrote: a pinned `LovableOwnerAlias`, else exactly one active account whose
   display name folds to the name (ADR 0220 §3 folding). A name only the baselines pair is
   **unconfirmed**: an owner who is the paired person, with no former name, is
   EXPLAINED_DIFFERENCE — never MATCH; another person, or a lost name, is still a MISMATCH; an
   account that answers to the name but is not the engine's pairing is a MISMATCH.
   *Effect:* report #1's 998 pair-resolved owners stay non-mismatching but move from MATCH to
   EXPLAINED (owner and former owner) until their names are pinned as aliases — pinning is how
   they become verified again (decisions J-15).
2. **Owners are compared by account (INTA-02).** `observed` reads `owner_id` and `expected` names
   the person's primary key; a second account with the same display name is another person. The
   report still stores (reference, field) pairs only.
3. **«lõpetatud» is compared (INTA-03).** ADR 0213 §10.4 rule 4 decides it: any closure is it.
   Closed in Juristid (any disposition, any continuation) is MATCH; open is MISMATCH — also when
   the night holds it as `CLOSURE_REASON_UNKNOWN`, because that is a difference a person must
   resolve, not one the contract explains. The stage stays not representable (Lovable states
   none). *Effect over report #1's reading:* lifecycle EXPLAINED −1,823 and MATCH +1,823 (all
   1,823 were closed in Juristid on 29.11, so no new MISMATCH is expected).
4. **A blank OneNote link is compared (INTA-04).** The 1,484 links the r98/r99 documents called
   «non-https» were all **blank** in Lovable (no link), not links of another scheme. Blank in
   Lovable and no link in Juristid's newest Lovable reference is MATCH; a link Juristid still
   holds against Lovable's blank (the night's `LINK_REMOVED` hold) is MISMATCH. Only a non-blank,
   non-https link (`http:`, `onenote:`) is EXPLAINED_DIFFERENCE. *Effect:* onenote_link
   EXPLAINED −1,484 and MATCH +1,484 (all 1,484 were blank on both sides).
5. **The green headline says what was compared; a stored report goes stale (INTA-05).** With
   explained differences the green headline reads «Võrreldud väljad on kooskõlas (selle lugemise
   järgi); N välja M-st jäi võrdlemata (selgitatud erinevus, ei ole kontrollitud kooskõla)»;
   «Kogu register on kooskõlas» is shown only when nothing was left uncompared. A stored-reading
   report is **outdated** when a newer scheduled reading exists (a failed night's too, not only a
   successful APPLY's) or when its reading is older than 26 h (the nightly job's own staleness,
   `lovable_sync.STALE_AFTER`) — so the overview is never «ok» once the nights stop. Read from the
   existing report and run rows; no migration.
6. **One unreadable value never ends a run (CODE-04).** An impossible day («31.2.2026» in
   `valja`, «2026-02-31» in any dated column) is no day: a sent statement is held (as the
   engine's `SENT_VALUE_UNREADABLE`), another column reads as blank. Any other failure on one row
   makes that Teema alone UNVERIFIED («unreadable: <kind>») and the comparison goes on.
7. **Five readings the oracle and the engine read differently (CODE-05)** — never reconciled by
   copying the engine and never by importing it:
   * (a) «Jõustunud», «Rohkem ei tegele», «rohkem pole tegevusi plaanis» — **decided** (ADR 0213
     §10.4 rules 2–3: `CLOSURE_BY_STATUS`, compared with case and spacing aside): the oracle now
     closes with the stated reason (`CLOSING_WORDS`, restated); the stage is compared only for
     the exact form label. «joustunud» (no diacritic) is no contract spelling: held by the
     engine, not representable to the oracle. The test runs both side by side.
   * (b) «12.3.2026.» — **decided**: a closing full stop is set aside exactly as for «ei
     saatnud.»; the oracle reads the day. «Ei saatnud!», ««ei saatnud»» — **not decided** (which
     punctuation is «around» the words is LV-03's question): held, listed in `KNOWN_DIVERGENCES`.
   * (c) «Kindla kuupäevaga» at «ootan jõustumist» — **not decided**: the approval lists adopted
     stages by the form's labels; the engine's reviewed vocabulary also reads the older label as
     adopted. A fixed commencement at a non-blank label outside Lovable's form vocabulary is
     EXPLAINED (not compared), no longer a false MISMATCH.
   * (d) «Vastutaja puudub» in `vastutaja` (not `uus_vastutaja`) — **not decided**: the engine
     treats it as a name; the former owner is EXPLAINED, no longer a false MISMATCH.
   * (e) a repeated commencement row — **decided** (ADR 0213 §10.6: a set by kind, day and scope
     note): the oracle states it once. A duplicate *in Juristid* is still a difference.

   The open questions are in `_worklogs/overnight-2026-11-29-30/decisions/J-15.md`.
8. **Independence, stated honestly (INTA-07).** The comparison rules are independent; the
   **reading** is not entirely. The fresh mode reads Lovable through the synchronisation's own
   read-only reader (`lovable_source`), so a reader defect (a lost child row, a mis-mapped
   column) reaches the night and the fresh comparison alike; and the oracle joins a row to a
   Teema through the state's `source_id`, which the synchronisation writes. Two guards now: I-6
   extends to `verifier.py` (the oracle package only) and `parity_fresh.py` (the oracle package,
   `lovable_source` and the models only — never `lovable_sync`, `lovable_reading`,
   `lovable_pilot`); and `compare` checks identity instead of assuming it — a state whose
   reference, or whose Teema's reference, is not the row's number is UNVERIFIED («identity
   mismatch»). A second, independent reader is not built in r101. *r103 (PK-14, INTA-07 (3)): fresh mode now recounts each snapshot table's rows per Teema by a minimal second path (transport only, key columns only) and makes every comparison a drift reaches UNVERIFIED, never MATCH; when the topic index count differs the whole comparison is UNVERIFIED with `ROW_COUNT_DRIFT`.*
9. **The recorded population is the compared one (INTA-10).** `manage.py lovable_parity` records
   as eligible every operational topic **and** every Teema a state names — the oracle's own
   population and the fresh mode's — so a full report reads «eligible = teemad», and a sample can
   draw a historical Teema.

**Unchanged:** the verdict classes, the 100/150 limits, every hold, the r99 corrections (one link
per stage link, the trimmed OneNote link, NOT_WRITTEN_BY_CONTRACT on a Teema closed throughout)
and r100's register-ARCHIVE promotion (ADR 0213 §16: the oracle compares Lovable's fields, not the
record mode, so a promoted Teema reads exactly as before). Tests:
`tests/lovable_contract/test_parity_oracle_r101.py`, the extended I-6 in
`tests/lovable_contract/test_contract_invariants.py`, and `test_parity_oracle_r99.py` (A_PAIR now
EXPLAINED, commented INTA-01).

## Amendment 2026-11-30 (r104): the owner's decisions on the open parity questions (J-15 D1–D6)

The owner approved on 30.11.2026 (`_worklogs/r103/OWNER-DECISIONS.md` item 4,
`_worklogs/overnight-2026-11-29-30/decisions/J-15.md`): D1 option A and the recommendations for
D2–D6. I-6 holds unchanged (the oracle imports nothing outside `app.legacy_import.parity`); the new
read-only `parity/evidence.py` and `manage.py lovable_parity_evidence` are guarded by it too. No
migration, no setting, no host script.

1. **D1 A — who an owner name is, from independent evidence only.** A pinned `LovableOwnerAlias`
   confirms a name to the oracle only when its note states the evidence: «Tõend: <kind>:
   <reference>», kind one of `konto` (the person's account record), `personal` (the Chamber's staff
   record), `lovable` (Lovable's own user/profile record), `onenote` (the register page) or
   `dokument` (a document naming the person so), with a reference a person can look up. The
   synchronisation's pairing (`applied["owner"]`, a night's decision) is **not** a kind and never
   evidence. An alias without stated evidence is **UNVERIFIED**: like the engine's pairing it only
   explains an owner who is its person (EXPLAINED_DIFFERENCE, never MATCH); another owner is still a
   MISMATCH. The engine is unchanged: it reads every alias as before (ADR 0220 §3).
   *Former colleagues* (a name with no active account — the audit's 18 names, 961 Teemad) are
   **not** pinnable (`pin_owner_name` refuses a person who may not hold work) and need no alias: the
   night keeps the name as the former owner's (owner decision 14.11.2026), the oracle compares
   that (MATCH) and the owner stays not representable. The ≈2,000 comparisons D1 can make
   verifiable are report #1's group A — 998 Teemad whose owner name only the engine's pairing
   answers (one source name, R98-PARITY-DIAGNOSIS) — owner and former owner each.
   *Mechanism:* `evidence.OWNER_NAMES_SQL` lists every owner name in the newest stored reading with
   the oracle's answer (`CONFIRMED_ALIAS`, `ACCOUNT`, `UNVERIFIED_ALIAS`, `PAIR_ONLY_UNVERIFIED`,
   `NO_ACTIVE_ACCOUNT`, …), the engine's paired person shown as *not evidence*, and how many Teemad
   become verifiable once the name is confirmed. A technical administrator checks each
   `PAIR_ONLY_UNVERIFIED` / `UNVERIFIED_ALIAS` name against an independent record and pins it in
   Haldus → Lovable'i nimed with the «Tõend: …» note; a name no record confirms stays unverified.
   *Effect:* an existing alias without such a note moves from MATCH to EXPLAINED until its note
   states evidence (`evidence.ALIASES_SQL` lists them).
2. **D2 — quotes and a closing «.» or «!» around «ei saatnud»** («Ei saatnud!», ««ei saatnud»»,
   „ei saatnud“) are «ei saatnud» (NOT_SENT), in the oracle and in `vocabulary.TREATMENT` (LC-V1
   checks the engine agrees). A leading «!», a comma, a colon, «?» or «…» stay held
   (`KNOWN_DIVERGENCES`).
3. **D3 A — the older `hetkeseis` labels are the same stages**: «ootan jõustumist» (awaiting
   entry, adopted), «Eesti seisukoht», «ootan ELi õiguse ülevõtmist»
   (`vocabulary.LEGACY_HETKESEISUD`, restated from the reviewed vocabulary, ADR 0148 §2 / 0131 §9;
   LC-V1 checks the engine's mapping). Stage, lifecycle and commencements are compared there; a fixed
   commencement at «ootan jõustumist» is KNOWN_DATE. A label outside both lists is still not
   compared.
4. **D4 — «Vastutaja puudub» names no one in `vastutaja` too.** Measured first:
   `evidence.NO_ONE_SQL` counts the Teemad by column and those still carrying the words as the
   former owner's name (`NO_ONE_TEEMAD_SQL` lists them). Then the engine (`operative_owner`, both
   the reader and the night) and the oracle read it as no one: no former owner's name. *Effect:* on
   the first night after deployment each Teema that carries «Vastutaja puudub» as its former
   owner's name has it cleared — one changed Teema each, counted toward `MAX_CHANGED_MATTERS`
   (100); until that night the oracle reports those former owners as MISMATCH. The coordinator runs
   the query before deploying and, above ~90 such Teemad, plans a supervised run.
5. **D5 / D6 — unchanged, MISMATCH.** A blank Lovable link while Juristid keeps one, and
   «lõpetatud» open in Juristid, stay differences a person must resolve.

Tests: `tests/lovable_contract/test_parity_decisions_r104.py` (before/after per decision, the
evidence SQL run over the same fixtures and agreeing with the oracle), the updated r101 cases (each
change commented with J-15), LC-V1, and I-6 extended to the evidence module.
