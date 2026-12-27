# 0270 — New files are checked for viruses in the background, and nobody waits

Date: 2026-12-23 · Status: **Accepted** (the request is the owner's, 23.12.2026: «just having a backup in there would
be fine … as long as it doesn't take up too much time from the user … No waiting behind the program»; the owner
approved the Estonian texts and switching it on the same day). Additive migrations `documents/0018_file_scan`, `audit/0048_file_scan_events`.
Reverses ADR 0072's removal of the scanner in another shape; ADR 0269 stays the door.

## Decision

1. **No save, upload or page waits, and none knows the check exists.** The `file-scanner` worker *finds* the versions
   stored since the check was first switched on that have no answer yet (`app/documents/file_scan.py`). A scanner that
   is slow, updating, down or switched off delays nothing; what came meanwhile is found when it is back.
2. **Files stored before the switch are never examined** (owner, 23.12.2026). `DocumentVersion.malware_scan_state`, dead
   since ADR 0072 and PENDING on every row, is not a queue and is not read.
3. **Three answers.** Clean, found, and *could not be checked*: a limit reached, a password, an error, a stored file that
   does not match its checksum, or a scan that broke off three times. ClamAV's default is to answer «OK» when it runs
   out of time; `AlertExceedsMax` makes it say so, and only the exact answer `stream: OK` counts as clean. A scanner that
   does not answer, or has no signatures, has said nothing: nothing is recorded and the file waits.
   Anything else that goes wrong with one file is counted against it, so it goes behind the others and none can stop
   the queue.
   ClamAV's guess from the links in an e-mail (`Heuristics.Phishing.*`) is switched off with `PhishingScanURLs no`: it
   calls ordinary newsletters and forwarded letters phishing, and we store many e-mails, so it would lock files that
   carry nothing. Known phishing is still found by its signature.
4. **A finding locks the bytes and nothing else.** Download and open redirect to the document's page, which says why.
   The answer is kept by checksum, so every copy is locked. The lock stays when the check is switched off.
   A file that could not be checked stays usable.
5. **An administrator is told and decides** in Haldus → Viirusekontroll: keep it locked, or allow it (a false alarm);
   either can be changed later, and each is in the access trail. A waiting finding, a silent scanner, a file that has waited two hours or
   signatures older than four days turn «Süsteemi seis» and `production_status` red, which the host monitor sends on. A file is named
   there only if the administrator may read its document.
6. **It cannot take the application down.** Both services sit behind the compose profile `scanner`, no other service
   depends on them, and each has a memory cap. `clamav` mounts none of our data, holds no secret, and is reached only by
   the worker, over a network with no way out; a second network, its own, is for signature updates.
7. **The scanner can be replaced**: one class in `scanner_backends.BACKENDS` and `MALWARE_SCANNER_BACKEND`.
8. **A clean answer is asked for again after 30 days** (added 27.12.2026), once the signatures have changed: at most 100
   files a night, between 1 and 5, one at a time and only while no new file waits. Until the new answer the file is as
   it was. A finding locks it (4) and reaches the administrator (5); a try that ends without an answer leaves the old one.
   Files stored before the switch are still never examined (2).

## Measured (ClamAV 1.5.5, full signatures)

About 1.0 GB when loaded, 1.1 GB at the peak and while signatures reload (`ConcurrentDatabaseReload no`; files wait up to
38 s meanwhile; with `yes` it is 2.0 GB). Cap 2 GB. A 95 MB PDF takes 4 s, a 90 MB ZIP of PDFs 2 minutes, all of it
examined. With a 10 s limit the same ZIP answers `Heuristics.Limits.Exceeded.MaxScanTime`.

## Consequences

There are minutes between a save and its answer in which a file can be opened. That is the owner's choice: the door
(ADR 0269) and the scanner on each computer stand in front of it. A version reads as text and is searchable whether or not it
is locked; parsing happens in the sealed service (ADR 0230). Files of the old archive are not `DocumentVersion`s and are
not examined.

**Switching on**, once: `MALWARE_SCANNER_BACKEND=clamav` in `juristid.env`, `docker compose … --profile scanner up -d
clamav file-scanner`, `MONITOR_SCANNER_PROFILE_ON=1` for the monitor, then the switch in Haldus. **Off**: the switch;
to free the memory too, stop the two services and set the monitor back to 0.
