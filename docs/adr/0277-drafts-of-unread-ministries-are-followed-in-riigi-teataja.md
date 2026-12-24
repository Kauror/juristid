# 0277 — Drafts of the ministries we cannot read are followed in Riigi Teataja

Date: 2026-12-24 · Status: accepted (owner, 2026-12-24, on «May I have the Riigi Teataja reading
built?»; the Estonian texts, the same day: «Otherwise, it's good»)

## Context

The registers of Siseministeerium, Regionaal- ja Põllumajandusministeerium and Välisministeerium
forbid programs or reject them (ADR 0217 §3), and so does EIS. Their Teemad were followed nowhere.

Riigi Teataja publishes a list of draft procedures (`/et/otsing/eelnoud`): every draft that entered
EIS, with its EIS number, title and stages, each with a date and an address: coordination and the
Government in EIS, the Riigikogu, the President, the publication. It needs no login and its
`robots.txt` does not forbid it (read 2026-12-24). It holds no documents or letters, and the
address behind its search page is not a published interface.

## Decision

1. **Three new sources of the register watch** (`RT_SIM`, `RT_REM`, `RT_VAM`), one per ministry,
   read by `app/register_watch/sources/riigi_teataja.py`. A Teema of such a ministry is searched for by
   the two distinctive words of its title, like the other ministries' (ADR 0217 §7). A lawyer may
   replace the words, or type the draft's EIS number («SIM/26-1378»), which follows exactly that draft.
2. **Each stage is a finding**, and nothing reaches the Teema until a lawyer adds it. Because the list
   goes on past the ministry, the Riigikogu's stages and the publication, with the act's address, are
   offered too. The Riigikogu's are left out when the Teema already follows its bill there.
3. **It is read gently and without a name.** At night, five seconds apart, one search per Teema (a
   year at a time only when the answer is full), with no cookies and a user agent that names neither
   the application nor the Chamber. Only the first search word leaves; the rest is matched here. The
   outbound rule for restricted and test Teemad holds as for every register.
4. **A changed page is a failed reading, never «nothing new».** An answer without its count or list,
   rows that cannot be read, or rows that do not hold what was asked for are errors on the run. An
   empty answer is believed only after the same search has found a draft known to be there.
5. **EIS is only linked to.** No address in an answer is opened by the application; one that leads
   anywhere but EIS, the Riigikogu, the President's register or Riigi Teataja is replaced by the
   draft's own page in Riigi Teataja.
6. **No model.** What this source finds is not sent for judging (`watch.SEARCHED` leaves it out).
7. **The Teema says what is and is not read.** These ministries stay in `coverage.UNREAD_REGISTERS`:
   that list says whose letters no program can read, `phrases.MINISTRY_SOURCE` says where a Teema is
   searched for, and a ministry may be in both only through one of these sources. While the list is a
   Teema's only source, the note on its page and on the «Registritest» tab says that only the stages are
   read and links the ministry's register. A Teema with no source keeps «not updated».
8. **Three failed nights are said, judged by the watch's own reading.** The nightly sweep does not read
   the list, so `coverage.record_night` asks how the watch fared: read if any Teema's search was answered,
   failed if all that were asked failed. A night when no Teema asked counts neither way, and a list
   nobody follows any more is not failing. The note, the bell and the alarm then name the stages and link
   Riigi Teataja.

## Not done, each its own decision

- **New drafts of these ministries on «Uued eelnõud».** The nightly sweep (ADR 0218) does not read the
  list: the candidates would need the model's verdict or stand there ungraded.
- **Every Teema from EIS to its entry into force.** The list could follow the other ministries' drafts
  too. The date an act takes effect is in the act, not in the list; today `Jõustumised` are typed in or
  come from Lovable.

## Consequences

- A title worded differently in EIS is not found until a lawyer gives other words or the EIS number.
- Riigikantselei has no drafts of its own in the list and stays unread.
- The migration changes choices only; the release before this one ignores the new sources' rows as
  names it does not know, so a rollback loses nothing.
