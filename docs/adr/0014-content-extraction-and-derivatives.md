# ADR 0014 — Content extraction: derivatives, the worker, and child-content search


> **Amended by ADR 0072 (2026-09-10).** Two of this record's premises no longer
> hold. Extraction is not a persistent capability of every canonical document:
> corpus-wide extraction is an operator command and is not deployed as a
> service, because running it over the archive saturated production's storage.
> And the malware gate this record defined is gone with the scanner ADR 0066
> built for it — no scan state stands in front of any parser. What stands
> unchanged is everything about *derivatives*: they are rebuildable, they are
> not evidence, the original bytes are immutable, and a parser upgrade builds
> alongside the representation that is serving.
- Status: accepted
- Date: 2026-08-19
- Stage: 2B
- Related: ADR 0003 (document lifecycle), ADR 0005 (authorization), ADR 0006
  (search architecture), ADR 0013 (search projection and child content)

## Context

Stage 2A left Juristid able to store a ministry PDF correctly and unable to say
what was in it. ADR 0003 named `DocumentDerivative` as Stage-2 work and left
`DocumentVersion.extraction_state` as the hook. ADR 0013 deferred Entry,
Submission and document-body search with a specific condition attached: it could
be built once child visibility could be shown to be evaluated from current
source data before ranking, counting or snippet output.

This ADR records what was built and, more usefully, the decisions that were
close.

## Decisions

### Derived content is a separate layer, and it is disposable

`DocumentDerivative` holds one parser's output for one exact `DocumentVersion`.
`DocumentTextFragment` holds that output's text in locator-sized pieces. Both
cascade from the version and both may be deleted at will:

```
DocumentVersion (evidence, immutable)
    → DocumentDerivative     (what a parser made of it)
        → DocumentTextFragment (that text, with somewhere to point)
            → SearchDocument   (that text, vectorised)
```

Each layer is rebuildable from the one below and the bottom layer is bytes.
`rebuild_document_derivatives` regenerates the top three for a selected scope,
and a test asserts the regenerated corpus is identical — same content hashes,
same fragment count, same locators, same text. That test is the whole
justification for backing up only PostgreSQL and the evidence directory
(Stage-2B brief 68, 81).

**It extracts before it deletes.** The command originally deleted the existing
derivatives and then re-parsed, which put a window between the two in which the
file had no searchable text at all — and a parser regression, a missing OCR
language or a full disk turned that window into a permanent state for every
version the run had reached. On `--all` that is the archive. The order is now
the same one the publish path already used and for the same reason: the new
representation is built and promoted, and only then is what it replaced dropped.
A version whose rebuild did not reach `DONE` keeps exactly what it had, and the
run says how many did.

**`EmailAttachmentLink` is deliberately not in that layer**, despite being
created by a parser. It records that one exact binary arrived inside another
exact binary — a fact about the evidence rather than an opinion about its
contents — and it cannot be recomputed once the parser that knew has been
replaced. It sits under `PROTECT` and survives a derivative rebuild.

### One active derivative per version per kind, enforced by the database

A partial unique constraint on `(version, kind) WHERE status = 'ACTIVE'`. New
output is written as `BUILDING`, the previous `ACTIVE` row is demoted to
`SUPERSEDED`, and the new one is promoted — in one transaction, in that order.
Getting the order wrong raises rather than silently leaving duplicates.

The property this buys is that **a parser upgrade cannot empty somebody's search
results**. If the new version fails on a file the old one handled, the old
representation is still `ACTIVE` and still serving. Degraded is recoverable;
empty is indistinguishable from a document that was never there.

### Parsers are pure functions of bytes

An adapter receives a `SourceFile` and returns a `ParseResult`. It does not touch
the database, does not know about `Document` or `Matter`, does not decide
extraction state and does not open a network connection. Everything that writes
lives in `orchestrator.py`.

The payoff is that "the parser raised halfway" has exactly one meaning: nothing
was written. There is one place to reason about partial success rather than nine,
and a parser can be tested against a byte string with no fixtures at all.

### Locators are what the format actually knows

* PDF → page. The format has pages.
* PPTX → slide. The format has slides.
* XLSX → sheet and row range. The format has both.
* DOCX → section, paragraph range or table, and **never a page**.
* TXT/CSV → line or row range.
* Email → headers and body.

Word paginates at render time against a specific printer and font set; the file
contains no page boundaries. An invented `lk 4` sends a lawyer to the wrong place
in a ninety-page draft, and one such experience costs more trust than the locator
ever earns. The DOCX derivative records `pagination: not-available-in-format` so
the absence reads as a decision rather than an oversight.

### OCR runs per page, and only where the page needs it

The trigger is a page whose native text layer is below
`EXTRACTION_OCR_MIN_NATIVE_CHARACTERS` — not a property of the file. The normal
government PDF is a typed covering letter with a photographed annex behind it,
and a per-file decision gets that wrong in both directions.

Where both exist, native text wins. The author's own characters are exact and a
recognition engine's are a guess with a known error rate. Every fragment records
which of the two it is, and the preview badges OCR text, because presenting a
recognition result as the document's own text is a provenance defect.

The engine is local (Tesseract, `est+eng`, shipped in the image). No document
content leaves the host. `manage.py check_ocr_runtime` asserts the engine and its
language data are present, because Tesseract asked for a language it does not
have falls back to English and returns confident nonsense — which reaches the
search index looking exactly like success.

### The worker container writes evidence, and that was a correction

The extractor was first given evidence read-only. The argument was containment:
this is the process that opens untrusted files with half a dozen parsers, and it
only ever reads the originals, so it should not be able to alter them.

It is true of every format except one. **An email's attachments are themselves
new evidence**, and the worker is the process that captures them, so on a
read-only mount every `.eml` failed. The mount is read-write and the reasoning
is recorded here rather than quietly reversed, because the argument was
plausible enough to be made again.

What actually protects existing evidence is unchanged and was never the mount: a
PostgreSQL trigger rejects any UPDATE to the byte-identity columns, and there is
no code path that overwrites a stored object.

The same deployment found a second thing. An exception raised while *publishing*
a successful parse — a full disk, that read-only mount, a database that went
away — left the row in PROCESSING, to be reclaimed after the stale timeout and
fail identically for ever. `extract_document_version` now catches it and records
`publish_failed`, which needs `--force` to retry: a publish failure is an
environment problem, and a queue that silently retries one is a queue that hides
it.

### The queue is PostgreSQL

`SELECT … FOR UPDATE SKIP LOCKED` claims a version; the claim is a row state with
a timestamp; a claim older than `EXTRACTION_STALE_CLAIM_MINUTES` is reclaimed. A
worker that dies leaves evidence of what it was doing rather than a lock nobody
can clear, and its work is picked up without an operator running anything.

**The claim is a fence, not a lock.** The lock is held for one statement, and
parsing happens outside any transaction — deliberately, because holding a
connection open through a multi-minute OCR job would idle it for nothing. The
consequence went unstated for too long: nothing enforces a ceiling on how long a
parse may take, so a large scanned PDF can legitimately outlive its own claim
and be reclaimed by a second worker that is following the stale-claim rule
correctly. Both then finish, and both write. The observed shape of that is a
version marked `FAILED` by the loser of a race it did not know it was in, while
the winner's derivatives sit beside it perfectly intact, plus the attachment
Documents of a rolled-back publish left as orphaned evidence blobs.

The claim timestamp is therefore carried through the run and re-asserted at the
moment of writing: every terminal state change is one conditional `UPDATE …
WHERE extraction_claimed_at = <the value this pass took>`, and a pass that
matches no row writes nothing at all. In the publish path the re-assertion is
the *first* statement in the transaction, so it takes the row lock before any
derivative or attachment is created — a concurrent second publish queues on it
and then discovers its own fence is gone, rather than the two interleaving.

Preventing the reclaim was considered and rejected. A renewed lease would need
either a heartbeat from inside the parsers, which are pure functions of bytes by
design and may not touch the database, or a hard parse deadline, which would
turn a slow-but-succeeding OCR job into a failure. Making theft *safe* costs one
`WHERE` clause and the duplicated work; making it impossible costs the
architecture.

**OCR is bounded in time.** Tesseract is a subprocess and the parse that waits
for it is synchronous, so a page it cannot make progress on holds the worker
open indefinitely — no transaction, no error, just a queue that stopped, with
the heartbeat as the only symptom and a second worker reclaiming the row and
wedging on the same page. `EXTRACTION_OCR_TIMEOUT_SECONDS` bounds one engine
run, and exceeding it is an ordinary named extraction failure on one file.

**Reclaims are bounded in number (AUD-045).** A file that kills the worker
outright — out of memory, a native crash — never reaches a terminal write, so
the stale-claim rule handed it to the next worker, which it killed too, for
ever. Every claim now counts (`extraction_attempts`: one for a fresh or forced
request, plus one per reclaim of an unfinished claim), and a stale claim already
at `EXTRACTION_MAX_ATTEMPTS` (default 3) is settled `FAILED` with error code
`attempts_exhausted` inside the claim's own locked statement instead of being
taken again. `--force` starts the count over. The intake reader applies the
same budget to staged files. Its cause is closed at the source too: a PDF page's
size is bounded against `EXTRACTION_MAX_IMAGE_PIXELS` *before* PDFium allocates
the bitmap, for OCR and thumbnails alike — an oversized page is OCR'd at a lower
resolution and the extraction note says so.

**Rejected: Celery with Redis.** At six lawyers and a few files a day it is a
second piece of infrastructure to run, back up, monitor and explain, in exchange
for capabilities none of the work needs (AGENTS.md forbids introducing either
without measured need). If throughput ever becomes the constraint, the answer is
more worker processes against the same table.

### Search: one queryset, and the child's live restriction in the join

ADR 0013's concern was that indexing children would force the projection's
authorization predicate to vary by `source_kind`, turning one scoped queryset
into a union of three — "and a union is exactly where a count stops being
trustworthy."

It does not. `SearchDocument` gains real foreign keys to `Entry`, `Submission`
and `Document`, and `projected_visibility_q` maps each kind to the field path
that reaches its live override:

```
(parent is normal AND this row's own child is normal) OR participation
```

That is `child_visibility_q` with the second half selected by kind, in one `Q`,
over one queryset, producing one count. **The projection still stores no
visibility**, at either level, and a test asserts the column does not exist.
Restricting a document takes effect on the next query with no reindex, asserted
by a test that deliberately does not rebuild.

### Fragment text is copied into the projection

`SearchDocument.body_text` duplicates `DocumentTextFragment.text`. The
alternative — computing the vector from a joined column via a subquery and
reading `ts_headline` through the join — was tried on paper and costs a subquery
per vector plus a second query per result page, in exchange for text PostgreSQL
compresses anyway. The layering still holds: evidence rebuilds fragments,
fragments rebuild this.

### Trigram indexes become partial

Stage 2A had one row per Matter, so indexing every row's title cost nothing.
Stage 2B adds a row per fragment, where the design headroom is millions. Both
trigram indexes are now `WHERE source_kind = 'MATTER'`, and the fuzzy tier in the
query is restricted to the same rows so the planner can use them. Fuzzy matching
is a short-string feature — titles, references, names — and "which page of this
annex is nearly spelled like your typo" is not a question anybody has.

*Amended by ADR 0116 (ENG-010).* The indexes are no longer partial. The fuzzy
tier is still confined to Matter rows, but the substring tiers for child titles,
document names and aliases test other kinds, and with MATTER-only indexes they
had none — which, ORed with the rest, made every search a sequential scan. Title,
identifier and alias trigram indexes now cover every row; they index short
columns only, and body text is still never trigram-indexed.

### Snippets are text, not markup

`ts_headline` marks matches with two private-use bracket characters. The service
splits on them and returns a sequence of highlighted and plain runs; the template
writes the `<mark>` itself. There is no path by which output from a document
becomes markup in the page.

### Preview never renders the source format

Office files are shown as extracted text. Emails are shown as parsed fields and a
plain-text body — raw email HTML is never rendered, and script and style
*elements* are removed contents-included before sanitising, because a sanitiser
that strips tags and keeps text folds a stylesheet into the indexed body. Images
are shown only through the authorized download route, which is always
`Content-Disposition: attachment`.

The detail page keeps original and derivative visibly apart: a solid card with a
checksum and a download, and below it a section headed *Tuletatud eelvaade* that
names the parser that produced it.

### Email attachments become evidence with a row, not a sentence

Each ordinary attachment becomes its own `Document` with role
`EMAIL_ATTACHMENT` — never something more specific, because mail arrives from
ministries, members, associations and colleagues alike and guessing would file
half of them wrongly. Inline resources (signature logos, tracking pixels) are
counted in the message's metadata and do not become Documents.

An attachment's MIME type comes from its extension against the upload allowlist,
never from what the message claimed: a message's declaration is
attacker-controlled in exactly the way a browser's `Content-Type` is, and the
upload path already refuses to believe that one. Its malware-scan state starts at
`PENDING` and is never inherited — the message having been scanned says nothing
about what was inside it.

**Nesting is bounded across passes, not within one.** A message attached to a
message is preserved whole rather than expanded, which is the right call — but
the Document it becomes is itself a message, so the worker opens *it* on a later
pass and finds the message inside that one. `EXTRACTION_MAX_EMAIL_DEPTH` was
enforced by the EML parser, where it could never bind: each pass is a fresh
parse that starts counting at zero. The nesting exists only in the chain of
`EmailAttachmentLink` rows, so that is where it is counted, at the point where
an attachment becomes a Document. A file of nothing but envelopes could
otherwise manufacture a Document and an evidence blob per level, one entirely
reasonable-looking worker pass at a time.

The limit refuses *messages* and not their annexes. A PDF three envelopes deep
is still somebody's annex and cannot extend the chain, because nothing opens a
PDF looking for more messages.

### The malware gate is explicit about the environment

`is_eligible_for_extraction` processes `CLEAN` always; processes `PENDING` only
when `REAL_DATA_ALLOWED` is off. In a real-data environment an unscanned file is
simply not processed, and the scanner that would change that is a Secure Pilot
Gate deliverable. Nothing anywhere turns `PENDING` into `CLEAN`: replacing a
missing control with a lie about one is worse than not having it.

### The OneNote tool ends at an archive

*(The tool was deleted on 2026-12-27; see the amendment at the end.)*

`tools/onenote_export/` is outside the application: nothing in `app/` imports it
and it does not import Django. It reads with delegated `Notes.Read` — the least
privileged scope, and app-only authentication is not available for the OneNote
API in any case — through the device-code flow, so there is no client secret to
store or rotate.

It produces a neutral archive (`manifest.jsonl` plus per-page `page.html`,
`page.txt`, `metadata.json` and attachments) and a reconciliation report. It
creates no Matters and updates no register rows.

The reconciliation refuses to merge on similarity. Four tiers are automatic —
page id, canonical URL, shared reference token, reviewed mapping — and title
similarity is a review queue that can never become a decision. Stage 2A's
discovery work already proved a OneNote hyperlink in this register can point at
the wrong page; a similar title is weaker evidence than that, not stronger.

The token allow-list deserves its own line: page HTML names its resources by
URL, following one means attaching a Microsoft 365 access token, and a tool that
follows a URL it found in a document eventually sends somebody's token to a host
named in that document. Two hosts are permitted and the path shape is checked.

## Alternatives considered

**Synchronous extraction in the web request.** Rejected. OCR on a scanned annex
takes minutes; a lawyer filing incoming mail would wait for it, and a timeout
would leave the intake half-done.

**Celery and Redis.** Rejected — see above.

**Storing extracted text as the document.** Rejected, and it is the invariant
this whole stage is built to protect. The original binary is what Koda received
or sent.

**Rendering email HTML in a sandboxed iframe.** Rejected for Stage 2B. It would
be a second, subtler security surface (CSP, referrer policy, remote resource
blocking) for a gain — seeing the sender's formatting — that nobody asked for.
The original `.msg` is one download away.

**Trigram-indexing document bodies.** Rejected; the master specification (14.1)
names it as how a PostgreSQL search installation becomes unmaintainable.

**An external search engine.** Rejected. Specification 14.6 sets the conditions
for re-evaluating that decision — multi-million searchable fragments, or a
sustained failure to meet latency targets despite sound indexing — and neither
is close.

**A full OneNote migration now.** Out of scope by the brief, and correctly:
matching is unsolved, the links are known to be unreliable, and real content
cannot enter this environment before the Secure Pilot Gate.

## Consequences

A document uploaded through Saabunud is searchable by its contents a few seconds
later, with the page it was found on. Entries and sent opinions are searchable
for the first time, which closes the gap ADR 0013 stated in the empty-results
text.

The derived corpus is larger than the evidence that produced it and is not backed
up. That is the trade the rebuild test exists to justify.

`DocumentVersion` gained two operational columns (`extraction_claimed_at`,
`extraction_note`). Both are outside the immutability trigger's protected set,
which is unchanged.

## Reversibility

Parsers: high, one module each. The derivative and fragment models: moderate —
they are additive tables holding derived data, so dropping them costs the search
corpus and nothing else. The search projection's foreign keys: low, and
deliberately, because removing them would mean going back to a stored visibility
value.

## Amendment 2026-12-20 — Postipoiss letters are read

The owner decided (20.12.2026) that the files of the Chamber's own outgoing
letters in Postipoiss are read, locally and without AI, so each letter's page can
show its text in paragraphs. `postipoiss_import read-letters`
(`app/legacy_import/letter_reading.py`) reads only Postipoiss letter files that
have neither a reading of the same bytes as a Teema document nor archive text,
through `orchestrator.parse_source`, so the parse runs in the isolated
`batch-parser` like every other document (docs/adr/0230). One file at a time,
with a pause between files. The result is an `OpinionArchiveText` row with
parser `postipoiss-letter-reader`; `opinion_archive_search extract-text` leaves
those rows alone. The rest of the opinions archive is unchanged: still `BLOCKED`
where real data is allowed.

## Amendment, 2026-12-27: the OneNote export tool is deleted

On the owner's word. `tools/onenote_export` read OneNote through Microsoft Graph for the bounded proof of Stage 2B. ADR 0204
chose desktop OneNote and no Graph, and nothing has used the tool since. The pages come in through
`tools/onenote_capture` and the nightly import, and the rule about which page a register link names is
`app.legacy_import.onenote_capture.register_page_guids`; both stay as they are.
