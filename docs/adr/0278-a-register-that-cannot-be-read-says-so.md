# 0278 — A register that cannot be read says so

Date: 2026-12-24 · Status: **Accepted** (owner, 24.12.2026: «we have to add a note to the topics that are for ministries
that we cannot read»; «when … trying to access the registry, and fails several times … it has to tell the administrator
and in the topics that are from that ministry»; the texts: «Never read. Yeah, the texts are fine.», then, the same day: «The one kontrolli registrit käsitsi. That is not
needed. … Just keep the one that it is not automatically readable. And if it's possible, add a link to it. … The käsitsi
is irrelevant in Estonian. Otherwise, it's good.»). Additive migration `register_watch/0014`.

## Context

Nine sources are read every night (ADR 0217, 0218). The registers of the Ministry of the Interior, the Ministry of
Regional Affairs and Agriculture, the Ministry of Foreign Affairs and the Government Office are not: their servers
refuse programs. A Teema of theirs said so only on its «Registritest» tab. And when a register that is normally read
stopped answering, the run's log said it, the Teemad did not, and nobody was told that it was the third night in a row.

## Decision

1. **Two notes on the Teema's page, never both.** A Teema of a never-read ministry says it is not updated from the
   register; a Teema whose register is failing says since when. Both link the
   register. The «Registritest» tab says the same in place of its own line. A Teema of a never-read ministry that
   follows a bill in the Riigikogu is watched there and carries no note. A closed or restricted Teema carries none.
2. **Failing means three nights in a row** (`coverage.FAILED_NIGHTS`). In the 32 nights before this the longest
   outage was two nights. A register counts as read when the sweep read it or the per-Teema watch did the same night.
   A register the run had no time for was not read.
3. **An empty register is a failing one.** A register that answers but shows no document at all from the last seven
   days counts as a failed night. The Riigikogu is not judged this way: a recess looks the same.
4. **One row per register** (`RegisterState`), written by the sweep after its reading and before any model is asked.
   The sweep, not the watch: it asks every register every night, whether or not a Teema is searched for in it.
5. **The administrator is told in three places.** The bell, once per outage, for every account that may manage
   accounts or is a technical administrator (`RegisterAlert`; it leaves the inbox when the register is read again).
   Haldus: the overview's «Registrite jälgimine» signal, and «Registrid» on the «Allikad» page. The server:
   `production_status` has a row of its own, and names the register in the row's label because the monitor's message
   carries labels only.
6. **RIK's registers are also searched for «seaduseelnõu»** (`ADR_SWEEP_WORDS`). Their search matches a word from its
   beginning, so «eelnõu» does not find «Seaduseelnõu», which the Ministry of Culture writes.

## Consequences

- «Does any source cover this Teema» is one function, `coverage.is_watched`. A later source for these ministries is added
  there, and the first note stops on the Teemad it covers.
- A note goes away by itself the night the register is read again. Nothing has to be switched off.
- A ministry that becomes readable is moved from `UNREAD_REGISTERS` to a source; its note then stops.
- The note follows the ministry on the Teema: a confirmed sender first, else the proposed one (ADR 0215). A Teema with
  no sender gets none.
- If the sweep itself does not run, this state stands still; the «Register sweep» row already reports that.
- The sweep makes six more requests a night, one for each RIK register, and one more to a register whose drafts are
  all older than a week.

## Amendment, 28.12.2026: a never-read register is said on «Registritest» only

The owner asked for the never-read note, and the one that only a draft's stages are read (ADR 0277), to stand on the
«Registritest» tab alone. Neither is on «Teema» or «Dokumendid» any more. The note that a register has failed three
nights in a row stays on «Teema», because it is rare and a document may be missed meanwhile; it left «Dokumendid».

## Amendment, 28.12.2026 (2): the failing note on «Teema» is shown once to each person

The owner: the warning should go once the lawyer has opened the page and surely seen it, with a small × beside it.
`RegisterNoteSeen` holds, for a person, a Matter and a register, the start of the failure that was seen. It is written
when half of the note has been on the screen, or by ×. The note comes back only when the register has worked and failed
again, because that failure has another start. «Registritest» goes on saying it, for everyone. Without a script the
note stays until × is pressed.
