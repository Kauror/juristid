# 0290 — Work that is no Teema has a page of its own kind: «Muud tööd»

Date: 2027-01-02 · Status: **Accepted** (owner, 2.1.2027, on the drawn pages: «Build it as drawn»).
Migrations: `matters/0060` (one column, one check), `other_work/0001` (three tables), `audit/0053` (event names).

## Context

Some of the lawyers' work is no law-making topic and repeats: a yearly survey with its own letters, questionnaires and
results. The owner: «this is a survey that we do each year … it needs files … every year, there's a new one, so it's
under the same page»; «at one point it could end, but it shouldn't be sort of an active type of thing»; and other
recurring or one-off work should fit as well. As a Teema it would stand for ever in the open list with no stage, no next
step and no deadline, and every count would have it.

## Decision

1. **A page is a `Matter` with `is_other_work=True`.** Files, reading their text, search, permissions, related Teemad,
   the audit trail and permanent deletion all hang on a Matter, and the page needs every one of them. It has no number: the
   database refuses one (`matters_other_work_unnumbered`).
2. **The default manager leaves it out.** `Matter.objects` is the Teemad. `Matter.with_other_work` has both kinds and is
   named only where the page belongs: its own views, the search index and its checks, the header's search, the ChatGPT
   lookup, the row lock and «Seotud teemad». `Matter.all_objects` stays everything. ADR 0285 rejected the default manager
   for its archive Teemad, because the Teemad table and most surfaces had to keep them. Here it is the other way round:
   almost nothing may see a page, so a list written next year leaves it out without knowing of it. What reads a child table
   by itself (the news watch, the candidate pool of suggestions) says so in its own query.
3. **Its content is years and dated rows**, in three tables of `app/other_work`: a year is a label unique on its page, a
   row is a day, what was done, files and a link, and a file is an ordinary `Document` that stands on a row. A row with no
   year stands under «Kõik aastad»; a page with no years is one plain list. Rows are not `Entry`: an Entry is a Teema's
   chronology and carries its rules.
4. **It can end, and nothing says it is going on.** «Lõpeta» closes it, and it is then read-only until «Ava uuesti». An
   open one has no badge. There is no stage, next step, deadline, reminder or notice.
5. **The doors:** the second tab of the Teemad page, search, and the Teemad it is related to. Any address built for a Teema
   (`/teemad/<id>/`) leads on to the page when the id is one.
6. **Left out of:** the Teemad table, its tabs and Excel files, Osakond, Minu asjad, Statistika, ChatGPT's lists and
   counts, the AI helpers, the register watch, suggestions of similar Teemad, the bulk hand-over, and the Lovable
   synchronisation with its inventory. The full export has it: the department's data leaves whole.
7. **An audit event about a row says its year and day, never its words**, because an event outlives a page that was
   deleted for good.
8. **A page can be filled from a folder and a list** (`other_work_import`): a dry run unless `--apply`, one transaction, all
   lines or none, every row and year marked with the batch's name in its audit event. `--undo` takes the batch back, except
   rows a person has changed since; the page itself stays.

## Consequences

- **A rollback shows the pages as Teemad.** Code from before this release does not know the column, so its default manager
  has them, as Teemad with no number. The Lovable check would then name them. A rollback that is to last hides them
  first; one of minutes does not matter.
- Every new figure or list built on `Matter.objects` is right as it is. One built on `Document`, `ChangeEvent` or another
  child table has to leave `matter__is_other_work` out itself. `tests/test_other_work.py` and
  `tests/test_other_work_statistics.py` hold the present ones.
- The first version copies nothing from last year and reminds nobody.

## Alternatives

- **An ordinary Teema, closed or open:** active work that is not active, or finished work that goes on every year.
- **A model of its own, with its own files:** a second evidence store, second search rows, second permissions, second
  deletion.
- **A Teema each year:** the owner wants one page, and the lists would gain a row a year.
