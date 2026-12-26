# AI access — operating the read-only MCP server

How a colleague's ChatGPT reaches Juristid, how to switch it on for the first
time on the real-data host, how to let one person in and keep everybody else
out, how to tell what is wrong, and how to switch it off in one command without
touching the rest of Juristid. The decision and its reasons are
[ADR 0185](../adr/0185-a-read-only-mcp-server-for-ai-clients.md); this file is
the procedure.

| What | Where |
| --- | --- |
| Why it is built this way | [`../adr/0185-a-read-only-mcp-server-for-ai-clients.md`](../adr/0185-a-read-only-mcp-server-for-ai-clients.md) |
| The first release that carries it | [`RELEASE-NOTES-FOR-OPERATORS.md`](RELEASE-NOTES-FOR-OPERATORS.md) |
| Every later release (step 9 replaces a running `mcp`) | [`../../deploy/unraid-main/README.md`](../../deploy/unraid-main/README.md) §"Deploying a release" |
| Reaching the host safely, keeping secrets out of the transcript | [`../../deploy/unraid-main/OPERATOR.md`](../../deploy/unraid-main/OPERATOR.md) |
| Operating AI access | **this file** |
| AI writes: why prepare → «Kinnita» saves → receipt, and the gateway | ADR 0189; *Phase 2: AI writes* below |

Every command below runs **on the host, from the checkout**, exactly as the
release runbook's do:

```bash
cd /mnt/user/appdata/juristid-main/repo
```

OPERATOR.md's rules hold here unchanged: one shell, commands typed or run from a
file rather than piped into `ssh`, no `docker compose … config`, no printed
environment, no `set -x`. Two values on this page are credentials — the OpenAI
runtime key and a person's one-time enrolment link — and neither belongs in a
chat, a ticket, a screenshot or a transcript.

## What it can and cannot do

**It can** answer, from a colleague's own ChatGPT conversation in the Chamber's
workspace, the questions Juristid's pages answer: search the register and the
documents' extracted text, fetch one record, show a Teema's snapshot, its
chronology and its documents, list what enters into force in a window, and list
the matters a colleague is responsible for or Koda is waiting on an organisation
for (`list_matters`) — and, since docs/adr/0201 §9, how the Lovable synchronisation
stands and what changed in Lovable's register, from Juristid's own records
(five `get_lovable_*` tools, [`LOVABLE-TOOLS.md`](LOVABLE-TOOLS.md); Lovable
itself is never contacted). Every tool is read-only, and every answer carries links back to the records.
Every call runs **as the person who connected**, through the same visibility
rules as the browser (ADR 0181): nothing they could not open in Juristid comes
back, and an unknown id and a forbidden one look the same.

**Restricted content is labelled, not withheld** (owner decision 10.12.2026, audit A-27).
`Piiratud` is a label inside Juristid (ADR 0181), and the owner decided that the Koda ChatGPT
workspace reads restricted content through the connector too. Every record an answer names
carries `sensitivity` (`NORMAL`/`RESTRICTED`, «Tavaline»/«Piiratud») — its effective value: the
Teema's, raised by the record's own override and, for a reply or file derived from a restricted
`Kaasamine` round, by the round's (ADR 0162). `search`'s bare `{id, title, url}` keeps it as a
«[Piiratud] » title mark; `fetch` carries it in `metadata`; a NORMAL Teema says
`holds_restricted_records`. Counts and statistics include restricted records. The anonymous
connection (ADR 0253) does not tell which workspace member asked. Labelling is
`app.mcp_server.sensitivity`, applied in `server.read_labelled` before each tool's projection;
it never changes which records come back.
The no-sign-in connection's instructions ask the assistant to give no content of a restricted record there,
to say that the data is limited and to send the person to Juristid itself or to the Teema's
responsible person, by name (owner, 24.12.2026). That is an
instruction to the model; the server still returns the record.

**It cannot** write anything — there is no write tool (Phase 1; AI *writes*,
each one approved by the person on Juristid's own page, are the separate
gateway in *Phase 2: AI writes* below, off unless switched on), the process connects
as its own SELECT-only database role `juristid_mcp`, and its connections also
start read-only (`default_transaction_read_only=on`); send
mail or notifications; read a stored file's bytes (document text comes from the
extracted fragments in PostgreSQL); run a query, a path, a URL or a model name a
caller supplies; or act as anybody other than the person whose token it holds.

**It is budgeted** (ADR 0185 §7, since r104): one connection (token family —
a refresh keeps it) may make 600 read calls in any rolling 10 minutes and 5,000
in any rolling 24 hours; beyond that a call reads nothing and answers «Rate
limited» with the seconds to wait. The counts are kept in the `mcp` process's
memory (a restart clears them; production runs one process, so the limits are
exact).

**Nobody can connect** unless an operator granted that account, the account is
active with a business role (SPECIALIST, DEPARTMENT_HEAD or READER) and is not a
technical account, the person enrolled their own authenticator, and at the moment
of connecting they pass the shared gate, type their own account's e-mail address
and a current code from that authenticator. No persona is chosen or needed — a
READER, who is never offered as one, connects like anybody else. The gate
password alone is never enough (ADR 0185 §3).

**What it holds.** No volume, no evidence mount, none of the browser's secrets.
`mcp` has its own environment file; `mcp-tunnel` holds only OpenAI's runtime
key, the tunnel id and the one origin it may trust. Grants and tokens are rows
in the Juristid database (`app.mcp_access`), backed up and restored with
everything else; tokens are stored only as SHA-256 digests.

**Stated rather than hidden:** a person who knows the gate password **and**
holds a colleague's authenticator can connect as that colleague (ADR 0185,
*Consequences*). The other residual risks are under *Residual risks* below.

## The pieces

| Service | Container | Image | Environment | Reaches |
| --- | --- | --- | --- | --- |
| `web` (existing) | `juristid-main-web` | the release image | `juristid.env` + `MCP_ENABLED`, `JURISTID_PUBLIC_ORIGIN`, `MCP_RESOURCE_URLS` | serves `/.well-known/oauth-authorization-server`, `/oauth/authorize`, `/oauth/token`, `/oauth/revoke` and the enrolment pages through the Cloudflare tunnel |
| `mcp` | `juristid-main-mcp` | the release image | `juristid-mcp.env` only; database role `juristid_mcp` (SELECT only) | `db` on `internal`; listens on `mcp:8001` on `mcp_edge`, no host port |
| `mcp-tunnel` | `juristid-main-mcp-tunnel` | `ghcr.io/openai/tunnel-client:v0.0.23@sha256:6142bf2c…` | `juristid-mcp-tunnel.env` only | only `mcp_edge`: `http://mcp:8001/mcp`; `api.openai.com:443` outbound; the public origin's OAuth metadata — never `db`, `web` or `tunnel` |

Both new services are behind the `mcp` profile. A release's `up -d --no-build`,
a restore's `up -d tunnel` and the backup scripts neither start, replace nor
stop them; they start only when named, and that is the switch. Both run
read-only, with every capability dropped, `no-new-privileges`, bounded memory,
CPU and processes, and bounded logs. `mcp-tunnel` runs as `nobody`.

## First-time enablement

**Before any of it.** The owner has approved switching AI access on; the release
that carries it is deployed and its migration applied
([`RELEASE-NOTES-FOR-OPERATORS.md`](RELEASE-NOTES-FOR-OPERATORS.md)); and you
know the full commit production runs now.

### 1. The tunnel and its runtime key — on platform.openai.com

Done once, in the browser, by somebody with the Platform roles for it:

1. **Tunnels management** (`platform.openai.com/settings/organization/tunnels`):
   create a tunnel named for this purpose (`Juristid`), scoped to the Chamber's
   ChatGPT workspace **Kaubanduskoda**. A tunnel created without the workspace
   scope exists in Platform and never appears in ChatGPT. Note its id,
   `tunnel_` and 32 hex characters.
2. **API keys**: create a **Restricted** key with Tunnels **Read** + **Use** and
   nothing else. Not an admin key, not "All". It is shown once: put it straight
   into the file in step 2, never anywhere else.

The person who creates the ChatGPT connector later needs Tunnels **Read** +
**Use** on their own account, or the tunnel will not be offered to them.

### 2. The two environment files — on the host

Root's, mode 600, in the config directory beside `juristid.env`, from the
templates in the checkout:

```bash
install -m 600 -o root -g root deploy/unraid-main/juristid-mcp.env.example /mnt/user/appdata/juristid-main/config/juristid-mcp.env
```

```bash
install -m 600 -o root -g root deploy/unraid-main/juristid-mcp-tunnel.env.example /mnt/user/appdata/juristid-main/config/juristid-mcp-tunnel.env
```

The MCP server's own signing key and its own database password, each
generated straight into its file so it reaches neither the terminal nor the
shell history:

```bash
sed -i "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$(openssl rand -base64 64 | tr -d '\n/+=')|" /mnt/user/appdata/juristid-main/config/juristid-mcp.env
```

```bash
sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(openssl rand -base64 48 | tr -d '\n/+=')|" /mnt/user/appdata/juristid-main/config/juristid-mcp.env
```

Then fill in the rest **in an editor**, reading the comments in each file as
you go:

| File | Key | Value |
| --- | --- | --- |
| `juristid-mcp.env` | `POSTGRES_USER` | `juristid_mcp`, as the template has it — **not** `juristid.env`'s role |
| `juristid-mcp.env` | `POSTGRES_PASSWORD` | already generated above; its own, never `juristid.env`'s |
| `juristid-mcp.env` | `JURISTID_PUBLIC_ORIGIN` | `https://juristid.orgusaar.ee` |
| `juristid-mcp.env` | `MCP_RESOURCE_URLS` | the tunnel's MCP endpoint, `https://api.openai.com/v1/mcp/<tunnel id>` (confirm in step 7) |
| `juristid-mcp-tunnel.env` | `CONTROL_PLANE_API_KEY` | the restricted runtime key from step 1 |
| `juristid-mcp-tunnel.env` | `CONTROL_PLANE_TUNNEL_ID` | the tunnel id from step 1 |
| `juristid-mcp-tunnel.env` | `MCP_OAUTH_TRUSTED_ORIGINS` | `https://juristid.orgusaar.ee` |

No `replace-me…` may remain in either file: a placeholder stops the process
(juristid.E016). The preflight now checks both files' modes and refuses one
that names a key it must not hold.

### 3. The web environment — the keys first, then the switch

**The keys before `MCP_ENABLED=1`, always.** `web` will not start on real data
with `MCP_ENABLED=1` and a missing or weak key (mcp_access.E004) — and `web` is
all of Juristid, not only AI access (security review NEW-09). With
`MCP_ENABLED=0` it needs none of them and starts as before.

The keys live in `juristid.env` only — never in `juristid-mcp.env`, which the
preflight and juristid.E046 refuse:

- `MCP_AUTHENTICATOR_KEY` — what the personal authenticators are sealed under
  (MCPSEC-07);
- `MCP_TOKEN_DERIVATION_KEY` — what a rotated refresh token's successor is
  derived under (NEW-01), so that `DJANGO_SECRET_KEY` and one refresh token
  are not enough to compute a connection's later tokens (mcp_access.E005).

Generate them straight into the file, so no value reaches the terminal or the
shell history. The helper keeps a key that is already set (it never rotates
one), replaces the template's commented line, a placeholder or an empty value,
appends the line when the file has none at all, and then proves its own write.
It never replaces a line `web` may be running with: two lines naming the key,
or a real value shorter than 40 characters (`web` itself accepts 32), stop it
before it writes anything, for a fix by hand (HR-18).
A valid key is one line `KEY=value` at the start of the line whose value —
as Compose reads it — is 40 or more characters and no placeholder (the one rule
in `scripts/deploy/lib.sh`, `mcp_key_state`, which the preflight,
`juristid-mcp-writer-keys.sh` and `juristid-mcp-key-check.sh` use too). A
Windows line ending, trailing blanks and an unquoted ` # comment` are not part
of the value, so such a line is still valid and is kept as it is. A line that
names the key in any other form Compose also reads — indented, `export KEY=`,
`KEY = …` or `KEY: …` — is *malformed* and is never replaced, since it may be
the key `web` runs with: the helper stops, changes nothing and asks for that
line to be fixed by hand. Deleting the line instead makes the helper generate a
new key — for `MCP_AUTHENTICATOR_KEY` that means every enrolled authenticator
becomes unreadable and everybody enrols again.

```bash
scripts/deploy/juristid-mcp-web-keys.sh --env-file /mnt/user/appdata/juristid-main/config/juristid.env
```

It must end with `Only now set MCP_ENABLED=1.` Check it yourself as well; each
of these must print exactly `1`:

```bash
grep -c '^MCP_AUTHENTICATOR_KEY=[^[:space:]]\{40,\}$' /mnt/user/appdata/juristid-main/config/juristid.env
```

```bash
grep -c '^MCP_TOKEN_DERIVATION_KEY=[^[:space:]]\{40,\}$' /mnt/user/appdata/juristid-main/config/juristid.env
```

Anything other than `1` — or a `FAIL` from the helper — and you stop here,
with `MCP_ENABLED` still off. Run the helper again; it is idempotent. (These
`grep` lines check the line the helper writes. On a file saved with Windows
line endings they print `0` for a key the rule calls `ok`; the state probe
below is the one to believe.)

To see *why* a key is not ready — without printing any value — ask the same
rule for each key's state (`ok`, `missing`, `duplicated`, `malformed` or
`weak`), from the repository checkout:

```bash
bash -c '. scripts/deploy/lib.sh; for k in "${MCP_WEB_KEYS[@]}"; do printf "%s: %s\n" "$k" "$(mcp_web_key_state "$1" "$k")"; done' _ /mnt/user/appdata/juristid-main/config/juristid.env
```

`malformed` means the key is named in another form than `KEY=` at the start
of the line (indented, `export`, blanks or a colon around the separator): fix
that line by hand in an editor, then run the helper again. The preflight
reports the same states when `MCP_ENABLED` is on.

For every MCP key slot at once — web's two keys, the write gateway's signing
key, database password and gateway key, and `mcp`'s copy of the gateway key —
run the read-only check. It prints `FILE KEY: state` per slot and nothing
else: no value, no part, length or digest of one. It writes nothing, and exits
0 only when every slot is `ok` (1 otherwise, 2 when a file cannot be read):

```bash
scripts/deploy/juristid-mcp-key-check.sh --web-env-file /mnt/user/appdata/juristid-main/config/juristid.env --writer-env-file /mnt/user/appdata/juristid-main/config/juristid-mcp-writer.env --mcp-env-file /mnt/user/appdata/juristid-main/config/juristid-mcp.env
```

**The first deploy that carries the HR-18 rule runs this check on the host,
read-only, before d1** — and stops if any slot is `duplicated`, `malformed` or
`missing`: the preflight or a helper would refuse it, and the fix is by hand.

`weak` is different. It means the value is under the *helper's* minimum (40
for web's keys and the gateway key, 50 for the writer's signing key, 32 for its
database password), not under the process's: `web` and `mcp-writer` still
start with a gateway key of 32 or more (juristid.E052) or a database password
of 16 or more (E019). A `weak` writer or gateway slot is not a reason to stop
a deploy (for web's two keys the preflight refuses `weak` when `MCP_ENABLED` is
on, exactly as before HR-18); replace it only in a planned change, together
with what depends on it (see each helper's refusal message for the cost). An empty or `replace-me` value is `weak` too,
and there the helper generates the key.

**Only then**, in `juristid.env`, in an editor, the three lines the template
added (read their comments in `deploy/unraid-main/.env.example`):

| Key | Value |
| --- | --- |
| `MCP_ENABLED` | `1` |
| `JURISTID_PUBLIC_ORIGIN` | `https://juristid.orgusaar.ee` — identical to `juristid-mcp.env` |
| `MCP_RESOURCE_URLS` | identical to `juristid-mcp.env` |

The two files must agree on the last two: `web` issues a token for a resource,
`mcp` accepts it only if the resource is on its own list. The preflight in
step 5 refuses a `juristid.env` that has `MCP_ENABLED` on without the keys, so
the recreate below is never reached with a `web` that cannot start.

**Rotating it** makes every enrolled authenticator unreadable: the next
authorization of each colleague is refused with the generic message, the `web`
log says `the authenticator secret cannot be read`, and nobody's wrong-code
counter moves. Rotate only together with re-enrolling everybody —
`mcp_access revoke --user …`, `grant`, `enrolment-link`, for each person. A
`DJANGO_SECRET_KEY` rotation, by contrast, no longer touches the
authenticators. **Rotating `MCP_TOKEN_DERIVATION_KEY`** costs at most a
refresh retried inside the 30-second grace window (that family is revoked and
the person reconnects); nobody re-enrols. The helper never rotates a key it
finds: to rotate one, delete its line in an editor and run the helper again.

### 4. Name the release that is running

Starting `mcp` resolves the release image from the same two variables a release
does, and without them it resolves `juristid-main-web:local` — whatever was
last hand-built here. So read the running release and export it, in this shell:

```bash
docker inspect --format '{{.Config.Image}}' juristid-main-web
```

```bash
docker exec juristid-main-web cat /app/GIT_SHA
```

```bash
export JURISTID_GIT_SHA=<the full 40-character sha the second command printed>
```

```bash
export JURISTID_IMAGE_TAG=${JURISTID_GIT_SHA:0:12}
```

The first command must print `juristid-main-web:` followed by exactly
`$JURISTID_IMAGE_TAG`. Anything else and you are not looking at a release this
runbook knows — stop.

### 5. Preflight, then start the server

```bash
scripts/deploy/juristid-deploy-preflight.sh --repo /mnt/user/appdata/juristid-main/repo --target $JURISTID_GIT_SHA --compose-file deploy/unraid-main/compose.yml --env-file /mnt/user/appdata/juristid-main/config/juristid.env --data-root /mnt/user/appdata/juristid-main --backup-root /mnt/user/backups/juristid-main
```

It must say both MCP files are mode 600, that the AI-access services resolve
and that web's AI-access keys are in place. Then recreate the application services with the new web environment
— every service that reads `juristid.env` named (`notifications` too, since
ADR 0188), `--no-deps` so neither `db` nor `tunnel` moves,
`--no-build` so a missing tag is an error and never a build:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps web intake-reader searchindex intake-sweeper notifications
```

> **After the database-role cutover** ([`deploy/unraid-main/DATABASE-ROLE-CUTOVER.md`](../../deploy/unraid-main/DATABASE-ROLE-CUTOVER.md)):
> `web` connects as `juristid_app`, which owns nothing and cannot create roles, so every
> `exec -T web … mcp_db_role --apply` / `mcp_writer_db_role --apply` below refuses by name before
> any SQL («… not a superuser … Nothing was changed»). The same work is then done by writing the
> statements, with the owner named, to a file and applying the complete file as one transaction
> over the `db` container's local socket (never by a pipe into `psql`, which commits whatever
> arrived before a generator stopped); the password reaches the SQL only as its SCRAM-SHA-256 verifier:
>
> ```bash
> mkdir -m 700 /mnt/user/appdata/juristid-main/config/cutover-stage
> sed -n 's/^POSTGRES_PASSWORD=//p' /mnt/user/appdata/juristid-main/config/juristid-mcp.env | scripts/deploy/juristid-role-sql.sh generate /mnt/user/appdata/juristid-main/config/cutover-stage/mcp.sql -- docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid_owner --password-stdin
> scripts/deploy/juristid-role-sql.sh apply /mnt/user/appdata/juristid-main/config/cutover-stage/mcp.sql
> scripts/deploy/juristid-role-sql.sh cleanup /mnt/user/appdata/juristid-main/config/cutover-stage
> ```
>
> `mcp_writer_db_role` the same, with `juristid-mcp-writer.env`. Without `--password-stdin` the
> role keeps its password. Before the cutover everything below is unchanged.

**Create the MCP server's database role before it ever starts** (MCPSEC-03).
`web` runs it, because `web`'s role owns the tables; the password goes from
`juristid-mcp.env` to the command's stdin and is printed nowhere — not by
`sed`, not by the command, which hands PostgreSQL only its SCRAM verifier:

```bash
sed -n 's/^POSTGRES_PASSWORD=//p' /mnt/user/appdata/juristid-main/config/juristid-mcp.env | docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_db_role --apply --password-stdin
```

It answers `Role juristid_mcp: SELECT only on schema public (owner …), read-only
by default, statement_timeout 60s, temp files at most 256MB, 12 table(s)
withheld; password set.` (Until r103 it was 1 table: `django_session`. Since
SEC-08 the credential and sign-in tables are withheld as well —
`app/mcp_server/db_role.py` `WITHHELD_TABLES` — and E047 stops `mcp` while any
of them is readable, so after deploying a release that withholds a new table,
run this step before `mcp` restarts.) Besides SELECT, the role carries its bounds as role
settings, applied at every login (NEW-02): `temp_file_limit` 256 MB (which it
cannot raise), `statement_timeout` and `idle_in_transaction_session_timeout`
equal to the tool-call timeout, `default_transaction_read_only = on`, and a
connection limit of 16. If `juristid-mcp.env` sets `MCP_CALL_TIMEOUT_SECONDS`
to something other than 60, add `--statement-timeout-seconds <that value>`.
`juristid.E047` stops `mcp` if any of them is missing. It is idempotent: run it
again whenever in doubt, and after rotating the password. To read the SQL first,
`… exec -T web python manage.py mcp_db_role --print-sql` prints it and changes
nothing. A later release's new tables are readable without re-running it (the
role has a default privilege on the owner's future tables).

Then start the MCP server:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp
```

If it restarts in a loop with `juristid.E047`, it is connected as a role that
can write — `POSTGRES_USER` in `juristid-mcp.env` is not `juristid_mcp`, or the
role step above was skipped.

Wait for both to be healthy (`starting` for up to a minute is normal):

```bash
docker inspect --format '{{.Name}} {{.State.Health.Status}}' juristid-main-web juristid-main-mcp
```

Then the deeper check, inside the server:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp python manage.py check_mcp_server
```

And confirm the OAuth side answers through the public name — this is metadata,
not data, and safe to read:

```bash
curl -s https://juristid.orgusaar.ee/.well-known/oauth-authorization-server
```

It must name `https://juristid.orgusaar.ee` as `issuer` and `S256` among the
code challenge methods. A 404 means `web` did not pick up `MCP_ENABLED=1`.

### 6. Start the tunnel client

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp-tunnel
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp-tunnel wget -q -O - http://127.0.0.1:8080/readyz
```

`ready` is the answer to wait for (the first minute may say `503 oauth discovery
pending`). What else it can say is under *Diagnosing* below. If it never gets
there, `docker exec juristid-main-mcp-tunnel nslookup mcp` must resolve
(*After recreating `mcp`*, under *Starting and restarting only the MCP
component*). The client's own
log shows it polling OpenAI:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs --tail 50 mcp-tunnel
```

### 7. Connect ChatGPT — in the workspace

By a workspace admin of **Kaubanduskoda** who has Tunnels **Read** + **Use**
(labels as ChatGPT shows them in October 2026; the console moves things around):

1. ChatGPT → **Settings** → **Plugins** (Apps & Connectors) → **Add** →
   **Add custom MCP server**.
2. Name `Juristid`. **Connection: Tunnel**, and pick the tunnel from step 1 or
   paste its id. The tunnel is offered only while `mcp-tunnel` is ready.
3. **Authentication: OAuth.** No client id or secret to enter: ChatGPT
   identifies itself by its client metadata document, which Juristid has
   pre-registered (`MCP_OAUTH_CLIENTS`). ChatGPT reads the metadata, finds
   `https://juristid.orgusaar.ee` as the authorization server and opens it in
   the admin's browser.
4. Complete the sign-in (step 8 must have been done for the admin's own account
   first, or this step is refused — correctly). ChatGPT then lists the
   read tools; every one should show as read-only. Which tools, and how many, is not
   written here (a number in prose goes stale: audit A-33): the list is
   `tool_specs()` in `app/mcp_server/server.py`, exactly what the server registers.
   Compare ChatGPT's list with it.
5. **Confirm the resource.** If the sign-in fails with a resource refusal
   (`invalid_target`), the `web` log has one WARNING
   `MCP authorize refused resource '…'` naming the resource ChatGPT asked for
   (*Diagnosing*). It is logged at `/oauth/authorize`, where an unknown
   resource is refused; `/oauth/token` only records an `McpAccessEvent`. Put
   exactly that URL in `MCP_RESOURCE_URLS` in **both** files, recreate `web` and
   `mcp` (*Restarting only the MCP component* and the step 5 command), and try
   again.
6. **Admin Console → Plugins** (Connectors): **publish** the plugin to the
   workspace, restricted to the people who will use it. ChatGPT keeps a frozen
   copy of the tool list from this moment (see *Updating the tools*).

### 8. Let the first person in

*Granting and revoking a person*, below, for the admin who completes step 7
first, then for each colleague.

### 9. Prove it end to end

From a granted colleague's ChatGPT: «Mis seis on teemaga <a known reference>?»
The answer must cite `https://juristid.orgusaar.ee/…` links, and opening one
must show the record. Then from an account that is **not** granted: connecting
must be refused at the authorization step. Record both in the enablement report.

## Health

| Question | Command | Healthy answer |
| --- | --- | --- |
| Are both containers up and healthy? | `docker inspect --format '{{.Name}} {{.State.Health.Status}}' juristid-main-mcp juristid-main-mcp-tunnel` | `healthy` twice |
| Does the server answer and see its database? | `docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp python manage.py check_mcp_server` | exit 0 |
| Is the tunnel client ready to take work? | `docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp-tunnel wget -q -O - http://127.0.0.1:8080/readyz` | `ready` |
| What has the tunnel client observed? | `docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp-tunnel wget -q -O - 'http://127.0.0.1:8080/health?details=true'` | `"ready": true`; per-component detail |
| Who holds access? | `docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_access list` | the people you granted, nobody else; `lukus kuni` `-` and `valesid koode` small |
| Is anybody guessing authenticator codes? | `docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs --since 24h web \| grep 'MCP grant'` | nothing. Every lock and every suspension prints one WARNING line naming the grant and the account (never a code); a suspension means twenty wrong codes without a success |
| Is anybody locked or suspended right now? | the `mcp_access list` command above | `lukus kuni` is `-` for everybody, no `PEATATUD`, `valesid koode` small. Nothing pages anybody (NEW-04): this and the WARNING line are the alert, so look at both at every release and whenever a colleague says connecting fails |

The tunnel client's health and admin endpoints listen on the container's
loopback only (`HEALTH_LISTEN_ADDR=127.0.0.1:8080`): they are reachable through
`exec` and from nowhere else, which is deliberate — its embedded admin UI can
change the log level and export logs.

`docker inspect` showing `unhealthy` for `mcp-tunnel` while `mcp` is healthy is
almost always the OpenAI side (key, tunnel id, network) — *Diagnosing*.

## Granting and revoking a person

The grant is an explicit, audited, per-account decision (ADR 0185 §3), made in
`web`, which is the process that may write:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_access grant --user <upn>
```

It refuses an account that is inactive, has no business role — an
ADMINISTRATOR without one included — or is a technical account (`is_staff` /
`is_superuser`) even with one. SPECIALIST, DEPARTMENT_HEAD and READER accounts
may all be granted. It prints the person's one-time enrolment link; a new one,
when that expires, comes from:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_access enrolment-link --user <upn>
```

**The link is a credential.** It is valid for `MCP_ENROLMENT_LINK_SECONDS`
(30 minutes) and works once. Give it to that person directly — in person or in a
private message to them — and never in a shared channel, a ticket or a report.
If it expires, run the command again.

**What the person does** (no persona at any step; tell them so — the command
prints the same hint):

1. *Enrol.* Open the link. The shared gate asks for the department password at
   `/konto/varav/` and comes straight back to the link. The page asks for **their
   own account's e-mail address** (the address the account signs in with; case
   and surrounding spaces do not matter); only then does it show the QR code
   and the key. They add it to an authenticator app («Juristid MCP») and type
   the six-digit code back. A wrong address gets «See e-posti aadress ei sobi
   selle lingiga» and shows nothing; it counts towards the same throttle as the
   consent page.
2. *Connect.* In ChatGPT, add the Juristid connector. ChatGPT opens
   `/oauth/authorize` in the browser; behind the gate the page names the client
   and asks for **their own e-mail address** and a current code from that
   authenticator, then «Luba». Nothing on the page names any colleague.

Ending one person's access ends the grant and every token issued under it at
once; their next ChatGPT call is refused:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_access revoke --user <upn>
```

Deactivating the account, changing its role or bumping its security epoch has
the same effect on its tokens without a separate command. The audit trail of
grants and revocations is in Juristid's own audit log.

<!-- TODO(integrator, workstream C): reconcile the flags above with
`app/mcp_access/management/commands/mcp_access.py` (`--user` per ADR 0185 §3)
before the first enablement. -->

## Switching AI access off — immediately, without stopping Juristid

One command, and ChatGPT can no longer reach anything. `web`, the gate, search
and every other service carry on untouched:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml stop mcp-tunnel mcp
```

`stop`, not `down`: the containers stay for the logs and for a quick restart.
Because both are behind the profile, nothing restarts them — not a release, not
a host reboot's `unless-stopped` (a stopped container stays stopped), not a
restore.

To make every outstanding token worthless as well — for a suspected leak, or
before a long pause — revoke every grant:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_access revoke-all
```

To also close the OAuth routes on `web` (they then answer 404 and no new grant,
enrolment or token can be made), set `MCP_ENABLED=0` in `juristid.env` and
recreate the application services with the running release's exports from
*First-time enablement* step 4:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps web intake-reader searchindex intake-sweeper notifications
```

Order of strength: `stop` cuts the path, `revoke-all` voids the credentials,
`MCP_ENABLED=0` removes the door. In an incident do the first at once and the
other two straight after.

## Starting and restarting only the MCP component

Restart without changing anything (a wedged process, a rotated key file):

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml restart mcp mcp-tunnel
```

`restart` keeps the container's configuration. After **editing an environment
file**, recreate instead, with the running release's exports from
*First-time enablement* step 4 in this shell:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp-tunnel
```

Start them again after `stop` the same way. Then the checks under *Health*,
and — after any recreate of `mcp` — the check below.

### After recreating `mcp`: can the tunnel client still find it?

The tunnel client dials `http://mcp:8001/…` (the path is in its environment file), and Docker answers DNS **per
network**: `mcp` must carry the alias `mcp` on `mcp_edge`, the one network the
tunnel client is on. `compose.yml` names that alias explicitly
(`networks: mcp_edge: aliases: [mcp]`), so a recreate from the current file
attaches it. Check it anyway, every time `mcp` is recreated — a release, an
environment-file change, a host-side `docker network` change — and after the
host or its Docker daemon restarts (on 2026-10-25 the host also rebooted
between the recreate and the moment the missing alias was seen, and which of
the two dropped it was not established). CI recreates `mcp` and restarts the
daemon on every run and asks the same question
(`scripts/check-mcp-edge-alias.sh`), but on the runner's Docker, not this
host's:

```bash
docker exec juristid-main-mcp-tunnel nslookup mcp
```

It must print an address. `can't resolve` / `NXDOMAIN` means the container
lacks the alias on `mcp_edge` — the compose file on the host predates the
explicit alias, or the container was created some other way. Recreate `mcp`
from the current file (the command above) and check again. Only as a stopgap
that the next recreate loses:
`docker network connect --alias mcp juristid-main-mcp-edge juristid-main-mcp`
(disconnect it first if it is already attached without the alias).

Then the tunnel client's readiness, which must print `ready`:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp-tunnel wget -q -O - http://127.0.0.1:8080/readyz
```

If it does not say `ready`, restart it:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml restart mcp-tunnel
```

**The tunnel client probes `mcp` only at its own start-up and never retries.**
If `mcp` cannot be resolved or reached at that moment, it logs
`startup catalog failed; control-plane polling disabled` and then sits idle,
running and apparently healthy, while ChatGPT cannot connect. Fixing `mcp`
afterwards does not wake it; only a restart of `mcp-tunnel` does. This is what
happened on 2026-10-25: a `up -d --no-deps mcp` left the alias on `mcp_write`
only, the tunnel client got NXDOMAIN for `mcp`, and the connector failed until
the alias was attached and the client restarted.

**After a reboot it waits instead (since 2026-11-04).** dockerd, not Compose,
restarts `unless-stopped` containers after a host or daemon restart, so
`depends_on: mcp: service_healthy` does not hold then. Three reboots
(2026-10-25, 2026-11-04 twice) each left the client started before `mcp` and
needed a manual restart. The `mcp-tunnel` entrypoint in `compose.yml` now polls
`http://mcp:8001/healthz` every 5 s and only then `exec`s
`/usr/bin/tunnel-client run`, and the healthcheck's 300 s start period covers
the wait (`starting`, not `unhealthy`). Upstream's `MCP_STARTUP_WAIT_TIMEOUT`
was not enough on its own: it retries a refused connection but not a name that
does not resolve yet. The wait cannot fix a *missing alias*, because `/healthz`
is asked by the same name. A client stuck at `starting` after `mcp` is healthy
is therefore the alias check above.

## The tunnel client's endpoint (anonymous or signed-in)

Since r119 (8.12.2026) the tunnel serves the anonymous read-only endpoint
(docs/adr/0253), and the signed-in tunnel (OAuth app «juristid») was removed on
the owner's decision. One service, `mcp-tunnel` (container
`juristid-main-mcp-tunnel`), serves whichever endpoint its environment file
names; `compose.yml` sets only the host limit (`HARPOON_HOSTS_INCLUDE_REGEX=^mcp$`).
The monitor, the release gates and the first-night check all expect that one
container.

`config/juristid-mcp-tunnel.env` holds the tunnel's
`CONTROL_PLANE_API_KEY` and `CONTROL_PLANE_TUNNEL_ID`,
`MCP_OAUTH_TRUSTED_ORIGINS`, and

- anonymous: `MCP_SERVER_URL=http://mcp:8001/a/<MCP_ANON_PATH_SECRET>/mcp`
  (the secret from `juristid-mcp.env`; never paste it into a chat or a ticket)
  and `MCP_OAUTH_DISCOVERY=disabled`;
- signed-in: `MCP_SERVER_URL=http://mcp:8001/mcp`, and no `MCP_OAUTH_DISCOVERY`
  line (the default, `auto`, is what the sign-in needs).

Without `disabled`, the client finds no sign-in metadata on the anonymous path,
falls back to the server's root metadata, which describes the signed-in
endpoint, and passes that on to OpenAI. That was so until 24.12.2026, when
ChatGPT was asking colleagues to sign in. `/health/oauth` inside the container
must say `disabled`.

**The client logs its whole target address at start-up, secret path included.**
Pipe its log through `sed -E 's#/a/[^/" ]+#/a/X#g'` before reading or sharing it.

The signed-in tunnel's own key and id are kept in
`config/juristid-mcp-tunnel.signed-in.env` (root, 600). Switching is: put the
other file's key, id and `MCP_SERVER_URL` in `juristid-mcp-tunnel.env`, then
recreate only the client:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml --profile mcp up -d --no-build --no-deps mcp-tunnel
```

Then *Health*, and in ChatGPT «Refresh tools» on the app and one call.

**What the anonymous endpoint sees of a caller** (audit A-01, 10.12.2026). The
peer is this tunnel client, for every call. `mcp` ignores any
`CF-Connecting-IP` unless the peer is in `MCP_ANON_TRUSTED_PROXY_CIDRS`
(leave it empty here), so the per-source limit
(`MCP_ANON_IP_REQUESTS_PER_10M`, 300 HTTP requests per 10 minutes) is one
budget the whole workspace shares, next to the overall tool-call budget
(`MCP_ANON_CALLS_PER_10M` 600, `MCP_ANON_CALLS_PER_DAY` 5000). A 429 at the
tunnel therefore means the workspace together, not one person, hit it.
`MCP_ANON_ALLOWED_CIDRS` must stay empty behind the tunnel: set without a
trusted proxy, `mcp` refuses to start (`juristid.E060`). **Kit prerequisite**
for the release that carries this rule: before replacing `mcp`, run the NEW
image's checks against the host's file, and stop if it names E060:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml --profile mcp run --rm --no-deps mcp python manage.py check --fail-level ERROR
```

(with `JURISTID_IMAGE_TAG` set to the new release). The fix is to empty
`MCP_ANON_ALLOWED_CIDRS` in `juristid-mcp.env` behind the tunnel.
Review of the anonymous endpoint and `MCP_OPEN_READ` with K: **17 December
2026** — a review date, not an expiry; nothing changes by itself.

**Quarterly review of the anonymous endpoint** (owner decision 13.12.2026,
security audit S-04; ADR 0253 §4). On **13 March, 13 June, 13 September and
13 December** each year, the first on **13 March 2027**, the owner answers four
questions and records the answer in ADR 0253:

1. Is the endpoint still wanted? If not, switch it off (`MCP_ANON_ENABLED=0`,
   «Switching AI access off» above).
2. Has anybody left the Koda ChatGPT workspace since the last review? If so,
   rotate `MCP_ANON_PATH_SECRET` in `juristid-mcp.env` (at least 32 URL-safe
   characters), recreate `mcp` and the anonymous tunnel client, and point the
   workspace app at the new URL. The old URL then answers 404.
3. Does Haldus → «MCP päringud» show anything unexpected for «Anonüümne» calls:
   volumes, tools, searches, rate-limit refusals?
4. Is the READER account (`MCP_ANON_USER_UPN`) still a Lugeja and nothing more?

Like the 17 December date, these are review dates, not expiries: nothing in the
code or the configuration changes by itself.

### Moving the hand-started anonymous tunnel under Compose (once)

Until this change the anonymous tunnel ran as a plain `docker run` container,
`juristid-main-mcp-tunnel-anon`, from `config/juristid-mcp-tunnel-anon.env`;
the monitor still expected the deleted `juristid-main-mcp-tunnel` and its
container check stayed CRIT, so no further container alert could be sent.
With the release that carries this `compose.yml` in the host checkout, and the
owner's go:

1. `cp -p config/juristid-mcp-tunnel.env config/juristid-mcp-tunnel.signed-in.env`
   (keep the signed-in key and id).
2. Write `config/juristid-mcp-tunnel.env` (root, 600) with an editor: the key and
   id from `juristid-mcp-tunnel-anon.env`, `MCP_OAUTH_TRUSTED_ORIGINS` as before,
   and the anonymous `MCP_SERVER_URL` — the value
   `docker inspect juristid-main-mcp-tunnel-anon` shows today.
3. `docker rm -f juristid-main-mcp-tunnel-anon`, then the `up` above.
4. `docker inspect juristid-main-mcp-tunnel` turns `healthy`; one ChatGPT call
   shows an «Anonüümne» row under Haldus → Integratsioonid → «MCP päringud»;
   the monitor's next fast run sends «containers ok» (state file
   `monitor-state/containers`).
5. Keep `juristid-mcp-tunnel-anon.env` until a night has passed, then remove it.

Back: `docker rm -f juristid-main-mcp-tunnel` and start the plain container
again with the same flags as before (r119 README, «After the kit»).

## Diagnosing a failed search or a refused connection

**Where the logs are.** All of them are bounded container logs (50 MB each):

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs --tail 200 mcp
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs --tail 200 mcp-tunnel
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs --tail 200 web
```

The `mcp` log goes to stdout and never to the database (ADR 0185 §1): it is
meant to record each call by tool name, outcome and duration, never the
question asked or the text returned. The MCP SDK's own log is held at WARNING,
because its INFO lines quote what the caller sent (a resource URI, a prompt or
tool name; NEW-10), and no JSON-RPC error the server answers carries the
caller's text either. A traceback can still carry what the code held, so like
every log here it stays on this host (OPERATOR.md).

**What a refusal means.**

| Seen | Where | Means | Do |
| --- | --- | --- | --- |
| HTTP 401 on a tool call | `mcp` log; ChatGPT asks the person to reconnect | the bearer token is missing, unknown, expired (1 hour), revoked, or issued for a resource not in `MCP_RESOURCE_URLS`; or the grant ended, the account was deactivated or its security epoch moved | usually nothing — ChatGPT refreshes or re-authorizes. Repeated for everybody after a change: compare `MCP_RESOURCE_URLS` in both files |
| HTTP 403 on a tool call | `mcp` log | the token is valid but lacks the `juristid.read` scope | a client asking for the wrong scope; reconnect the plugin |
| A tool answers «not found» | ChatGPT | the id is unknown **or** not visible to that person — deliberately indistinguishable | check the record in the browser as that person (for a SPECIALIST or DEPARTMENT_HEAD, their persona; a READER sees what every business role sees, ADR 0181) |
| ChatGPT asks a colleague to reconnect every 90 days | ChatGPT | the token family's absolute lifetime (`MCP_REFRESH_FAMILY_MAX_SECONDS`, MCPSEC-08): the connection is as old as the authenticator code typed for it | nothing; it is the design. `McpAccessEvent` reason `family_expired` |
| `invalid_target` at `/oauth/authorize` | `web` log WARNING `MCP authorize refused resource '…' for client '…'` | the client asked for a `resource` that is not in `MCP_RESOURCE_URLS` — on 2026-10-25 ChatGPT began sending its tunnel URL (`https://tunnel-service.…/v1/mcp/tunnel_…`) | the quoted resource is the URL `MCP_RESOURCE_URLS` must list, in **both** files; recreate `web` and `mcp`. The line never carries `state` or `code_challenge` |
| `invalid_grant` / `invalid_target` at `/oauth/token` | `McpAccessEvent` (`token_refused`, its `reason`); **not** the `web` log | an expired or reused code, a PKCE mismatch, or a `resource` that differs from the one authorized (`resource_mismatch`) or was dropped from `MCP_RESOURCE_URLS` since (`resource_not_allowed`) | a new resource is refused at `/oauth/authorize` first, where the WARNING above names it; here look at the event's reason |
| «Kood ei sobi või sellel kasutajal pole MCP ligipääsu» | browser | a wrong code, an e-mail address that names no account (a typo), another colleague's address, no grant, a pending grant (never enrolled), a technical account, or no business role — deliberately one message, so the page does not reveal which addresses exist or who holds a grant | check the address they typed is their account's `upn`; `mcp_access list`; a new `enrolment-link` if they never enrolled |
| «See e-posti aadress ei sobi selle lingiga» | browser, enrolment page | the address typed is not the account the link was issued to (or names nobody) | the person types their own account's address; if the link was handed to the wrong person, `mcp_access enrolment-link --user <upn>` for the right one |
| «Liiga palju valesid koode» (after the person's own right code) | browser | the grant is locked: five wrong codes in a row; consecutive locks last 15 min, 1 h, 4 h | wait, or `mcp_access unlock --user <upn>` once you know the wrong codes were the person's own |
| «Ligipääs on peatatud» | browser; `web` log WARNING `MCP grant … suspended` | the fourth consecutive lock — twenty wrong codes without a success. Treat it as somebody guessing at that colleague's code | talk to the person first; then `mcp_access unlock --user <upn>`. The wrong-code count stays in `mcp_access list` until their next success |
| «Liiga palju katseid» | browser | this gate session or this address failed too often in 15 minutes, whichever e-mail addresses it named (unknown ones count, and so do wrong addresses on the enrolment page) | wait; repeated, it is somebody spraying codes or addresses — the `web` log and `McpAccessEvent` rows with reason `throttled` or `unknown_account` show when |
| `/readyz` says `503 oauth discovery failed` | `mcp-tunnel` | the client could not read `mcp`'s protected-resource metadata, or the metadata named an origin it does not trust | `MCP_OAUTH_TRUSTED_ORIGINS` must be exactly the public origin; `mcp` must be healthy |
| `/readyz` says `503 mcp probe failed` | `mcp-tunnel` | the client cannot reach `http://mcp:8001/mcp` | `mcp` stopped or unhealthy |
| `mcp-tunnel` log: `startup catalog failed; control-plane polling disabled` | `mcp-tunnel` | at its start-up the client could not resolve or reach `http://mcp:8001/mcp` — `mcp` not yet up, or (2026-10-25) `mcp` without the alias `mcp` on `mcp_edge`, so `nslookup mcp` gives NXDOMAIN. It never retries: the container stays running and ChatGPT cannot connect | `docker exec juristid-main-mcp-tunnel nslookup mcp` must resolve (*After recreating `mcp`*); then `restart mcp-tunnel` and wait for `/readyz` `ready` |
| `mcp-tunnel` log: 401/403 from the control plane | `mcp-tunnel` | the runtime key is wrong, expired or lacks Tunnels Read + Use, or the tunnel id is not the key's organisation's | a new restricted key in the tunnel file, then recreate `mcp-tunnel` |
| The tunnel is not offered in ChatGPT | ChatGPT | the tunnel lacks the workspace scope, the admin lacks Tunnels Use, or `mcp-tunnel` is not ready | Platform → Tunnels; `/readyz` |
| A tool answers «Rate limited: … Retry after N seconds» | ChatGPT; `mcp` log: outcome `rate_limited`, one WARNING `MCP read budget exhausted: user …` per exhaustion | that connection (token family) made 600 read calls in the last 10 minutes or 5,000 in the last 24 hours (ADR 0185 §7). Ordinary research never gets near it | wait the seconds named; repeated or for a person who was not working, treat it as a misused token: `mcp_access revoke` the grant and talk to the person. Limits: `MCP_READ_CALLS_PER_10M` / `_PER_DAY` in `juristid-mcp.env`, then recreate `mcp`. The counts are in `mcp`'s memory: a restart clears them, and with more than one `mcp` process each counts its own (production runs one) |
| `mcp` restarts in a loop | `docker inspect`, `mcp` log | a system check refused its configuration (`SystemCheckError`, `juristid.E0xx`) | the message names the variable; fix the file, never the check |

<!-- TODO(integrator, workstreams B and C): align the 401/403 rows and the
`/oauth/token` error names with the final server and token-endpoint code. -->

## Rolling back

**A code rollback** of Juristid follows the release runbook; where `mcp` is
running, step 9's `mcp` line moves it to the rolled-back image with the others.

**Rolling back AI access itself** — switching it off after an enablement went
wrong — is *Switching AI access off* above: `stop`, then `revoke-all`, then
`MCP_ENABLED=0`. Nothing else changed: no existing table was altered, no
record rewritten, no index rebuilt (ADR 0185, *Consequences*). The
`mcp_access` tables stay, empty of any live grant; rolling the *code* back below
the release that created them is RECOVERY.md's schema decision tree, like any
migration.

**Upgrading the tunnel client** is a deliberate change like `tunnel`'s: read
the release notes at `https://github.com/openai/tunnel-client/releases`, resolve
the new tag's index digest from `ghcr.io`, change tag and digest in
`compose.yml` (`tests/test_supply_chain_pinning.py` holds the format), release
that commit, then recreate only `mcp-tunnel`. Rolling it back is the same with
the previous pin.

## Updating the tools and refreshing the connector

ChatGPT keeps a **frozen snapshot** of the tool list taken when the plugin was
added or last refreshed. A release that adds, removes or changes a tool's
name, description or schema is not seen by anybody until a workspace admin:

1. deploys the release (step 9 replaces `mcp`);
2. opens **Admin Console → Plugins → Juristid** and chooses **Refresh** (it
   re-reads the tool list through the tunnel — `mcp-tunnel` must be ready);
3. reviews the tools shown, every one still read-only;
4. **publishes** again.

A release whose notes do not mention the MCP tools needs none of this.

**r96 changes the descriptions** (titles, the prepare paragraph, the receipt
tool's description, the status lines and the server instructions: «Kinnita» on
the Juristid page saves at once; `commit_prepared_action` only fetches the
receipt). Tool names, input schemas and annotations are unchanged, so nothing
breaks without a refresh — but ChatGPT keeps showing the **r94 wording** («Save
an approved change», «complete a change the user approved») from its frozen
snapshot until a workspace admin does steps 2 and 4 above. The repository text
and the deployed `mcp` image do not update that snapshot; record the refresh
(who, when, the description shown afterwards) in the release log — until it is
recorded, the connector is *not* updated.

**The release with the five Lovable tools** (docs/adr/0201 §9, migration
`legacy_import` 0020) mentions them, so after deploying it:

1. prove the `mcp` role reads the new tables, as that role:
   `docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp python manage.py lovable_sync report --json`
   must print one JSON object (counts and codes only). `permission denied for
   table legacy_import_…` means re-running step 5's idempotent `mcp_db_role
   --apply --password-stdin` from `web`, then `restart mcp`;
2. `check_mcp_server` inside `mcp`, and *After recreating `mcp`*;
3. steps 2–4 above: **Refresh**, check that the five `get_lovable_*` tools are
   listed beside the eight, all read-only, and **publish**;
4. one question from a granted colleague's ChatGPT, e.g. «Mis seis on Lovable'i
   sünkroonimisega?», answered through `get_lovable_sync_status`.

[`LOVABLE-TOOLS.md`](LOVABLE-TOOLS.md) has the tools' arguments, bounds and
permission rules.

## Phase 2: AI writes — prepare, approve (and save) in Juristid, report (docs/adr/0189, 0234)

A colleague can ask ChatGPT to *prepare* an ordinary, reversible change — a
note, a meeting, a procedural link, the next step, completing a step, the
opinion deadline, an important date, a new Teema, its title or summary, its
owner. **Nothing is written because a model asked.** Every change is:

1. **prepared** — the MCP client calls a `prepare_<operation>` tool; `mcp`
   forwards it, with the person's own bearer token, to the write gateway, which
   validates it through the same rules as the page and stores a *proposal*
   with a preview. No business record changes;
2. **approved and saved** — the person opens the approval link on Juristid's
   own page (`/mcp-ligipaas/muudatus/<id>/`, behind the gate, as their own
   persona). Since r96 (docs/adr/0234) the page derives the change again from
   the proposal's arguments with Juristid's own code — it never shows the
   gateway's stored preview — and the person confirms *that* with their own MCP
   authenticator. In the same transaction, under the record locks and after
   checking everything again, `web` writes the approval row and runs the
   canonical service the page runs — once;
3. **reported** — the client calls `commit_prepared_action` (the name is kept
   for compatibility; it does not approve, authorise or execute anything) and
   gets the saved record's receipt, `awaiting_approval` with the link, or an
   error for a declined, expired, failed or stale proposal. The gateway
   executes nothing.

No delete, no file upload, no URL fetched, no mail or notification sent, no
SQL, no account, credential or settings change, no «opinion sent». A technical
administrator without a business role never writes, whatever a token says.

### Topology

| Service | Container | Environment | Database role | Networks | Reaches |
| --- | --- | --- | --- | --- | --- |
| `web` | `juristid-main-web` | `juristid.env` + `MCP_WRITES_ENABLED` (nothing else new) | owner | `internal` | serves the approval page; never calls the gateway |
| `mcp` | `juristid-main-mcp` | `juristid-mcp.env` + `MCP_WRITES_ENABLED`, `MCP_WRITE_GATEWAY_KEY`; `MCP_WRITE_GATEWAY_URL=http://10.213.250.10:8002` from compose.yml | `juristid_mcp`, SELECT only, read-only sessions — unchanged | `internal`, `mcp_edge`, `mcp_write` | `db`; the gateway over `mcp_write` |
| `mcp-writer` | `juristid-main-mcp-writer` | `juristid-mcp-writer.env` only | `juristid_mcp_writer` (prepares and reports only once `mcp_writer_db_role --apply` has narrowed it — until the operator runs it the role still holds the r95 business-table writes; below) | `internal`, `mcp_write` | `db`; listens on `10.213.250.10:8002` — its fixed `mcp_write` address — and nowhere else; no host port |
| `mcp-tunnel` | `juristid-main-mcp-tunnel` | unchanged | — | `mcp_edge` only | `mcp` — **not** `mcp-writer`: the two share no network |

`mcp_write` (`juristid-main-mcp-write`) is `internal: true` — no route off the
host — and holds `mcp` and `mcp-writer` only. Its subnet is fixed,
`10.213.250.0/28` (outside Docker's default pools), so the gateway can listen on
one fixed address, `10.213.250.10`, and **only there**: the services it shares
`internal` with — `web`, the workers, the Cloudflare `tunnel` — cannot even open
a connection to port 8002. `mcp` calls that address, not the name `mcp-writer`,
which Docker may answer with the `internal` address. `mcp-writer` is behind the `mcp`
profile, runs the release image with a read-only root, every capability
dropped, `no-new-privileges`, bounded memory/CPU/processes, and mounts nothing.
Its checks refuse it: writes off (E051), no strong gateway key (E052), no https
origin (E053), MCP access off or no https audiences — it verifies each
forwarded bearer token itself — (E054), debug (E055), any browser secret: gate
password, MFA key, MCP authenticator or derivation key, mail password (E056),
and a database role that is not the writer role below (E050). `web` refuses to
start holding the gateway key (E057); no process but `mcp-writer` may connect
as the writer role (E058).

The gateway key is **not** authorization. It proves the caller is the `mcp`
container; every request is authorized by the person's own token, re-verified
by the gateway (hash, `juristid.write` scope, grant active and write-enabled,
account active, security epoch, a business role). Since r96 nothing the
gateway does saves a business record: only the person's approval on `web` does.

### The writer's database role

`juristid_mcp_writer` — `app/mcp_writes/db_role.py`, `WRITE_ALLOWLIST`, each
table with its reason. LOGIN; NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOINHERIT,
NOREPLICATION, NOBYPASSRLS; member of no role, owner of nothing; no CREATE on
the database or schema, no TRUNCATE, REFERENCES or TRIGGER anywhere. Since r106
SELECT on exactly the 20 tables `READABLE` names (token verification with people
through the password-less view `accounts_user_mcp`, its own bookkeeping, what
the operations' prepare/state read, the Lovable hold checks, break-glass) and
no default privilege: a new table is unreadable until `READABLE` names it, and
E050 refuses any other read, even one column.
Since r96 (docs/adr/0234 §2) it writes **only its own bookkeeping**:

| Table | Privileges | Why |
| --- | --- | --- |
| `mcp_writes_mcpwriteproposal` | INSERT | a prepared proposal — never UPDATE: `web` moves its status, and a trigger keeps what it proposes fixed for every role |
| `mcp_writes_mcpwriteevent` | INSERT | the gateway's append-only events |
| `mcp_writes_mcpwritecounter` | INSERT, UPDATE | the budgets (one upsert per window) |
| `audit_securityauditevent` | INSERT | the gateway's security audit rows (append-only) |

**Never** any write on `accounts_*`, `mcp_access_*`, `django_*`, `auth_*`,
`mcp_writes_mcpwriteapproval` (SELECT only: only `web` approves) — and, since
r96, on the thirteen business tables r94's role could write
(`FORMER_BUSINESS_WRITES`: `matters_matter`, `matters_entry`,
`workflow_nextaction`, `audit_changeevent`, `search_searchdocument`, …). The
command refuses an allow-list naming one, and the gateway's own start-up check
(E050) refuses a role that still holds one. Proven, not guessed:
`tests/test_mcp_writer_cannot.py` runs every attack (rewrite a proposal's
arguments, preview, target, expiry, grant, client, family, status or result;
forge an approval; insert an executed proposal; write any business table;
call an operation's `execute`) as the role itself and asserts PostgreSQL's
refusal, and `tests/test_mcp_writer_role_runs_*.py` run the gateway's own
suites again as the role. Role settings: `statement_timeout` and
`idle_in_transaction_session_timeout` equal to `MCP_WRITE_CALL_TIMEOUT_SECONDS`
(30), `temp_file_limit` 64 MB, `CONNECTION LIMIT` 8.

### Writer role after r96 — the one-time narrowing, and its rollback

The r96 image narrows the role; the role itself changes only when an operator
re-applies it. Order, during the release (writers held as the release runbook
holds them):

1. **Before the swap**, stop the gateway so no r94 commit runs against the new
   schema: `… stop mcp-writer`. Note the open proposals (there should be none):
   `… exec -T web python manage.py mcp_writes list --status PENDING` and
   `--status APPROVED`. Migration `mcp_writes/0002` retires every one as
   EXPIRED (`format_retired`, one `FORMAT_RETIRED` event each); executed ones
   and all history stay.
2. **Swap and migrate** as the runbook does (`web` runs `migrate`).
3. **Re-apply the role** with the new image — the same command as first-time
   enablement step 3, from `web`:

   ```bash
   sed -n 's/^POSTGRES_PASSWORD=//p' /mnt/user/appdata/juristid-main/config/juristid-mcp-writer.env | docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_writer_db_role --apply --password-stdin
   ```

   It now answers `writes on 4 allow-listed table(s)`. It revokes everything
   and grants back exactly the new list, so r94's business grants are gone.
   `--print-sql` first shows the statements without running them.
4. **Verify read-only** that the business grants are gone (expect
   `(False, False, False)`):

   ```bash
   docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py shell -c "from django.db import connection; c = connection.cursor(); c.execute(\"SELECT bool_or(has_table_privilege('juristid_mcp_writer', t, 'INSERT')), bool_or(has_any_column_privilege('juristid_mcp_writer', t, 'UPDATE')), bool_or(has_table_privilege('juristid_mcp_writer', t, 'DELETE')) FROM unnest(%s::text[]) AS t\", [['matters_matter','matters_entry','workflow_nextaction','audit_changeevent','search_searchdocument']]); print(c.fetchone())"
   ```

5. **Start the gateway** (`… up -d --no-build --no-deps mcp-writer`): its
   start-up check runs `privilege_problems_writer`; a restart loop naming
   `juristid.E050 … must never write` means step 3 was skipped.
6. **Smoke**: `check_mcp_write_gateway`; with the owner, one end-to-end change
   on a test Teema the owner names — prepare, open the link, the preview, the
   code: the page says «Kinnitatud ja salvestatud», the note appears once;
   `commit_prepared_action` answers `executed` (`replayed` false, then true).

**Rollback to r94** (code): `stop mcp-writer`; expire any format-2 proposal
still PENDING (r94 would approve it under r94's rules) —
`… exec -T web python manage.py shell -c "from django.utils import timezone; from app.mcp_writes.models import McpWriteProposal as P; print(P.objects.filter(status='PENDING', format_version=2).update(status='EXPIRED', failure_code='rollback'))"`;
swap back to the r94 image (the r94 code runs against the forward schema: it
writes rows with the new columns' defaults, which are format 1, and the
triggers allow every transition it makes); **then re-apply r94's role** with
r94's image — the same `mcp_writer_db_role --apply` command run from the r94
`web` container — which grants r94's business writes back; start
`mcp-writer`. Leave the schema forward (do not reverse 0002: its counter table
and columns are ignored by r94). Re-deploying r96 later: the same six steps.

### MCP roles after r106 — the grant transition, and its rollback

r106 changes both roles' grants: `juristid_mcp` loses `accounts_user` and reads
the view `accounts_user_mcp` (accounts 0008); `juristid_mcp_writer` keeps its
four write grants and reads exactly `READABLE` (20 tables, the view instead of
`accounts_user`). r106's `mcp` / `mcp-writer` refuse to start on r105's grants
(E047 / E050 name `accounts_user` and the reads beyond `READABLE`), and r105's
refuse r106's (their `User` reads `accounts_user`). So the grants move **with**
the code, from the TARGET image, in the release kit's d2:

1. `migrate accounts 0008_user_view_for_mcp` (additive: a view nothing old reads).
2. Right before the swap, from the TARGET image (`run --rm --no-deps web`, never
   the running r105 `web`, whose command would re-widen):
   `mcp_db_role --apply` (no password: it keeps the role's) and
   `sed -n 's/^POSTGRES_PASSWORD=//p' …/juristid-mcp-writer.env | … mcp_writer_db_role --apply --password-stdin`.
   Both run in `web`, whose settings are not the MCP processes': pass each
   role's current `statement_timeout` as `--statement-timeout-seconds` (read it
   from `pg_db_role_setting`, or `juristid-mcp.env` /
   `juristid-mcp-writer.env`), or the role gets `web`'s default (60 / 30).
   Each runs in one transaction; a refusal changes nothing. Accounts 0008 is a
   `RunSQL` migration, so `migration_plan` lists it as consequential — expected. Between this step and
   the swap the r105 `mcp` answers a privilege error — seconds.
3. The swap recreates `mcp` and `mcp-writer` on r106; E047 / E050 check the roles.
4. Verify read-only (expect `f|f|t|t|20`):

   ```bash
   docker exec juristid-main-db psql -U juristid -d juristid -tAc "select has_any_column_privilege('juristid_mcp','accounts_user','SELECT'), has_any_column_privilege('juristid_mcp_writer','accounts_user','SELECT'), has_table_privilege('juristid_mcp','accounts_user_mcp','SELECT'), has_table_privilege('juristid_mcp_writer','accounts_user_mcp','SELECT'), (select count(*) from pg_class c where c.relnamespace='public'::regnamespace and c.relkind in ('r','p','v','m') and has_any_column_privilege('juristid_mcp_writer', c.oid, 'SELECT'))"
   ```

**Rollback to r105** (code and grants together, never grants alone while r106
runs): stop `mcp` and `mcp-writer`; swap the image and checkout back to r105;
then **re-apply r105's roles from the r105 `web`** — `mcp_db_role --apply` and
`mcp_writer_db_role --apply --password-stdin` — which grant `accounts_user`
back to both and the writer's schema-wide read (r105's shape); start `mcp` and
`mcp-writer`. Leave accounts 0008's view in place (r105 never reads it; its
roles may read it, harmlessly — it holds no hash). Re-deploying r106 later: the
four steps above.

**Recovery.** A restored dump carries the grants it was taken with; after
`juristid-restore.sh`, RECOVERY.md's `mcp_db_role` / `mcp_writer_db_role
--apply` from the restored release's `web` re-asserts that release's shape.
From r106 on that is the narrowed one, every time.

### First-time enablement of writes

Precondition: Phase 1 runs (`mcp` and `mcp-tunnel` healthy), the release that
carries Phase 2 is deployed with writes off everywhere, and the owner has said
go. The full sequence with its checks is the release kit's
(`C:\CC\_worklogs\mcp-phase2\DEPLOY-PLAN.md`); in short, on the host, from the
checkout, with the running release's exports from step 4 in this shell:

**1. The writer's environment file**, root's and 600:

```bash
install -m 600 -o root -g root deploy/unraid-main/juristid-mcp-writer.env.example /mnt/user/appdata/juristid-main/config/juristid-mcp-writer.env
```

Fill in `JURISTID_PUBLIC_ORIGIN` and `MCP_RESOURCE_URLS` in an editor — the same
values as in `juristid-mcp.env`. Leave `POSTGRES_USER=juristid_mcp_writer`.

**2. The secrets**, generated into the files and never printed — the writer's
signing key and database password, and one gateway key into both
`juristid-mcp-writer.env` and `juristid-mcp.env` (and a check that
`juristid.env` holds none):

```bash
scripts/deploy/juristid-mcp-writer-keys.sh --writer-env-file /mnt/user/appdata/juristid-main/config/juristid-mcp-writer.env --mcp-env-file /mnt/user/appdata/juristid-main/config/juristid-mcp.env --web-env-file /mnt/user/appdata/juristid-main/config/juristid.env
```

It must end with `Every secret the write gateway needs is in place.` It
generates only a secret that is missing, empty or a `replace-me` placeholder;
a malformed, duplicated or short real one stops it, unchanged, for a fix by
hand (`--rotate-gateway-key` still replaces the gateway key in both files).

**3. The writer's database role**, created from `web` (its role owns the tables
and is the image's superuser); the password goes from the file to stdin and is
printed nowhere, and PostgreSQL is handed only its SCRAM verifier:

```bash
sed -n 's/^POSTGRES_PASSWORD=//p' /mnt/user/appdata/juristid-main/config/juristid-mcp-writer.env | docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_writer_db_role --apply --password-stdin
```

It answers `Role juristid_mcp_writer: SELECT on schema public (owner …) except
1 withheld table(s); writes on 4 allow-listed table(s); statement_timeout 30s,
temp files at most 64MB; password set.` A line `Not yet in this database` means
the release's migrations have not run — stop. To read the SQL first,
`… exec -T web python manage.py mcp_writer_db_role --print-sql` changes
nothing. Idempotent; run it again after rotating the password and after every
release that adds a table to the allow-list.

**4. Start the gateway** — its checks run first, so a refused configuration
exits rather than listening:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp-writer
```

```bash
docker inspect --format '{{.Name}} {{.State.Health.Status}}' juristid-main-mcp-writer
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp-writer python manage.py check_mcp_write_gateway
```

A restart loop naming `juristid.E050` means the role step was skipped or
`POSTGRES_USER` is wrong; E056 means a browser secret is in its file.

**5. Prove the tunnel cannot reach it** — the tunnel client must not even
resolve the name (busybox in its image):

```bash
docker exec juristid-main-mcp-tunnel nslookup mcp-writer
```

```bash
docker exec juristid-main-mcp-tunnel wget -q -T 3 -O /dev/null http://10.213.250.10:8002/healthz
```

Both must fail (`can't resolve` / `bad address`). If either succeeds, stop the
gateway (*Switching AI writes off*) and fix the networks before anything else.

**6. Switch writes on**, `mcp` first, then `web` (the approval page and the
scope): set `MCP_WRITES_ENABLED=1` in `juristid-mcp.env` and recreate `mcp`;
then in `juristid.env` and recreate the application services:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps web intake-reader searchindex intake-sweeper notifications
```

Recreating `mcp` is followed, as always, by *After recreating `mcp`*:
`nslookup mcp` from the tunnel client, then its `/readyz`.

**7. Refresh the connector** (*Updating the tools and refreshing the
connector*): the write tools are new tools, and ChatGPT shows them only after
an admin refreshes and publishes. Review that every `prepare_*` tool and
`commit_prepared_action` are listed with their annotations.

**8. Let one person write.** Write is granted per person, on top of an existing
grant, only for an active account with a business role:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py mcp_access grant-write --user <upn>
```

The person then reconnects ChatGPT (a new authorization asks for
`juristid.write`; the consent page says «Lugemine ja muudatuste
ettevalmistamine»). `mcp_access list` shows the write state.

### Smoke tests

On the host, after step 6, nothing changing any record:

- the read tools still answer (a `search` from ChatGPT, as in step 9 of
  Phase 1);
- `mcp-writer` is `healthy` and `check_mcp_write_gateway` passes;
- step 5's two commands fail from `juristid-main-mcp-tunnel`;
- from `juristid-main-web`, which shares `internal` with the gateway, port 8002
  cannot be reached at all — neither its fixed address (not on `web`'s
  networks) nor its `internal` address (nothing listens there):

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python -c "import socket; print([socket.socket().connect_ex((h, 8002)) for h in ('10.213.250.10', 'mcp-writer')])"
```

  must print two non-zero numbers (refused or unreachable) — never a `0`;
- from `mcp`, the gateway answers, and without the key refuses:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T mcp python -c "import urllib.request as u; r=u.Request('http://10.213.250.10:8002/v1/prepare', data=b'{}', method='POST'); print(u.urlopen(r).status)"
```

  must end in `HTTP Error 401` — never a 2xx.

Then, with the owner, one end-to-end change on a test Teema the owner names:
prepare a note from ChatGPT, open the link, check the preview, approve with the
code — the note is saved then, once, its history row says «ChatGPT kaudu,
isiklikult kinnitatud»; the receipt call (`commit_prepared_action`) from
ChatGPT answers the receipt; again — `replayed`, still one note.

### Switching AI writes off — four switches, any one is enough

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml stop mcp-writer
```

**Stopping `mcp-writer` disables every AI write at once while reading goes
on**: prepare and receipt requests answer «writes unavailable», the read tools are
untouched, nothing depends on the gateway. It stays stopped through releases,
restores and reboots until somebody starts it by name.

- **One person:** `… exec -T web python manage.py mcp_access revoke-write --user <upn> --reason "<why>"` — their read access stays; their next token refresh drops the write scope, and the gateway refuses their current token at once (it re-checks the grant on every call).
- **Everybody's write grants:** `… exec -T web python manage.py mcp_access revoke-all-writes --reason "<why>"` — reading untouched (`--reason` is required; without it the command stops with a usage error).
- **A process:** `MCP_WRITES_ENABLED=0` on any one of `web` (no approval page, no write scope), `mcp` (no write tools listed) or `mcp-writer` (refuses to start, E051), then recreate that service.

In an incident: `stop mcp-writer` first, `revoke-all-writes` straight after,
then the flags. Pending proposals simply expire (`MCP_WRITE_PROPOSAL_SECONDS`).

### Budgets (docs/adr/0234 §4)

Every prepare and receipt (`commit_prepared_action`) call is counted per user, grant, token family and
client and for the deployment, in 10-minute and one-day windows; over a limit
the gateway answers `rate_limited` (HTTP 429, `retry_after_seconds`) and says
nothing was saved. Limits are `MCP_WRITE_*` settings in `juristid-mcp-writer.env`
(0 switches one off; defaults and rationale in the ADR). The approval page is
never budgeted. **Diagnose:** Haldus → Süsteemi seis, «ChatGPT kaudu tehtavad
muudatused» (counts only), or `… exec -T web python manage.py mcp_writes
budgets` (limits, waiting proposals, the busiest counters by user/grant id and
client hash prefix, refusals counted beyond the events written). A person
blocked by mistake recovers by waiting for the window; raising a limit is an
env change and a recreate of `mcp-writer`.

### Rolling back

- **Writes only:** the switches above. No canonical record is rewritten by
  switching off; committed changes stay as ordinary records with their history
  rows, changed back through the pages like any other edit.
- **The code:** a rollback to the previous release (`PREVIOUS_SHA`) follows the
  release runbook; first `stop mcp-writer` and set `MCP_WRITES_ENABLED=0` on
  `web` and `mcp` (the previous image does not know the setting or the
  service). The new tables (`mcp_writes_*`, `mcp_access` 0002's columns) stay
  in the schema; the previous code ignores them. Dropping the role is not part
  of a rollback; if decided: `REASSIGN`/`DROP OWNED` are unnecessary (it owns
  nothing) — `DROP ROLE juristid_mcp_writer` as the owner.

### What AI writes leave open

- **The gateway is on `internal` for `db`**, because `db` is on `internal`
  only (moving `db` is the deliberate change *db/tunnel* pinning forbids). It
  listens only on its `mcp_write` address, so its `internal` neighbours cannot
  connect to it; but **it keeps the egress of an ordinary bridge**: code
  running inside `mcp-writer` could reach `web`, the workers, the host and the
  internet through `internal`. Nothing in it fetches or sends (the AST guard in
  `tests/test_mcp_writes_adversarial.py`), so this needs a compromise of that
  process. **Possible later step**, at a planned and announced `db` restart: a
  `db_writer` network with `internal: true` that `db` and `mcp-writer` join,
  and `mcp-writer` leaving `internal` — it then has no route off the host at
  all. Not done in this release, because it changes `db`'s definition.
- **Code running inside `mcp` holds the gateway key.** It still needs a
  person's token with `juristid.write` and, for any effect, that person's
  approval on Juristid's page with their authenticator.
- **Code running inside `mcp-writer`** can, once the role is narrowed (`mcp_writer_db_role --apply`, below), insert proposals,
  events, security audit rows and budget counters — nothing else. It cannot
  change a stored proposal (no UPDATE; a trigger refuses it for every role),
  forge an approval, or write any business table; it can still *read* every
  table but sessions and insert proposals for the tokens it holds, which its
  person then sees derived by `web` and must approve with their own code. The
  budgets (docs/adr/0234 §4) bound how much it can insert. Its temporary-table
  and advisory-lock residuals are the read role's (NEW-02, above).
- **`web` is the executor** and holds the application's full role, as for every
  browser write; the boundary is the personal code on Juristid's own page.
- **An approval is consent to the preview, not to the text's truth.** A note
  prepared from a prompt-injected document says what it says; the preview
  shows it in full, autoescaped, before the code is asked for.
- **The approval code is the MCP authenticator's**, the same factor that
  authorizes the connection: somebody who holds the gate password and a
  colleague's phone can connect *and* approve as them (ADR 0185,
  *Consequences*, unchanged).

## Residual risks

What the security review (2026-10-22) left open on purpose, so that nobody
mistakes a known gap for an oversight. MCPSEC-01 to -10, -13, -14 and -16 are
fixed in code; these are not, and each says what holds instead.

- **Consent phishing (MCPSEC-11).** A colleague can start a connection in their
  own ChatGPT and send the `/oauth/authorize?…` address to somebody else to
  approve. Whether that binds the approver's account to the sender's connector
  depends on how ChatGPT ties `state` to the browser, which Juristid cannot see.
  What holds: the consent page names the client, makes the approver type
  their own address and their own code, and says to continue only if you
  started this connection yourself, just now, and to press «Keeldu» if
  somebody sent you the link. Tell colleagues the same
  when you grant them.
- **The enrolment link is a bearer secret (MCPSEC-12).** For 30 minutes,
  whoever holds it and the gate password can enrol their own phone as that
  person — the page also asks for that person's e-mail address, but addresses
  are not secret (they follow one pattern), so that step stops a link handed
  to the wrong colleague by mistake, not a thief; the real person then only
  sees «link invalid». So: hand it over in
  person or read it out by phone, never by e-mail, Teams or a ticket; and
  after `ENROLMENT_COMPLETED` appears (`mcp_access list` shows `autentija
  jah`), confirm with the person that it was them before they connect
  ChatGPT. If they say no: `mcp_access revoke`, then `grant` again.
- **The audience list, not the arrival resource (MCPSEC-15).** A token minted
  for any `MCP_RESOURCE_URLS` entry is accepted at every entry. Harmless while
  the tunnel URL is the only one. Before a public MCP URL is ever added (which
  needs the owner's approval anyway), bind the token to the resource it
  arrived at.
- **Search freshness (MCPSEC-17).** `search` and `search_records` titles and
  snippets come from the search projection, so a record removed a moment ago
  can still surface by title until it is reindexed; `fetch` re-checks and
  answers not-found. `check_search_freshness` covers it as it does for
  `/otsing/`.
- **What the SELECT-only role can still do (NEW-02).** Code running inside
  `mcp` (which takes a compromise of that process) can read every table but
  `WITHHELD_TABLES` (`django_session`, since SEC-08 the credential and sign-in
  tables, and since r106 `accounts_user` itself: people are read through the
  view `accounts_user_mcp`, whose `password` is only the unusable marker — ADR
  0185 §8). `mcp-writer` reads only its 20 `READABLE` tables. It can still:
  switch its session's read-only default off and create *temporary* tables,
  because TEMPORARY stays with PUBLIC (revoking it is a database-wide change
  that would reach `web`); lower or lift its own `statement_timeout` and
  `idle_in_transaction_session_timeout`, which are user-settable; and take
  advisory locks (`pg_advisory_lock`) on keys `web` uses, blocking its
  writers until the session ends — no privilege prevents that. What holds:
  spilled sorts and hashes are bounded at 256 MB per session by
  `temp_file_limit`, which only a superuser can raise; at most 16
  connections; and stopping `mcp` ends every session, and with it every lock
  and every temporary table. What does **not** hold: PostgreSQL does not count
  explicit temporary tables against `temp_file_limit`, so such a session could
  still fill the database disk with them. Closing that is
  `REVOKE TEMPORARY ON DATABASE juristid FROM PUBLIC` plus a `GRANT` to the
  owner role — a database-wide change, deliberately not made by
  `mcp_db_role`, and the owner's decision.
- **Locks and suspensions page nobody (NEW-04).** A lock or a suspension
  writes an `McpAccessEvent` (`GRANT_LOCKED`, `GRANT_SUSPENDED`) and one
  WARNING line in the `web` log, and `mcp_access list` shows it (`lukus kuni`,
  `PEATATUD`). It is not also a `SecurityAuditEvent`: a new event type there
  is a migration in `app.audit`, outside this app. So a suspended colleague
  may learn of it from the consent page before an operator does — the two
  *Health* rows above are the check.
- **Anybody with the gate password can suspend a colleague's MCP access
  (NEW-05, by design).** Twenty wrong codes across the throttle windows, or
  from two gate sessions, suspend that person's grant until
  `mcp_access unlock`. Tokens already issued keep working — a suspension
  signals guessing, not theft — so the colleague loses only *new*
  connections. Thirty failures from the office's one shared address throttle
  everybody there for 15 minutes. What holds: the WARNING line and
  `mcp_access list` say who; talk to the person, then unlock.
- **A timing difference between «no grant» and «wrong code» (NEW-06).** The
  no-grant answer skips one or two local database round trips that a wrong
  code costs, and an address that names nobody skips a few more. Through
  Cloudflare that is hard to measure, every sample costs a throttle unit, and
  it reveals at most whether an address names an account, or one holding an
  MCP grant — the message, the status and the page are identical.
- **`mcp` could reach `web` and choose its own client address (NEW-07a).**
  `web` believes `CF-Connecting-IP` from any peer once `TRUST_CF_CONNECTING_IP`
  is on (`app/core/client_ip.py` checks the header, not where it came from),
  and `mcp` shares the `internal` network with `web` because it needs `db`.
  `mcp` has no reason to call `web` at all, so code running inside `mcp` (a
  compromise of that process) could call `web:8000` directly with an address
  of its choosing for the audit rows and the throttles — never an identity
  and never an authorization input (ADR 0016). Closing it is a network
  change — `db` on a network of its own that `mcp` joins instead of
  `internal` — not made in this release.
- **The tunnel client's own egress (NEW-07b).** `mcp-tunnel` reaches only
  `mcp` by name, but its bridge's default route still reaches the Docker host
  and the office LAN, as every container's here does. Pre-existing, generic.
- **A release moves `mcp`, never `mcp-tunnel` (NEW-07c).** A future change to
  `mcp-tunnel`'s network or configuration takes effect only when somebody
  recreates it by name (*Starting and restarting only the MCP component*).
  First enablement creates both fresh.
- **Two factors, not one person (ADR 0185, *Consequences*).** Somebody who
  knows the gate password and holds a colleague's authenticator can connect as
  that colleague. The lockout (MCPSEC-01) bounds guessing; it cannot help
  against a phone that was handed over.

## What must not be done

- **Never give `mcp` or `mcp-tunnel` a host port**, a Cloudflare hostname or
  another network, and never put any other service on `mcp_edge`: the tunnel
  client must reach `mcp` and nothing else (MCPSEC-02,
  `tests/test_deployment_unraid_main.py`). The fallback ADR 0185 names — a public MCP hostname — widens
  the surface and needs the owner's explicit approval first.
- **Never put `juristid.env` in either service**, and never copy the gate
  password, the MFA key or a mail credential into `juristid-mcp.env`.
  `tests/test_service_secret_isolation.py` and the preflight both refuse it.
- **Never start `mcp` or `mcp-tunnel` as a side effect** — of a release, a
  restore, a script. They start because somebody decided, by name.
- **Never print** the runtime key, the signing key, the database password or an
  enrolment link — not to check it, not in a "masked" form. The same for the
  gateway key and the writer's database password.
- **Never give `mcp-writer` a host port, `mcp_edge`, a volume, `juristid.env`
  or `juristid-mcp.env`**, never put any other service on `mcp_write`, never
  put `MCP_WRITE_GATEWAY_KEY` into `juristid.env`, and never grant the writer
  role a write on an account, grant, token or approval table — not "for a
  quick fix", not by hand (`mcp_writer_db_role --apply` narrows it again, and
  E050 stops the gateway on it).
- **Never start `mcp-writer` as a side effect**, and never approve a change for
  somebody else: an approval is one person, one proposal, one button.
- **Never grant an account because an address looks right.** A grant is for a
  named person who asked, approved by the owner.
