# Juristid — the real-data instance on the Unraid host

The Chamber's twenty-year legislative register and the OneNote material attached
to it, in one system. This is the environment that holds the real thing.

| | |
| --- | --- |
| LAN URL | **none — there is no host port** |
| Auth mode | `shared_gate` (temporary; see below) |
| Public URL | `https://juristid.orgusaar.ee` — behind the shared gate |
| Compose project | `juristid-main` |
| Containers | `juristid-main-web`, `juristid-main-db`, `juristid-main-intake-reader`, `juristid-main-intake-parser`, `juristid-main-batch-parser` (ADR 0230, `PARSER-ISOLATION.md`), `juristid-main-worker` (three helpers, ADR 0284), `juristid-main-tunnel` |
| Network | `juristid-main-internal` (its own bridge) |
| Appdata | `/mnt/user/appdata/juristid-main/` |
| Evidence | `…/evidence` — **back this up** |
| Derivatives | `…/derivatives` — rebuildable, needs no backup |
| Page XML | `…/legacy-source` — **back this up**; source evidence |
| Source corpus | `/mnt/user/juristid-main/source/` — **read-only**, mounted `:ro` |
| Secrets | `/mnt/user/appdata/juristid-main/config/juristid.env`, mode 600, never in Git |
| Backup and recovery | [`RECOVERY.md`](RECOVERY.md) — how to back up, verify, restore and roll back |
| Releases that the server installs itself | [`UPDATES.md`](UPDATES.md) — setting the updater up, and renewing the server's own files |
| Reaching the host, and running commands on it | [`OPERATOR.md`](OPERATOR.md) — access paths, proving which host answered, and why a deploy script is never piped into `ssh` |
| Where the operational register comes from | Lovable, read-only — see below |

**The register's source is Lovable (since 2026-11-03).** The live Teemad are
exactly Lovable's operational topics, each with a verified Lovable identity, in
the synchronisation cohort `lovable-register`
([ADR 0203](../../docs/adr/0203-lovable-is-the-whole-register-source-authoritative-replacement.md)).
Lovable is followed one way by `scripts/deploy/juristid-lovable-sync.sh`
(`manage.py lovable_sync`, from cron, under the host lock;
[ADR 0192](../../docs/adr/0192-the-lovable-pilot-teemad-follow-lovable-nightly-one-way.md),
[ADR 0201](../../docs/adr/0201-lovable-is-observed-wider-than-the-pilot-read-only.md)),
in the mode its database control row holds (APPLY since 2026-11-14). The Excel-register era (2026-08 to
2026-10) — importing the historical corpus, the Excel register import and
refreshing the register — is over: its commands and their procedures were
removed on 2026-12-23 and are at the Git tag `excel-register-import-last`. The
data they brought in stays.

The synthetic rehearsal at `juristid-test`, which ran beside this stack on its
own project, network, database and appdata tree, was removed on 2026-12-23.

**Working directory.** Every host command in this file and in
[`RECOVERY.md`](RECOVERY.md) runs from the repository checkout. The
scripts are `scripts/deploy/…` and the Compose file is
`deploy/unraid-main/compose.yml`, both relative to it:

```bash
cd /mnt/user/appdata/juristid-main/repo
```

A command run from `deploy/unraid-main` instead finds neither the scripts nor
`deploy/unraid-main/compose.yml`, and fails rather than doing something else —
but only because every command names its file in full. Keep it that way.

## Why this environment is allowed to hold real data

Four properties, each enforced somewhere a mistake would be visible rather than
silent.

**There is no host port.** No service in `compose.yml` has a `ports:` key. The
only route in is the Cloudflare tunnel. You cannot reach this by typing the
server's LAN address, and `tests/test_deployment_unraid_main.py` fails if a port
ever appears.

**There is an authenticator in front of it.** `AUTH_MODE` is `shared_gate`
today. Personal sign-in (`AUTH_MODE=local_password`, ADR 0145) is deployed
**dormant** and is switched on only by following
`docs/LOCAL_AUTH_ACTIVATION_RUNBOOK.md` after an explicit approval;
`cloudflare_access` stays a supported alternative. Real data with
`AUTH_MODE=none` refuses to start (`juristid.E006`).

**Nobody is provisioned automatically.** In `cloudflare_access` mode a verified
email that matches no active, non-synthetic account is refused. In `shared_gate`
mode the persona list is exactly the accounts an administrator created.

**The unsafe combinations refuse to start.** `manage.py check` fails on real data
with `DEBUG` (E004), real data with the synthetic sign-in (E003), real data with
no authenticator (E006), `cloudflare_access` unconfigured (E007), the synthetic
sign-in beside a real authenticator (E008), an unknown mode (E009), a missing or
too-short gate password (E010, E011), a disabled rate limit (E012), a gate
session cookie that is not `Secure` (E013), a gate idle limit outside 300
seconds–the absolute limit (E021), and — on real data — a template
`replace-me…` value left in any secret (E016), a `DJANGO_SECRET_KEY` under 50
characters (E017), a gate password under 16 (E018), a `POSTGRES_PASSWORD`
under 16 (E019), a missing `DJANGO_BEHIND_TLS_PROXY=1` (E020 behind a password,
E022 behind Cloudflare Access) and a missing or
short `LOCAL_AUTH_MFA_ENCRYPTION_KEY` (E048).

**`LOCAL_AUTH_MFA_ENCRYPTION_KEY` is required here** (docs/adr/0186 §7). The
administrators' authenticators for Haldus are sealed under it; without it they
would be sealed under a key derived from `DJANGO_SECRET_KEY`, and rotating that
would lock both administrators out. Generate it in the release kit before the
swap — `openssl rand -base64 48` into `juristid.env` — back it up apart from the
database dump, and keep it out of `juristid-mcp.env` (E046). Set
`ACCOUNT_LINK_BASE_URL` to the public `https://` origin as well, so the links
`issue_administrator_link` prints are absolute.

**`DJANGO_BEHIND_TLS_PROXY=1` is required here.** It is what lets the
application believe `CF-Connecting-IP`, the address Cloudflare saw. Without it
every request seems to come from the tunnel's own address, so the gate's
per-client throttle becomes one bucket for the whole department: five wrong
passwords from anybody would lock everybody out. On a synthetic stack the same
gap is only a warning (E014).

Every process here runs those checks before it does anything. The intake
reader, the search worker and their healthchecks are `manage.py` commands,
which check first. The web process starts through
`scripts/serve-after-checks.sh` — `manage.py check --deploy --fail-level ERROR`,
then gunicorn — because gunicorn alone runs no checks: before 18.10.2026 a
refused configuration served pages and answered `/healthz` with 200 (JOPS-004).
Now it exits before anything listens, Compose restarts it, and
`docker compose ps` shows `juristid-main-web` restarting instead of healthy;
`docker compose logs web` names the check. Warnings are printed at each start
and do not stop it.

`juristid.E066` in that log means that the database does not answer: look at
`db`, not at `web`. After the host restarts, `web`, `mcp` and `mcp-writer` may
restart a few times until the database is up, and then go on by themselves
(docs/adr/0271 §7).

## The shared gate — what it is, and what it is not

**Temporary.** It exists so the development phase can proceed without waiting
for a Cloudflare dashboard, and it is replaced by `AUTH_MODE=cloudflare_access`
with no other change.

**It authenticates the door.** One password for the department, supplied
host-side in `JURISTID_SHARED_GATE_PASSWORD`, hashed once at process start,
compared in constant time, and rate limited per client with an escalating,
capped lockout. Passing it proves somebody knows the department's password.

**It does not authenticate the person.** Behind the gate you pick whose work you
are looking at. That selection drives `Minu töö`, ownership filters and profile
context — and it is not evidence that the named human is at the keyboard. Every
audit row records both:

```
authenticated_via = SHARED_GATE
acting_as_user    = <the selected persona>
```

Passing the gate is logged as `SHARED_GATE_PASSED`, deliberately not as
`AUTHENTICATION_SUCCEEDED`, so nobody reading the trail later mistakes "somebody
typed the department password" for "this person signed in". Persona changes are
logged every time, with the previous and the chosen persona.

**What this means in practice.** Anyone with the password sees everything
NORMAL and can select any persona, including one entitled to RESTRICTED
material. The gate is the perimeter; the persona is a lens. One secret is shared
by several people, so it cannot be revoked for one of them — only rotated for
all. Anything that later needs "who did this" as evidence needs
`cloudflare_access` first. See `docs/adr/0016`.

### The flow

```
juristid.orgusaar.ee
    ↓  shared password
Vali kasutaja                ← the root asks who is reading before showing work
    ↓  select a persona
selected persona → Minu asjad
```

Osakond is still there, still on the bar, and still the one page that renders
with **no** persona selected — reached by its own address, or by explicitly
switching to *Ilma kasutajata*. It renders for a *department scope*, not for an
arbitrary person's identity: NORMAL visibility, no participation, so nothing
RESTRICTED appears merely because the password was typed. Everything except
Osakond needs a persona, because authoring anything needs somebody to attribute
it to.

Changing persona does not ask for the password again, and does not restart the
12-hour clock. Signing out closes both. A session ends 12 hours after the
password (`SHARED_GATE_SESSION_SECONDS`) or after 8 hours without a request
(`SHARED_GATE_IDLE_SECONDS`), whichever comes first (docs/adr/0016, amendment of
2026-10-17).

### Rotating the password

Edit `JURISTID_SHARED_GATE_PASSWORD` in the host's environment file and
**recreate** the application services with the running release's exports:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps web intake-parser batch-parser intake-reader worker
```

Not `docker compose restart`: a restart keeps the container's original
environment, so the old password would stay in force while the file said
otherwise, and nothing below would happen (security review 2026-10-29, F-06).
Then prove it, in a private window: the old password is refused, the new one
accepted (checks A–D under "Before calling it live"). Nothing is stored
anywhere else, so nothing else has to change.

**Rotating the shared password now ends every open gate session.** Each session
records which password it was opened under (a keyed digest, never the password
or its hash), and the gate checks it on every request: the first request after
the restart from a session opened under the old password ends that session
completely — persona included — and asks for the new password. That is what
makes rotation the way to take the door back from somebody who should no longer
have it. There is no need to rotate `DJANGO_SECRET_KEY` for it (which would
also end every session, and reset the throttles), and changing persona never
carries a session across a rotation. Each ended session is recorded once as
`SESSION_ENDED` with `reason = shared_password_changed` (docs/adr/0183).

**Never rotate back to a password used before.** The check is made when a session
next makes a request, not at the moment of rotation, so a session opened under
password A that made no request while B was configured would pass again if A
were set once more. Always choose a new password.

Tell the department the new password before the recreate: everybody types it
once at their next request. The release that introduced this (ADR 0183) did
the same once by itself — sessions opened before it carry no version and are
treated as opened under an old password.

## First deployment

Everything below runs on the Unraid host, from the checkout. Nothing in it
destroys anything; the one step that could is called out.

```bash
cd /mnt/user/appdata/juristid-main/repo
```

### 1. The source corpus

Copy the three source trees to `/mnt/user/juristid-main/source/`:

```
source/
  excel/Tööd eelnõudega.xlsx
  onenote-desktop-archive/
  migration-audit/
```

The transfer was verified against the audit's own manifest by
`historical_import inspect`, removed on 2026-12-23 with the rest of the
Excel-era import code (tag `excel-register-import-last`).

After the copy, treat that directory as read-only source material. It is mounted
`:ro` into both application containers so the importer cannot rewrite it.

### 2. Configuration

```bash
install -d -m 700 /mnt/user/appdata/juristid-main/config
cp deploy/unraid-main/.env.example /mnt/user/appdata/juristid-main/config/juristid.env
chmod 600 /mnt/user/appdata/juristid-main/config/juristid.env
install -m 640 -g 10001 /dev/null /mnt/user/appdata/juristid-main/config/register-watch.env
```

The last line makes the nightly jobs' key file, empty for now, and is for a new
host only: it empties a file that is already there. `web` mounts it, and when it
is missing Docker makes a folder of that name instead.

The template is the one in `deploy/unraid-main/`. The `.env.example` in the
repository's root is for a developer's computer; `web` refuses to start on it
(juristid.E067).

Fill in `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`,
`JURISTID_SHARED_GATE_PASSWORD` and the hostname. Keep
`DJANGO_BEHIND_TLS_PROXY=1` as the template has it: it is required, and the
application refuses to start on real data without it (E020).

Leave `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUDIENCE` empty for now: they are
the two values `AUTH_MODE=cloudflare_access` needs, and this stack runs
`shared_gate`. When the Access application exists, the audience tag comes from
Cloudflare One → Access → Applications → this application → Overview →
*Application Audience (AUD) Tag*.

There is deliberately no `APPLICATION_REVISION` and no `APPLICATION_STAGE` in
the template. Both used to be copied here and both went stale where nobody
looked; the stage now comes from the code and the revision from the image. See
the template's own comments.

### 3. Cloudflare

**Not on a test server** (`JURISTID_INSTANCE_ROLE=test`, docs/adr/0271). `up -d`
starts the tunnel, and a copy of the live server's `cloudflared/` folder would
answer for the live site's address from the test copy. Leave the folder empty
there; the deployment preflight and the updater refuse a test instance that has
anything in it.

Create the tunnel locally on the host, so the credential is generated here and
never leaves:

```bash
cloudflared tunnel login
cloudflared tunnel create juristid-main
```

Put its JSON and a `config.yml` routing the hostname to `http://web:8000` in
`/mnt/user/appdata/juristid-main/cloudflared/`.

`juristid.orgusaar.ee` is the live hostname. It served the synthetic rehearsal
first, so the cutover is a change of which tunnel claims it — see **Cutover**
below. There is no second live hostname.

Cloudflare Access is the next hardening step and is **not** required to run:
with `AUTH_MODE=shared_gate` the application authenticates its own requests. When
the Access application exists, set `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUDIENCE`
and `AUTH_MODE=cloudflare_access`, and restart. Nothing else changes.

Under Access, «Välju» ends the local session and then sends the browser to
`https://<team>.cloudflareaccess.com/cdn-cgi/access/logout`, built from
`CF_ACCESS_TEAM_DOMAIN` (only a plain `https://<team>.cloudflareaccess.com` is
accepted; anything else falls back to this host's own `/cdn-cgi/access/logout`).
Until that logout has happened the browser's fresh session refuses the
assertion it signed out with, and shows a page offering the logout rather than
signing the person back in. Before relying on it, check once on the real Access
application that after «Välju» the next visit asks for the Koja sign-in again;
if the application's own token survives the team logout, the page's second
button (this host's `/cdn-cgi/access/logout`) ends it (docs/adr/0183).

### 4. Load the release image

This host does not build the image — not on the first deployment and not on any
later one. (The image is Debian 13 with both base images pinned by digest in the
`Dockerfile`; its code under `/app` is root-owned, and uid 10001 owns only the
storage roots and the upload staging directory.) Build it off-host for the reviewed commit, transfer the artifact,
verify its digest and load it, exactly as **Deploying a release** parts A and B
describe below; the exports, the digest check and `docker load` are the same
commands. Come back here with the image loaded and the two variables exported
in this shell.

### 5. Start

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml --env-file /mnt/user/appdata/juristid-main/config/juristid-db-init.env up -d db
docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm web python manage.py migrate
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build
```

`--env-file` on this one command, and only here (ADR 0179). The database no
longer reads the application's environment file: `POSTGRES_DB` and
`POSTGRES_USER` are the literal `juristid` in `compose.yml`, and its
`POSTGRES_PASSWORD` is interpolated from `JURISTID_DB_BOOTSTRAP_PASSWORD`, which
only [`juristid-db-init.env`](juristid-db-init.env.example) holds (mode 600:
before the database-role cutover the same password as `juristid.env`'s
`POSTGRES_PASSWORD`, after stage 3 the rotated superuser password). The password
is needed only while an empty cluster is initialised. `--env-file` lends the
file's values to that interpolation without passing the file into any
container. Leave it out, or pass `juristid.env` by mistake, and the image
refuses to initialise («superuser password is not specified»): no application
env file can name the bootstrap superuser's password (PR #792 review, P2-02).
Run the line again with `juristid-db-init.env`. The next command
that starts `db` without `--env-file` recreates it once with the password
empty, which is the day-to-day shape and harmless: the cluster already holds
the password, and the data is on the bind mount.

`JURISTID_GIT_SHA` and `JURISTID_IMAGE_TAG` must still be exported here.
Without them `run --rm web` resolves `juristid-main-web:local`, and since no
such image exists on a fresh host, Compose would *build* one — which is the
thing this host must not do. `--no-build` on the replacement is the same
guarantee stated on the command itself.

Migrations are a deliberate step, never container start-up work: on boot they
would run on every restart.

### 5a. Confirm the intake reader is reading

The reader is what makes `Uus teema` fill itself in. It is the only queue
consumer this stack runs, its universe is the files behind an open form, and it
settles to idle within a second of having nothing to do (docs/adr/0072).

```bash
docker inspect -f '{{.State.Health.Status}}' juristid-main-intake-reader
```

`healthy` means its loop turned inside the last five minutes. The probe reads a
heartbeat the loop writes rather than a port, because the failure worth catching
is a parser wedged on one file — a process that is alive with a queue that has
stopped, which is what a lawyer experiences as «Loen faili…» for half an hour.

**The virus check runs in the background, and only behind its own profile**
(docs/adr/0270). `file-scanner` and `clamav` start with `--profile scanner` and
nothing depends on them; no save, reading or page waits for a scan. Switching on:

1. in `config/juristid.env`: `MALWARE_SCANNER_BACKEND=clamav`; leave out
   `MALWARE_SCANNER_HOST` and `_PORT` (compose sets them), and drop any line left from
   before docs/adr/0072. Then recreate `web`, so Haldus shows the page.
2. `docker compose … --profile scanner up -d --no-build clamav file-scanner`; `clamav`
   downloads its signatures first and is healthy within a few minutes.
3. `MONITOR_SCANNER_PROFILE_ON=1` in the monitor's settings.
4. Haldus → Viirusekontroll → «Lülita sisse». Files stored from that moment are checked.

An ordinary release recreates neither service: a release that changes the application
image names `file-scanner` too, with the profile.

What stands between a browser and the evidence store is upload validation: a size ceiling, an extension allowlist and a
content-signature check, all of them in the request that uploads
(`app/documents/uploads.py`).

**The corpus extraction worker is not a service either.** Running it over the
whole archive is what saturated this host's parity disk on 2026-09-10 — 155 s
checkpoint fsyncs, a single-row INSERT blocked for two minutes, a gunicorn
worker killed. It is absent from `compose.yml` so that `up -d` cannot start it.
If text really is wanted out of imported material, run it deliberately, outside
working hours, and watch the array:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm \
    web python manage.py run_extraction_worker --once --limit 50
```

**What waits for it, and how you see it.** A canonical document version waits
in `PENDING` («Järjekorras» on Statistika) until the night or this command reaches it. That
includes imported material, files attached through `Saabunud` and the Teema
panels, and — while intake suggestions are switched off (ADR 0088) — files read
on `Uus teema`. Those are promoted `PENDING` rather than as already read,
because nothing they yielded went onto the form (docs/adr/0072, amendment of
2026-10-10). The nightly `documents` step reads the queue, oldest first and at
most 400 a night; this command is for not waiting for it. `deployment_readiness` prints the backlog as a warning on every run —
how many versions wait and when the oldest was filed — so it is never silent,
and it does not fail a release. A file that keeps killing the worker is settled
`FAILED` after `EXTRACTION_MAX_ATTEMPTS` (3) claims, with its reason on the
version, and leaves the queue. Running the worker as a standing service again
is a product-owner decision that would amend ADR 0072 §3.

### 6. Accounts

Create the real people, by hand, once. There is no self-service and no
auto-provisioning. This command is for the shared gate and Cloudflare Access
only: under personal sign-in (`AUTH_MODE=local_password`) it refuses, and people
are added in Haldus → Kasutajad (`+ Uus kasutaja` → `Kinnita ja saada kutse`),
the first administrator with `bootstrap_account_admin`
(docs/LOCAL_AUTH_ACTIVATION_RUNBOOK.md, AUD-051):

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm web \
  python manage.py provision_user --upn <email> --display-name "<name>"
```

`--role DEPARTMENT_HEAD` for the head of the department; the default is
`SPECIALIST`. These become the persona list behind the gate, and later the
accounts Cloudflare Access asserts against — which is why the UPN must be the
person's real address. The command refuses anything else: an address that is
not one, an `.invalid` identity, a second spelling of an address (`+tag`,
non-ASCII), a role that is not department work, and personal sign-in being on.
It gives the account no password, because neither mode reads one.

Running it again for somebody who already exists exactly so changes nothing. If
the existing account differs — another name, another role, deactivated, a
technical account — it is refused and nothing is changed: a role change or a
return from leave is a decision about a person, not a side effect of onboarding.

**Not `createsuperuser`.** That makes an ADMINISTRATOR superuser, which is never
offered as a persona and can never be given work (docs/adr/0034) — so a lawyer
onboarded with it cannot find themselves behind the gate, and under Cloudflare
Access would be signed into the Django admin instead of the product. It is only
for the one technical administrator account, which never appears as a persona
(ENG-013). That account's admin is for reference data: every business record
there is read-only and shows only what the account may read through the
product, which for an administrator excludes RESTRICTED Matters; a role, a
superuser flag or a break-glass grant is not set there (ENG-008). Outside
`AUTH_MODE=none`, `/admin/login/` checks no password (AUD-051 AU-2): it sends a
signed-in staff account on to the admin and everybody else to the mode's own
sign-in. Behind the shared gate no staff account is a persona and none has a
usable password, so the admin has no browser entrance there; reference data is
maintained through the reviewed `reference_data` commands until personal
sign-in is activated.

## Importing the historical corpus and the register

The OneNote corpus and the Excel register entered this instance in 2026-08/09
through `historical_import` and `import_legacy_register` (ADR 0012). Both were
superseded by the register replacement of 2026-11-03 (ADR 0203) and removed on
2026-12-23; their procedures are at the Git tag `excel-register-import-last`.
The legacy source pages and source references they stored remain.

## Everyday operations

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml ps
docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs -f web
docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs -f intake-reader
docker compose -p juristid-main -f deploy/unraid-main/compose.yml logs -f worker
docker compose -p juristid-main -f deploy/unraid-main/compose.yml restart web
```

`worker` holds three small helpers, each a process of its own (ADR 0284):
`searchindex`, `intake-sweeper` (RECOVERY.md) and `notifications` (ADR 0188).
One that ends is started again by itself, and the other two do not notice. Their
lines share one log. To ask all three whether their work is done, or one of them
by name:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T worker python manage.py check_worker
```

The monitor says so (`worker`) when one of them does not stay up: read the log
for why. `restart worker` starts all three afresh and is safe at any time.

`searchindex` is the search freshness helper. It sleeps until a canonical change
owes the index a rebuild — an Organisation rename, an alias edit, a Tag or
PolicyArea rename, a person's display name — and then performs one atomic full
rebuild (ADR 0041). Nothing is owed most of the time, so an empty log is the
normal state. To ask the question directly:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py check_search_freshness
```

If it says the index has been owed a rebuild for too long, the worker is what to
look at first. `rebuild_search_index` remains the manual answer and is always
safe to run.

### The nightly cycle (ADR 0229)

Once installed (an authorised deployment), every routine synchronisation and
monitoring job runs in one cycle at 00:00 Europe/Tallinn, started by
`deploy/unraid-main/cron/juristid-nightly.cron`: the Lovable synchronisation,
then the register watch → «Uued eelnõud» sweep beside the Government agenda.
There is no daytime polling; the 5-minute on-demand line for «Sünkrooni nüüd»
stays. What the night did:

```bash
cat /mnt/user/appdata/juristid-main/nightly/last-cycle.txt
bash /mnt/user/appdata/juristid-main/repo/scripts/deploy/juristid-nightly-cycle.sh --plan
```

Each step has one outcome — SUCCEEDED, SUCCEEDED_NO_NEW, PARTIAL,
SKIPPED_DELIBERATE, SKIPPED_UNEXPECTED, FAILED or INTERRUPTED — read from its own
run record, and the daily monitor reports a night that never started, was
refused, interrupted or overdue, or had a problem step (`nightly` in
`docs/alerts.md`). An interrupted night is never re-run by cron; after reading
its log, recover it by hand: `juristid-nightly-cycle.sh --manual`. Pause it with
`touch /mnt/user/appdata/juristid-main/nightly/PAUSED` (one step:
`PAUSED-<step>`). The cycle holds `/tmp/juristid-nightly-cycle.lock` from start to
end; a release or a restore takes the same lock first and refuses while the
cycle runs, and the cycle refuses to start under them. A host lock
(`/tmp/juristid-host-lock`) left by a backup or a Lovable sync that was killed —
its pid gone and the lock older than 30 minutes, lib.sh `host_lock_is_stale` — is
taken over by the cycle and logged `STALE host lock taken over (…)` (OPS-07); a
release's, a restore's, a kit's or a live holder's lock is never taken over and
still skips the steps. The takeover (lib.sh `claim_stale_host_lock`, also used by
`take_host_lock` in the backup and the restore) never moves the lock directory: it
renames only the owner file and keeps it only if it is the very file proven stale.
A lock that changed hands in between — a standalone backup or sync took it — gets
its owner file back and is logged `host lock changed hands while it was being taken
over; left to its holder (…)`. If the file cannot be put back the log says `WARN …
a person must settle it`: the lock stays (nameless, held), and the file
`owner.claim.*` inside it names the holder. `--plan` prints the host lock's state
(`free`, `HELD`, `STALE`) without touching it.

**Execution budgets (ADR 0231).** Every in-container step runs under
`python -m app.core.nightly_bounded`: register watch 68 min, Riigikogu 98 min, the
sweep and the agenda 38 min each; every register call and model request stops five
minutes before that, and at the budget the step's processes are terminated and
verified gone. The cycle releases its lock only once nothing of a step is left
running in the container. A step stopped at its budget is `FAILED` with reason
`TIMEOUT` (`BUSY`: its previous run was still alive; `STUCK`: not verified gone —
`nightly/state/<night>.stuck` exists and the cycle is holding its lock). By hand:

```bash
docker exec juristid-main-web python -m app.core.nightly_bounded status --step register-watch
docker exec juristid-main-web python -m app.core.nightly_bounded stop --step register-watch
```

`status` answers `gone` (exit 0) or `alive` (exit 3); `stop` terminates the step's
process group and verifies it gone (exit 0), or answers `stuck` (70). Haldus →
Registrite jälgimine → «Öine tsükkel» shows each step's last verdict.

**What the application says about the nights (r101).** Haldus → Öised tsüklid lists a
step skipped on purpose for three recorded nights or more, or newly skipped right after
it ran, under «Tahtlikult välja lülitatud»; `production_status` fails its
`Nightly cycle` row for a failed, partial or missing night and for a step off on purpose
three nights or more (the monitor's `status` check then warns daily). Nothing there
pauses or resumes anything — lift the pause where it was set. A Lovable night that used
80 % or more of a Teemad limit says `near limit: changed 89/100` in its reason and
health detail; the limits themselves (100 changed, 150 hand-overs) are unchanged. A
synchronisation run left RUNNING by a killed process is named by `production_status`
(«left RUNNING by a stopped process») and marked `FAILED` (`RUN_LOST`) by the next run,
which holds the run lock — only when that lock is free and the row is over six hours
old; it never blocks `lovable_parity --fresh` (which checks the lock, not the status).

### AI kasutus: the exchange rate (ADR 0236, amendment 30.11.2026)

Prices in USD are converted with a stored ECB reference rate (units of USD per 1 EUR, as the ECB
publishes it). A rate more than five days older than the day it prices makes that day's estimate
«ligikaudu» (an estimate, not a lower bound), so the month never reads complete. Haldus → AI
kasutus → «Arvestuse seis» shows the newest rate, the first day it counts as old, and the last
automatic retrieval with its reason.

**Nightly (owner decision J-12, option C).** The nightly cycle's `ecb-fx` step runs
`manage.py fetch_ecb_rates --outcome-json` in `juristid-main-web` (its own lane, budget 8 min,
log `$APPDATA/ecb-fx.log`). It reads only
`https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml` (and, after missed publication
days, `eurofxref-hist-90d.xml`), stores new dates insert-only with the ECB's own date, and never
modifies a stored rate. Weekends and holidays store nothing and are not errors. Source down or a
refused answer: nothing stored, the step is FAILED in the night's row, every other step runs as
usual. A stored rate that differs from the ECB's: refused, the step is PARTIAL — check which figure
is right; this step never corrects a stored rate (rates are never rewritten; a correction is a
separate, reviewed database change). Egress: the web container already reaches the registers
(`internal` bridge network, not `internal: true`); nothing to open. Switch off with
`JURISTID_AI_FX_FETCH=0` in the web service's environment (the step then reads «skipped on
purpose»); pause one night with `touch $APPDATA/nightly/PAUSED-ecb-fx`.

**Host kit.** The step exists only once `scripts/deploy/juristid-nightly-cycle.sh` of the same
release is installed on the host (the cycle runs the repository copy under
`/mnt/user/appdata/juristid-main/repo`). Check with
`bash $APPDATA/repo/scripts/deploy/juristid-nightly-cycle.sh --plan` — the step list must end with
`ecb-fx`. Until then nothing fetches automatically and the application does not count the step as
missing.

**Nightly maintenance (audit A-05, 10.12.2026).** The cycle's `maintenance` step runs
`manage.py nightly_maintenance --outcome-json` in `juristid-main-web` (its own lane, budget 8 min,
log `$APPDATA/maintenance.log`): it deletes MCP call-log rows older than 90 days (docs/adr/0252)
and Django sessions whose expiry has passed; a live session is never touched. It also deletes what
has been out of use for 90 days: an AI client's one-time links and codes, the tokens of a
connection that has ended, one-time sign-in links, and counters of failed attempts and writes. The
grants, the access events and a lockout still in force stay. The picture on a page comment goes 180
days after the comment was closed (docs/adr/0263; the text stays), and a used one-time mark of a saved
form after 90 days (docs/adr/0135). Nothing is fetched.
A part failing makes the step FAILED (exit 1) and the other parts still run; a night with
nothing past its time reads «SUCCEEDED_NO_NEW».

**Kit prerequisite:** the release that carries this step installs this release's
`scripts/deploy/juristid-nightly-cycle.sh` on the host in the same deploy, and the kit refuses to
call the deploy done unless `juristid-nightly-cycle.sh --plan` lists `maintenance` last. Two
fallbacks keep a missed install from going quiet: until the step's first scheduled record exists,
opening Haldus → «MCP päringud» still deletes calls past 90 days, as before; and from 1 January 2027
(`nightly_outcome.NEW_STEP_GRACE_UNTIL`) a night without a `maintenance` record shows the step as
missing on «Ööde ajalugu» and in the daily monitor, even if it never ran. After the first record
the page deletes nothing. Pause one
night with `touch $APPDATA/nightly/PAUSED-maintenance`; count without deleting with
`... exec -T web python manage.py nightly_maintenance --dry-run`.

**Nightly reading of new files.** The cycle's `documents` step runs
`manage.py nightly_read_documents --outcome-json` in `juristid-main-web` (its own lane, budget
30 min, log `$APPDATA/documents.log`): it reads the files added since the last night (uploads and
imports, `extraction_state` PENDING) into search, the smallest first, through the same claim and publish
as `run_extraction_worker`. At most 400 a night (`JURISTID_NIGHTLY_DOCUMENTS_LIMIT` in
`config/juristid.env`); no new file is started within 3 minutes of the soft deadline, so a large
import finishes over several nights. A file gets 5 minutes at its first try; one that needs longer
is put back (`put_back`), not tried briefly again, and read with the full 20 minutes on a night
when that much is left before the soft deadline. If one has waited a week, the longest waiting goes
before the new files, one a night. An unreadable file is counted (`failed_files`) and never
fails the step; the file reader being unavailable, or an error, is FAILED. Nothing is fetched.
**Kit prerequisite:** as for `maintenance`, the release installs this release's
`juristid-nightly-cycle.sh`, and `--plan` must list `documents` last. From 16 January 2027
(`NEW_STEP_GRACE_UNTIL`) a night without a `documents` record counts as missing. Pause one night
with `touch $APPDATA/nightly/PAUSED-documents`; see the queue without reading with
`... exec -T web python manage.py nightly_read_documents --dry-run`.

**By hand.** The same retrieval, any time (prints what it stored or why not; exit 1 if nothing
could be read):

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py fetch_ecb_rates
```

Or enter a verified rate yourself from the ECB reference-rate page (the figure is units per 1 EUR,
the date is the ECB publication date); the command refuses a different value for a date that
already has one and never rewrites history:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web   python manage.py set_ai_price --currency USD --fx-per-eur 1.0957 --fx-date 2026-11-27   --fx-source https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/eurofxref-graph-usd.en.html
```

The figures above are the rate already stored (a repeat prints `rate already present`).

## Recurring operations — refreshing the register

> **Removed.** The Excel register refresh cycle (`register_snapshot_delta`,
> `import_legacy_register`, `refresh_current_register`,
> `register_next_action_enrichment`, `final_register_cutover` and the other
> Excel-era import and cutover commands) was superseded by ADR 0203 on
> 2026-11-03 and its code was removed on 2026-12-23. It is at the Git tag
> `excel-register-import-last`; ADR 0045 and ADR 0053 record how the 21.08,
> 28.08 and 01.09 workbooks were applied. The recurring register operation is
> now the nightly `lovable_sync` run (ADR 0192).

### Two related commands

**`onenote_policy_area_enrichment`** — `inventory` / `plan` / `apply`, with
`--expect-plan-sha256` and `--json`. Nothing to do with the register refresh; it
proposes canonical `Valdkonnad` from where a lawyer filed a page in OneNote.
`inventory` and `plan` are read-only and are the right way to keep the numbers
current. **`apply` awaits a human review that has not happened** — the first
real-data plan exists (71 relations, 4 of 24 filing locations exact-matched) and
nobody has read it. Mappings enter production only through `REVIEWED_ALIAS_RULES`
in `app/legacy_import/onenote_policy_areas.py`, which is a code change and
therefore reviewed; there is deliberately no admin table, because an unreviewed
row in a database is exactly the guess the module exists to prevent. The apply is
additive — it never removes an area, never creates one, never creates a `Tag`,
never rewrites a captured section — so a second run is a genuine no-op.

**`resolve_archive_recipients`** — read-only unless `--apply`, which needs `--expect-plan-sha256` (the digest the read-only run printed, ADR 0184); also `--mappings
PATH` (a reviewed alias file, TOML or JSON) and `--show N` (default 25, `0` for
all). It attaches historical opinion recipients that improved reference data can
now resolve exactly. Idempotent: a Submission that already carries the
organisation is counted `juba seotud` and skipped before resolution is even
attempted. It never creates an `Organisation`, never creates a `Submission` and
never rewrites `recipient_raw`.

**On this instance it has nothing to do, and will have nothing to do for a
while.** It walks `OpinionSubmissionImport` rows, and no canonical opinion
Submission has been filed here — that operation is blocked by two independent
gates (see below). Run it without `--apply` if you like; the unresolved-value
list is the work list for reviewed aliases, ordered most-blocking first. Note
that `--mappings` is the one input in this whole family with **no digest gate**:
whatever file you point it at is what it believes. Keep it under review the way
you would keep a migration under review.

### What must not be run here, and why

- **`check_era_contracts` without `--check`.** It regenerates a Markdown file
  under the container's `/app`. Always `--check` here.
- **Everything already in *What must not happen here* below**, which applies here
  unchanged — no `down -v`, no prunes, no test suite through this
  stack, no real data leaving this host.

## Deploying a release

Deploy a **commit**, never a branch. `git pull` deploys whatever `main` has
become since somebody decided to deploy, and on a repository several people and
several agents push to, that is routinely not the thing that was reviewed. The
difference is invisible until something unreviewed is serving members' material.

So the target is a full 40-character SHA, and the preflight refuses an
abbreviation — two commits can share a prefix and the resolution is silent.

A release is two halves in two places, and the boundary between them is a
contract rather than a preference:

| | Where | What happens |
| --- | --- | --- |
| **A** | off the host — GitHub Actions | the image is built for that one commit, saved, digested, and published as a release artifact |
| **B** | on the Unraid host | the artifact is verified, loaded, and the already-built image is deployed |

**The Unraid host never builds the production image.** Not `docker build`, not
`docker compose build`, not `up --build`. Its writable Docker storage sits
behind a USB-attached parity disk, an on-host build is slow enough that BuildKit
has died in the middle of one, and the machine serving the Chamber's real data
is the wrong place to find out how a half-finished build fails. The host's only
image operations are `docker load` and `docker compose up`. `compose.yml` still
carries a `build:` stanza — CI resolves and checks it — which is exactly why
every command below that could build says `--no-build`: the command, not the
operator's memory, is what keeps the contract.

### A. Build the release image — off the host

`.github/workflows/release-image.yml` is the build. It takes two commits — the
full 40-character one to build, and the full 40-character one production runs
now — checks out exactly the first, refuses a dirty tree, refuses a commit that
is not one of main's own revisions (on main's first-parent history: the merge
commit, never the pull request's head) or that CI has not passed on in every
job (ENG-015) — main's own `ci.yml` run, or, while that is absent or still running
and never over one that finished red, the merged pull request's run when the
tree it recorded as tested is exactly this commit's tree — refuses a payload the
Chamber's lawyers will notice that has no entry in
`docs/release-notes/uuendused.toml` (see `docs/release-notes/README.md` for the
rule and the waiver), builds `linux/amd64` with `GIT_SHA` baked in, asks the
image which commit it is and refuses one that answers wrongly, proves the
application imports inside it, and saves it.

`ci.yml` no longer runs on a push to main. It runs on pull requests and on
manual dispatch; when a pull request lands, `main-proof.yml` checks that the
pull request's green run tested exactly the merge commit's tree, and only when
it cannot prove that does it dispatch `ci.yml` on main. So "main's own run" is
usually absent, and the pull-request proof is the ordinary path, not a fallback
anybody has to arrange.

Run it from the Actions tab, or:

```bash
gh workflow run release-image.yml -f sha=<full-40-char-sha> -f previous_sha=<the full commit production runs now>
```

`previous_sha` is the revision in the footer of the running instance, or
`cat /app/GIT_SHA` in the running `web` container. Both commits are recorded in
the manifest, with the release-note verdict beside them.

The artifact it uploads is named `release-image-<sha12>` and holds three files,
where `<sha12>` is the first twelve characters of the commit:

| File | What it is |
| --- | --- |
| `juristid-main-web-<sha12>.tar.gz` | the image, `docker save`d and gzipped, tagged `juristid-main-web:<sha12>` |
| `juristid-main-web-<sha12>.tar.gz.sha256` | the archive's SHA-256, in `sha256sum -c` format |
| `release-manifest-<sha12>.txt` | revision, image tag, image id, platform, build stamp, archive size and SHA-256, builder |

That is the whole artifact contract. There is no second format, no `latest`, and
no image built anywhere else that counts as a release. Download the artifact
from the workflow run and transfer all three files to the host — the path they
land in is the operator's; step 5 names it as `$RELEASE_DIR`.

### B. Deploy the release — on the Unraid host

Everything from here runs on the host, in **one shell**, in this order, and from
the checkout — every path below is relative to it, and the shell never leaves
it (step 5 reads the release files through a variable instead):

```bash
cd /mnt/user/appdata/juristid-main/repo
```

How to get that shell — which address, how to prove the host that answered is
this one, and why the steps below are typed or run from a file rather than piped
into `ssh` — is [`OPERATOR.md`](OPERATOR.md). Read it once before the first
release you run; the one shell this section depends on is the subject of one of
its rules.

### 1. Write down what is running now

```bash
curl -s https://juristid.orgusaar.ee/healthz
```

The `revision` this returns is the rollback target, and it is the one fact that
becomes unavailable the moment the deployment goes wrong. Read it before, not
after.

### 2. Preflight

Read-only. It changes nothing, moves nothing, and prints the commands to run.

```bash
scripts/deploy/juristid-deploy-preflight.sh --repo /mnt/user/appdata/juristid-main/repo --target <full-40-char-sha> --compose-file deploy/unraid-main/compose.yml --env-file /mnt/user/appdata/juristid-main/config/juristid.env --data-root /mnt/user/appdata/juristid-main --backup-root /mnt/user/backups/juristid-main
```

It verifies that the commit exists, that it is ahead of what is running, that
the checkout is clean, that the Compose file resolves with no host port and a
read-only corpus, that the environment file exists and is mode 600, that
there is room to write a backup, and that the nightly cycle is not running
(ADR 0229 §5: the release itself must then hold the cycle lock to its end).

**If it says the checkout is dirty, stop.** Somebody changed something on the
server, and finding out what matters more than this release. Do not
`git reset --hard`, do not `git clean`, do not check out over it: whatever those
changes are, deleting them destroys the only record that they existed. Nothing
in a deployment is urgent enough to be worth that.

### 3. Move the checkout to the reviewed commit

```bash
git -C /mnt/user/appdata/juristid-main/repo checkout --detach <full-40-char-sha>
```

Detached on purpose. The deployment is at a commit, not on a branch that can
move underneath it.

The checkout is no longer where the application code comes from — that is
inside the loaded image. What the checkout supplies is `compose.yml` and the
scripts under `scripts/deploy/` at the reviewed revision, so that the Compose
file the stack is started from and the backup script that runs before the
migration are the ones that commit was reviewed with.

### 4. Name the release

Two variables, exported once, before the first command that resolves the
release image. Everything after this point — the identity check, the migration
plan, the migration, the replacement — reads them, and that is the point: one
shell, one identity, no step that can quietly resolve a different image.

```bash
export JURISTID_GIT_SHA=<full-40-char-sha>
```

```bash
export JURISTID_IMAGE_TAG=${JURISTID_GIT_SHA:0:12}
```

The SHA is what the image was built from and what it reports as its revision.
The tag names the image `docker load` puts on the host in the next step, so the
previous release stays on the host under its own name and a rollback is a tag
rather than a rebuild.

`juristid-main-web:local` is the fallback tag Compose uses when
`JURISTID_IMAGE_TAG` is unset, and it is deliberately the one tag that gets
overwritten. A `migrate` that runs against `:local` is a schema change made by
whatever was last hand-built on this host, which is not the thing that was
reviewed. Exporting both variables first is what stops that. And on this host
it stops one more thing: a `run --rm web` whose tag resolves to an image that
does not exist would make Compose build one, here, from the `build:` stanza.

### 5. Verify and load the release image

The three files from part A are in the directory they were transferred to. The
`.sha256` names the archive without a directory, so the check runs from there —
the one step that leaves the checkout, and the step after it goes back:

```bash
RELEASE_DIR=<the directory the three files were transferred to>
```

```bash
cd "$RELEASE_DIR"
```

Check the digest **before** loading — the `.sha256` was written beside the
archive by the job that built it, and it is the only thing that proves the
bytes the host is about to load are the bytes that job produced:

```bash
sha256sum -c juristid-main-web-${JURISTID_IMAGE_TAG}.tar.gz.sha256
```

It must print `OK`. Compare the digest with the `archive_sha256` line of
`release-manifest-${JURISTID_IMAGE_TAG}.txt` as well, and the manifest's
`revision` line with `$JURISTID_GIT_SHA`. Anything else — a mismatch, a missing
file, a manifest for a different commit — means the transfer is not the
release, and nothing is loaded.

Then load it:

```bash
docker load < juristid-main-web-${JURISTID_IMAGE_TAG}.tar.gz
```

`docker load` prints the tag it restored, which must be
`juristid-main-web:${JURISTID_IMAGE_TAG}` — the same tag Compose resolves from
the variables exported in step 4. Then ask the image itself:

```bash
docker run --rm --entrypoint cat juristid-main-web:${JURISTID_IMAGE_TAG} /app/GIT_SHA
```

It must print the full `$JURISTID_GIT_SHA`. This is the line the preflight's
printed plan carries, and it is load-bearing: it is the last check before a
command that would *build* if the image were missing.

Back to the checkout, which every step from here assumes:

```bash
cd /mnt/user/appdata/juristid-main/repo
```

Loading writes no business data, mutates no database and does not replace the
running application — it only puts the candidate image on the host. Everything
that changes something still happens after the backup in step 8.

### 6. Read the migration plan — from the target image

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm web python manage.py migration_plan
```

`run --rm`, not `exec`. The distinction is the whole point of the step.

Application source is `COPY`ed into the image and this stack bind-mounts no
source into `/app` — only evidence, derivatives, the OneNote source and the
read-only corpus. So the container that `exec` would enter is still the
**previously deployed** image, and moving the checkout in step 3 changed nothing
inside it. Asked there, `migration_plan` reads the old release's migration graph
and can answer "No pending migrations." for a release that carries several,
which is the reassuring answer given at exactly the wrong moment.

`run --rm web` starts a one-off container from the image loaded in step 5 — the
target code — against the running database. That is the pair the question is
about: **new code, current schema.** It reports and never migrates.

It is also the first time the target code's system checks read this host's
environment file. If it stops with `SystemCheckError`, the release's `web` would
refuse to start as well (the checks run before gunicorn): fix the environment
file now, before the backup and before anything is replaced — never the check.
The usual ones: a secret below its floor (E016–E019), and
`DJANGO_BEHIND_TLS_PROXY=1` missing (E020) — add the line and run this step
again.

If everything is additive, the old web process keeps working against the new
schema while it is replaced — reading it and writing to it — which is what makes
the sequence below safe. A NOT NULL column without a database default is
flagged rather than called additive, because the old process's INSERT does not
name it.

If anything is not additive, this is not a rolling deployment. Decide first
whether the release now serving survives the new schema; if it does not, tell
the department, take the application down, migrate, and bring it back. Six users
and an announced ten minutes is better than a silent compatibility gamble.

### 7. Release-specific pre-migration audits

Most releases have none, and this step is then nothing. Some do, and the reason
they belong *here* rather than after the migration is that a target-image
one-off container can answer a question about the **current** database before
the schema moves — which is when a finding is still cheap to act on.

The same `run --rm web` shape as step 6, for the same reason: the audit has to
be the new release's audit, because an audit the old image does not have cannot
be run by entering the old image.

**A release that installs a new integrity constraint.** Where the target release
adds a database-level guarantee over relationships that already exist, run that
release's read-only integrity check against the still-unmigrated database
first — for example:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm web python manage.py check_evidence_integrity --skip-storage-scan
```

`--skip-storage-scan` keeps it to the relational question — "does any row point
at something it should not" — instead of walking the evidence store, which is a
maintenance window rather than a deployment step. The command reads; it does not
migrate and it writes nothing.

**If it reports relationship findings, stop.** No migration, no repair, no
"fix it and carry on". Rows that a new constraint would reject are a question
about which of the two records is right, and that is a human decision taken with
the register in front of you — not something a deployment decides at half past
eight. Nothing here repairs anything automatically, and nothing here should
grow that ability.

**Read the findings, not the exit status.** The command exits non-zero when it
found *anything*, and what it found decides what to do — three different
answers, and only the first two have a summary paragraph naming them:

| It reported | Which means | What to do |
| --- | --- | --- |
| `foreign-final-evidence`, `evidence-less-restricted`, `foreign-current-version` | a relationship is wrong; the bytes are intact and point somewhere they may not | **Stop.** A human decision about the record of what Koda sent. No automatic repair, and **no restore** — a backup holds the same relationship. |
| `missing-object`, `size-mismatch`, `sha-mismatch`, `unreadable-object` | evidence is not intact | **Stop.** A restore, by [`RECOVERY.md`](RECOVERY.md). Never edit rows to match what the store now holds: a row corrected to fit missing bytes turns a detected loss into an undetectable one. |
| anything else — `version-number-gap`, `stuck-processing` | neither of the above, and neither summary line is printed | **Stop and find out what it is.** A version number gap means something reached the table outside the application; a stuck extraction is a worker question. Neither is caused by this release and neither is answered by continuing past it. |

A run that did not finish — the command missing from the image, the container
failing to start, the database unreachable, a traceback instead of a report —
is **not a pass**. It is an audit that did not happen, and the release waits
until it has.

Whether a given release needs this step is a property of that release, and the
release note says so. Do not make it unconditional: a check for a constraint the
target release does not contain is a command that either does not exist in the
image or answers a question nobody asked.

**Today that release exists.** Main carries `submissions/0005` and `0006`, the
two migrations that install exactly this kind of guarantee over relationships
already in the database. A production instance that has not yet crossed them
owes the audit above before it does — once, on the release that installs them.
It is named here rather than left to a release note because the condition is a
fact about the database in front of you: `migration_plan` from step 6 lists
them as pending, and that listing is what makes this step apply.

**RUN INVARIANT PREFLIGHT BEFORE MIGRATING** — on the release that carries
`workflow/0009_next_action_values_are_checked`. That migration installs five
`CHECK` constraints on `workflow_nextaction` (its `kind`, `date_semantics`,
`date_precision` and `status` vocabularies, and «no date means `EXACT`»), and
`migration_plan` lists it as consequential (`AddConstraint`). A row already
breaking one of them makes `migrate` fail half way through step 9. So ask first,
from the target image, against the still-unmigrated database:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm web python manage.py check_domain_invariants
```

It reads and never writes: no repair, no audit row, and the output is primary
keys and offending values only — never a title or a name. Exit 0 prints
«No invariant violations found.» and the release proceeds. Exit 1 lists what it
found under a kind name, and **the kind decides, not the exit status**:

| It reported | Which means | What to do |
| --- | --- | --- |
| `next-action-kind`, `next-action-date-semantics`, `next-action-precision`, `next-action-status`, `next-action-undated-period` | `workflow/0009` would fail on these rows | **Stop. Do not migrate.** Which value a step was meant to carry is a decision for somebody who knows the work; nothing here repairs it, and nothing should. |
| `engagement-deadline-before-round`, `submission-sent-in-future`, `engagement-in-future`, `external-position-in-future`, `website-overview-published-in-future`, `closed-matter-open-next-action`, `closed-matter-planned-website-overview`, `closed-matter-open-feedback-wait` | a row breaks a rule the services now refuse to write; no constraint guards it | These do **not** block the migration. Record the identifiers for review and carry on. Imported archive rows are reported, never rewritten. |

A preflight that did not finish — the command missing from the image, a
traceback instead of a report — is **not a pass**, exactly as for the evidence
check above.

### 8. Back up

First the **recovery fingerprint** of the running system, so step 10 can prove
the release changed the canonical state the way the plan said and no other
way. `exec`, into the image now serving: this is a statement about the state
before the release, taken by the code that wrote it. The `web` container does
not mount the backup root, so the fingerprint goes to stdout and this shell
writes the host file — never `--out` with a host path (RECOVERY.md,
*Fingerprinting the live system*):

```bash
FP=/mnt/user/backups/juristid-main/fingerprints/fp-before-release-${JURISTID_IMAGE_TAG}.json
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py recovery_fingerprint --skip-evidence-bytes > "$FP"
```

```bash
test -s "$FP" && grep -q '"fingerprint_version"' "$FP" && echo "fingerprint OK: $FP"
```

No `OK` — or a non-zero exit from the `exec` — is a stop: move the file aside
and find out why before anything changes. The fingerprint is read-only, which
is why it can sit ahead of the backup without weakening the rule below.

Then the backup — always, and immediately before the migration rather than
that morning:

```bash
scripts/deploy/juristid-backup.sh --project juristid-main --compose-file deploy/unraid-main/compose.yml --data-root /mnt/user/appdata/juristid-main --backup-root /mnt/user/backups/juristid-main
```

This is the copy a failed migration is rolled back to. Everything written
between it and the failure is lost in that rollback, which is why it is taken
now — after the image is loaded and the plan is read, immediately before the
first command that changes the database — and not earlier. Loading an image is
not a schema change, and the backup's job is to be the last thing before one.

### 9. Migrate, then replace

Still the same shell, so still the same two variables, so still the same image
that step 6 read the plan from.

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml run --rm web python manage.py migrate
```

**Once the database roles are split** (`config/juristid-migrate.env` exists;
[`DATABASE-ROLE-CUTOVER.md`](DATABASE-ROLE-CUTOVER.md)) `web` can no longer
migrate («must be owner»), and the preflight prints these two lines instead:
the migration as the migrator, then the runtime's grants re-asserted so a table
the release added is reachable before `up` starts anything on it: `run --rm
migrate python manage.py migrate`, then `run --rm migrate python manage.py
database_roles --apply-runtime-grants` (copy them from the preflight's printed
plan, which is `scripts/deploy/lib.sh` `deployment_plan`).

Before replacing anything, ask Compose what the replacement would do. Read-only:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --dry-run
```

**If the dry run would recreate `juristid-main-db` or `juristid-main-tunnel`,
do not run the unqualified command below.** A code release must not move
either. From 26.09.2026 (ENG-071 changed every service's logging settings)
until the 20.11.2026 maintenance their running containers did not match
`compose.yml`, and releases replaced only the application services with the
second form below. That maintenance recreated `db` and `tunnel` from the
merged pins (#594); afterwards the dry run recreated nothing, and r81's gates
recorded their configuration hashes equal to the running ones. Drift is a host
fact this repository cannot see, so the dry run stays on every release: a
rollback to r80 or earlier checks out the pre-#594 pins and brings it back, and
any future change to `db` or `tunnel` in `compose.yml` does the same. Apply
such a change only as a separately announced maintenance step, when the owner
decides to.

If the dry run recreates only application services:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build
```

If it would recreate `db` or `tunnel`, name the services that run the release
image instead — every one of them, read off `compose.yml` (today `web`,
`intake-parser`, `batch-parser`, `intake-reader` and `worker`), so none is left on the
old image:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps web intake-parser batch-parser intake-reader worker
```

`--no-build` is not decoration. `compose.yml` has a `build:` stanza, and a plain
`up -d` that found the tag missing — a typo in the export, a load that did not
happen — would build the image on this host, silently, from whatever the
checkout holds. With `--no-build` the same mistake is an error naming the
missing image, which is the honest outcome. Unqualified when the dry run allows
it: `web`, `intake-reader` and `worker` all run the
release image and all move together, and a fourth application service added later moves with them
without anybody editing a list.

**Once, at the release that brings ADR 0284:** the three containers `worker`
replaces are no longer in `compose.yml`, so Compose neither stops nor replaces
them, and they would go on running the previous release beside it. Remove them
before the line above; nothing is stored in them:

```bash
docker rm -f juristid-main-searchindex juristid-main-intake-sweeper juristid-main-notifications
```

Going back over that release is the reverse: check out the previous release's
`compose.yml` first, `docker rm -f juristid-main-worker`, then start its services.
The previous image has no `worker` in it, so the new file with the old tag does
not work.

**The one exception is AI access.** `mcp`, the read-only MCP server ChatGPT
reaches (docs/adr/0185), runs the release image too, but it is behind the `mcp`
profile, so neither form above touches it: a running `mcp` stays on the
previous image. The preflight looks for you (MCPSEC-13): where
`juristid-main-mcp` is running, the plan it prints carries the `mcp` line below
and then a `test …` line that must print `mcp and web run
juristid-main-web:<tag>`; where it is stopped, the plan says to leave it
stopped. To look yourself:

```bash
docker ps -a --filter label=com.docker.compose.project=juristid-main --filter 'name=^juristid-main-mcp$' --format '{{.Names}} {{.Image}} {{.Status}}'
```

If it is not listed, or listed as `Exited`, **do not run it**: naming a profiled
service starts it, and AI access that somebody stopped stays stopped until
somebody decides otherwise ([`docs/mcp/OPERATIONS.md`](../../docs/mcp/OPERATIONS.md)).
`mcp-tunnel` is never part of a code release: it runs a pinned upstream image,
like `tunnel`, and a release has no reason to move it. The first release that
carries AI access has its own steps in
[`docs/mcp/RELEASE-NOTES-FOR-OPERATORS.md`](../../docs/mcp/RELEASE-NOTES-FOR-OPERATORS.md).

If `juristid-main-mcp` is listed as running, replace it as well — in the same
shell, so it resolves the same exported tag:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp
```

Then prove the tunnel client can still find it. Docker answers DNS per network,
and `mcp-tunnel` resolves `mcp` on `mcp_edge` alone; `compose.yml` gives `mcp`
that alias explicitly, but check it after every recreate:

```bash
docker exec juristid-main-mcp-tunnel nslookup mcp
```

It must print an address; NXDOMAIN means `mcp` lacks the alias on `mcp_edge`
(recreate it from the current `compose.yml`). Then the tunnel client's
`/readyz` — the readiness command under *Health* in
[`docs/mcp/OPERATIONS.md`](../../docs/mcp/OPERATIONS.md) — must say `ready`.
If it does not, restart the tunnel client — it probes `mcp` only at its
own start-up and, on failure, logs `startup catalog failed; control-plane
polling disabled` and never retries (2026-10-25). After a reboot its
entrypoint waits for `mcp` first, so this restart is for a recreate, not a
reboot:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml restart mcp-tunnel
```

[`docs/mcp/OPERATIONS.md`](../../docs/mcp/OPERATIONS.md), *After recreating
`mcp`*, has the detail.

**The MCP write gateway follows the same rule** (docs/adr/0189). `mcp-writer`
runs the release image behind the `mcp` profile; the preflight reads
`juristid-main-mcp-writer` too, and where it is running the plan carries this
line and a `test …` line that must print `mcp-writer runs
juristid-main-web:<tag>`:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d --no-build --no-deps mcp-writer
```

Where it is stopped or absent, **do not run it**: a stopped `mcp-writer` is AI
writes switched off, and only the activation steps in
[`docs/mcp/OPERATIONS.md`](../../docs/mcp/OPERATIONS.md) ("Phase 2") start it.
A release whose migrations add a table the write operations need re-runs
`mcp_writer_db_role --apply` from `web` before replacing `mcp-writer` (its
startup check, juristid.E050, names a table it cannot write).

Migrations are a deliberate step, never container start-up work: on boot they
would run on every restart, including the restart that happens at three in the
morning because the host rebooted.

### 10. Post-flight

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py deployment_readiness
```

**If the release manifest says `search_rebuild_required: YES`,** run it with
`--search-phase=pre-rebuild` here instead. The new code reads only rows built
under its own `INDEX_VERSION`, so until step 11 rebuilds the index the check
finds every row stale — which is expected at this moment and reported as a
warning in this phase. Step 11 then ends with the plain command above, which
fails on exactly that state: a skipped rebuild cannot end the deployment green
(ENG-142). A release whose manifest says `NO` runs the plain command here, as
always, and it fails if search is stale for any other reason.

`exec`, and here that is the correct word. Steps 6, 7 and 9 asked questions
about code that was not running yet, so they had to start a container from the
target image. This one asks about the process that is now serving, so it enters
it. The rule is not "`run` is safe and `exec` is not" — it is that the command
must be aimed at whichever image the question is about.

Fails closed on an unapplied migration, a migration the database has that this
build does not, a missing or wrongly-mounted storage root, a PostgreSQL major
that is too old, or a build that cannot say which commit it came from. It reads
and reports; it never migrates.

It also prints the authenticator this process resolved, and that line is worth
reading rather than scrolling past. `AUTH_MODE` lives in the host's environment
file, which is deliberately outside Git, so nothing in this repository can tell
you what it says — only the running process can, and this is where it does.
**Confirm it is the mode this deployment is supposed to be running** (`shared_gate`
today; `cloudflare_access` after the Access application exists). A real-data
process with no authenticator would already have been refused at step 9 by
`juristid.E006`, so what this catches is the subtler case: a mode that starts
cleanly and is not the one anybody intended.

Then confirm the running revision is the one that was deployed:

```bash
curl -s https://juristid.orgusaar.ee/healthz
```

`revision` should be `$JURISTID_GIT_SHA` — the exact one, compared in full, not
the twelve characters the image tag happens to share with it. The footer's build
time is the `build_stamp` from the release manifest and moves with the image on
its own, so a revision that changed beside a build time that did not is a
replacement that did not actually happen.

Then compare with the fingerprint from step 8. `/tmp` in the new `web`
container is empty, and the container cannot see the backup root, so the file
goes in on stdin first:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web sh -c 'cat > /tmp/fp-before.json' < "$FP"
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py recovery_fingerprint --skip-evidence-bytes --compare /tmp/fp-before.json
```

The last line and the exit status are the verdict. **A release with no
migration must exit 0** («Canonical state matches the earlier fingerprint»);
anything else is a stop — the canonical state moved during a code-only release
— and nothing is rolled back on reflex: follow [`RECOVERY.md`](RECOVERY.md).
A release that migrated exits non-zero by design, because `migration_leaves`
now names the new leaves: read the differences and check that they are exactly
the migrations step 6 listed, and canonical counts only where a migration in
that plan writes rows or adds a model (a new model appears as a new count). Anything outside the plan is a stop. The line that says
the fingerprints «were taken by different builds» is expected on every release.

**The expected differences are derived, never hand-written.** A release kit's
`FP_EXPECTED_LINES` comes from `tools/release_fingerprint.py` (r89, 23.11.2026,
stopped after a correct swap because a hand-written list left out the new
model's `None -> 0`). `$TARGET` is the full sha the release image is built from
(the image's revision) and `$PREVIOUS` the full sha production runs; the helper
and every file it reads come from `$TARGET` itself:

```bash
set -euo pipefail
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
git show "$TARGET:tools/release_fingerprint.py" > "$tmp" || exit 1
rc=0
FP_EXPECTED_LINES="$(uv run --no-sync python -I "$tmp" --repo "$(git rev-parse --show-toplevel)" \
  --ref "$TARGET" --previous-release "$PREVIOUS")" || rc=$?
if [ "$rc" -eq 3 ]; then echo "REFUSED: review this release's expected lines by hand"; exit 3; fi
if [ "$rc" -ne 0 ]; then echo "the helper failed (exit $rc)"; exit "$rc"; fi
FP_HELPER_BLOB="$(git rev-parse "$TARGET:tools/release_fingerprint.py")" || exit 1
```

Run it with the project's own Python 3.13 (`uv run python -I …`, or the release
image's `python`): it uses 3.10+ syntax. Record `FP_HELPER_BLOB` in the kit
beside the lines. The kit's d1 already
refuses an image whose revision is not `$TARGET`
(`scripts/deploy/juristid-verify-release-artifact.sh --revision "$TARGET"`), so
the lines and the image come from the same commit.

For a release with no migration it prints nothing (the fingerprint must be
identical). For a release with one migration it prints the two leaf lines and
`canonical_counts.<app>.<Model>: None -> 0` for each model that migration
creates, and nothing else. It refuses — exit 3, `REFUSED: …`, before anything
is deployed — a release it cannot vouch for: more than one migration, a
migration that is not its app's new leaf or does not depend on production's
leaf, a changed migration or `migrations/__init__.py`, a release that moves the
models the fingerprint does not count, anything in the file but plain
`makemigrations` output (module-level code, a decorator or class keyword,
`replaces`, `run_before`, `initial`, `atomic`, an import outside its short
allowlist, an operation argument that is not inert data: calls only of listed field (keyword arguments only), index and constraint classes, references only to listed constants, never `RawSQL`, `Func` or a `template`, `function` or `sql` keyword), any operation outside
its schema-only list (they keep row counts as they were; a default or a type change may still rewrite values in place, which no fingerprint sees), a proxy or unmanaged model, a model the fingerprint does
not count, a release that changes `uv.lock`, `pyproject.toml`, `config/`, the
`Dockerfile`, `.dockerignore`, any `.gitattributes` or an `app/*/apps.py` (each can
bring migrations from elsewhere, or make the file Django imports differ from the
blob the helper read), a migration that is not a regular `100644` file or that a
checkout attribute other than `text`/`eol=lf` would rewrite, a release with a migration that changes `app/core/ids.py`
(a migration may call it), two paths under `app/` that differ only in case, and a
helper that is not `$TARGET`'s own copy. Such a release needs
its expected lines reviewed by hand, line by line. The verdict itself is
unchanged: an exact comparison.

**Then prove the image loads that file, before `migrate`.** The lines above vouch
for the migration *file* in git; application code could still move where Django
loads an app's migrations from at runtime. So d1, with the release image and the
web service's own environment, runs the same pinned copy of the helper inside the
release image (a self-contained step: its own temporary file and `trap`):

```bash
set -euo pipefail
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
M="$(printf '%s\n' "$FP_EXPECTED_LINES" | sed -n 's/^migration_leaves: newly present: //p')"
set -- --check-loaded --root /app
if [ -n "$M" ]; then
  sha="$(git cat-file blob "$TARGET:app/${M%%.*}/migrations/${M#*.}.py" | sha256sum | cut -d' ' -f1)"
  set -- "$@" --migration "$M" --sha256 "$sha"
fi
git show "$TARGET:tools/release_fingerprint.py" > "$tmp" || exit 1   # the same pinned copy
chmod 644 "$tmp"
docker run --rm --env-file "$WEB_ENV_FILE" -v "$tmp:/tmp/release_fingerprint.py:ro" \
  --entrypoint python "juristid-main-web:$TAG" \
  -I /tmp/release_fingerprint.py "$@" < /dev/null || exit 1
```

Before it looks, it imports what `manage.py migrate` imports first — Django's set-up, the
system checks with the URLconf, every app's `management` package.

It refuses (exit 3) unless `MIGRATION_MODULES` is empty after Django starts, every
project app's migrations load from its own `app/<app>/migrations/`, and — for a
release with a migration — that migration is its app's only leaf and its bytes have
the blob's sha256. Neither half vouches for deliberately hostile application code,
which could run SQL at start-up with no migration at all; release code is reviewed
and tested as code.

Anything beyond this is release-specific and the release note names it. A
release that changes how something is indexed, projected or derived may need a
rebuild afterwards; a release that changes none of those needs nothing here.
Run what that release asks for, against the running new image — so `exec`, like
the readiness check above. Step 11 is the one this repository currently owes.

### 11. The search index contract, when the release changes it

Conditional, like step 7, and conditional on the same kind of fact: a release
that leaves `app.search.models.INDEX_VERSION` alone needs nothing here. **The
release manifest says which it is** — `index_version: OLD -> NEW` and
`search_rebuild_required: YES/NO`, derived from the two commits by
`scripts/ci/index_version_change.py` — so the condition is read, not remembered.

**Why a release can need it at all.** Every `SearchDocument` records the
contract it was built under, and the query chokepoint reads only rows carrying
the current one (`app.search.services.visible_documents`). So a release that
changes `INDEX_VERSION` makes every existing row ineligible the moment it starts
serving — deliberately, and before any rebuild. A row indexed under the old
contract can hold text the new contract would not put in it, and no predicate
can take words back out of a stored vector, so the only safe answer is to stop
reading the row. Search then returns too little and the reader can tell, rather
than returning something they should not see and cannot.

**Why nothing does it for you.** The `searchindex` helper is running by now — step 9's
replacement started `worker` with the other application services, and it needs no separate
command. But what it consumes is `SearchRebuildDebt`, and every row in that
table is recorded by a *vocabulary edit*: an Organisation renamed, an alias
changed, a Tag or a PolicyArea renamed, a person's display name changed
(`app/search/freshness.py`, ADR 0041). Nothing writes a row meaning "the
contract changed at deploy", and the table arrives from its own migration empty.

So the worker is healthy, `check_search_freshness` is green, and the whole
corpus is unreadable — all three at once, and truthfully. **A green
`searchindex` says nobody has renamed anything. It does not say the corpus was
rebuilt.** The two questions are answered by two different commands, and this is
the one that answers the second:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py rebuild_search_index
```

`exec`, like the readiness check: by now the running image *is* the target
image. The rebuild fills a new generation beside the one in use, so readers keep
the previous complete index for its whole run and a failure leaves that index in
place — which is why it is safe here and safe to run again. It is safe beside
the worker too: only one rebuild runs at a time, and a second one refuses.

It also clears the `SearchRebuildDebt` rows that existed when it started
(ENG-085), so `check_search_freshness` goes green with the index rather than
staying red until the worker rebuilds everything a second time.

Then prove it, rather than assuming it — `--full`, because only the full pass
recomputes every row's text; the default samples each kind:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py check_search_integrity --full
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py deployment_readiness
```

The second is the **final** post-flight, without `--search-phase`: it fails if
any search row is still on an older index version.

**Any finding stops the release.** Rows left on an older index version means the
rebuild did not take and the corpus is still unreadable; a completeness finding
means a canonical record is not projected; a null vector is a row that exists
and can never match; a row claiming a Matter its own source does not belong to
is a projection that disagrees with the register. None of those is repaired
here, and none of them is a reason to declare the release done. `check_search_integrity`
reads and reports; `rebuild_search_index` is the repair, and it is the only one.

Last, the other question — is anything *owed* that has not been done:

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py check_search_freshness
```

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml ps
```

Nothing should be owed, and `ps` should show `juristid-main-worker`
running beside the others (and, where AI access is on, `ps mcp mcp-tunnel
mcp-writer` — named, because they are behind a profile — shows those healthy as
well; `mcp-writer` only where AI writes are on).
From here on the worker keeps the index fresh on
its own, and this step is not part of an ordinary release again until something
changes `INDEX_VERSION` a second time.

**Whether this release is one is in its manifest.** The version has moved
several times (`AUTH003.1`, `OPSUM.1`, `TEEMA.1`, `DOKUMENT.1` with ADR 0113, `SONAVORM.1` with ADR 0117, and `SONAVORM.2` when overviews, important dates and work victories became searchable, F-008);
any release whose range crosses a move owes this step once, and the manifest's
`search_rebuild_required` line says so without anybody having to know the
history.

It is named here rather than left to a release note for the same reason step 7
is: the condition is a fact about the deployment in front of you rather than a
claim this repository can make about it. Run the step. If the corpus was already
rebuilt under this contract, `rebuild_search_index` costs a few seconds and
`check_search_integrity --full` confirms it; if it was not, those few seconds are the
difference between a search that works and one that silently answers nothing.

Since ADR 0118 the rebuild builds a new generation beside the one in use, so
search keeps answering from the old index until the new one is complete, and
saves wait for at most one batch rather than the whole rebuild; the command's
last line says how long that was. Run it only after the previous release has
stopped serving — a save served by the old release after the swap would put
its row back where the new release does not read it. A second rebuild started
while one runs refuses; wait for the first. If `check_search_integrity` then
reports «Katkenud täisehitus» or «Vanad põlvkonnad», a rebuild was
interrupted: run `rebuild_search_index` again, which cleans up before it
builds.

### 12. The archive projection, when a release moves it

The opinion archive has its own projection and its own check, and
`opinion_archive_search verify` is already gate 4.5 of
[`docs/production-readiness.md`](../../docs/production-readiness.md). What
belongs here is what to do when it reports something after a release.

```bash
docker compose -p juristid-main -f deploy/unraid-main/compose.yml exec -T web python manage.py opinion_archive_search verify
```

A finding here is normally *stale derived state*: the release changed how a
letter is projected, and the rows still describe it the old way. The remedy is a
rebuild — and a rebuild is a controlled derived-state operation, not a step a
deployment performs on its own authority. **Ask for it explicitly, the way any
other data operation is asked for**, and run it only once that authorisation
exists. Nothing in a deployment may reach `opinion_archive_search rebuild` by
itself; a release that needs one has not finished until somebody has said so.

**If a rebuild has just run and `verify` reports the same findings, stop.** That
is no longer stale data. A rebuild recomputes every row from canonical rows, so
a finding that survives one means the builder and the check disagree about what
the row should say, and running the rebuild again cannot change either of their
minds. It is a defect in the release, it belongs in an issue with the finding
text, and the projection stays as it is until the code is fixed — the rows are
derived, the canonical archive is untouched, and there is nothing here to
restore.

### Rolling back

Code-only rollback is the same part-B sequence with the previous reviewed SHA.
Its image is still on the host under `juristid-main-web:<its sha12>` unless
somebody removed it, so step 5 is usually only the `docker run … /app/GIT_SHA`
check; if the tag is gone, re-download that commit's release artifact and load
it — never build it here. Rolling back *across* a migration is not the same
sequence, and it is not a command — [`RECOVERY.md`](RECOVERY.md) has the
decision tree.

### What a deployment must never do

A deployment carries code and schema migrations. It does **not** import the
register, promote the current register, apply an opinion archive, backfill
owners or run a historical cutover. Those write the Chamber's record, they each
have their own review gate, and none of them may happen because somebody
restarted a container. A test asserts that no service's start-up command can
reach one.

## Backup, restore, disaster recovery

All of it is in [`RECOVERY.md`](RECOVERY.md): what is canonical and what is
rebuildable, how a set is produced and verified, the restore order for a fresh
host, the rollback decision tree, and — stated plainly there — the fact that the
current backups are a local recovery copy rather than off-host disaster
recovery.

## AI access (MCP)

A colleague can ask Juristid from the Chamber's ChatGPT workspace through a
read-only MCP server (docs/adr/0185). It is two services behind the `mcp`
profile — `mcp`, which runs the release image with its own environment file
and read-only database transactions, and `mcp-tunnel`, OpenAI's Secure MCP
Tunnel client — plus OAuth routes on `web` that are off until `MCP_ENABLED=1`.
Neither service publishes a port, mounts a volume or reads `juristid.env`, and
neither starts unless it is named.

AI *writes* (docs/adr/0189) add a third service behind the same profile,
`mcp-writer`: the write gateway that executes a change only after the person
approved it on Juristid's own page with their own authenticator. It has its
own environment file (`juristid-mcp-writer.env`) and its own least-privilege
database role (`juristid_mcp_writer`), sits on `internal` and the internal-only
`mcp_write` network (never `mcp_edge`, so the tunnel client cannot reach it),
listens only on its fixed `mcp_write` address (set in `compose.yml`, so its
`internal` neighbours cannot connect either), and publishes no port. `docker compose -p juristid-main -f
deploy/unraid-main/compose.yml stop mcp-writer` switches every AI write off
while reading goes on.

Everything about it is in [`docs/mcp/OPERATIONS.md`](../../docs/mcp/OPERATIONS.md):
first-time enablement, granting and revoking a person, health checks, and how
to switch AI access off in one command without touching the rest of Juristid.
What a release has to do about it is in step 9 above.

## What must not happen here

- **No `docker compose down -v`.** The `-v` removes volumes, and the evidence
  tree is the one thing in this system that cannot be regenerated.
- **No `docker system prune`, no `docker volume prune`, no host reboot as a
  troubleshooting step.** This host runs other people's services.
- **Nothing that stops or removes an unrelated container.**
- **No `git clean`** in the checkout.
- **No image build.** Not `docker build`, not `docker compose build`, not
  `up --build`. The release image comes from `release-image.yml`, verified and
  `docker load`ed; see **Deploying a release**.
- **No weakening of the safety checks** to get a process to start. If
  `manage.py check` refuses, the configuration is wrong, not the check.
- **No real data leaving this host.** Not into Git, not into CI, not into a PR
  comment, not into a screenshot, not into a log uploaded anywhere. The
  repository is public.
- **No test suite through this Compose project.** See below — this one has
  already happened.

### Never run the application test suite through this stack

Not `docker compose -p juristid-main run … pytest`, not `docker exec
juristid-main-web pytest`, not a one-off container attached to
`juristid-main-internal`. Tests belong in CI, in a development checkout, or in a
Compose project created for testing.

**This is not advice; it happened.** On 2026-08-24 a pytest run in a container
derived from this stack's image wrote 63 synthetic test files into
`/mnt/user/appdata/juristid-main/evidence`. Three things combined:

1. the image sets `DJANGO_SETTINGS_MODULE=config.settings`, and pytest-django
   reads the environment *before* `pyproject.toml` — so production settings won;
2. `docker compose run` inherits the service's environment and volumes, so
   `EVIDENCE_ROOT=/app/evidence` still pointed at the real evidence bind mount;
3. Django's test runner created and dropped its own `test_juristid` database, so
   the rows vanished and the bytes did not.

The consequence was 1,473 bytes of harmless fixtures and an integrity report
that has exited non-zero ever since. The same path was open to a larger file,
and the same misconfiguration decides which *database* a plain `manage.py`
command talks to — there the test runner would not have saved anything.

Three controls now make the mistake fail closed rather than write:

- `pyproject.toml` passes `--ds=config.test_settings`, the one form that beats
  an inherited `DJANGO_SETTINGS_MODULE`;
- `config/test_settings.py` refuses to finish importing when the environment has
  `REAL_DATA_ALLOWED` on, carries `JURISTID_RUNTIME`, or names a deployment's
  storage root — and both application services here set `JURISTID_RUNTIME`
  precisely so a test process started through them stops;
- `tests/conftest.py` gives every test its own temporary evidence, derivative
  and legacy-source directories, whether or not the test asks.

Any of the three alone would have prevented it. If a refusal ever gets in the
way, the environment is wrong, not the refusal.


## Cutover

The synthetic rehearsal this section names was removed on 2026-12-23; the
cutover below is kept as the record of how the name moved.

`juristid.orgusaar.ee` is the live hostname and stays the live hostname. The
synthetic rehearsal used it first; moving it means pointing the DNS record at
this stack's tunnel, not creating a second name.

```bash
# The rehearsal keeps running, on its own project, network and database.
# Its data is preserved. Only the public name moves.
cloudflared tunnel route dns juristid-main juristid.orgusaar.ee
docker compose -p juristid-main -f deploy/unraid-main/compose.yml up -d tunnel
```

## Before calling it live

From a new private window, in this order:

| | Check |
| --- | --- |
| A | an unauthenticated visitor sees no Juristid data at all |
| B | a wrong password is rejected |
| C | repeated failures are rate limited |
| D | the correct password opens the department Ülevaade |
| E | the dashboard is useful with no persona selected |
| F | selecting a persona changes `Minu töö` |
| G | changing persona changes the profile context |
| H | persona switching appears in the security audit |
| I | RESTRICTED material does not appear in the department scope |
| J | there is no direct origin bypass — no host port answers |
| K | signing out ends both the persona and the gate |
| L | historical data survives a container restart |
| M | a search for a term that certainly matches returns results |

A–L are covered by `tests/test_shared_gate.py` as logic. Doing them in a real
browser is what catches the difference between the logic and the deployment.

M is not covered by anything here, and cannot be: every test suite builds its
own index, so the one state this catches — a real corpus projected under a
contract the running code will not read — is unreachable from a test. Search a
Matter title you know exists. An empty result is what step 11 exists to prevent,
and it is the only symptom it has: nothing is red, nothing is logged, and every
container is healthy.
