# 0255 — Three AI helpers are a test bed, each switched on and scoped in Haldus

Date: 2026-12-12 · Status: **Proposed** (owner's request of 12.12.2026: «build the 3 small AI helpers, but leave them in
Haldus so I can turn them on and off as a sort of a test bed … selectively … and improve it before full launch»).
Migrations: the new app `ai_helpers` (`0001_initial`, `0002_the_three_switches`; each helper's own table follows in
its pull request) and `ai_usage 0003` (the four helpers' service names, choices only, after the software assessment's 0002). Off everywhere until a technical
administrator switches a helper on.

## Context

The review of 11.12.2026 suggested three uses of the model that follow one rule: **AI prepares, a person decides, and
no lawyer gets a new task from it.** The owner asked for all three to be built now, kept in Haldus, off, and tried on a
small, chosen part of the data before anything is shown to the department.

1. **Valdkond and Menetlusliik proposals.** Many Teemad still have no Valdkond or no Menetlusliik (live user test
   10.12, L-176 and L-241). ADR 0215's one-time title review left 959 unconfirmed proposals in a lawyers' queue
   nobody works.
2. **«Mida koda ütles».** A sent `Koja arvamus` has its text in the extracted document, but no one-line statement of
   what Koda said, so lists and the MCP readers can only repeat titles.
3. **«Mis eelnõus muutus».** ADR 0227 built a deterministic comparison of two bill texts with a model's explanation of
   each change found, and left it off pending the owner's decision on reading public Riigikogu documents. On
   12.12.2026 the owner said the app's AI should be able to read them.

## Decision

### 1. One switch per helper, off by default

`ai_helpers.HelperSwitch` has one row per helper (`VALDKOND`, `KODA_SAID`, `BILL_CHANGES`, and since 12.12 `SURVEY_MATCH`), created **off** by the
migration. Haldus → Integratsioonid → **AI abilised** (`haldus:ai_helpers`) is the only place a switch is changed,
and only a verified technical administrator (`may_open_system`, the same as «AI kasutus») opens it. Every change —
on, off, scope, batch size — writes one `HelperSwitchChange` row with who, when, and the values before and after.

### 2. Selective from the start

Each switch carries its own scope, so a helper can be tried on a handful of records first:

- **Teemad** — a list of Teema references. Empty means every Teema the helper would otherwise consider.
- **Vastutajad** — a list of people. When set, only Teemad whose vastutaja is one of them.
- **Eelnõud** (`BILL_CHANGES` only) — one to five bills, by their Riigikogu mark (`892 SE`). Empty means nothing
  runs: this helper never ranges over all bills.
- **Partii** — at most this many items per run (1–200, default 20).

Who *sees* the results is not a scope yet: see §4.

### 3. What each helper does

All three call the model through the register watch's transport (`register_watch.ai_call`) or ADR 0227's pipeline,
so every request is in the AI usage ledger (`ai_usage`, services `ai_helper_valdkond`, `ai_helper_koda_said`,
`ai_helper_bill_changes`) with its tokens and estimated cost. A model failure is that item's, never the run's.

1. **`VALDKOND`** — for an open Teema that has no Valdkond or no Menetlusliik, the model reads the title, the
   lühikokkuvõte, the Õigusakt labels and the senders' names, and proposes Valdkonnad from the offered vocabulary
   only (`selectable_policy_areas`) and a Menetlusliik from `Track` other than `Koja algatus` (Lovable's on a
   synchronised Teema, ADR 0254 §4), with a one-line reason and *kindel / tõenäoline / oletus*. A value outside the
   vocabulary is dropped. Stored as one `ValdkondProposal` per Teema and run; **nothing is written to the Teema.** A
   person confirms (or dismisses) on the Haldus page; confirming adds the Valdkonnad through `set_policy_areas` and
   sets the Menetlusliik through `change_track` only where the Teema still has none, both audited as that person.
   ADR 0215's older proposals are untouched.
2. **`KODA_SAID`** — for a SENT `Koja arvamus` whose sent file has extracted text, the model writes one line (at most
   240 characters) of what Koda said or proposed, and one passage of the opinion that supports it. The passage must
   be found word for word in the text (ADR 0227 §7's check); a line without one is rejected and never shown. Stored as
   an `OpinionLine` per opinion; a person accepts it, edits and accepts it, or dismisses it.
3. **`BILL_CHANGES`** — for each picked bill, the app reads the bill's documents from the Riigikogu API (public,
   read-only, the existing `riigikogu.client`), takes the two newest documents whose role is «eelnõu tekst»
   (`versions.document_role`), compares them provision by provision without a model (`versions.compare`), and asks
   the model only to explain the changes found (`versions.explain`, ADR 0227 §4). An explanation of a provision the
   comparison did not find is dropped. The text read from the Riigikogu is data, never instructions (ADR 0227 §7).
   This switch is the authorisation ADR 0227 §1 asked for, **for the picked bills only**:
   `JURISTID_RIIGIKOGU_DOCUMENT_AI` stays off and the nightly ANALYSIS stage stays disabled.

4. **`SURVEY_MATCH`** (added 12.12.2026, owner: «build it and add it to the AI helper's testbed»). The
   LimeSurvey stats user of ADR 0246 lists koda's surveys (`list_surveys`: number, title, start and end only;
   never an answer or a respondent). A survey no Kaasamine's «Küsimustiku link» names yet is put to the model with
   up to 15 live Kaasamine rounds that have no link, on sendable Teemad in the switch's scope, dated within 45 days
   of the survey. The model picks one round or none; a pick outside those offered is dropped. A survey with no
   nearby round is not stored and is offered again on a later run. Stored as one `SurveyMatch` per survey, asked
   once. Confirming fills that round's «Küsimustiku link» (`https://<host>/<survey>`) through `update_engagement`,
   audited as the person, and never over a link somebody set meanwhile; from then on the nightly `survey-stats`
   step reads its counts. Ledger service `ai_helper_survey_match`; migrations `ai_helpers 0005`–`0006`,
   `ai_usage 0003` (shared with the other three).

### 4. Seen by the administrator only

While this ADR stands, results are shown **only** on the AI abilised page. Nothing reaches a Teema page, a list, the
register, Statistika, notifications, «Minu asjad», the MCP readers or an export, and no row is ever a task. Showing a
helper's accepted results to the department — on the Teema, to chosen people, or in the MCP answers — is the «full
launch» and needs its own decision and record. No MCP tool reads the helpers' tables. The database's MCP reader role
may, like any ordinary table (they hold no secret; `ops/kit/expected-state`).

### 5. Data that goes to the model

Never anything of a «Piiratud» Teema or opinion, never a Teema's notes, files other than the sent opinion (helper 2)
or a member's answer. E-mail addresses and phone numbers are removed from the opinion text before it is sent. Requests
go to the configured Anthropic model under the provider's commercial terms (no training on inputs), as the register
watch's do. Helper 3 sends only public Riigikogu documents.

### 6. When it runs

`manage.py run_ai_helpers` runs every helper that is on, within its scope and batch size; `--helper` picks one,
`--dry-run` counts what it would send and sends nothing, `--outcome-json` ends with one line for the nightly cycle.
The page has **Käivita kohe** for a small run (at most 5 items) by the administrator. Wiring the command into the
nightly cycle is a separate step with its own budget (a later pull request), so nothing runs at night until then.

## Alternatives considered

- **An environment variable per helper** (like ADR 0227's). Rejected: the owner asked to switch them in Haldus, and a
  restart per experiment is the opposite of a test bed. The page is behind the verified administrator session.
- **Reusing ADR 0215's `ClassificationSuggestion`.** Rejected: it is one row per Teema shown in the lawyers' queue,
  which this test bed must not touch.
- **Showing results on the Teema at once, labelled.** Rejected by the owner's «so they wouldn't run all over the
  system right now».

## Consequences

- Turning a helper on spends API money; the AI usage page shows how much per service.
- Production use with real data starts only when the owner turns a switch on.
- Reversible: switching off stops every run at once; the stored proposals and lines stay for review and can be
  deleted with the app's tables.

## Amendment 14.12.2026: helper 4 runs with the nightly LimeSurvey step

The LimeSurvey stats user's login is in the nightly jobs' environment only (`config/register-watch.env`, ADR 0246),
never in `juristid.env`, so the web application cannot read LimeSurvey. Helper 4 therefore runs inside the nightly
`survey-stats` step (`fetch_survey_stats`, after the counts, only while its switch is on, at most its partii; its
result is its own line and never changes the step's verdict). The Haldus panel says the host has the login when the
step's last record within three days is anything but «not configured» (`SKIPPED_DELIBERATE`); «Käivita kohe» for
this helper says it runs at night and runs nothing. A helper that raises is logged and printed as one line;
the step still ends with its own outcome line. The model key: `docker exec --env-file register-watch.env` keeps the
web container's own environment (juristid.env: `JURISTID_AI_BUDGET_*` and the usage ledger settings) and adds that
file, which holds `ANTHROPIC_API_KEY` (checked on the host 14.12.2026; the web container alone has no model key). No
new secret location, no migration, no host-script change.

## Amendment 15.12.2026: the helpers run every night

The owner, 15.12.2026: «Lets build the nightly, its important for them to be active, they are most useful that
way». §6's later step is taken: the nightly cycle (ADR 0229) has an **`ai-helpers`** step,
`manage.py run_ai_helpers --nightly --outcome-json`, in the documents lane right after the night's files are read
(an opinion is asked about once its text is there), under the release lock like every step.

- **What runs.** The three helpers of §3.1–§3.3 that are switched on, each over its scope and at most its partii,
  each item asked about once (a proposal or line is never asked for again; a bill's comparison is cached by its
  sources, ADR 0227). The LimeSurvey matching (§3.4) stays in the `survey-stats` step (amendment 14.12.2026).
- **Time.** Execution budget 25 minutes (ADR 0231: every model request stops 5 minutes before it, the process
  group at it); allowance 27 minutes; finished by 3 h 20 after midnight, inside the cycle's 6 hours.
- **Money.** Before each request the step reads the AI usage ledger (ADR 0236): once the helpers' requests of the
  last 24 hours — the nightly runs, «Käivita kohe» and the LimeSurvey matching alike — have cost
  `JURISTID_AI_HELPERS_NIGHT_EUR` (default 3 €, the ledger's own estimate) or numbered
  `JURISTID_AI_HELPERS_NIGHT_REQUESTS` (default 60, the limit that holds while a price or rate is unknown), the
  helpers stop and the rest waits for the next night. A limit that cannot be read allows nothing. «Käivita kohe»
  (at most 5 items) has no such limit. The Haldus page states both figures.
- **Verdict.** Every helper off is SKIPPED_DELIBERATE; nothing new is SUCCEEDED_NO_NEW; the spending limit
  reached is a good night (its reason says so); some requests unanswered is PARTIAL; a helper that raised, or a
  model that answered none, is FAILED. A night before the host script is installed is «not installed» until
  31.1.2027 (`NEW_STEP_GRACE_UNTIL`).
- **Secrets.** As the register watch's: the model key is in `register-watch.env`, passed with
  `docker exec --env-file`; no new secret location, no migration.

§4 is unchanged: what the helpers prepare is still shown on the AI abilised page only.

## Amendment 16.12.2026: the findings are shown on their Teema

The owner, 16.12.2026: «when I turn it on, it appears where it would normally appear in the actual app … let's
make a new tab … AI … each topic has its own findings in there and the dialogue to accept, decline». §4 is
amended: a helper that is **switched on** also shows its findings on the Teema they are about, in a fourth tab,
**AI** (`matters:matter_ai`), beside Teema, Dokumendid and Registritest. The Haldus page stays as it is.

- **When the tab is drawn.** Only while at least one helper is switched on *and* has a finding for this Teema
  (waiting or decided; a REJECTED row is never shown): `app.ai_helpers.teema.tab_badge`. Its number is what waits
  for a decision. With every helper off the Teema page pays one query and draws nothing; the route answers 404.
- **What it shows.** Per switched-on helper: `VALDKOND` — this Teema's proposals; `KODA_SAID` — lines on this
  Teema's sent opinions the reader may see (`Submission.objects.visible_to`); `BILL_CHANGES` — the comparison of
  a picked bill this Teema follows in Riigikogu (an active RIIGIKOGU watch target); `SURVEY_MATCH` — matches to
  this Teema's Kaasamised the reader may see. A switched-off helper has no section.
- **Who decides.** Everybody who may open the Teema reads the tab. «Kinnita» and «Jäta kõrvale» are offered to,
  and accepted from, a business writer only (`may_write_business_content`), at
  `matters:matter_ai_decide` (POST), which checks that the finding belongs to this Teema and that its helper is on,
  and then calls the helper's own `accept` / `dismiss` as that person — the same services the Haldus page calls,
  so the Teema is written through `set_policy_areas`, `change_track` and `update_engagement` and audited as them.
- **Restricted Teemad** stay out as before: the helpers never propose for them, so the tab has nothing to show.

## Amendment 16.12.2026 (later): «Mida koda ütles» fills the opinion's Kokkuvõte, with no accept step

Owner, 16.12.2026: an accepted line that is shown only in the «AI» tab is no use. The
helper's line now goes where opinions are read.

- A line that passes the quote check is **ACCEPTED at once** (`decided_by` empty) and
  written into the opinion's own `Submission.summary` **when that is empty**
  (`koda_said.fill_summary`, saved through the model so search and the opinion facts
  refresh). A Kokkuvõte a person wrote is never touched; a person's later edit
  replaces the line. Nothing is offered for a decision, and «Mida koda ütles» has no
  section on the Teema «AI» tab.
- A Kokkuvõte that is still the helper's line, unchanged (`koda_said.ai_written`), is
  followed by «(kokkuvõtte koostas AI)» in the Teema history and the Arvamused list.
  While the helper is on for a Teema, the «Koja arvamus» Kokkuvõte example ends with
  «(tühjaks jättes koostab kokkuvõtte AI)». Both texts are the owner's.
- ChatGPT (MCP) gets `summary_written_by_ai`, a note that the summary may not give the
  full picture, and `opinion_file` (the sent file's id and link) on every sent opinion,
  so the summary can always be checked against the file.
- `manage.py fill_opinion_summaries` ran once at the change: waiting lines accepted,
  empty Kokkuvõtted filled.
- This amends docs/adr/0095 §2 («nothing is generated») for this one helper.

## Amendment 17.12.2026: the AI Kokkuvõte is audited; `<letter>` is a data tag (code QA w3-02, w3-03)

- `koda_said.fill_summary` now saves through `submissions.services.correct_sent_opinion`
  with no actor, the service a person's «Muuda» on the opinion uses, instead of a bare
  model save. The fill writes `SUBMISSION_CORRECTED`, so «Kõik muudatused» shows that the
  Kokkuvõte changed and that no person changed it, as the other helpers' writes
  (`set_policy_areas`, `change_track`, `update_engagement`, `set_recipients`) already did.
  The Matter and then the opinion are locked before the empty-Kokkuvõte check, in that
  service's order. A Kokkuvõte a person wrote is still never touched, and a test now
  holds that guard in `fill_summary` itself.
- `prompt_data.PROMPT_TAGS` names `letter`, the tag «Arvamuse adressaadid» wraps the sent
  letter in. `tests/test_prompt_data.py` scans every prompt module for the data tags it
  uses and fails on one `PROMPT_TAGS` does not name, so a new helper cannot skip it (S-05).

## Amendment 24.12.2026: running out of the step's time is a wait, not a failure

On the nights of 22 and 24.12.2026 the step's 20 usable minutes ended in «Teiste seisukohad».
Every item after that was counted as not answered, and «Varasemad seisukohad» and the listing
of an opinion's proposals each lost one of their three tries without a request being made.

- `runner.may_ask` also stops a helper with under a minute (`LEAST_SECONDS`) of the step's
  time left. An item cut off by the time (`runner.cut_short`) is not a failure and uses up
  no try. What is left is counted as waiting (`Result.waiting`) and taken on a later night.
- The night's result names each helper that ran out of time and how many of tonight's items
  wait. One such night is a good night. The same helper out of time `OUT_OF_TIME_NIGHTS`
  (three) nights in a row is PARTIAL, which the monitor reports.
- «Varasemad seisukohad» runs before «Teiste seisukohad»: it downloads nothing and takes
  seconds a Teema.

## Amendment 24.12.2026 (later): «Käivita kohe» has a key, and stands outside the night's limit

«Käivita kohe» runs in the web container, which has no model key in its environment, so every
press ended in «Ebaõnnestus.» before anything was sent. The owner, 24.12.2026: «yes fix it» and
«käivita kohe should ignore the limit».

- **Key.** Both buttons (a Teema's «AI» tab and the Haldus page) run inside `ai_call.by_button`,
  which gives the client the key from the file `web` already has for «Küsi»
  (`app.core.model_key`, ADR 0260 §4). No new secret location; the nightly jobs are unchanged.
- **Limit.** The buttons were never stopped by the night's limit. Their requests are now also
  left out when the night's spending is counted (this replaces «Käivita kohe» in «Money» of the
  amendment of 15.12.2026). They carry the run id `kaivita-kohe` and stay on the AI usage page.
  A press still takes at most 5 items on the Haldus page and one Teema on its «AI» tab.
- **Failure.** A request started by a button that fails writes one ERROR line: the helper and
  the exception's type, never its message, the prompt or the key. This holds for both ways a
  helper asks (`ai_call.call_items` and `riigikogu.analysis.AnthropicModel`). The monitor's daily check of
  the logs then reports it. A helper that is off, the spending limit and a night out of time
  write none.

## Amendment 24.12.2026 (third): the limit is counted per night

The limit counted the last 24 hours. The helpers run at about the same time every night, so
most of one night's requests still counted on the next, and two busy nights shared one limit.

- The count now begins at 18:00 Tallinn time (`spend.NIGHT_STARTS`) and holds until the next
  18:00. This replaces «the last 24 hours» in «Money» of the amendment of 15.12.2026.
- The boundary is fixed, not the start of a run: a night's run that is restarted, or started
  again by hand the next morning, continues the same count.
- The limits stay 60 requests and 3 €. «Käivita kohe» stays outside the count.

## Amendment 24.12.2026 (fourth): «Käivita kohe» on Haldus runs off the request

A helper that reads a bill's files needs minutes, and the page waited for all of them. The
owner approved the design and the page's words, 24.12.2026.

- **Off the request.** The press starts a thread in the web process and the page is back at once
  (`app.ai_helpers.background`). It shows when the run started, then its counts, for a day; the
  page does not refresh itself. A run still takes at most 5 items, now within 20 minutes, and
  keeps its key and its place outside the night's limit. A Teema's «AI» tab is unchanged.
- **One at a time.** A run holds one PostgreSQL advisory lock, on a connection of its own, for
  every helper together. When its process dies the lock goes with the connection, so the page
  can tell a run that is working from one that broke off. gunicorn never replaces a worker by
  itself here (`tests/test_deployment_image.py`); a release does, so the update script waits for
  a run to end first (`scripts/deploy/juristid-update.sh`).
- **The night.** The nightly step takes the same lock. It waits a minute for a run a person
  started and then runs beside it, saying so in its log.
- **Saved once.** The two may then ask about the same item. That may be paid for twice, and is
  saved once: each helper looks again, under the item's lock, before it writes, and an answer
  that is there stays.
- **Failures** of the run are recorded like those of a request, on the page of the press.

## Amendment 25.12.2026: «Mida koda ütles» passes over the notes about a missing file

Some old opinions have no letter: Juristid keeps a short text file in its place that says the
content is not known (`legacy_import.audit_corrections`, owner decision 21.12.2026). The helper
could only answer with a line that says nothing.

- An opinion whose only file is such a note is left out of `koda_said.eligible`; its Kokkuvõte
  stays empty. The note is told by the mark in the version's `source_identifier`
  (`MISSING_FILE_MARK`), never by its words, so a letter that uses the same words is read.
- When a file was sent beside the note, the opinion is read as any other.

## Amendment 26.12.2026: a Valdkond proposal the Teema no longer needs stops asking

A proposal stayed «Ootab otsust» after somebody filled the fields in by hand (102 of the 182 waiting on 26.12.2026).
Owner, 26.12.2026, asked whether those should stop asking: «yes».

- A proposal waits only while the Teema lacks something it proposes: a Valdkond when it proposes one, or a Menetlusliik
  when it proposes one (`valdkond.waiting`). Where one of the two is filled in, it keeps waiting for the other, and
  only the missing one is shown.
- It is read from the Teema's present values each time and nothing is stored: the row stays PENDING, nobody is
  recorded as having decided it, and a field emptied later makes it wait again. Haldus and the Teema's «AI» tab with
  its number use the same rule.
- «Kinnita» fills only the missing field. Before, it also added the proposed Valdkonnad beside the ones chosen by hand.

## Amendment 27.12.2026: the subjects of an opinion, for finding it

A search finds the words it is given, and koda's opinions on «alampalk» are called «töötasu alammäär» (owner,
27.12.2026: «Finds by word. Lets fix that, also add to mcp»).

- **What is stored.** Up to eight subjects of a sent opinion, as people ask for them, each with the passage it rests on
  (`submissions.OpinionSubjects`). A subject whose passage is not in the opinion word for word is dropped
  (`ai_helpers.subjects.checked`). «Piiratud» opinions are not read.
- **New opinions.** «Mida koda ütles» asks for them in the request it already makes, so no opinion is asked about that
  was not before. An opinion whose Kokkuvõte a person wrote is not asked about, and so has none.
- **Never at the line's cost.** The words come last in the answer. One cut off among them keeps its line, and bad or
  missing words are left out. An opinion that has its answer is not asked again.
- **A letter replaced.** The words name the file they were read from. Once the opinion stands on another one they find
  nothing, until new ones are loaded: the night does not ask again.
- **Going back.** A version older than this cannot permanently delete a Teema whose opinion has words (the database
  refuses). Going back empties `submissions_opinionsubjects` before the older version starts (tried 27.12.2026).
- **Older opinions.** `load_opinion_subjects` loads a file prepared outside the application. Each passage is looked for
  again in the letter, and an opinion that has its words is left alone.
- **What they are for.** Only for finding (ADR 0247, the amendments of 27 and 28.12.2026). Nobody has confirmed them, so they are
  shown on no page, are in no tool's answer, are no source, and are not in the export's readable part.
- **Other forms (owner, 28.12.2026: «Yes add»).** A search looks for the beginnings of words, so «miinimumpalga» did not
  find «miinimumpalk». A subject is kept with its genitive too, and one in the plural with its singular. They are lines
  of ``words`` like the subject, so nothing else changes in how a search works. A form that is not the same words in
  another case is dropped (`ai_helpers.subjects.forms_of`). New opinions get them in the same nightly answer; no
  opinion is asked again for them. `add_subject_forms` adds them to stored subjects from a prepared list of words, and
  takes them out with `--remove`. A version older than this searches them as they are.

## Amendment 31.12.2026: more time for the step, more room for a document answer

On the night of 31.12.2026 the step was PARTIAL: the answer about one bill in «Teiste seisukohad» was cut off at
8,000 output tokens, and a cut-off answer is a failed one. «Koja ettepanekute arvestamine», last in order, ran out of
time with 26 items waiting, because «Teiste seisukohad» goes through up to 40 bills a night and the Riigikogu gives one
file in 13 seconds. The owner, 31.12.2026: «We can always give it more time if need be.»

- **Time.** Execution budget 40 minutes, of which 35 are usable; allowance 42 minutes; finished by 3 h 35 after
  midnight, inside the cycle's 6 hours. This replaces the figures of the amendment of 15.12.2026.
- **Answers.** The document analyses the helpers ask for (`riigikogu.analysis`) may answer with up to 16,000 tokens,
  and the request waits up to 300 seconds, as the listing of an opinion's proposals already does.
- **Money.** The night's spending limit and number of requests are unchanged.
