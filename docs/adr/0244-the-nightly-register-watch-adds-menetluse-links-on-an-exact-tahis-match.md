# 0244 — The nightly register watch adds `Menetluse link`s on an exact tähis match

Date: 2026-12-07 · Status: **Proposed** (owner approved the proposal in the project thread of 7.12.2026: «approve»;
built as its own pull request; the first run is a dry run and nothing is switched on without the owner's go).
No migration, no database-role change, no change to the Lovable synchronisation.

Builds on 0089 (`Menetluse link` is a reference, not an ingestion), 0217 (the per-Teema register watch) and 0224
(Riigikogu bills are followed by their UUID).

## 1. What the owner asked

«Could this be added automatically during the nightly runs? When it finds the exact match, it could add them
there.» The lawyer copied the Riigikogu page and the ministry's register documents into the Teema's
`Menetluse link` card by hand, although the watch had already found the same addresses.

## 2. The rule: an exact tähis, nothing fuzzier

A link is added only when **all** of these hold:

* the Teema is one the watch may search (`watch.watched_matters`): open, `NORMAL` visibility, real data;
* the Teema's own title names a bill tähis («837 SE»), and the source is the one the watch created **from the
  title** (`TargetOrigin.TITLE`). A phrase search, a lawyer's own search word or a model's judgement never qualifies;
* for the Riigikogu, the bill page of the title-origin target (resolved from the exact number and kind); for a
  ministry register, a stored finding whose own title carries **the same tähis**;
* the address is https on one of the registers' own hosts (the watch's fenced hosts plus `www.riigikogu.ee`).

A finding a lawyer dismissed, or the model called unrelated, is not used.

## 3. Add-only, said plainly, never louder than a person

* An address the Teema holds is left alone. An address a lawyer **removed** is not brought back: removal is a
  decision (2026-11-22) and the watch does not reverse it. Nothing is corrected, reordered or deleted.
* At most `MAX_LINKS` (5) live links per Teema, counting the lawyer's own.
* The label ends «· lisatud automaatselt» (a lawyer who edits the label takes the row over), `created_by` is empty,
  and the `PROCEDURAL_LINK_RECORDED` history event carries `"automatic": true`. No new column: nothing about the
  record's shape changes, so the synchronisation's preserved-state digest is unchanged for existing rows.
* A link is still **a pointer and nothing else** (0089): the application fetches nothing from it.

## 3a. Synchronisation

`MatterProceduralLink` is Juristid's own record. The synchronisation already treats it as preserved state
(`lovable_pilot._preserved_sources`, `procedural_links`): a sync run changes no row of it. The test written
before the feature (`test_a_procedural_link_added_by_the_register_run_survives_a_sync_untouched`) holds that for a
row added by the register run. Lovable stays the source of truth for the Teema; this adds nothing to it.

## 4. It reads what the watch stored; it calls nothing

`auto_links.proposals_for` reads `WatchTarget` and `WatchFinding` rows. It opens no register and calls no model, so
a dry run costs nothing, and switching the feature on adds no outbound traffic and no model use.

## 5. Off until the owner says

`REGISTER_AUTO_LINKS` (`JURISTID_REGISTER_AUTO_LINKS`) is **off by default**; the nightly watch calls
`auto_links` after each Teema only when it is on. `manage.py auto_link_registers` is a dry run: it prints what
would be added; `--apply` writes it. The first production step is the dry run, read by the owner; switching the
nightly run on is a separate go.

## 6. Considered and not done

* **Matching by words of the title.** Fuzzier, and a wrong link in the card is worse than a missing one a lawyer
  adds in ten seconds.
* **Adding every finding as a link.** Findings are individual documents and belong in `Menetluse areng`, which a
  lawyer still decides; a link says where the proceeding lives.
* **A `created_automatically` column.** Would change the record's shape and the digest for no gain the label and the
  history event do not already give.
