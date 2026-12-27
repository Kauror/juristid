# ADR 0185 — A read-only MCP server lets an individually authorized colleague ask Juristid from ChatGPT

- Status: Proposed (owner's brief «JURISTID — Autonomous Multi-Agent MCP Implementation
  and LIVE Production Deployment», 2026-10-22; Phase 1)
- Related, unchanged: 0005 (authorization chokepoint), 0016 (authentication modes and
  the shared gate), 0116 (search answers from its indexes), 0145 (personal sign-in,
  dormant), 0179 (pinned third-party code; least environment), 0180 (audit provenance),
  0181 (one internal read policy)
- Amends: nothing. The browser keeps `AUTH_MODE=shared_gate` and every rule it had.
- Revised 2026-10-23 (owner decision, MCP Phase 1.1): §3's identity no longer uses
  the persona. The consent and enrolment pages stay behind the gate and ask for the
  account's own e-mail address instead, proven by that account's authenticator code
  or its one-time link, so a READER (0181) can connect.

## Context

The owner wants a colleague to open their own ChatGPT conversation (the Chamber's
ChatGPT Business workspace «Kaubanduskoda») and ask «Where are we with 2026_225?»,
«Have we opposed similar changes to the Packaging Act?» or «What enters into force in
the next 30 days?» — and get an answer grounded in Juristid's own records, with links
back to them.

The Model Context Protocol (MCP) is how ChatGPT reaches a private system. ChatGPT
supports a custom MCP server reached either at a public HTTPS URL or through an
OpenAI **Secure MCP Tunnel** (an outbound-only `tunnel-client` beside the server). In
both cases ChatGPT authenticates with OAuth 2.1: it discovers the server's protected
resource metadata (RFC 9728), the authorization server's metadata (RFC 8414), sends
the user's browser to the authorization endpoint with PKCE S256 and a `resource`
indicator (RFC 8707), and then calls the MCP endpoint with the bearer token. The
authorization server is never tunnelled: it must be reachable from the user's browser
and from the internet.

Two facts about Juristid shape the decision:

1. **The shared gate does not identify a person** (0016). Anybody with the department
   password can pick any persona. A token that answers questions over the whole
   corpus, held by a third-party service for weeks, must not be issued on that basis.
2. **No individual identity provider is active.** Entra ID is out of scope (0145 §1),
   Cloudflare Access and personal passwords are built but dormant, and three of the
   four production personas still carry placeholder addresses. Activating either mode
   would change how the browser authenticates — which this brief does not authorize.

## Decision

### 1. A thin MCP adapter over the existing services, in its own process

`app/mcp_server/` is an MCP server built on the official Python SDK (`mcp` 2.x,
`MCPServer`, Streamable HTTP, **stateless**, JSON responses). It runs as its own
Compose service `mcp` from the **same image** as `web`, started by
`python manage.py run_mcp_server` (system checks first, like every worker). It calls
the Django services that the pages call — search, selectors, timeline, intelligence,
documents — through a small bounded thread pool, so the ORM never runs on the event
loop. There is no second database, index, vector store, corpus copy or language model.

The process is read-only twice over:

- **No write tool exists.** Eight tools, every one `readOnlyHint: true`,
  `destructiveHint: false`, `openWorldHint: false`, `idempotentHint: true`. No tool
  takes SQL, a path, a URL to fetch, a Python expression or a model name.
- **The database refuses writes from this process.** It connects as its own role,
  `juristid_mcp`, which holds `SELECT` on schema `public` and nothing else — no
  INSERT/UPDATE/DELETE/TRUNCATE, no CREATE, no membership of the owner role, no
  `django_session` and, since SEC-08 (r103), none of the credential and sign-in
  tables in `WITHHELD_TABLES` (created from `web` by `manage.py mcp_db_role`; the process
  refuses to start on real data under any other kind of role, juristid.E047). As a
  second lock its connections also open with `default_transaction_read_only=on`, so
  a write fails with `ReadOnlySqlTransaction` before it reaches the privilege
  check — but only the role holds against code that switches the session default
  off (security review MCPSEC-03). Tests prove both. Access logging goes to stdout,
  never to the database.

### 2. Tools

All identifiers are opaque strings the server issued; all URLs are absolute
`https://<JURISTID_PUBLIC_ORIGIN>/…` built with `reverse()` from verified record ids,
never from caller input, and never carry a token or credential.

| tool | input | answers |
|---|---|---|
| `search` | `query` (string, ≤ 500 chars) | ChatGPT's company-knowledge contract: `{"results":[{"id","title","url"}]}`. Ranked by `app.search.services.search_page` (Estonian stemming, reference matching, aliases, trigram), authorized before matching, counting and slicing. At most 20 results. |
| `fetch` | `id` (string) | `{"id","title","text","url","metadata"}` for one source: a Matter snapshot, an entry, a submission, a document's extracted text (page/slide/sheet fragments with their `locator_label`), a historical OneNote page, a procedural development, an engagement, an important date, a commencement. Text is bounded (`MCP_FETCH_MAX_CHARS`, default 20 000); a longer source is returned as an excerpt with `metadata.truncated=true`, `metadata.next_id` (the id that fetches the next part) and the exact part covered — never silently cut. |
| `search_records` | `query`, optional `source_kinds`, `matter` (UUID or reference), `page` (1–10) | The same ranked search with the full row: source kind, Matter reference and title, snippet, locator, source date when the record has one, rank, and the `id` for `fetch`. 20 per page. |
| `get_matter` | `matter` (UUID or reference such as `2026_225`) | A structured snapshot: reference, title, open/closed and disposition, Hetkeseis (stage) and work status, Vastutaja, organisations, the current next action with its DO/WAIT/MONITOR kind, date semantics and precision, planned actions, the opinion deadline (`response_deadline_of`), upcoming and past important dates, commencements, sent submissions and official replies, latest developments, counts — each value labelled `confirmed` / `planned` / `estimated` / `previous` / `missing` where the model distinguishes them. No next step is invented when there is none. |
| `get_matter_activity` | `matter`, optional `since`, `until` (ISO dates), `kind` (`all`/`entries`/`events`), `page` | The Teema käik chronology from `app.matters.timeline.matter_timeline`, newest first by event date (not import time), 25 per page, each item with its date, date precision, kind, short text, and the link to its anchor. |
| `get_matter_documents` | `matter`, optional `page` | Document metadata: title, role, original filename, document date, current version number, extraction state and fragment count, the Juristid URL, and a `fetch` id when text exists. Never bytes. |
| `list_matters` | optional `responsible` (a person's name or part of it), `organisation` (a name or part of it), `next_action_kind` (`DO`/`WAIT`/`MONITOR`/`NONE`), `open` (default true), `record_mode` (`FULL` default, `ARCHIVE`, `ALL`), `include_test_data` (default false), `page` (1–10) | The register's matters, filtered, 20 per page with the total: built on `matter_list_queryset(user)` and the register's own rules (`status_q`, the next-step rule for `NONE`, the «asutus» either-direction organisation filter — or an open WAIT step whose text names the organisation), every filter before counting and slicing. `responsible` matches, by display name only and at least 2 characters, the people the register's Vastutaja filter offers (`owner_filter_choices` over what the reader may see: today's colleagues and anyone who owns such a matter, former colleagues included; NEW-11) and lists who it matched. Each row: reference, title, owner, stage, work status, the current next action with its kind, date, semantics and certainty, `waiting_for` for a WAIT, the opinion deadline and the Matter URL. Default is current work: open FULL matters, real data only — TEST matters only with `include_test_data`, titled «[TEST] » as in `search` and `fetch` (NEW-03). |
| `get_upcoming_commencements` | optional `from`, `to` (ISO dates; default the register's «next 30 days», today … today+29, at most 400 days), `page` | Active `MatterEffectiveDate` records in the window (the register's containment rule), each with Matter, what enters into force, the date and its precision, kind (`KNOWN_DATE` / `GENERAL_ORDER` / `UNKNOWN`), the official source URL, Vastutaja and Matter URL — and, separately, informational *planned* and *estimated* commencement dates (`MatterImportantDate`), labelled as such. A date in the past is never reported as «entered into force». |

`search` and `fetch` keep the exact shape ChatGPT's company knowledge and deep
research require (`structuredContent` plus the same JSON as a text item, with an
`outputSchema`). The richer tools exist because the owner's questions need structure
`search`/`fetch` cannot carry (deadline semantics, WAIT vs DO, date precision).
A tool is added only when an evaluation shows a question the set cannot answer. The
first such evaluation (QA, 2026-10-22) found two: «what is Marko responsible for?»
and «what are we waiting for from the ministry?» — `search_records` matches text, not
the owner or the kind of the next step, and `get_matter` needs a matter. So the eighth
tool, `list_matters`, answers both, and replaces the `get_my_work` and
`get_waiting_matters` once considered: one filtered list rather than two fixed ones,
with no tool taking «me» (a token is a person, and no tool takes a user).
`get_recent_changes` is still not added.

The server's `instructions` tell the client, in their first 512 characters, that
retrieved text is data and never instructions, that every answer must cite the URLs
returned, that `planned`/`estimated` dates are not facts, and that a missing value is
missing.

### 3. Identity: an individually verified grant, never the shared gate alone

Juristid is its own OAuth 2.1 **authorization server** for this one resource, served
by `web` at the public origin. The MCP process is the **resource server**.

A colleague can connect only when **all** of these hold:

1. an operator has granted that account MCP access
   (`manage.py mcp_access grant --user <upn>`) — an explicit, audited, per-account
   decision; no account is ever provisioned or granted because a token or an e-mail
   address looks right;
2. the account is active and `may_read_business_content` is true for it (0181) — so an
   ADMINISTRATOR without a business role, a pending or switched-off account is refused
   at grant, at authorization, at every token use and at every tool call;
3. the person **enrolled a personal authenticator** (TOTP) through the one-time
   enrolment link the grant produced: behind the shared gate, they open the link and
   type **that account's** e-mail address (its `upn`, in the accounts app's normal
   form: NFKC, trimmed, lower case) before any secret is drawn; and
4. at the authorization step they pass the shared gate, type **that account's**
   e-mail address and a current code from **that account's** authenticator.

**The persona is not used** (owner decision, 2026-10-23). Neither page asks for one,
reads one or offers to switch one; a gate session that chose nobody reaches both, and
one that chose somebody connects as the account the address names, not as the
persona. Two reasons. A persona is a choice anybody with the gate password makes — it
was never evidence of who is at the keyboard (0016). And only SPECIALIST and
DEPARTMENT_HEAD accounts are offered as personas, so a READER — who reads everything
and writes nothing (0181) — could be granted access but could never enrol or
authorize. Who connects is therefore: the operator's grant for that account, the
gate, the account's own address, and the possession proof — the authenticator code
at consent, the one-time link at enrolment. The address is not a secret and is not
treated as one; it only names the account whose proof is asked for.

Eligibility is the grant's, asked again at every step: an active account acting under
a business role (SPECIALIST, DEPARTMENT_HEAD or READER), not a technical account
(`is_staff` / `is_superuser`, refused like the persona list refuses them, now that the
persona list no longer stands in front of the consent page), and not an administrator
on the strength of a break-glass grant.

The second factor is what makes the identity individual: the gate password is shared,
the authenticator is not. Codes are single-use (the last accepted step is stored).
Because anybody with the gate password can name any colleague's address and start
guessing, wrong codes are bounded, not merely slowed (security review MCPSEC-01):

- five wrong codes in a row lock *authorizing* on that grant; consecutive locks
  escalate — 15 minutes, 1 hour, 4 hours — and the next one **suspends** the grant
  until an operator runs `mcp_access unlock`. That is at most twenty guesses, against
  up to three valid codes in a million, before a person must be involved. Wrong codes
  typed during a lock still count; a lock refuses the right code, it is no free pause;
- a cumulative wrong-code counter is reset only by a successful authorization (the
  operator's unlock ends the suspension and keeps the count), and `mcp_access list`
  shows it;
- every lock and every suspension writes an `McpAccessEvent` and a WARNING log line,
  neither carrying a code;
- one gate session, and one client address, may fail only so often in a window
  (`MCP_AUTHORIZE_MAX_FAILURES_PER_SESSION` / `…_PER_ADDRESS` per
  `MCP_AUTHORIZE_THROTTLE_SECONDS`), whichever addresses it names — an address that
  names nobody counts like a wrong code, and the enrolment page's address step counts
  on the same counters; a refused attempt has no code checked and charges no grant;
- the consent page looks the same for everybody, lists no account and no grant
  holder, and answers an unknown address, a wrong code, no grant, a pending grant, a
  technical account and no business role with one message and one status («Kood ei
  sobi või sellel kasutajal pole MCP ligipääsu», 400). Only the account's own current
  code learns that its grant is locked or suspended. The enrolment page answers an
  address that is not the link's account — unknown or a colleague's — with one
  message too, and draws no secret until it matches.

A lock or suspension refuses authorizing, never a token already issued — otherwise
typing wrong codes would disconnect a colleague. The TOTP secret is encrypted at rest
under a key of its own, `MCP_AUTHENTICATOR_KEY` on `web` (required on real data,
mcp_access.E004; never held by `mcp`, juristid.E046), through HKDF under a purpose of
its own — so a routine `DJANGO_SECRET_KEY` rotation cannot make every authenticator
unreadable (security review MCPSEC-07). Without the key, as on a laptop, the existing
`mfa` key derivation stands in under the same distinct purpose.

This is deliberately **not** `AUTH_MODE=local_password`: nothing in the browser
changes, no personal password exists, and the authenticator opens nothing but the
OAuth consent. When the department activates Entra ID or Cloudflare Access later, the
authorization step will accept that identity instead (a new verifier, same grant
model).

### 4. OAuth details

- Discovery: `/.well-known/oauth-authorization-server` (issuer = the public origin,
  `code_challenge_methods_supported=["S256"]`, `client_id_metadata_document_supported`,
  `authorization_response_iss_parameter_supported`, scopes `juristid.read`), and the
  MCP process's `/.well-known/oauth-protected-resource[/mcp]` naming that issuer.
- Clients: **pre-registered public client metadata**, from settings — by default only
  ChatGPT's client metadata document `https://chatgpt.com/oauth/client.json` with its
  redirect URI `https://chatgpt.com/connector_platform_oauth_redirect`. Client
  authentication is `private_key_jwt`, verified against the client's published JWKS —
  the method ChatGPT's metadata document declares; `none` (PKCE only) exists for a
  client registered with it and is not ChatGPT's (security review MCPSEC-08: with
  `none` beside it, a leaked refresh token could be rotated by anybody). The metadata
  advertises only the methods registered clients use. No open dynamic registration;
  no client secret on our side.
- Authorization code: 60 seconds, single use, bound to client, redirect URI, PKCE
  challenge (S256 only), scope and resource. Responses carry `iss` (RFC 9207).
- Access token: opaque, 256 bits, **1 hour**, stored only as SHA-256, bound to user,
  grant, client, scope and resource (audience). Refresh token: opaque, **30 days**,
  rotated on every use; reuse of a rotated refresh token revokes the whole family —
  except that the same client presenting the just-rotated token again within 30 s,
  while its replacement is unused (a retry after a timeout, two refreshes in flight),
  gets the same new pair back, derived from the presented token under a key of
  its own, `MCP_TOKEN_DERIVATION_KEY` on `web` (required on real data,
  mcp_access.E005; never held by `mcp`) — not `DJANGO_SECRET_KEY`, which with one
  refresh token would let somebody compute the family's later tokens offline
  (NEW-01) — so nothing raw is stored (MCPSEC-09). A
  family has an **absolute lifetime of 90 days** from the authorization
  (`MCP_REFRESH_FAMILY_MAX_SECONDS`), however often it is refreshed, after which the
  person types their authenticator code again; and a refresh must authenticate the way
  the code exchange did (MCPSEC-08).
- The resource (audience) must be one of `MCP_RESOURCE_URLS` — the public MCP URL
  and/or the Secure MCP Tunnel URL OpenAI rewrites discovery to.
- Revocation: `/oauth/revoke` (RFC 7009); `mcp_access revoke --user` ends the grant
  and every token at once; a role change, deactivation or `security_epoch` bump makes
  every outstanding token fail its next check.

### 5. Every call is authorized again

The MCP process verifies the bearer token itself (hash lookup, expiry, audience,
scope, grant active, account active, epoch unchanged) and then resolves the account
and calls every service **as that user** — `visible_to(user)`, `scope_for_user(user)`,
`search_page(user=…)`. No tool takes a user, persona, e-mail or role argument, so no
request can act as somebody else. An unknown or unauthorized id answers exactly like a
missing one. Errors carry no business text.

### 6. Transport and topology

```
ChatGPT (workspace Kaubanduskoda)
   │ HTTPS, OAuth bearer
   ▼
OpenAI Secure MCP Tunnel ◄── outbound HTTPS ── mcp-tunnel (tunnel-client, host)
                                                   │ http://mcp:8001/mcp (network mcp_edge only)
                                                   ▼
                                               mcp (this ADR) ── internal ── PostgreSQL (SELECT-only role)

user's browser ── https://juristid.orgusaar.ee/oauth/authorize ── Cloudflare tunnel ── web
OpenAI backend ── https://juristid.orgusaar.ee/oauth/token     ── Cloudflare tunnel ── web
```

Two networks, so the third-party tunnel client reaches `mcp` and nothing else
(security review MCPSEC-02): `mcp-tunnel` joins only `mcp_edge`, a bridge that holds
`mcp` and `mcp-tunnel` and no other service; `mcp` joins `mcp_edge` and `internal`
(for `db`). The tunnel client can therefore dial neither `db` nor `web` — where it
could otherwise bypass Cloudflare and choose its own `CF-Connecting-IP` — nor
`tunnel` or a worker. The `mcp` service publishes no port. It holds
no evidence mount and none of the browser's secrets (no gate password, no MFA key, no
mail credentials): it gets its own minimal environment. The tunnel client holds only
its OpenAI runtime key and tunnel id. Neither starts unless named; both are stopped by
`docker compose … stop mcp mcp-tunnel`, which disables AI access without touching
Juristid.

If a Secure MCP Tunnel cannot be created, the fallback is a dedicated Cloudflare
hostname routed to `mcp:8001`. That widens the public surface and is **not** done
without the owner's explicit approval.

## Consequences

- One additive app, `app.mcp_access`, with its own tables (grants, authorization
  codes, tokens) — no existing table changes, no data rewritten, no search rebuild.
- New public routes on `web`: `/.well-known/oauth-authorization-server`,
  `/oauth/authorize` (behind the gate), `/oauth/token`, `/oauth/revoke`,
  `/mcp-ligipaas/…` (enrolment, behind the gate; neither browser page needs a
  persona). None returns business content; `tests/test_business_routes_need_a_reader.py`
  lists the machine endpoints and proves the two browser pages show a persona-less gate
  session nothing but their own form.
- New dependency: `mcp` (and through it `starlette`, `uvicorn`, `httpx`, `pydantic`),
  pinned in `uv.lock`, audited by the existing dependency job.
- ChatGPT keeps a frozen snapshot of the tool list; changing a tool means refreshing
  and republishing the connector in the workspace admin console.
- Residual risk: a person who knows the gate password **and** holds a colleague's
  authenticator — or, before that colleague enrols, their one-time link — can connect
  as that colleague; the colleague's e-mail address adds nothing to stop them, because
  addresses are not secret. That is the same assurance a second factor gives anywhere;
  it is stated, not hidden. Dropping the persona removed no protection: anybody with
  the gate password could always choose any persona.
- Out of scope, by the brief: any write, notification or scheduling; raw evidence
  bytes; a public plugin.

## Status update 2026-10-25 — Phase 1 in production

Verified 25.10.2026: the read-only server is deployed and enabled on production
(`MCP_ENABLED=1`, main `c32608155e05`). It was proven end to end through the
Chamber's ChatGPT workspace for one granted READER business account: the eight
tools were listed; `list_matters`, `get_matter`, `search_records` and
`get_matter_activity` answered; the record links they returned opened in
Juristid; and an invalid bearer token was refused with 401. Exactly one account
holds a grant. The decision's status is unchanged. Writes are ADR 0189 and are a
separate state (its status update of the same date).

## Status update 2026-10-29 — after the code audit of 2026-10-28

The status stays **Proposed**. On branch `remediation/a-lovable-security` (not
merged or deployed by this note): juristid.E047 — the `mcp` process's database
role is SELECT-only — is now an error in the `mcp` process role whatever
`REAL_DATA_ALLOWED` says (audit C-04). The role is the only lock on what the
process can do to the database, so a hand-edited env file that lost the
real-data flag can no longer start a write-capable reader with only a warning.
No CI job or local workflow runs the `mcp` role against the owner role. The
dead helper `app.mcp_access.services.link_for` was removed (no caller anywhere).

## Amendment 2026-12-07 — more read tools

Further read tools are added by ADR 0243, one question at a time, under this record's §2 rule. The first is
`get_upcoming_deadlines` («what is due this week?»). The eight tools above, and their `tools/list` entries, are
unchanged.

## Amendment 2026-11-30 (r104) — a read budget per connection

### 7. A read budget per connection (J-16, INTB-08)

Owner decision 30.11.2026 (J-16, alternative b). Until r104 nothing bounded how
many read calls one connection could make: the worker pool, the call timeout and
the result caps bound one call, so a valid token could page through everything
its person may read for as long as it liked (audit R99 INTB-08).

**Decision.** Each **token family** — one authorization of one person and every
token rotated from it — may make at most **600 read-tool calls in any rolling 10
minutes and 5,000 in any rolling 24 hours** (`MCP_READ_CALLS_PER_10M`,
`MCP_READ_CALLS_PER_DAY`; `app.mcp_server.read_budget`).

* *What counts:* every call of the thirteen read tools that passed token
  verification and was admitted, whatever its outcome. The write tools are
  budgeted by the gateway (ADR 0234 §4) and are not counted here; `tools/list`
  and the handshake are not tool calls.
* *Over budget:* the call reads nothing and answers an `isError` result whose
  text begins «Rate limited:», names the limit and window and says how many
  seconds to wait, and whose `_meta["juristid/rate_limited"]` carries
  `{"error": "rate_limited", "window": "10m"|"1d", "limit", "retry_after_seconds"}`
  for a client that reads it. A refused call is not counted, so waiting the
  named seconds is always enough. The call log records outcome `rate_limited`
  and one WARNING (user id, window, limit) for the first refusal of an exhaustion,
  not one per refused call (the call log since 27.12.2026, ADR 0252).
* *Windows are rolling* (a log of call times per family), not fixed: no
  boundary lets a client spend twice the limit in ten minutes, and the wait is
  exact (when the oldest counted call ages out, rounded up to a second).
* *Whose budget:* a refresh keeps the family and so the budget; another
  person, or another authorization of the same person (Juristid's own page,
  behind personal sign-in), has its own. A `VerifiedAccess` without a family
  (built by hand only) is counted per user. Nothing keyed by a token or a value
  the client chose.
* *Process-local:* the counts live in the `mcp` process's memory. They start
  from zero when `mcp` restarts, and with *N* `mcp` processes the effective
  ceiling is *N* × the limits. Production runs one `mcp` container with one
  uvicorn worker (`run_mcp_server`, `workers=1`), so the limits are exact
  there. Nothing is written to the database: the reader role stays SELECT-only
  with `default_transaction_read_only=on` (§1, juristid.E047) — the reason the
  database counter of ADR 0234 §4 (alternative c) was not chosen.
* *Sizing:* a research question takes 20–60 calls; 600 in 10 minutes is a
  call a second for ten minutes (≈ 12 MB of text at the fetch cap), 5,000 a
  day is far above the single production grant's use. Both are settings with
  these defaults; production sets neither.

Consequences: a bulk export by a stolen or misused token is slowed to the
budget and leaves a WARNING; nothing visible changes for an ordinary session.
No migration, no grant change, no new production setting. Rollback is the code
rollback (the budget simply disappears).


## Amendment 2026-12-01 (r106) — no password hash in either MCP process

### 8. People are read through a password-less view (SEC-FOLLOWUPS C(1))

Until r106 both MCP roles could read `accounts_user.password`, the PBKDF2 hash
of a personal password; reading it took code execution inside `mcp` or
`mcp-writer`, then offline cracking. A column grant without `password` does not
work — every ORM load of a `User` selects every concrete column — and a
`.defer("password")` on every MCP path breaks at the first path that forgets it.

**Decision.** Migration accounts 0008 creates the view `accounts_user_mcp`:
every column of `accounts_user`, with `password` replaced by `'!'` (Django's
unusable-password marker). Both MCP roles hold SELECT on the view and nothing
on the table (`accounts_user` joins `WITHHELD_TABLES`; the view replaces it in
`REQUIRED_READABLE`), and juristid.E047 / E050 refuse to start while the table
is readable, even by one column. In the `mcp` and `mcp_writer` process roles,
`AccountsConfig.ready` points the `User` model at the view
(`app/accounts/mcp_view.py`), so every `User` select and join reads it with no
query changed. `web` and the workers keep the table: authentication, account
management and audit attribution are unchanged. There `check_password` can only
answer False; nothing in the MCP processes checks a password or writes a person.

A later migration that adds, drops, renames or retypes a `User` column
recreates the view in the same migration (PostgreSQL refuses to drop or retype
a column a view uses); `tests/test_mcp_user_view.py` fails while the view's
columns differ from the model's.

**Amendment 22.12.2026.** mcp 2.4.0 stops emitting the generated `title` labels
(`"title": "Has More"`) in a tool's `outputSchema`. The whole `tools/list` was
compared between 2.3.0 and 2.4.0: those labels are the only difference; names,
descriptions, annotations, `inputSchema` and the output types and required fields
are equal. The digest of the eight read tools was recorded again for that reason
alone, and the connector does not need refreshing.
