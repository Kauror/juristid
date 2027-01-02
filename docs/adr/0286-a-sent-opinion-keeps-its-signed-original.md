# 0286 — A sent opinion keeps its signed original

Date: 2026-12-31 · Status: **Proposed**, waiting for the owner's word. Migration `audit/0052`: two event names, no row and no column changes.
Amends 0144 §5 («only on a draft»), for one case.

## Context

A sent opinion stands on one file, `final_version`, and may have further sent files (`SubmissionSentFile`, 0144 §5).
`bind_further_sent_files` takes them only while the opinion is being recorded: what went out is fixed when it is recorded.

For older letters the register often holds the letter itself, as `.docx` or `.pdf`, while the signed container it was sent
in was kept elsewhere. When such a container turns up later, the application has no true place for it. As an ordinary
file it is unconnected to its opinion. As an opinion's working document (`DocumentLink`, 0129) it would be called a draft.

## Decision

1. **One service, `add_signed_original`.** It adds one further sent file to an opinion that is `SENT`, and only a signed
   container (`.asice`, `.bdoc`, `.ddoc`) that holds a file whose SHA-256 is that of the opinion's `final_version`.
2. **The proof is read, not told.** The service opens the stored container with the nightly reader's parsers, limits and
   isolation, and compares with the stored hash. File names and the caller's word count for nothing. The container's own
   bytes are checked against its stored hash first.
3. **The same bytes or nothing.** The same letter in another format is refused. Whether two files say the same is a
   judgement, and this is not the place for one.
4. **Everything else is refused as before:** another Matter, a removed file, a working document, a file less restricted
   than the opinion, a draft's letter, a file already sent with an opinion. The locks and `check_evidence_is_usable` are
   those of `bind_further_sent_files`, which itself still refuses after the send.
5. **The opinion is not written.** Its letter, day, status, title and addressees stay, so no count moves.
6. **`remove_signed_original` takes back only this.** It finds the row through the event that added it. A file recorded
   with the send cannot be taken off this way. The document stays on the Matter.
7. **Both are recorded and shown nowhere,** as `SUBMISSION_SIGNED_ORIGINAL_ADDED` and `SUBMISSION_SIGNED_ORIGINAL_REMOVED`:
   the undo needs the rows, a reader does not. The file is simply there, beside the letter (owner, 2.1.2027), so neither
   `Teema käik` nor «Kõik muudatused» has a line for it (`HIDDEN_BY_DESIGN_EVENT_TYPES`).

No signature is verified, as everywhere else (0015, 0125). There is no page and no command.

## Alternatives considered

- **Write the row directly from an import.** It goes past the rule, leaves no event, and proves nothing.
- **Let `bind_further_sent_files` take a sent opinion.** Any file could then join a letter after the fact.
- **Make the container the `final_version`.** It rewrites what the send was recorded with.

## Consequences

- The container is shown with the letter wherever sent files are, and has their protection: it cannot be revised,
  reclassified or removed while the send stands.
- Reading a container takes as long as the nightly reader takes, before any lock is held.
- Reversible: `remove_signed_original` for each, then the code. The two event names stay in the history.
