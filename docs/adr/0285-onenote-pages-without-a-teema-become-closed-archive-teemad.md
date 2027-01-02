# 0285 — OneNote pages without a Teema become closed archive Teemad

Date: 2026-12-31 · Status: **Accepted** (owner, 31.12.2026). One migration (`reporting/0012`, a trigger).
Builds on 0203 (the register's replacement) and 0213 (the nightly Lovable synchronisation); changes neither.

## Context

The department leaves OneNote. Some pages, with their files, belong to no Teema in Juristid and to no topic in the
register. Without a Teema their files have nowhere to be, because every document hangs on one. Giving them ordinary
Teemad would put old, undated, ownerless rows into every list and every yearly figure.

## Decision

1. **Each such page, or a few that belong together, becomes one closed archive Teema.** `origin=LEGACY_ONENOTE`,
   `record_mode=ARCHIVE`, closed; no number, owner, received date, reporting year or source era. A year or date the
   reviewed list gives is kept on the import record as evidence and feeds no filter.
2. **The import's own record is the mark, not the origin.** The historical importer made OneNote-only Teemad of the same
   origin, and those stay exactly where they are. Ours carry an `EvidencePilotRecord` with `pilot="onenote-archive"`,
   `record_kind="MATTER"`, and one `PAGE` record per page GUID.
3. **They are in the Teemad table and in no figure** (owner, 2.1.2027, replacing «on no list» of 31.12.2026). «Suletud»,
   «Kõik», the numbers on those tabs, every filter, both Excel exports and search have them, like any other finished
   Teema. One queryset method, `MatterQuerySet.without_onenote_archive()`, is named by each surface that leaves them out:
   Osakond, Statistika and its exports, ChatGPT's lists and counts, suggestions, news and overview matching, «Ootab otsust», the
   AI helpers, reminders, the bulk hand-over and the Lovable inventory. It is never the default manager: the table,
   search, the Teema page, permissions, file checks and deletion must still see them. **Only while nobody has reopened it:** «Ava
   uuesti» makes it a full record for good, and from then on it is an ordinary Teema everywhere, open or closed again,
   which its page already looked like (point 8).
4. **With `andmed=paris`, the address a statistic opens, the table leaves them out**: a figure's list holds what the
   figure counted.
5. **The register's replacement and the Lovable inventory go by the mark alone**
   (`MatterQuerySet.made_from_onenote_page()`), reopened or not: they are not the register's, so nothing retires them,
   no Lovable topic is tied to one, and the check after a replacement does not count them.
6. **One command, all or nothing** (`onenote_archive_teemad create`): a rehearsal unless `--apply`; the list's and the
   plan's digests, a typed intent and a proven backup set to write; a journal on disk before the commit; a second run
   says «already done». A page that has a Teema, or that a register Teema names, refuses the whole list.
7. **An undo that takes back exactly the journal** (`onenote_archive_teemad undo`), through a third named door in
   `app/matters/deletion.py`, `undo_onenote_archive`. It refuses the whole undo if a person has done anything on one of
   them, and if files have come since unless `--allow-files` says so. The stored bytes stay as orphans, so a database
   restore reverses it.
8. **To a reader it is a finished Teema like any other** (owner, 2.1.2027: «It is a topic. If it's finished, it says it's
   finished»). Its badge is «Lõpetatud», its files are in the file list, and no page calls it an archive record, an import
   or a OneNote page: no banner, no «Arhiiv» badge in search, no «Kirje liik», no «Päritolu» (both cells empty in the Excel), no creation row in `Teema
   käik` (`Matter.shows_archive_mark`). The mark stays in the database for points 3, 5 and 7.

9. **A finished subject that has no OneNote page may come the same way** (owner, 2.1.2027, on the subjects the
   department's file folders hold and the register does not: «let's add them all»). Its row names a `source` key
   («set/key») instead of pages, once in all lists, and there is no `PAGE` record. Everything else above holds: the same
   mark, the same gates, the same undo. Its files come by their own import and are taken back by that one first.

## Consequences

- A new figure, suggestion or work surface must name the method. `tests/test_onenote_archive_surfaces.py` and
  `tests/test_onenote_archive_statistics.py` hold the present ones; the second compares every metric of the catalogue.
- The kept Statistika facts now read the import records, so a write to that table moves their version too
  (`reporting/0012`); no column and no row changes.
- The command makes no page row. The OneNote capture import writes the page, its text and its files, and proves which
  Teema a page belongs to by the `PAGE` record.
- A reopened one has no reporting year until somebody gives it one, so a yearly figure counts it only from then on.
- Any other archive record a person reopens stays an archive record, as before; this decision does not change that.

## Alternatives

- **The origin alone as the mark:** it would have taken older Teemad off the lists and changed published figures.
- **Back to the archive when it is closed again:** work done on it would leave the figures it was counted in.
- **A column on the Teema:** a migration and a second truth beside the import record, for a fixed set of rows.
- **A filter in the default manager:** search and the Teema page would lose them, and a check that must see every Teema
  would pass without looking at these.
- **One Teema for all pages:** search would find a heap, not a page.

## Reversibility

The undo above, while nobody has worked on them. After that, each Teema is deleted by hand like any other.
