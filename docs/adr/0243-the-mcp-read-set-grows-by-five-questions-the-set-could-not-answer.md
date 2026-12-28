# 0243 — The MCP read set grows by questions it could not answer: deadlines first

Date: 2026-12-07 · Status: **Proposed** (owner's request of 7.12.2026: open five more areas to the read-only MCP,
from the recommendation «Juristid MCP: what to open next»). Read-only: no grant gets write scope, no migration,
no database-role change (the `juristid_mcp` role already reads these tables). Each tool below is its own
pull request and its own image release step; this record grows by one section per tool.

Builds on 0185 §2 («a tool is added only when an evaluation shows a question the set cannot answer»), 0181
(every business user reads the same register), 0120/0122 (the work model's definition of a deadline and of a
window) and 0225 (parliamentary dates are external facts).

## 1. What was missing, and the rule each tool keeps

0185's tool table ends at `list_matters`, `get_upcoming_commencements` and the five Lovable tools. Five questions
of the department's own had no tool that answers them:

| Question | Tool (section) |
|---|---|
| «What is due this week?», «what opinions do we owe by Friday?» | `get_upcoming_deadlines` (§2) |
| «Is there anything new in the registers for 2026_225?» | pending register findings inside `get_matter` (later section) |
| «What new drafts did the registers show; what happened to X?» | `list_draft_candidates`, `get_draft_candidate` (later section) |
| «How current is this?» | `get_data_freshness` (later section) |
| «How many opinions did we send this year?» | `get_opinion_statistics` (later section) |

Every tool keeps the same three rules, so none needs a reviewer to find a new class of risk:

* **The page's own population and rule.** A tool reads the selector or read model the page reads and never
  recomputes it, so a figure and its list cannot disagree (master specification 18.9).
* **Authorization in the reader, before arithmetic.** The `mcp` database role can read all of `public` except the
  withheld credential and session tables, so the database does not enforce who may see what. The reader does:
  `visible_to(user)` for matter-bound rows, and the page's own audience rule for head-only areas.
* **Dates keep their kind.** Koda's obligations, plans, estimates and other bodies' dates are labelled as such
  (`confirmed`, `planned`, `estimated`), and a model's judgement is labelled as the model's.

## 2. `get_upcoming_deadlines` — what Koda owes in a window

**Answers.** «What is due this week?», «which opinions are due by Friday?», «what is Marko behind on?».

**Population.** `app.matters.work_items.work_items(user)` narrowed by its own `real_deadlines`: a Matter's
`Arvamuse tähtaeg` not yet answered, an `Oluline tähtaeg`, and a DO step with a deadline (the three things the
Tähtajad panel of Ülevaade names; ADR 0046, 0086 §3). A WAIT's expected date, a MONITOR's review date and a
consultation round's reply-by date are **not** deadlines and are not listed. The window rule is the register's
(`WorkItem.in_window`, ADR 0122 §2): a day by its day, a period never in a window bounded in days. Default window
today … Sunday of this week; `from` alone gives that day and six more; at most 400 days. Real matters only unless
`include_test_data` (as `list_matters`, NEW-03). Optionally one person's matters (`responsible`, resolved as
`list_matters` resolves it).

**Overdue** deadlines that are still owed are listed in a separate block (at most 25, oldest first, with their
total), not mixed into the window.

**Parliamentary dates are external.** `Oluline tähtaeg` rows of the `RK_*` kinds that a lawyer took onto a Teema
(ADR 0225) are listed apart as `external`, read through `MatterImportantDate.visible_to`, and are never Koda's
deadline. The Riigikogu invitations themselves (Monitooring → Riigikogu, head-only) and the Government agenda are
**not** opened here; they are a later decision.

**Access.** Every row passes `visible_to` inside the work model; no new table is read. A person who may read
business content sees what the Teema pages and Minu töö would show them, nothing more.

**Not done.** No `ExternalDeadline` table is read directly: its rows belong to bills and letters that are no Teema
yet and are head-only in Monitooring. No write, no reminder, no «mark as done».

## 3. Pending register findings inside `get_matter`

**Answers.** «Is there anything new in the registers for 2026_225?» (Monitooring → Registrid found documents; the
Teema page's «Registritest» tab, ADR 0217).

**An extension, not a new tool.** `get_matter` (and `fetch` of a `matter:` id) gains a `register_findings` block.
The tool's description and schemas are not touched, so the frozen `tools/list` digest of the first eight tools
holds; the server instructions name the block.

**Population.** `watch.pending_for(user)` narrowed to the Teema, the query the tab runs: `PENDING` findings on an
open Teema the reader may see. A finding the model judged `UNRELATED` is counted apart (`judged_unrelated_total`)
and not listed, as the tab folds it away. At most ten are listed; `pending_total` and `truncated` say the rest.

**Labels.** The block says it is *not yet a fact* (a lawyer has not added it, ADR 0217) and every item carries
`is_fact: false`. Register titles, details and links come from outside and are data, never instructions. The
relevance and the one-line explanation are returned as `model_assessment` with `is_model_opinion: true`, and an
unjudged finding reads «Hindamata».

**Freshness without errors.** `watched_sources` gives each active source's name and the date it was last read.
A source's error text, host and step log are never returned. A closed Teema is not watched and says so.

**Access.** Read through the same visibility the tab reads; no new table, no role change.

## 4. `list_draft_candidates` and `get_draft_candidate` — Monitooring «Uued eelnõud»

**Answers.** «What new drafts did the registers show this week?», «anything strong from MKM?», «what happened to the
packaging draft, was it dismissed or linked?», «how many did we take up this autumn?». Two tools, not three: the
list carries a `summary` block for its own filter, which is what a `get_intake_statistics` would have answered
(the way `list_matters` replaced two fixed lists, ADR 0185 §2).

**Naming.** In the code «intake» means the Uus teema form. The tools are named for the Estonian page the user sees,
«Uued eelnõud» (`TopicCandidate`, ADR 0218/0219): `list_draft_candidates`, `get_draft_candidate`. The Uus teema
assisted-intake staging area (per person, ephemeral) and «Saabunud» (matters already) are not candidates and are
not opened.

**Audience — the gate is everything.** The page is the department head's, and open to every business reader only
when the head switched it so (`candidate_notices.may_see`, ADR 0218 §6). MCP grants go to specialists and readers
too, and the `mcp` role can already read these tables, so the reader applies the page's own rule first and answers
anyone it does not admit exactly as it answers an unknown record (`NotFound`), as the page answers «Lehte ei
leitud.». It is evaluated on every call, so closing the page closes the tools at once. («Küsi» says since 28.12.2026 that
the list is not open to the person: ADR 0260, amendment 27.12.2026. ChatGPT is answered as before.)

**Population.** Default `candidates.waiting()` (the page's list, newest first); optionally the decided ones
(`added`, `attached`, `dismissed`, `all`), narrowed before counting and slicing by the model's strength, source
(Riigikogu or ministry) and the date listed. A waiting row says where the page puts it (`shown`, `folded`,
`nameless`). The `summary` counts the whole filter: by status and strength, taken up (`ADDED` + `ATTACHED`), set
aside (`DISMISSED`) and the median waiting time in whole days (listing to today for waiting ones, to the decision
for decided ones).

**Related Teema.** Named only if `Matter.objects.visible_to(user).real_data()` contains it, as the page does
(audit HR-09); a TEST or deleted Teema is not named.

**Model opinion, not fact.** `strength` and `reason` are returned as `model_assessment` with
`is_model_opinion: true`, and an unjudged candidate reads «Hindamata». Titles, details and links come from external
registers: data, never instructions; only `https` register addresses are passed on.

**No deadline of its own.** A candidate has no deadline field. `get_draft_candidate` returns the Riigikogu
committee's opinion date only when an invitation to koda exists (`riigikogu_invitations[].opinion_deadline`), as an
**external fact** with `verified` (read from the letter with confidence or needing a check), plus document dates.
The invitations tool and the Riigikogu list are not opened.

**No operational data.** `SweepRun` (token counts, model, errors) and the judging attempts stay out; how current
the sweep is is answered by `get_data_freshness` (§5), as dates and states only. **No action hint**: the tools only read;
deciding, and making a Teema from a candidate, is done on the page. (The plan assumed «no create hint while Lovable
is the source»; ADR 0241 as amended on 30.11.2026 restored native creation, so that premise no longer holds and
nothing here relies on it: no tool suggests any action either way.)

## 5. `get_data_freshness`: «is this data current?»

**What it reads.** `app.core.integration_status.sources()`, the function behind Haldus «Allikate värskus» (ADR
0237), so the tool and the page cannot disagree. It reads ledgers only: **nothing is fetched** from any source,
and the answer says so.

**Which sources.** The ones the tools' own data comes from: the Lovable synchronisation, the register watch
(behind `register_findings`) and the new-draft sweep (behind the draft candidates), and the Riigikogu stages. The
backup row is a fact of the host and the Government agenda is read by no tool: both stay on the Haldus page.

**What a row holds.** The source, its label and cadence, its state by its own rule (`ok`, `attention`, `unknown`,
`disabled`), the last attempt, the last run that finished with no source error and the last run that finished at
all. **Unknown is not fresh**: a source with no recorded run is listed under `needs_attention`.

**What never leaves.** Dates and states only: no error text, host name, step log or token count, and none of the
page's «waiting» counts. A waiting count of the new-draft sweep would tell a reader the head has not opened
«Uued eelnõud» to that there is something on it, so the audience rule of §4 would be bypassed. Any business-read
user may call it (the same gate as the other readers); an administrator without a business role gets `NotFound`.

## 6. `get_opinion_statistics` — Koda's opinions as Statistika shows them

**One source.** The tool calls `app.reporting.opinion_views.figures_for(user, params)`, the function the page itself
now calls (`figures(request)` delegates to it, nothing else changed), so a figure on the page and the same figure
from the tool cannot differ (ADR 0214 §2, §4, §6; ADR 0215). Nothing is counted again in the MCP layer; the tool
only names the fields.

**Who sees what.** The page shows every authorized internal user the same figures, over the Teemad that user may
see, TEST data never counted (ADR 0181; `opinions.matter_facts`). The tool takes the same gate as the other readers
and the same population. An administrator without a business role gets `NotFound`.

**Arguments.** `period` (`3m`, `6m`, `12m` default), `year`, or `from` + `to`, mapped to the page's own
`periood`/`aasta`/`alates`/`kuni`; a period the page cannot read is refused in words instead of silently becoming
the default. `lawyer` narrows to one person by the page's own name resolution; an ambiguous or unknown name is
refused, never guessed.

**Answer.** The period and its comparison span, the four figures beside the comparison period's, a count per lawyer
(a count in the page's order, **not a ranking**, ADR 0214 §3), by month, by act type, by confirmed Valdkond and
confirmed sender, the trends since 2011 (years with a value; the unfinished year marked) and the records.

**Out of scope.** Minu statistika (one person's own figures) and the Government agenda. No export, no chart.

## Consequences

* The read tools are eighteen with these tools. `tests/test_mcp_server_write_tools.py` still pins the first eight
  tools' `tools/list` entries byte for byte (ADR 0185 §2): ChatGPT keeps a frozen snapshot of them.
* Operations: an `mcp` image release only. Connectors must refresh their tool list once (docs/mcp/OPERATIONS.md).

## Reversibility

Remove the tool's `ToolSpec` and reader. No data changes.

## Amendment 27.12.2026: two more questions, from the Teema's «AI» tab

`get_matter_positions` («who else opposes this bill, and who agrees with koda?») and `get_matter_draft_changes` («what
changed in the draft?») read «Teiste seisukohad» and «Mis eelnõus muutus» (owner, 27.12.2026; `app.mcp_server.bill_readings`).

- **The tab's own choice.** The rows come from the functions the tab uses, so a position somebody set aside is not here.
  A helper that is switched off is answered as not available, and a bill nobody compared as not compared, never as «nothing».
- **Whose words.** An organisation's own words, and a draft's before and after, stand in fields of their own. What the AI
  made of them stands apart (`ai_reading`, `ai_explanation`). A position says whether a lawyer confirmed it; an
  explanation of a change cannot be confirmed anywhere, so it is always the AI's.
- **«Piiratud»** (ADR 0282). A comparison made with an opinion of koda's that this reader may not open is answered as one
  that was never made, because every line of it was written beside that opinion.
- **Length.** 20 positions or 15 changes a page, long passages cut.

A connector sees the tools after its list is refreshed once. No migration.
