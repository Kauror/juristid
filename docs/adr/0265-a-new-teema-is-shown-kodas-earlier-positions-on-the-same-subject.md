# 0265 — A new Teema is shown koda's earlier positions on the same subject

Date: 2026-12-20 · Status: **Proposed** (owner's request of 20.12.2026: «Start building the past memory … when a new
topic comes in … maybe the next day … a search will run showing the topics that we've had similar and their
contents, because we have a system right in there right now which tries to find other similar topics»; idea 4 of the
19.12.2026 AI ideas study; owner's answers of 20.12.2026 14:21Z in §2, §3, §4, §5). Migrations `ai_helpers.0011`, `ai_usage.0008`. Amends ADR 0255 (one more helper) and
reads ADR 0062/0087's engine without changing it.

## Context

ADR 0087 §3 gave «Võimalikud seosed» a card that says whether koda *did* something on an earlier Teema and refused to
say *what*: «producing a précis of an earlier Koda position is explicitly outside v1». The department still answers
that question by opening each file. Every sent opinion now has a one-line «Kokkuvõte» (ADR 0255 §3.2), and a model
can read a dozen of them and their opening pages for a few cents.

## Decision

1. **One more helper, off by default.** `Helper.PAST_POSITIONS` «Varasemad seisukohad», its switch created off by
   `ai_helpers.0011`, scope and batch as every helper's (ADR 0255 §1–§2). Ledger service `ai_helper_past_positions`,
   inside the nightly spending limit (`spend.SERVICES`).
2. **The shortlist is «Võimalikud seosed», unchanged and free.** `engine.related_matter_candidates` and
   `engine.opinion_candidates` for the Teema, all years, read as its vastutaja or the lawyer who pressed «Käivita
   kohe» (a nightly Teema without an active vastutaja is skipped).
   No new matcher, no embeddings, no new search index (ADR 0087 §1, §7). The engine's threshold decides what may be
   sent; the model only chooses among it.
3. **It reads everything, and says only that a «Piiratud» one exists.** Owner, 20.12.2026: «It has to read
   everything. If there is a limited topic, it has to say, there is data in the limited topic about this, which then
   the lawyer can ask permission to access». So, unlike ADR 0255 §5's other helpers, «Piiratud» Teemad and opinions
   are read and sent («Piiratud» is a sensitivity label, not an access boundary: ADR 0181); TEST and deleted Teemad
   are not. On the tab such an opinion is only «Piiratud teemas on selle kohta andmeid.» and the Teema's number —
   never its title, summary, the model's line or passage. E-mail addresses and phone numbers are removed
   (`koda_said.scrub`); text inside `<topic>` / `<opinion>` tags is made inert (`prompt_data`) and named data in the
   system prompt. At most 12 opinions, 2 of one Teema, 4 000 characters of each.
4. **Every kept opinion rests on its own words.** The model keeps at most five, best first, with one line of why and
   a passage found word for word in that opinion's text or «Kokkuvõte» (`riigikogu.analysis.quote_in`); an opinion
   without one is dropped and recorded with why. No «where it differs» line: the owner, 20.12.2026, «when we have a
   new topic incoming … there will not be an opinion for weeks», so there is nothing yet to differ from.
5. **When it runs.** The nightly `ai-helpers` step (last in order until 24.12.2026, since then before
   the two helpers that download from the Riigikogu: ADR 0255 amendment 24.12.2026): open Teemad created in the last 14 days with no
   answer for their current words (title, «Lühikokkuvõte», «Koja seisukoht», own opinions' «Kokkuvõte»), so a new Teema
   is searched the night after it comes in and again only when its words change; a failed request is retried on
   later nights, three times in all (one cut off by the step's time, or started with «Käivita kohe», is not counted). A lawyer who may write can start it for one Teema at once with «Käivita kohe» on
   its «AI» tab (owner: «a button into the AI section where the lawyer can immediately call for the AI work»), once
   per wording of the Teema; the tab is drawn for every Teema in scope so the button can be reached. A run by hand of
   the whole helper (Haldus «Käivita kohe», `run_ai_helpers --helper PAST_POSITIONS` without `--nightly`) also takes
   older open Teemad, newest first: that is the one-time run over the open register, which the owner wants later.
6. **Where it is read.** The Teema's «AI» tab: a not-restricted opinion only for a reader who may open it
   (`Submission.visible_to`), a restricted one as in §3; «Kinnita» / «Jäta kõrvale» as `FindingDecision` on the
   item's fingerprint. Nothing is written to the Teema or to any
   opinion. Haldus → AI abilised lists the Teemad asked and why answers failed.

## Consequences

- One table (`ai_helpers_pastpositions`, reader-readable; the kit declares 211 public, 196 reader tables).
- One request per new Teema, about 0.05–0.10 € with the default model; at 30–60 new Teemad a month, 3–6 €.
- The engine's answer depends on the reader it runs as (a business reader sees everything, ADR 0181); what a person
  is shown is decided by §3 and §6 at the time they read, not by who the search ran as.
- «Käivita kohe» on a Teema runs inside the request (100 s model timeout) and outside the nightly limit, once per
  wording of the Teema, so a lawyer cannot repeat it for the same words.

## Reversibility

High. Switch off on Haldus: nothing more is asked and the tab section goes. The table and the switch row are removed by
reversing `ai_helpers.0011`.

## Amendment 26.12.2026 — a Teema already linked needs no search and no «Kinnita»

Owner, 26.12.2026, of an opinion of the «Eelnev teema» that waited for «Kinnita»: «its pretty clear they are tied. no
human needed», and «no additional reading is needed by AI». So:

1. **The sent opinions of a linked Teema are read from the link itself**, each time the tab is drawn, whether or not
   a search ever ran: every earlier stage through every branch (`continuations.historical_predecessors`, nearest
   first), then every Teema related by hand (`related_materials.selectors.confirmed_relations`). A relation by hand
   has no direction, so on a closed Teema only opinions sent before it closed are shown. All of them are shown, with
   their own «Kokkuvõte»; none is asked for where it is missing. Scope is §3's and §6's.
2. **They are not sent to the model** (`shortlist` leaves them out). When nothing else is on the shortlist, no request
   is made.
3. **They do not wait.** No «Kinnita», nothing in the tab's number. Nobody is recorded as having confirmed one: there
   is no `FindingDecision` for it and no stored row was rewritten. An earlier finding on the same opinion is shown
   once, as the linked one, with its passage. Take the link away and it is an ordinary suggestion again.
4. **«Jäta kõrvale» stays**, recorded on the opinion as a person's `FindingDecision`. An opinion set aside as a finding
   before the Teemad were linked stays away; `_save` keeps such findings through every new answer for that reason. One
   set aside while linked stays away after the link is removed, also when a search then finds it.

Suggestions from Teemad that are not linked ask as before. No migration.

## Amendment 31.12.2026 — either press takes a find off the tab, and a tied Teema is only on the rail

Owner, 31.12.2026, asked what «Kinnita» does here («it's illogical currently»): it recorded a name and a time that
nothing read. Then: «we have this seotud materjalid, so those could be added there … the button could be, lisa seotud
materjalideks or something like that», «it could be seotud teemad», «it doesn't have to be the same topic … similar,
tied to it, overlapping, whatever», and of the rows: «it should go away from the AI section when either decision is made.
Either adding it, then it moves to the right side panel where the connected topics are. And … jäta kõrvale … then it
just goes away». So, replacing §6 and points 1, 3 and 4 of the amendment above:

1. **«Lisa seotud teemadesse» in place of «Kinnita»** relates the earlier Teema to this one with the ordinary untyped
   `MatterRelation` (ADR 0062): shown on both Teemad, written to both histories, withdrawn with «×» on the rail, after
   which the row is a suggestion again. No `FindingDecision` is made. The model's finds are never related by themselves.
2. **A Teema tied to this one is not on the tab**, however it was tied: related by hand, or an earlier or later stage.
   The rail names it, and only there is it removed. The «Kokkuvõte» of its opinions, on the tab since 26.12.2026, is
   read on that Teema. Its opinions are still never sent to the model.
3. **No «Lisa seotud teemadesse»** on a closed Teema (the service refuses it) or for a «Piiratud» find, whose title §3
   keeps off the tab and a related Teema would show.
4. **«Jäta kõrvale» stays**, as a `FindingDecision`. One pressed on a linked opinion before today still holds.
5. **A new find shows** by the blue dot and in the tab's number, as before (owner, the same day: «the blue dot has to
   stay there. When it finds something new, it should show»), until one of the two is pressed.
6. **One confirmed before is shown with the same buttons**, without a dot. Its stored decision is not rewritten and no
   relation is made for it; setting it aside replaces it.
7. **«Seotud teemad» is a heading in «Seotud materjalid»** over the Teemad related by hand, as «Varasemad etapid» is over
   the stages. Chosen documents stay first, under the section's own name. (The owner's round of 6.10.2026 had one heading.)

No migration.
