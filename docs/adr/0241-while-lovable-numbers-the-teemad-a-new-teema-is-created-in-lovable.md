# 0241 — While Lovable numbers the Teemad, a new Teema is created in Lovable

Date: 2026-11-29 · Status: **Amended by the owner on 2026-11-30** — the creation restriction of 29.11 is
**superseded** (see «Owner's decision 2026-11-30» directly below). The collision analysis of 29.11 stands;
the remedy changed from «refuse native creation» to «number native Teemad in Juristid's own namespace».
Implemented on r102 (`feat/r102-native-namespace`); migration `matters 0053` (additive).

## Owner's decision 2026-11-30 — supersedes the 29.11 restriction

> «Preventing reference collisions was correct. Disabling native creation was not.»

**Numbering authority is separated from creation authority.** Lovable stays authoritative for its own
register and its `YYYY_N` numbers; Juristid creates Teemad again through every door.

1. **Creation is restored, with its established presentation:** the top bar's «+ Uus teema», Saabunud's
   «+ Lisa saabunud materjal» and «+ Uus teema», «Loo esimene teema», Monitooring «Uued eelnõud» →
   «Uus teema», the MCP `create_matter` prepare/approve flow, and every manual and assisted intake. The
   guard's refusal paths are removed from the views, MCP and `create_matter`
   (`app/matters/creation_authority.py`, `templates/matters/creation_paused.html`, the context processor's
   `native_creation_paused`/`lovable_register_url`, and the settings
   `JURISTID_NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE` and `JURISTID_LOVABLE_REGISTER_URL` are gone). The
   pages that draw the bar lose the +1 query the guard's read cost. J-06 (a save never silently loses a
   staged file) is unchanged.
2. **Juristid's own namespace, «J-YYYY-NNN».** While Lovable holds the numbering — an established register
   (a control row following Lovable or one that has ever run) not cut over: APPLY, COMPARE *and* OFF —
   `create_matter` numbers a native Teema from `NativeMatterReferenceSequence` (per year, row-locked) into
   `Matter.native_reference_year` / `native_reference_number`, shown «J-2026-001»
   (`app/matters/reference_namespace.py`). It never reads, advances or blocks `MatterReferenceSequence`.
   Without a Lovable register, and after the final cutover, the familiar `YYYY_N` sequence is used, which by
   then stands beyond every number Lovable gave. Existing Teemad keep their references.
   * **Why separate columns rather than a namespace column beside `reference_year/number`.** Some sixty
     modules read the `YYYY_N` pair as Lovable's identity — the night's `REFERENCE_TAKEN`
     (`lovable_sync._reference_hold`), the identity counts, the parity oracle, the pilot/rebase planner,
     OneNote and Postipoiss matching, register outreach, the historical importer. With the native number in
     its own columns every one of them is correct by construction (a native Teema has no `YYYY_N`), none
     needs a namespace filter somebody could forget, and the r101 code (code-only rollback) sees a native
     Teema as one without a `YYYY_N` reference instead of as a duplicate `2026_1`.
   * **Why «J-2026-001».** A letter first and hyphens, never an underscore: `Matter.parse_reference`,
     Lovable's `YYYY_N` pattern and the importers' patterns cannot read it as `YYYY_N`, and a person reading
     the register tells the two apart at a glance. Three-digit padding; readers also accept `J-2026-1`,
     `J 2026 1`, `J_2026_001`, `J2026-001` (`Matter.reference_q`). A bare `2026-1` stays Lovable's `2026_1`.
     One known edge: the OneNote title scanner's informational `reference_tokens`
     (`onenote_capture._REFERENCE`) would note «2026-001» inside a OneNote page title naming «J-2026-001»;
     it links nothing.
   * **Readers that accept both namespaces:** search and Ctrl+K (exact-reference tier; the search
     identifiers index `J-2026-001` and `J-2026-1`), the register's `q`, MCP `resolve_matter`,
     Monitooring's «Seo» and `teema=`, the Osakond changes search, the test-data purge, exports and
     Statistika rows (`display_reference`). Database: partial unique
     `(native_reference_year, native_reference_number)` and a together-check, both on the new columns only.
3. **Native Teemad are full records owned by Juristid** — documents, assignment, classification, steps,
   dates, opinions, meetings, notes, notifications, related Teemad, closure and reopening, search, filters,
   exports, MCP reads and approved writes, Minu asjad and Osakond. Source-ownership locks key on the
   synchronisation state (`source_ownership.ownership`), which a native Teema never has.
4. **Sync isolation (Lovable is one-way).** Nothing writes to Lovable. A native Teema is never enrolled in a
   cohort, never overwritten, never retired or deleted for absence from Lovable, and never matched to a
   Lovable topic by title or number: the night matches by Lovable id and `YYYY_N` only, and
   `REFERENCE_TAKEN` reads only the `YYYY_N` pair. Lovable's next sequential topic imports however many
   native Teemad exist (`tests/lovable_contract/test_lc_native_namespace.py`). The final cutover path is
   unchanged.
5. **Test data.** The existing classification is reused: `Matter.data_class` TEST («Testandmed»), allowed
   only on natively created Teemad (`validate_test_classification`, constraint
   `matters_test_data_is_native`). `Uus teema` offers an unticked «Testandmed» box to the **department head
   persona and a verified administrator only** — the owner works through the shared gate's personas, and
   ADR 0067's reason for taking the box off the lawyers' daily page (there it could only be ticked by
   mistake) still holds for specialists, whose form has no such field (a forged `is_test_data=on` creates
   REAL work). Natives are never auto-classified. TEST records carry the TEST badge, are excluded from
   official statistics and reporting by the existing `real_data()` populations, and are inspectable through
   the register's existing «Andmeklass» filter (Kõik / Päris / Test); Statistika itself has no TEST view and
   none is built. `register_watch.outbound.may_send` (register-watch AI) refuses TEST Teemad. The test-data
   purge command is unchanged and now also accepts a `J-YYYY-NNN` name; nothing is deleted.
6. **Reversibility.** The migration is additive; rollback is code-only (r101 on the r102 schema: the new
   columns are NULL in every row r101 writes, which both new constraints accept; r101 shows a native Teema
   without a reference and, with its guard, refuses new native creation).

The 29.11 decisions below are **superseded** where they restrict creation (decisions 1–4 of 29.11 and the
«Decision» section's guard); their collision analysis and the importers' bypass remain the record of why.

## Owner's decisions (2026-11-29) — superseded on 2026-11-30 (creation restriction)

1. **The guard stands throughout Lovable's authority over the numbering:** APPLY, COMPARE **and OFF**. A
   temporary pause of the synchronisation does not transfer the numbering authority. «Established» = a
   sync-control row that follows Lovable or has ever run (`creation_authority.creation_block`); it is one
   indexed read.
2. **Only the explicit final cutover restores native creation.** An independent installation without an
   established Lovable register (no control row, or an OFF row that never ran) is not affected.
3. **The creation buttons are hidden while the guard stands** — the top bar's «+ Uus teema», Saabunud's
   «+ Lisa saabunud materjal» and «+ Uus teema», the empty state's «Loo esimene teema», and Monitooring's
   «Uus teema» on a candidate row (replaced by a note). No prominent button leads only to a refusal. Cost:
   at most one lazy read of the control row on a page that would draw such a button for a writer.
4. **Every other guard stays:** the direct route (GET explains, POST from a stale form keeps what was typed
   and writes nothing, 409), the domain service (`create_matter` refuses before the sequence moves) and MCP
   (prepare and execute).
5. **A discreet link to the verified Lovable register** («Ava Lovable'i register») appears on the
   explanation page and in Saabunud's note only when the operator set `JURISTID_LOVABLE_REGISTER_URL` to an
   `https://` address. The address is never invented.
6. **Source-ownership rules for editing other fields are unchanged.**
7. **`JURISTID_NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE` must not be enabled** in production unless a
   separately approved collision-safe numbering arrangement exists. It remains only as the code's switch.
8. **Adding material to existing Teemad is unchanged** (files, notes, steps, «Seo», «Lisa märkena»).
9. **Wording follows the state:** while the synchronisation follows Lovable the refusal says the Teema
   arrives with the nightly synchronisation; while it is paused (OFF) it says the Teema arrives after the
   synchronisation resumes — never «next night».
10. Native creation stays in the code, dormant, for the activation that follows the cutover.

Sentences below that describe OFF as lifting the guard, or the buttons as staying visible, are superseded by
decisions 1 and 3.

Builds on 0192/0213 (the nightly synchronisation, new topics), 0203 (Lovable is the whole register's
source; the `2026_241` collision), open decision E9 (when Lovable is the source) and 0218 (Monitooring
«Uued eelnõud» → «Uus teema»). Audit r99 PROD-02 (P2).

## Context

While the nightly synchronisation follows Lovable, Lovable numbers the department's Teemad. Juristid's
`MatterReferenceSequence` is pushed to every number the register holds (`reserve_matter_reference`), so
its next number is the one Lovable gives its **next** topic: production counter 2026 = 274, so the next
native Teema would be `2026_275` — and so would Lovable's next topic. The night then refuses that topic
as `REFERENCE_TAKEN` (`lovable_sync._reference_hold`) and a person has to untangle two Teemad with one
number. It has happened once already (`2026_241`, a native test Teema, docs/adr/0203).

Every native creation allocates through one function: `services.create_matter(assign_reference=True)`
→ `allocate_matter_reference`. The synchronisation and every importer create through
`create_imported_matter`, which carries the source's own number and never allocates.

## Decision

**1. The predicate.** «Lovable is the source» is the one the application already uses for source-owned
fields (`source_ownership.FOLLOWING_MODES`, E9): the `LovableSyncControl` row is **COMPARE or APPLY and
not cut over** (`creation_authority.lovable_is_source`). COMPARE is included because a number taken in
COMPARE collides on the first APPLY night all the same. It lifts by itself at **final cutover** (Juristid
becomes the source) and in **OFF** (the operator's pause, E9's one unlocking lever). A never-activated
install has no row and is never guarded. The owner can lift it earlier, while Lovable is still the
source, with `JURISTID_NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE=1` (setting
`NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE`, default off) — e.g. once Lovable numbers in a range of its own.

*Why automatic rather than a setting alone:* the guard must end the moment cutover is recorded without
anyone remembering a second switch, and it must not be forgotten «on» after a restore into a fresh
install. The setting exists only to lift it deliberately.

**2. The guard is in the domain service.** `create_matter` refuses with `NativeCreationPaused` (a
`DomainError`) **before** the sequence is touched whenever it would allocate a number — so every door,
including a direct call, is refused by the same rule, nothing is written and the sequence does not
advance. The doors ask `native_creation_paused()` first only to say so before anything is typed.

**3. The bypass is structural, not a flag.** A creation that brings its source's own number
(`create_imported_matter`, `assign_reference=False`) never allocates and is never refused: the Lovable
synchronisation (new topics, 0213), `lovable_pilot`, the register/Excel/evidence importers, and
OneNote-only archive Teemad (no number at all, `historical_apply`, the historical review page). Postipoiss
and OneNote imports attach to existing Teemad. No view, form, URL module or MCP module reaches
`create_imported_matter`, `allocate_matter_reference` or `assign_reference=` — a test parses them
(`tests/test_native_creation_guard.py`) — and `file_new_matter`, the sequence every person-facing door
shares, has no such parameter.

**4. Every entry point and what it does now** (while Lovable is the source):

| Entry point | Before | Now |
|---|---|---|
| `Uus teema` `/teemad/uus/` GET — reached from the top bar «+ Uus teema», Saabunud «+ Uus teema», «Loo esimene teema» | the form | an explanation page instead of the form (below), 200 |
| `Uus teema` POST (a form drawn before the switch, a crafted POST, «Loo siiski uus») | creates | the form back with everything typed, the refusal above it (`role="alert"`), **409**; no upload read or held, no token claimed, nothing written |
| `Saabunud → Lisa saabunud materjal` `/saabunud/lisa/` GET | the file-first form | the same explanation page, title «Lisa saabunud materjal» |
| `Saabunud → Lisa` POST | creates | the form back with what was typed, the refusal as a message, **409**, nothing written |
| Monitooring → «Uued eelnõud» row, «Uus teema» button | redirect to `Uus teema` filled from the row | button **not drawn**; in its place «Uus teema luuakse Lovable'is. Olemasoleva teemaga saab siduda.»; «Seo» and «Märgi loetuks» unchanged |
| Monitooring «Uus teema» POST (`otsus=lisa`) | redirect to the form | refused with the message, back to the list; the row stays waiting |
| MCP `create_matter` prepare | a proposal | `OperationRefused("domain_rule", <refusal>)`, no proposal |
| MCP `create_matter` execute (a proposal approved after the switch) | creates | the same refusal via `domain_refusals`; nothing written |
| `file_new_matter` / `create_matter` called directly | creates | `NativeCreationPaused` |
| Synchronisation, importers, OneNote archive | create with their own number | unchanged |
| Attaching to an existing Teema (findings «Lisa teemale», candidate «Seo», agenda items, files, notes, steps) | — | unchanged |

The top-bar and Saabunud buttons **stay** and lead to the explanation: they are on every page, and reading
the switch to hide them would add a query to every page render (and to the page-cost budgets). The
Monitooring button is the one replaced, because it is a POST whose only outcome would be a refusal.

**5. The exact Estonian texts** (`app/matters/creation_authority.py`):

- Refusal (form, Saabunud, Monitooring, MCP): «Uut teemat ei saa praegu Juristides luua: teemade allikas
  on Lovable'i register. Loo teema Lovable'is — Juristidesse jõuab see öise sünkroonimisega.»
- Explanation page heading: «Uued teemad luuakse praegu Lovable'is»
- Explanation paragraphs:
  1. «Kuni teemade allikas on Lovable'i register, saab uue teema luua ainult seal. Juristidesse jõuab
     see öise sünkroonimisega koos numbriga, mille Lovable talle andis.»
  2. «Juristides loodud teema saaks sama numbri, mille Lovable annab oma järgmisele teemale, ja öine
     sünkroonimine ei saaks Lovable'i teemat siis üle tuua.»
  3. «Olemasolevale teemale saab faile, märkmeid ja tegevusi lisada nagu ennegi.»
- Explanation links: «Ava Lovable'i register» (only when `JURISTID_LOVABLE_REGISTER_URL` is set to an
  `https://` address; empty by default) and «Otsi olemasolevat teemat» (the Teemad register).
- Monitooring row: «Uus teema luuakse Lovable'is. Olemasoleva teemaga saab siduda.»

## Consequences

- A lawyer who receives a ministry letter creates the Teema in Lovable and adds the file in Juristid
  after the night brings the Teema in. The file-first `Saabunud → Lisa` and the staged reading on
  `Uus teema` are unavailable until cutover. **This is a real workflow cost** and the reason this ADR
  needs the owner's acceptance.
- MCP clients cannot create a Teema; they can still prepare every change on an existing one.
- A dev seed (`seed_dev_data`, `seed_e2e_data`, `seed_showcase_data`, `seed_riigikogu_demo`) run against
  a database whose switch follows Lovable is refused too — correct, and never the case in CI.
- Cost: one indexed read of the singleton per create request and one in `create_matter`
  (`tests/test_uus_teema_create_sequence.py` budget 199 → 201).
- **Residual risk, OFF:** an operator's OFF pause lifts the guard (E9). A Teema created natively during a
  pause takes Lovable's next number, and the night refuses that topic after APPLY resumes. If pauses are
  expected to be more than momentary, the owner may prefer «guard until cutover» (below).

## Alternatives

1. **Guard until cutover** (OFF too). Safest for numbers; a paused synchronisation then also pauses
   creation. A one-line change in `lovable_is_source` (drop the mode condition, keep `cut_over=False`
   and the row's existence).
2. **APPLY only** (the night's own `_writing_now`). Rejected: COMPARE nights precede APPLY nights, and a
   number taken in COMPARE collides on the first APPLY.
3. **A separate native range** (e.g. native Teemad numbered from `YYYY_9001`, or a letter suffix). Keeps
   creation open; needs an owner decision on the number format both systems display, a sequence column
   and a migration, and Lovable must never reach that range. A better permanent answer if cutover is far
   away; not a temporary guard.
4. **Hide the top-bar and Saabunud buttons.** Clearer, but every page then reads the switch; left as
   an owner choice.
5. **Renumber on import** (the night gives a colliding Lovable topic another number). Rejected: the
   number is the one identifier lawyers carry in their heads (0203).

## Open for the owner

- Accept the guard as described (COMPARE + APPLY, lifts at OFF and cutover)?
- OFF: keep it unlocking (E9) or guard until cutover (alternative 1)?
- Set `JURISTID_LOVABLE_REGISTER_URL` for the «Ava Lovable'i register» link?
- Hide the top-bar/Saabunud buttons instead of explaining at the destination?

## Reversibility

Complete: `JURISTID_NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE=1` (an env setting and a restart, no code
change) lifts it; cutover lifts it for good. Removing `creation_authority.py`, the call in `create_matter`, the four
door checks and the template restores the r99 behaviour exactly. No data is written by the guard.
