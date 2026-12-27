# 0252 — Every MCP tool call is logged and shown under Haldus (`McpToolCall`)

Date: 2026-12-08 · Status: **Accepted** (owner, 27.12.2026, as it works today; from the owner's request of 8.12.2026: «monitor and see the incoming prompts … collect
those so we can make the MCP tunnel better in the long run»). One migration: `mcp_writes 0003_mcptoolcall`; one new
database-role grant (see §4).

## 1. What is recorded, and what is not

Juristid never sees what a person typed into ChatGPT: only the tool calls ChatGPT makes. For each call we keep the
time, the user (from the access token), the tool, the arguments (search words and filters), the outcome
(`ok`, `empty`, `error`, …), the result count, the duration and the correlation id. Arguments are reduced to
scalars and lists of scalars or of flat objects (a `query_data` filter; one level only, since the 19.12.2026
accuracy audit, A-5), text is clipped to 300 characters, at most 30 keys, and a record over 4000 characters
keeps only `{"_truncated": true}`. The tool's answer is never stored.

## 2. Path

`mcp` (read role) cannot write, so after each call it posts the record to the existing `mcp-writer` gateway
(`/v1/record-call`) in a background task with a 4 s timeout; any failure is only logged and never changes the answer.
The gateway verifies the access token itself (any scope), takes the user from the token — the body cannot name
another user — and inserts one row. It still deletes nothing.

## 3. Page

Haldus → Integratsioonid → «MCP päringud» (`mcp_paringud`, technical administrators only): filters for period and
tool, the list of calls, and statistics per day, user and tool, top searches and the searches that found nothing or
failed.

## 4. Roles and retention

- `juristid_mcp_writer` gets `INSERT` on `mcp_writes_mcptoolcall` (and may read it); applied with
  `manage.py mcp_writer_db_role --apply`. The gateway grant stays insert-only.
- `juristid_mcp` (reader) has the table in `WITHHELD_TABLES`; ChatGPT cannot read its own log.
- Retention is **90 days** (`call_log.RETENTION_DAYS`). The gateway may not delete, so `web` purges expired rows
  when the page is opened (`purge_expired()`) and by `manage.py purge_mcp_calls` (`--dry-run` counts). Wiring that command into the nightly cycle needs its own step (schedule, outcome record, cycle script, kit) and is a separate change.

## 5. Consequences

Deploy order: migrate, then `mcp_writer_db_role --apply`, then restart `mcp` and `mcp-writer`. Kit gates that
count the writer's tables (four → five) and the reader's withheld tables (+1) change with it.

*Amendment 10.12.2026 (audit A-05).* The retention ran only when somebody opened the Haldus page, so it
depended on a visit and a GET deleted data. It is now the nightly cycle's `maintenance` step
(`manage.py nightly_maintenance --outcome-json`, its own lane, budget 8 min, ADR 0229/0231), which also clears
expired Django sessions (never a live one). A part that fails makes the step FAILED. The page only reads
once the step has left its first scheduled record; until then it still purges on opening, so a release
whose host script was not installed does not stop the retention, and from 1.1.2027 a step that never ran
counts as missing (`nightly_outcome.NEW_STEP_GRACE_UNTIL`).
`manage.py purge_mcp_calls` stays for a manual run.

*Amendment 27.12.2026 (owner's decision).* A client over its read budget (ADR 0185 §7) may ask again and again. Only
the first `rate_limited` answer in a row is logged; the next one is logged after a call has been answered again. Every
refused call still gets the same answer, and every other call is logged as before.
