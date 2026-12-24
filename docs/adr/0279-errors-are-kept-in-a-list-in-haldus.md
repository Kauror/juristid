# 0279 — Errors are kept in a list in Haldus

Date: 2026-12-24 · Status: **Accepted** (owner, 24.12.2026: «are we collecting errors like these?», «so we could
diagnose etc and fix stuff», «yes build it»; the page and its texts: «its ok»). Additive migration
`core/0006_recorded_failure`.

## Context

A press of «Käivita kohe» failed for everybody and nothing said why. An error no view catches leaves a traceback in the
container's log, and the monitor counts those lines without naming them. A press whose AI or outside service failed was
often caught, answered with a sentence and written nowhere. Finding a cause meant reading log files on the server.

## Decision

1. **Two things are recorded** (`app.core.failures`): an error no view caught (Django's `got_request_exception`), and a
   press whose AI or outside service failed, noted where the failure is caught (`failures.note`). An ordinary refusal,
   a missing page and a nightly run are not: refusals are not faults, and the night has its own record (ADR 0237).
2. **A row holds names, codes and numbers from an allow-list**: route names, a reason from a fixed list, the
   exception's class, the function and line in our own code, the HTTP status, the service, the role, the Teema's id and
   the build. Never the exception's message, a form value, an address, a person or a secret. A message can quote any of
   them, so it is not read at all.
3. **Recording never costs the page anything.** The row is written on `request_finished`, after the answer has gone,
   in its own short transaction with its own time limits, and every step swallows its own failure.
4. **A repeating fault is one row with a count.** The key is the kind of failure, the day, the role, the Teema and the
   build. After 500 new rows in a day the Teema is left out of the key; after 1000 nothing new is stored. One request
   leaves at most ten kinds, and an error that is noted and raised on is one failure.
5. **When the database is what failed** (it did not answer), the same fields wait in a small file in the container's
   temporary folder, at most about 256 KB and a day, and are stored after a later request. A record the table refuses
   for any other reason is dropped, not tried again. Whatever is lost leaves one warning. A container replaced
   meanwhile loses the file; the log line stays.
6. **The page is Haldus → Süsteem ja õigused → Vead**, for a verified technical administrator, read-only. A Teema's
   number is shown and linked only to a reader who may open that Teema.
7. **Ninety days**, deleted by the nightly maintenance step, like the MCP call log (ADR 0252).
8. **At most one message a day** (`new_errors`, `manage.py failure_report --mark`): the kinds met for the first time,
   and the known ones that came back after seven days without one or happened 20 times or more since the last message.
   Each row remembers how much of its count has been looked at. The monitor's own count of ERROR lines leaves out the
   web lines this list holds, so one failure is not told twice. It leaves nothing out on the first run, when the list
   cannot be read, or when the recorder's own warning says that something was not stored.

## Consequences

- A known kind that happens now and then sends nothing more; its count on the page grows. A kind whose last row is
  past 90 days is new again.
- The Teema is an id and not a foreign key: `app.core` imports no domain application for it, and a failure neither
  holds back nor follows a Teema's deletion.
- The table is a log: a restore brings it back but does not compare it, and the data export leaves it out as the
  system's own.
- A new button that asks an outside service calls `failures.note` where it catches the failure. One whose error is not
  caught needs nothing. A new ERROR line beside such a call belongs in the monitor's `FAILURES_LISTED_LOGGERS`.
- A failed model request is told in one place (`ai_call.tell_failure`): one entry here and, for «Käivita kohe», the
  ERROR line of ADR 0255, which the monitor leaves out as above.
- The ChatGPT read role may not read the table (`db_role.WITHHELD_TABLES`), so the release that brings it applies the
  reader's grants (`mcp_db_role`) after the migration and before `mcp` starts; otherwise `mcp` refuses to start
  (`juristid.E047`).
- Errors in the browser's own scripts are not recorded.
