# 0264 — Koda's proposals are a ledger, and each outcome is a quoted reading a person confirms

Date: 2026-12-19 · Status: **Accepted** (owner's requests and decisions of 19.12.2026: «let's turn on the tool
helpers that are already built … they should also go into the AI tab that we have on topics»; «tracking which of
your own proposals reach the law … would be extremely useful»; the six decisions recorded in §6). Migrations
`ai_helpers.0008`, `ai_usage.0007`. Amends ADR 0255 (two more helpers) and applies ADR 0227 under a helper's switch.

## Context

ADR 0227 built two analyses of public parliamentary text, «Teiste seisukohad» and «Koja ettepanekute arvestamine»,
and left them off: no production caller, no step that gathers their sources, shown only while the global
`RIIGIKOGU_DOCUMENT_AI` is on. The product specification names the intended model (proposal, outcome and
attribution kept apart); Töövõit was the simple stand-in. A proposal existed only inside an opinion's text.

## Decision

1. **A ledger.** `KodaProposal`: every concrete proposal of a sent `Koja arvamus`, one row each, with the
   opinion's own passage it rests on, found word for word (ADR 0227 §7's check) or the row is REJECTED and never
   shown. `OpinionListing` records that an opinion's text was read, so an unchanged opinion is asked once.
2. **An outcome per stage.** `ProposalOutcome`: what one source shows became of one proposal at one stage
   (`ProposalStage`: the ministry's answer, the bill as sent to the Riigikogu, a reading, the adopted act), with the
   source's own passage, its title and address. One current row per proposal and stage; a different later reading
   replaces it and the old row is kept.
3. **Official evidence first, alignment at most otherwise.** An official document that names koda's proposal and
   the decision (a ministry's comment table, the lead committee's list of amendments) is DIRECT, or SHARED when it
   names koda among several. A comparison of texts is ALIGNMENT at most and never says koda caused a change
   (ADR 0227 §6). «Tõendeid napib» is an ordinary result.
4. **One way to ask.** `app.ai_helpers.outcomes.judge` sends a numbered list of proposals and one stage's sources
   through ADR 0227's pipeline (`riigikogu.analysis.run`): source text is data inside a delimited block, the model
   has no tools, the answer is JSON by schema, a row whose quote is not in its source is dropped, and the same
   proposals against unchanged sources are never sent twice. `outcomes.record` is the only writer of outcomes.
5. **Two switches, off.** `POSITIONS` («Teiste seisukohad») and `OUTCOMES` («Koja ettepanekute arvestamine») are
   AI helpers under ADR 0255: created off by the migration, switched and scoped on Haldus → AI abilised by a
   verified technical administrator, every change logged, run nightly under the helpers' spending limit, their
   requests in the AI usage ledger (`ai_helper_positions`, `ai_helper_proposals`, `ai_helper_outcomes`). A switch
   authorises ADR 0227's pipeline for the Teemad in its scope only: koda's own sent opinions (e-mail addresses and
   phone numbers removed) and public ministry and Riigikogu documents. A «Piiratud» Teema, opinion or file is never
   sent. The global `RIIGIKOGU_DOCUMENT_AI` stays off, and what it gates stays off.
6. **The owner's decisions (19.12.2026).** A listed proposal that passes the quote check is accepted without a
   person; a lawyer may set one aside. An outcome waits for a person's «Kinnita» or «Jäta kõrvale» on the Teema's
   «AI» tab; there is no third answer, and an undecided row waits. Statistika counts an official outcome at once,
   marked as such, unless it was set aside, and any other outcome only once confirmed (`outcomes.counted`).
   Figures are department-level, never per lawyer. Opinions sent in 2026 and later (`outcomes.SINCE_YEAR`).
7. **The tab is open to a helper's own section.** A helper registers its section, its count of waiting findings
   and its decision function (`app.ai_helpers.teema`); a decision is a POST to `matters:matter_ai_decide_key`,
   gated like the tab's other decisions. A decision on a finding kept inside an analysis («Teiste seisukohad») is
   a `FindingDecision`, tied to the finding's source document and passage so it survives a re-analysis.
8. **No authority.** A reading writes only its own rows. A person may take a confirmed outcome onwards as a
   `Töövõidu kandidaat` through the existing service; the model never does. No task, bell or e-mail is created.

## Consequences

- The proposals of 2026 are listed once (a one-time run outside the nightly limit, on the owner's word) and new
  opinions as they are sent.
- Removing the feature is the two switches' rows, the four tables, `app/ai_helpers/outcomes.py` and the modules
  that register with it; nothing else reads them.
