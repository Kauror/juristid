# 0253 — A read-only MCP endpoint without sign-in for the workspace-only ChatGPT app (`MCP_ANON_ENABLED`)

Date: 2026-12-08 · Status: **Proposed** (owner's decision of 8.12.2026, option A: «no sign in at all. Anonymous
calls are fine … the safety for us is people being signed into the ChatGPT workspace, and that's the filter»).
No migration of its own: the boolean column `anonymous` is part of ADR 0252's `mcp_writes 0003_mcptoolcall` (one purely additive migration for both). Builds on 0185, 0251 and 0252.

## 1. Decision

People in the chamber's paid ChatGPT workspace can read through a second ChatGPT app that needs no Juristid
account and no OAuth. Writing stays on the existing authenticated app, which this changes in no way: its `/mcp`
route, the OAuth server, the web login, existing grants and the private Juristid app are untouched.

## 2. What the endpoint is

- **Off by default.** `MCP_ANON_ENABLED` is the one switch. Off, the route does not exist (the `mcp` process
  answers 404/405). To turn it off: remove the variable (or set it to 0) and recreate `mcp`.
- A second, small MCP server inside the `mcp` process at `POST /a/<MCP_ANON_PATH_SECRET>/mcp`
  (`app/mcp_server/anonymous.py`). It is built from the **read tools only**; the write tools are never
  constructed for it (they are unknown tools there), and the `mcp` process holds a read-only database role and
  writes nothing, so writing through it is impossible by construction, not by a check. `tools/list` is
  the same 23 read tools.
- It reads as **one READER account**, named by `MCP_ANON_USER_UPN`, loaded afresh on every call and refused
  unless it is active, has the role READER (never a lawyer, head or administrator) and may read business
  content. It sees what any connected reader sees (ADR 0251 while `MCP_OPEN_READ` is on). «My own matters» is
  empty for it, by design.

## 3. What stands between it and everyone else

1. **An unguessable path segment** (≥ 32 URL-safe characters, constant-time compare; any other path under `/a/`
   is a bare 404). The URL is the secret: it goes into the ChatGPT workspace app settings and nowhere else.
   The `mcp` process keeps no access log (`access_log=False`), no application log line or call-log row
   carries the path (`test_the_secret_is_in_no_log_…`); Cloudflare's own logs show the URL path to those who
   read them. Rotate by changing the variable and the workspace app URL. The server refuses to
   start with a short secret or no account (`AnonymousConfigError`).
2. **Source addresses.** *Amended 10.12.2026 (audit A-01).* The first version matched `MCP_ANON_ALLOWED_CIDRS`
   against Cloudflare's `CF-Connecting-IP`. Production does not come through Cloudflare: the OpenAI tunnel
   client (`mcp-tunnel`) is the transport peer and any `CF-Connecting-IP` is whatever the request carried, so
   a caller could pick its own rate-limit bucket and pass the list with a forged value. Now the source is the
   transport peer; the header is believed only from a peer in `MCP_ANON_TRUSTED_PROXY_CIDRS` (empty by
   default: never), for a deployment that really puts a Cloudflare connector in front. `MCP_ANON_ALLOWED_CIDRS`
   set without a trusted proxy refuses to start (`AnonymousConfigError`): behind the tunnel it could only
   check the tunnel client's own address. A workspace or network restriction belongs in front of the tunnel
   (the ChatGPT workspace app's own settings), not in this list.
3. **Limits, all shared.** Per transport source, 300 HTTP requests per 10 minutes (`MCP_ANON_IP_REQUESTS_PER_10M`,
   429 with `Retry-After`), and overall 600 tool calls per 10 minutes and 5000 per day (`MCP_ANON_CALLS_PER_10M`,
   `_PER_DAY`), in addition to the per-call worker pool, timeout and result caps every tool already has.
   Through the tunnel there is one source, so the first is one budget the whole workspace shares, as it already
   was in effect; neither is a per-person limit. The 10.12.2026 change raised no limit. The server logs the
   limits and which source model applies when the endpoint starts.
4. **The call log (ADR 0252)** records every anonymous call with `anonymous = true` and no user; the Haldus page
   shows them as «Anonüümne».
5. **The one switch**, as above.

## 4. What it does not give

It is not authentication: whoever holds the URL reads what the READER account reads. The workspace boundary is
the owner's accepted filter. It identifies nobody: «who asked» is not in the log, and through the tunnel not even
a source address is, because every call comes from the tunnel client.

**Review, 17 December 2026 (owner decision 10.12.2026).** This endpoint and `MCP_OPEN_READ` (ADR 0251) stay on
for the workspace-wide test. The owner reviews them with K on 17 December 2026. That is a review date, not an
expiry: nothing in the code or the configuration changes on or after it, and no automatic shutdown exists.
Switching off stays the operator's one step (`MCP_ANON_ENABLED`, docs/mcp/OPERATIONS.md). No personal data beyond what business reads already hold is added.

**Quarterly review (owner decision 13.12.2026, security audit S-04).** A bearer URL with no end date needs a
standing review, so after the 17 December 2026 meeting the endpoint is reviewed every quarter: on 13 March,
13 June, 13 September and 13 December, the first on **13 March 2027**. Each review decides whether the endpoint
stays on, rotates `MCP_ANON_PATH_SECRET` if anybody has left the Koda ChatGPT workspace since the last one,
looks at the anonymous calls in Haldus → «MCP päringud», and confirms the READER account is still only a Lugeja
(the checklist is in docs/mcp/OPERATIONS.md). The answer is recorded here, one line per review:

| Review | Decision | Secret rotated |
|---|---|---|
| 17.12.2026 (with K) | — | — |
| 13.03.2027 | — | — |

### Amendment 10.12.2026 — restricted content is labelled (audit A-27)

The READER account reads `Piiratud` content like every business reader (ADR 0181), so the workspace does too.
The owner confirmed on 10 December 2026 that this stays: restricted content is a kept feature, readable to the
Koda ChatGPT workspace, and is not filtered out of this endpoint. What changed is that it arrives labelled: every
record an answer names carries its effective `sensitivity`, a restricted title starts with «[Piiratud] », and the
server instructions say what the label means (`app.mcp_server.sensitivity`, docs/mcp/OPERATIONS.md). The
`Piiratud` help in the application no longer says the content never leaves the application
(`app.core.visibility_help`). This endpoint still identifies no workspace member.

### Amendment 26.12.2026 — restricted content is left out (ADR 0282)

Replaces the amendment of 10.12.2026. The owner decided that the server hides `Piiratud` from ChatGPT. This endpoint
and the signed-in one leave restricted records out of every answer and count; a Teema asked for by its reference
is answered only with the fact that it is `Piiratud` and the name of its responsible person.

## 5. Deploy

Migration `0003` (call log, with the `anonymous` column); the writer's grant on `mcp_writes_mcptoolcall` is unchanged (INSERT). Create the READER
account by hand in Haldus → Kasutajad (role Lugeja, a dedicated address such as `chatgpt-lugeja@…`; it is
created inactive and the one-time activation link makes it active — no migration or command creates it), set the four variables in the `mcp`
environment, recreate `mcp`, run the workspace app against the new URL. Nothing starts until
`MCP_ANON_ENABLED` is set.
