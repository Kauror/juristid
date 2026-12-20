# 0265 — A new Teema is shown koda's earlier positions on the same subject

Date: 2026-12-20 · Status: **Proposed** (owner's request of 20.12.2026: «Start building the past memory … when a new
topic comes in … maybe the next day … a search will run showing the topics that we've had similar and their
contents, because we have a system right in there right now which tries to find other similar topics»; idea 4 of the
19.12.2026 AI ideas study). Migrations `ai_helpers.0011`, `ai_usage.0008`. Amends ADR 0255 (one more helper) and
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
   `engine.opinion_candidates` for the Teema, read as its vastutaja (a Teema without an active vastutaja is skipped).
   No new matcher, no embeddings, no new search index (ADR 0087 §1, §7). The engine's threshold decides what may be
   sent; the model only chooses among it.
3. **Nothing that may not leave is sent.** Only Teemad `outbound.sendable_matters` allows and SENT opinions that are
   neither themselves nor their sent file «Piiratud»; e-mail addresses and phone numbers removed
   (`koda_said.scrub`); text inside `<topic>` / `<opinion>` tags made inert (`prompt_data`) and named data in the
   system prompt. At most 12 opinions, 2 of one Teema, 4 000 characters of each.
4. **Every kept opinion rests on its own words.** The model keeps at most five, best first, with one line of why and
   a passage found word for word in that opinion's text or «Kokkuvõte» (`riigikogu.analysis.quote_in`); an opinion
   without one is dropped and recorded with why. «Erinev seisukoht» (where its position differs from another kept one
   or the Teema's own) is shown only with its own passage found the same way.
5. **When it runs.** The nightly `ai-helpers` step, last in order: open Teemad created in the last 14 days with no
   answer for their current words (title, «Lühikokkuvõte», «Koja seisukoht», own opinions' «Kokkuvõte»), so a new Teema
   is searched the night after it comes in and again only when its words change; a failed request is retried on
   later nights, three times in all. A run by hand (Haldus «Käivita kohe», `run_ai_helpers --helper PAST_POSITIONS`
   without `--nightly`) also takes older open Teemad, newest first: that is the one-time run over the open register,
   on the owner's word only.
6. **Where it is read.** The Teema's «AI» tab, only the opinions the reader may open (`Submission.visible_to`),
   «Kinnita» / «Jäta kõrvale» as `FindingDecision` on the item's fingerprint. Nothing is written to the Teema or to any
   opinion. Haldus → AI abilised lists the Teemad asked and why answers failed.

## Consequences

- One table (`ai_helpers_pastpositions`, reader-readable; the kit declares 211 public, 196 reader tables).
- One request per new Teema, about 0.05–0.10 € with the default model; at 30–60 new Teemad a month, 3–6 €.
- The engine's answer depends on the vastutaja's view; what may leave is decided by the sendable filter after it,
  and what a person is shown by their own visibility, so neither depends on who the vastutaja is.

## Reversibility

High. Switch off on Haldus: nothing more is asked and the tab section goes. The table and the switch row are removed by
reversing `ai_helpers.0011`.
