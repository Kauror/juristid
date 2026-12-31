# 0264 — Koda's proposals are a ledger, and each outcome is a quoted reading a person confirms

Date: 2026-12-19 · Status: **Accepted** (owner's requests and decisions of 19.12.2026: «let's turn on the tool
helpers that are already built … they should also go into the AI tab that we have on topics»; «tracking which of
your own proposals reach the law … would be extremely useful»; the six decisions recorded in §6). Migrations
`ai_helpers.0008`, `ai_usage.0007`, `ai_helpers.0009` (amendment 19.12.2026), `ai_helpers.0010` (amendment
20.12.2026). Amends ADR 0255 (two more helpers)
and applies ADR 0227 under a helper's switch.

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

## Amendments (19.12.2026, before release)

Made while the six parts were put together into one release; nothing here changes a decision above.

1. **When a stage last read a bill: `StageCheck`** (migration `ai_helpers.0009`, schema only). One row per bill
   and stage step, `checked_at`, unique per bill and stage; the Riigikogu step, which reads the bill as sent and
   its readings at once, keeps its row under READING. Each night a step reads at most its partii of bills: the
   bills never checked first, then the longest unchecked (`outcomes.in_check_order`; the adopted-act step still
   takes adopted bills before those at the third reading among the never checked). A step marks a bill
   (`outcomes.mark_checked`) once it finished it without a failed read and without the spending limit stopping
   it, also when there was nothing to ask; a bill whose read failed keeps its place. Why a table: the three steps
   had each improvised a marker — the bill's `fetched_at`, which other readers move as well; the step's own
   outcome and analysis rows, which never move for a bill with nothing new, so a finished bill kept its place
   at the head of the queue; and a cache key, lost with the cache. Each could leave a followed bill unread night
   after night once there were more bills than the partii.
2. **The ministry's table: who is koda.** A commenter (or, in the Riigikogu's list of amendments, a proposer) is
   koda only under koda's own name (`riigikogu.organisation.is_koda_label`): «Eesti Kaubandus-Tööstuskoda» in
   its spellings, the bare «Kaubanduskoda», «EKTK». Another chamber of commerce is another organisation
   («Ameerika Kaubanduskoda Eestis», «Saksa-Balti Kaubanduskoda», «Rootsi Kaubanduskoda Eestis», «Soome-Eesti
   Kaubanduskoda», «Rahvusvaheline Kaubanduskoda», a foreign-qualified «Ukraina Kaubandus-Tööstuskoda»), and so
   is the Põllumajandus-Kaubanduskoda. A list entry counts as koda's only when one of its proposers passes that
   check; it is SHARED when it names anyone else. A ministry document without a table, whose running text only
   names koda, is never official evidence: it is asked about only when no file gave a table, and waits for a
   person. The lenient `organisation.names_koda`, which other readers rely on, is unchanged.
3. **«Teiste seisukohad» sends every opinion scrubbed.** E-mail addresses and phone numbers are removed from
   every opinion it sends, koda's and the other organisations' alike (`koda_said.scrub`), and the quote check runs
   on the text the model saw. When the Riigikogu lists no opinion of koda, the Teema's own sent «Koja arvamus» is
   used, never a «Piiratud» one; Haldus says so.
4. **READING is compared with the bill as initiated**, not with the previous reading: a bill first seen at a later
   reading still has every earlier change read, and an unchanged text sends nothing.
5. **Statistika.** The block is drawn only while the helper is on for the whole department (its switch lists no
   Teemad and no vastutajad), never per person and never while the page is narrowed to a lawyer; a hand-checked
   run over a few Teemad is not shown as the department's figures.
6. **The listing's request** has its own client timeout of 300 s (an answer of up to 16,000 tokens, not streamed);
   in the nightly step it is still bounded by the step's time left (ADR 0231).
7. **Deliberately not built:** figures per lawyer; an export of the block or its list; an MCP or «Küsi andmetelt»
   tool over the ledger; a closing tally on the Teema; ministry registers for acts that never reach the
   Riigikogu; opinions sent before 2026.

## Amendment (19.12.2026, after the first run on production)

The first run on production (ten opinions, owner's trial) listed one proposal. Eight of the ten newest opinions
were sent as signed containers (`.asice`), and a container's own text is only the list of its files and who
signed (`documents.extraction.asic`): the letter is a file inside it, a Document of its own. 17 of the 164
opinions of 2026 are sent that way.

1. **A signed container is read through to the files inside it** (`koda_said.opinion_text`, which «Mida koda
   ütles», «Arvamuse adressaadid», «Teiste seisukohad» and the listing all read): the files the container holds,
   in its order, never the container's own list; a «Piiratud» file inside is left out; a file sent both on its
   own and inside the container is read once. While none of the files inside has been read, the opinion has no
   text and waits, as an unread opinion always did. An e-mail's attachments are not read this way: an e-mail
   sent as the opinion is its body, and an attachment may be somebody else's text.
2. **An opinion that gave no proposal is listed once more when its text has changed** (`proposal_listing.changed`):
   the listing keeps the digest of the text it read, and «once per text» already was the rule. This is what
   reads again the opinions the first run settled from a container's list, and any opinion whose file is read
   only later. An opinion with an accepted or a set-aside proposal is never read again, so nothing a person has
   seen or decided moves. The earlier answers of «Mida koda ütles» and «Arvamuse adressaadid» are left as they are.

## Amendment (20.12.2026): the model points, the lawyer decides

The owner checked the first run of 2026 on five Teemad (20.12.2026) and found what a reading the model writes
cannot settle: a ministry's answer «Arvestatud» for a whole block of comments was copied onto proposals it did
not address; one ask was listed twice (a letter's body and its summary, a main ask and its fallback); a quote
from the opinion's reasoning stood in for the ask itself. The owner: «it just has to point me that there is a
possible that our opinion has been taken into account … then the lawyer should be able to add, yes, no, maybe»;
«the lawyer can modify the text in there, can merge, delete them»; «let's build redesign. The AI only points the
place, but it also can … compare the sections and show what has changed or why it was accepted».

1. **A proposal's result is the lawyer's mark.** `KodaProposal.verdict` is «Jah», «Osaliselt», «Ei» or «Ei tea»
   (`Verdict`), with the lawyer's own `note`, `marked_by` and `marked_at`; empty while not marked. A mark can be
   changed at any time. The model's `ProposalOutcome` rows stay as they are written, and are shown as
   **pointers**: the stage, the source and its passage, the model's reason, and its guess in the owner's words
   — «võib olla arvestatud» (REFLECTED, PARTIAL), «ei paista arvestatud» (NOT_REFLECTED, REVERSED), «ei selgu»
   (INSUFFICIENT). §6's «an official outcome counts at once» is withdrawn: nothing the model found counts on its
   own, official or not.
2. **«Vali allikas».** The lawyer chooses the pointer that shows what became of the proposal
   (`KodaProposal.chosen_outcome`), which confirms that pointer. A pointer that is wrong is set aside
   («Jäta kõrvale») as before. «Lisa töövõidu kandidaadiks» is offered only on the chosen pointer of a proposal
   marked «Jah» or «Osaliselt», and the lawyer's note goes into the candidate's text.
3. **The ledger is the lawyer's to correct** (`app.ai_helpers.ledger`). «Muuda» rewords a proposal (the model's
   wording is kept in `proposed_text`); «Ühenda» merges two or more proposals of one Teema into the one koda made
   first (earliest opinion, then its place in it): the others leave the ledger with `merged_into` set, and their
   passages and pointers are shown with the one kept; «Eemalda» takes a proposal out of the ledger; «Taasta»
   brings back a removed or merged one as it was; «Lisa ettepanek» adds a proposal the model missed to a sent
   opinion (`by_hand`). Every one of these writes a `ProposalChange` (action, before, after, who, when), kept for
   good. A merge carries the merged proposals' mark (when the kept one has none), source and notes into the
   one kept, so a mark never leaves Statistika; «Taasta» on a merged proposal gives back the ones that had been merged
   into it. A place a lawyer chose stays shown, and may still become a Töövõidu kandidaat, after a later reading of
   the same stage replaces it as the current one. An opinion with a proposal in the ledger is never listed again by the model (amendment 19.12.2026 §2
   already); a later re-listing leaves every opinion with a `ProposalChange` alone (`ledger.touched`).
4. **Statistika counts marks.** The block counts the period's proposals in the ledger, how many a lawyer has
   marked («Tulemusega») and not («Tulemuseta»), and the four marks; a merged or removed proposal is not
   counted, so one ask counts once. The evidence-level lines are gone: evidence is the chosen pointer's, shown in
   the list behind each number. Still department figures only (§6, amendment 19.12.2026 §5).
5. **What the model is asked.** The listing lists each ask once: an ask the opinion's summary restates, or a
   fallback to the main ask, is one proposal, and its passage is the sentence that asks, not the reasoning around
   it. When it still sees a proposal as essentially the same ask as an earlier one of the opinion, it says so
   (`same_as`); the later proposal points to the earlier (`KodaProposal.repeats`), shown as «Võimalik kordus» with
   a one-click «Ühenda». Nothing is merged by itself. The ministry's table: a block answer («Arvestatud» for
   several comments) is given only to the proposals whose ask its words address, the others are INSUFFICIENT. A
   later text: a provision that is gone is said as «Sätet hilisemas tekstis ei ole.» with the passage that now
   stands in its place. Every place gets one sentence of reason in Estonian. The cached analyses are not asked
   again for this (the cache key is the proposals' and sources' digests): the places found before keep their
   wording, a block «Arvestatud» included, until the opinion is listed again (§6), which gives new proposals and
   so a new key. An opinion a person touched is not listed again: there the lawyer's mark is the result.
6. **Listing again** (`manage.py relist_proposals --since 2026-01-01 [--apply]`): forgets the listing of every
   opinion since the date that no person has touched (`ledger.touched`: a change of the ledger, a mark, a chosen
   source, a proposal or place decided on), with its model-made proposals and places, and the stage checks of
   the bills their Teemad follow, so the nightly helper lists and reads them again under the current request.
   Without ``--apply`` it only counts. It is run on production only on the owner's word (it spends the nights'
   budget). `outcomes.counted` stays for the Haldus panel's figures.

## Amendment 20.12.2026 (afternoon): the tab the owner can read (mockup 3)

The owner, looking at Teema 2026_105: the marks were hard to read and to follow; «Jah» beside a place the
model called not reflected read as «yes, the model is right». The owner approved a third mockup and said to
build it.

1. **Three answers, one question.** The lawyer answers «Kas arvestati?» «Jah» / «Osaliselt» / «Ei». «Ei tea» is
   gone (`Verdict.UNSURE` removed; migration `ai_helpers.0011` clears it to unmarked). Not answering is the
   «don't know».
2. **The model's guess is a dashed answer, not a verdict.** The latest stage's guess becomes the dashed button
   (reflected → «Jah», partly → «Osaliselt», not reflected or reversed → «Ei»); one click confirms it. On the line
   of stages a place is only ✓ (reflected or partly) or ✕ (not reflected or reversed), «–» when unclear.
3. **The words side by side.** Each place shows koda's words beside the law's text; runs of three or more words
   they share are marked (`outcomes_teema.shared`). A later stage that quotes the same passage is one line
   («sama säte, sama sõnastus»), unless it is the chosen place. The model's reason sits under both.
4. **The answer saves the proof.** Of the places whose guess points the way the lawyer answered (✓ for «Jah»
   and «Osaliselt», ✕ for «Ei»), when they all quote one passage, answering saves the earliest, the one the tab
   shows in full, as the chosen source (`ledger.choose_source`, in the same transaction as the mark). So «Jah»
   never makes a ✕ place a Töövõidu kandidaat. «Vali allikas» is shown when the places quote different
   passages, or when an answer saved none; a source already chosen is kept.
5. **One count.** Above the list: proposals, the model's ✓ and ✕ (by its latest guess) and how many a lawyer
   has answered («üle vaadatud»). The tab's other AI sections are folded; this one, and a valdkond proposal
   waiting for a decision, stay open.

## Amendment 25.12.2026: an answer that read every opinion whole is added to, not replaced

«Teiste seisukohad» reads the 8 newest opinions besides koda's, together at most 120,000 characters. Four bills
have more (836, 947, 973 and 986 SE). On the owner's word their opinions were read whole outside the API, and the
positions found are to be put in place of the shorter answers as one analysis per bill, model `claude-session`,
with no entry in the AI usage ledger, because no request was made.

1. **`full` marks such an answer.** Its result lists the files looked at (`positions.FULL`). The nightly helper
   never puts a shorter reading in its place.
2. **A new opinion is added.** Only the listed opinions not in `full` are read, at most 8 a night, together with
   koda's. Their positions join the standing answer: under the issue of the same name, otherwise as a new issue.
   What a lawyer decided on the standing positions stays, as they are untouched.
3. **A failed question changes nothing.** The standing answer stays and the bill is tried again on a later night,
   three times at most. After that the new files are not downloaded again until another opinion is listed, and
   every run's notes say that they were not added.
4. **Koda's own opinion alone is no reason to read again.** When only koda's opinion changes, the standing
   relations («sama», «erinev») stay as they were read. Accepted: it is rare, and a full reading costs more than it
   would correct.

## Amendment 25.12.2026: older opinions may be listed, Statistika counts from 2026 on

On the owner's word the proposals of opinions sent before 2026 may be listed too, read outside the API (model
`claude-session`, no entry in the AI usage ledger, because no request was made). They pass the same quote check
and are shown on their Teema's «AI» tab like the others.

1. **Statistika does not change.** The block and the list behind its numbers count only the proposals of opinions
   sent in `outcomes.SINCE_YEAR` (2026) or later, whatever the period. What became of an older proposal is never
   looked up, so it would only read as «Tulemuseta». A lawyer's answer on an older proposal is kept on the Teema
   and is not counted.
2. **The nightly helper does not change.** It lists, and asks what became of, opinions of 2026 and later only
   (`outcomes.opinions`). Older proposals start no request.
3. **What does include them.** The Teema's «AI» tab, the counts of listed opinions on Haldus → AI abilised, and the
   full data export, which copies every row.

## Amendment 25.12.2026: how many opinions, and how many Teemad, were taken into account

Owner: «we've sent X number of opinions, out of which a Y number was taken into account»; and by Teema too, because
several opinions on one Teema can bring one success. Statistika's opinions tab gets «Koja arvamuste arvestamine»
beside the proposals' block, drawn under the same conditions (department only, the helper on for all of it).

1. **One success is enough.** An opinion is «Arvestati» when a lawyer has marked at least one of its proposals
   «Jah» or «Osaliselt»; a Teema when one of its opinions is. Ten opinions on one Teema and one success is 1 of 10
   and 1 of 1.
2. **Not known is not a failure.** «Ei arvestatud» only when every proposal is marked «Ei» (a Teema: when nothing is
   open and nothing succeeded). Anything else without a success is «Tulemus teadmata», and so is an opinion whose
   text nobody has read. «Ettepanekuta»: read, and no proposal found. No percentage is shown: a success is known
   after one answer, a failure only after all of them, so a share would mislead.
3. **The opinions are the page's own** (`opinions.opinion_facts`, ADR 0214), sent in `outcomes.SINCE_YEAR` or later.
   An opinion known only from the imported register counts as sent and is «Tulemus teadmata».
4. A proposal merged into another is the same ask, so its opinion takes the mark of the one it was merged into.
5. Both blocks use the same green for a success and the same red for «Ei»; «Osaliselt» is amber.

## Amendment 25.12.2026: «Küsi andmetelt» answers from the same figures

Asked how many opinions and proposals of 2026 were taken into account, «Küsi andmetelt» said the register keeps no
such figure, while Statistika showed it. §7 of the first amendment had left the tool out as not built in that round;
none of the owner's decisions was against it.

1. **One tool, for the chat only.** `get_opinion_outcomes` (`app.stats_chat.outcome_tool`) returns what
   `proposal_outcomes.success` and `proposal_outcomes.block` return for the page, so the two cannot differ.
2. **The page's limits hold.** Department figures, never per lawyer; opinions sent in `outcomes.SINCE_YEAR` or later;
   only while the helper is on for the whole department. Outside them the tool says that this is not counted and gives
   no number, never 0. While no lawyer has answered, it says that too: a missing answer is not a refusal.
3. **The MCP server is not widened.** The metric catalogue, `query_data` and `get_opinion_statistics` are shared with
   ChatGPT's and Claude's connectors, so the figures are in none of them.
4. **«Vastamata».** In Statistika the proposals without a lawyer's answer are called «Vastamata», no longer
   «Tulemuseta» (owner, 25.12.2026). The list's address keeps `naita=tulemuseta`, so saved links still open.

## Amendment 27.12.2026: every year since 2016, and what is confirmed kept apart from what is not

The proposals of the opinions sent since 2016 have now been read, and what became of most of them looked up, outside
the API. The owner asked for that work to reach Statistika, «Küsi andmetelt» and ChatGPT («Can this carry over to
statistics? Especially mcp and the küsi in statistics?»), and approved three things on 27.12.2026 («Yes 1-3, i like
the idea of disclamer where we tell which data has been validated by human, elwhich is still pending»). This changes
the owner's decisions of 20.12.2026 (only a lawyer's mark counts for anything) and 25.12.2026 (from 2026 on; not for
ChatGPT).

1. **Statistika counts opinions sent in 2016 or later** (`proposal_outcomes.COUNTED_SINCE`). `outcomes.SINCE_YEAR`
   stays 2026: it picks the opinions the nightly helper sends to the paid model, and a test holds that counting older
   years sends none of them.
2. **Three groups, one each** (`app.ai_helpers.results`). A proposal is *confirmed* once a lawyer has answered «Kas
   arvestati?», and then only their answer counts; *the AI's* while nobody has answered and the latest stage that
   could tell points to an answer, the one the Teema's tab offers; otherwise *unknown*. The first two are shown
   side by side and never added together. «Pole kindel» (ADR 0283) and a reworded text answer nothing.
3. **An opinion or a Teema is confirmed on lawyers' answers alone**, as before. Only where those leave it open may the
   AI's reading place it, and then it is the AI's: one confirmed «Ei» beside an AI «Jah» is «AI: arvestati», and one
   confirmed «Ei» beside an AI «Ei» is «AI: ei arvestatud».
4. **It is said.** While a figure holds an AI result, both blocks say «Kinnitatud tulemused on jurist üle vaadanud. AI
   tulemused ootavad veel juristi kinnitust.» An AI result reads «AI: …» and its bar is striped. «Tulemusega» became
   «Juristi kinnitatud» and «Vastamata» became «Tulemus teadmata», which now holds only proposals with neither; the
   addresses `naita=tulemusega` and `naita=tulemuseta` still open.
5. **Single proposals, for ChatGPT and «Küsi»: `get_koda_proposals`.** Each with its result, who the result rests on,
   and the source's stage, passage and link; found by words, Teema, period, result and basis. It says that only
   opinions that have been read are covered, so a missing Teema is never «koda asked for nothing». Department figures
   as before: no lawyer's name and no lawyer's note. `get_opinion_outcomes` stays «Küsi»'s own and gives the AI's
   figures under keys of their own.
6. **Every answer ends with how much is confirmed.** In «Küsi» the application writes the line from the tools'
   results, so the model cannot leave it out; when two reads say different counts, the sentence of point 4 stands
   there instead. ChatGPT is given the line and told to repeat it, which cannot be enforced.
7. **«Piiratud» stays out of ChatGPT** (ADR 0282). An outcome keeps its source document's id, and that document may be
   restricted while the opinion is not. A place whose source the reader may not open is dropped for that reader, with
   its guess, from the counts too; so are the places of a proposal merged in from an opinion they may not see.
8. The ledger's own counts now leave out a deleted opinion and one the reader may not open; before, only the Teema's
   visibility was asked.

No migration, and nothing here asks the model anything.

## Amendment 28.12.2026: «Kinnita» or not, and the source stays in the background

The owner: «Kinnita, or not; everything else in the background, it has the source to it». This replaces «Vali allikas»
of 20.12.2026 (afternoon, point 4).

1. **«Vali allikas» is gone.** While a proposal waits, each place that reads one way has «Kinnita» and «Jäta kõrvale».
   «Kinnita» saves the answer that place points to and the place as its source, in one transaction. A place read as
   unclear has «Jäta kõrvale» only. «Jah», «Osaliselt» and «Ei» can still be changed at any time.
2. **The source follows the answer.** An answer given with the three buttons takes the latest place that points the
   same way, and of the places that quote that same passage the earliest. A source already chosen is kept while it
   agrees with the answer. Where no place agrees, the answer is saved without a source (`ledger.clear_source`) rather
   than with one that says the opposite.
3. **A dot says what waits.** On the AI tab a section with something to decide stands open and has a blue dot
   («Ootab otsust»); both go when everything in it is decided. «Eelnõu muudatused» asks for no decision and has none.

## Amendment 30.12.2026: «Teiste seisukohad» goes through its bills in turn

The helper took the bills without an analysis first. A bill with no opinion of koda, or nobody else's, never gets an
analysis, so it came first every night. On 30.12.2026 there were 26 such bills and a batch of 20: the 13 analysed bills
had not been read again since they were analysed, and a new opinion on one would have been missed.

1. **The turn is counted from the check, not from the analysis.** Each bill read through is kept in `StageCheck` under
   `POSITIONS` (`outcomes.mark_checked`), also when there was nothing to compare. The bills never checked come first,
   then the longest unchecked. A failed read, the spending limit and the end of the step's time leave a bill's place as
   it is, as in the stages of «Koja ettepanekute arvestamine».
2. **The first night.** Before any check is kept, the bills never analysed come first, then the longest unanalysed.
3. **Listing again** (amendment 20.12.2026, point 6) forgets the checks of the proposals' stages only.

Migration `ai_helpers/0020` widens the values `StageCheck.stage` allows. No row changes and nothing else is asked of the
model.

## Amendment 31.12.2026: «Teiste seisukohad» has no «Kinnita», and its dot is each person's own

KO, 31.12.2026: «let's fix them all», on a check of every button's name and effect. «Kinnita» on another organisation's
position stored a name and a time, and nothing followed from it.

1. **«Kinnita» and «Kinnitatud» are gone; «Jäta kõrvale» stays** and hides a position for everybody, as before, also one
   confirmed earlier.
2. **The dot and the tab's number are for the opinions this person has not seen** on that Teema. Opening the «AI» tab
   shows the dot once more and clears it for them alone. The findings stay in the list. The dot's hint is «Uus arvamus
   teiselt organisatsioonilt» (KO, 31.12.2026: «Yeah, that's better»), because nothing there waits for a decision.
3. **It comes back with a new opinion**, not with a new comparison of the same ones: what is remembered is the opinion's
   file (`PositionSeen`: person, Teema, document). An opinion with a position confirmed earlier is not new to anybody.
4. The table is personal: left out of the data export, and withheld from the `mcp` role.

Migration `ai_helpers/0021` adds an empty table. After the release everybody's dot stands until they open the tab.
