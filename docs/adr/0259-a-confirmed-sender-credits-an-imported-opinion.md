# 0259 — a confirmed sender credits an imported opinion

Date: 2026-12-14 · Status: **Accepted** (owner, 14.12.2026: copy the 15 confirmed senders into Juristid,
crediting the former colleagues by the name their Teemad already carry rather than by new accounts).

## Context

An imported «välja saadetud» statement (`LovableOpinionOutcome`, docs/adr/0213 §10) says on which day an opinion
went out, never by whom. Every count by lawyer therefore credits it to the Teema's owner, which is today's
owner (docs/adr/0214 §6). For a Teema that changed hands after the opinion went, that is the wrong lawyer.
Lovable confirmed the sender of 15 such opinions by hand (its `opinionResponsibilityExceptions`, 9.12.2026);
the list is in its code, not its database, so the synchronisation never carries it. Fourteen of the senders
left the Chamber and have no account; Juristid already knows them as `Endine vastutaja` names
(`Matter.former_owner_name`), and Statistika counts their other opinions under those names.

## Decision

* `legacy_import.ImportedOpinionCredit`: one row per Teema and sent day, naming an account (`owner`) or a
  former colleague's name (`former_owner_name`), exactly one of them, with the basis in a sentence.
* `reporting.opinions.opinion_facts`, the one reader of sent opinions, credits the imported fact of that Teema
  and day to that person: the fact carries a copy of the Teema's facts with that person as owner, so every
  count by owner (Statistika, Osakond, exports) agrees without knowing about credits; an account is also the
  fact's actor, which Minu statistika reads, and a former name is never anybody's account.
* The Teema's own owner, its history and the imported statement are unchanged.
* Rows are written only by `manage.py credit_imported_opinions`, which holds the 15 lines, checks each
  against the synchronised Teema, its reference and the imported sent day before writing anything, and can run
  twice.

## Not in this step

No screen edits these rows, and the synchronisation does not write them. A future confirmed sender is another
line in the command (or, if Lovable stores handovers with dates, the synchronisation's own trail).
