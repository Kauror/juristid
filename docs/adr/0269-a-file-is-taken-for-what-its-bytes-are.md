# 0269 — A file is taken for what its bytes are, and a file left out is named

Date: 2026-12-23 · Status: **Proposed** (owner, 23.12.2026: «we have a fixed list of documents that we allow, the
containers, for example … and we block exe files, which is a given»; the Estonian texts wait for the owner). No
migration. Extends ADR 0072 §2 (upload validation) and ADR 0125 (signed containers).

## Decision

1. **One more question at the door.** After size, extension and leading bytes, `app/documents/file_door.py` asks what
   the file is. A program is refused whatever its name says; so is a Word or Excel file with macros.
2. **A ZIP is looked into.** Every member must be a format the door takes, or one of a short list of ordinary office
   formats (`ZIP_EXTRA_EXTENSIONS`). A locked ZIP is refused. The limits are the parsers' own (member count, inflated
   size, compression ratio), shared by a ZIP and the ZIP inside it; a third level is refused.
3. **The same question for files inside e-mails and signed containers**, asked by `email_intake` for a person's upload
   and the nightly reading alike. A name that disagrees with the bytes is not refused when the bytes settle another
   format the door takes: a `.docx` renamed `.doc` is stored as what it is. RTF, HTML or XML named
   `.doc` or `.xls`, which registers do send, is kept under its name unless it carries macros.
4. **A file left out never stops the message.** The message is stored and read, its other files are added, and the
   document's page names each file left out with a few words of why. The original message still holds it.
5. **Standard library only.** The check reads a ZIP's directory, inflates members within the limits and searches bytes.
   It opens no document; the format parsers stay in the sealed service (ADR 0230).

## Consequences

The list of what was left out is kept in the metadata of the message's text derivative, so there is no new table, and a
message read before this change names nothing until it is read again. Importers run by hand
(`add_evidence_version`) are unchanged: their sources are chosen and checksummed. This is not a virus scan: an
ordinary-looking PDF or Word file made to do harm passes it.
