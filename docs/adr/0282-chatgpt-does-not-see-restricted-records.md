# 0282 — ChatGPT does not see «Piiratud»

Date: 2026-12-26 · Status: **Accepted** (owner, 26.12.2026: «Piiratud teemad, yes, it should hide them from ChatGPT»).
No migration. Replaces the amendment of 10.12.2026 in ADR 0253 (audit A-27: labelled, not withheld).

## Context

Inside Juristid `Piiratud` is a label: every business reader reads the record (ADR 0181). From 10.12.2026 the
two MCP connections, both used from ChatGPT, returned restricted records too, marked. From 24.12.2026 the no-sign-in
connection's text asked the model to give no content of one. That was a request to a model; the server still sent the content.

## Decision

1. **Both connections leave restricted records out**, the signed-in one (ADR 0185) and the anonymous one (ADR 0253).
   The person who signed in may read the record in the application; what is withheld is its copy in ChatGPT.
2. **One switch at the one authorization point.** `server.run_reader` runs every tool inside
   `authorization.without_restricted()`. While it is active `scope_for_user` gives every reader, a break-glass actor
   included, the NORMAL-only scope that `visible_to` and `visible_children` already know. It only narrows: who reads
   nothing still reads nothing. It is a context variable, so it ends with the call and never reaches a web request.
3. **Counts too.** A figure that includes a restricted Teema says that it exists. ChatGPT's figures are therefore
   lower than Statistika's while something is `Piiratud`.
4. **Records without a visibility of their own follow their Teema**: draft candidates, Riigikogu invitations, page
   comments, and archive letters, by their links, their import, their Postipoiss pairing, or the same file.
   An attachment follows the message it came in, and a file in a signed container the container, however deep and
   read live (`app.core.derived_visibility.documents_restricted_by_origin`). The rule follows the
   recorded link to the message: a file added on its own, or copied to another Teema by a correction, has no such
   link and follows its own setting.
5. **A Teema asked for by its reference or id is answered with one sentence**: it is `Piiratud`, its data is not
   available here, and the user can sign in to Juristid or contact its responsible person, by name. No title, no
   dates. A plain «not found» would have ChatGPT tell a colleague that the Teema does not exist, and the owner's
   text for the connection already names the person. Whoever may not read the register is told nothing.
6. **A second lock.** The labeller (`app.mcp_server.sensitivity`) still reads the sensitivity of every record an
   answer names. On these connections a restricted one there is a fault: the whole answer is refused.
7. **Writes.** The gateway proposes nothing on a restricted Teema, and the receipt of an earlier proposal loses its
   content if the Teema has since become restricted. The approval page in the application is unchanged.
8. **The application is unchanged**: pages, exports, «Küsi» and the statistics board.

## What stays visible

- Asking for references one by one shows which are `Piiratud` and who is responsible for them (point 5).
- The Lovable tools say how many Teemad of a comparison the reader may not open («hidden»), and their totals of the
  synchronisation include them, without naming any. Archive totals count files, not Teemad.
- A letter nobody has linked to a restricted Teema is not known to belong to it.
- Text somebody copied from a restricted record into a NORMAL one is NORMAL.
- What ChatGPT read before a record was marked is not taken back.

## Tests

`tests/test_mcp_restricted_hidden.py` calls every read tool with some two hundred sets of arguments, adds a
restricted Teema (and, separately, restricted children of a NORMAL one), and requires the same answers. A tool that is
added without being compared fails the file.
