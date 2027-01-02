# 0289 — Files without a Teema have a place of their own

Date: 2027-01-02 · Status: **Proposed** (asked for by the owner, 02.01.2027: "add them into Juristid, but without, you
know, a topic … so maybe if we find something, we can tie them to it"). Additive migration `documents/0020`.
Limited exception to 0076 (§5). Uses 0023's precedent, 0028's serving rules and 0282's ChatGPT boundary.

## Context

Moving OneNote and SharePoint into Juristid leaves files nobody can place: the subject is the Chamber's, the Teema is
not known. Until now Juristid could hold a file only on a Teema, as a Koda letter in «Arhiivikirjad», or not at all.

## Decision

1. **A table of its own, `documents.LooseFile`.** It holds the file's bytes (one row for one content), its name, its own
   date where known, the folder it came from, the import it came with and its text. `Document.matter` stays required: a
   Teema invented to hold unplaced files would stand in the register and in every count after it.
2. **A list beside «Arhiivikirjad»: «Failid teemata».** Search by name, folder and text; open; year filter. The tab is
   there only while there are such files. Everybody who reads business content reads it. It counts nowhere in
   Statistika, and the main search page does not search it, as it does not search «Arhiivikirjad».
3. **«Seo teemaga» moves one file or several to a Teema**, for everybody who writes business content. Each becomes an
   ordinary `Document` through the ordinary services, with its date, folder and provenance, and its own copy of the bytes.
   From then on the Teema's page, search, the virus check and the export treat it as any other file. Where the Teema
   already has the same content, the row points at that document and nothing is added.
4. **Closed Teemad take files too.** These are old papers, and most of their Teemad are finished. It is an archive
   letter's link, not new work, so it takes the evidence lock and not the open-Teema one.
5. **«Eemalda seos» takes a wrongly tied file back**, off a closed Teema as well. 0076 gives a person no way to take a
   file off a closed Teema; this is an exception for the one document this list itself put there. An opinion that stands
   on the file, or a legal hold, still refuses it. A file taken off its Teema any other way returns to the list too.
6. **Import by `manage.py loose_files`**: a dry run by default, a list with dates and folders, one file at a time so a
   stopped run goes on, and every file that stays out listed with its reason. Content already on a Teema, in
   «Arhiivikirjad» or in the list is not brought in twice. `--undo` takes an import out again, bytes too, except
   files tied meanwhile.
7. **The nightly reading reads them after the Teemad's own files**, inside the same limits.
8. **ChatGPT finds them** with `search_everything` (kind `LOOSE_FILE`) and reads them with `fetch`. In a read that leaves
   «Piiratud» out, a file whose content is a restricted document on some Teema is left out.

## Consequences

- Several thousand files wait behind no other reading, but a first import takes as many nights as the limit makes of it;
  `loose_files --read` does it at once.
- A file with no Teema has no «Piiratud» of its own: every business reader sees it until it is tied.
- The virus check examines documents, so a file is examined when it is tied. Before that it is served as an archive
  letter is, and refused when the same content is locked elsewhere.
- A Teema deleted for good returns the files it got from this list to the list.
- Tied files take their bytes twice. That is the price of never sharing one stored object between two rows.

## Alternatives

- **`Document` without a Teema:** every authorization and every count starts from the Teema; each would need a new case.
- **One hidden Teema as a container:** it would need excluding from the register, the statistics, search and the export.
- **«Arhiivikirjad»:** those are letters Koda sent, and Statistika counts from them.
