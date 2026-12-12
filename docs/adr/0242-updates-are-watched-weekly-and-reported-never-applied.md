# 0242 — Updates are watched weekly and reported, never applied; the monitor sends one weekly report

Date: 2026-12-04 · Status: **Proposed** (owner's request of 4.12.2026: «a heartbeat that checks for new updates
for the core systems … the app has to give me a report if something fails, if there are updates»). No migration,
no production change. Nothing is switched on until the owner merges, deploys and sets
`MONITOR_UPDATE_WATCH_URL`.

Builds on 0196 (the host monitor and its alerts) and 0229 (the nightly cycle). Dependabot
(`.github/dependabot.yml`) and the pip-audit/Trivy gates in `ci.yml` stay as they are.

## 1. What was missing

Failures already reach the owner: `juristid-monitor.sh` sends a CRIT/WARN on the transition, through Unraid's
`notify` and its Telegram agent (docs/alerts.md). What nothing did:

* say that a **newer version exists** of what Juristid runs: Dependabot proposes uv and Actions bumps as pull
  requests, but nobody looked at the **images** (PostgreSQL, the Python and uv base images, cloudflared, the MCP
  tunnel client), and a security advisory surfaced only at the next FULL CI run of some unrelated change;
* give **one periodic summary**: the weekly digest named only sizes and set counts.

## 2. Decision

**Update watch — on GitHub, not on the host.** `.github/workflows/update-watch.yml` runs `tools/update_watch.py`
every Monday 02:30 UTC (and on demand). It compares:

| What | Against | Reported as |
|---|---|---|
| direct Python dependencies (every group) at their `uv.lock` version | the newest PyPI release | minor (incl. patch) or major |
| the locked runtime and development sets | pip-audit 2.9.0 (the `ci.yml` auditor) | security advisory |
| every `image@sha256` pin in the Dockerfile and Compose files | the registry's current digest of the same tag | rebuilt — how a PostgreSQL 18.x or Python 3.13.x release and Debian security rebuilds arrive |
| a pin whose tag is a version (`2026.11.1`, `v0.0.21`) | the registry's tags of the same shape | newer tag |

Why GitHub: the application containers have narrow egress by design, the runner has the network and the
repository, and it keeps working when the host is down. What leaves: package and image names already public in
this repository. No secret, no host detail, no register data.

**Where the result goes.** The run's summary, a 90-day artifact, and **one rolling issue** labelled
`update-watch`, titled `Update watch: N security, M updates (YYYY-MM-DD)`. The body is replaced every week; a
comment is added only when the findings change, so a new finding reaches the owner's GitHub notifications
(e-mail) and a quiet week does not. **An open advisory makes the run red**, so GitHub mails it the same
morning. A lookup that fails is listed under «Could not check», never hidden.

**The host reads only the verdict.** With `MONITOR_UPDATE_WATCH_URL` set (an unauthenticated GET of the public
issue list), the monitor's daily tier reports `updates` WARN when the watch lists an advisory, has not run for
more than 8 days, or cannot be read; once per transition, like every other key. Plain updates are not a failure.

**One weekly report.** The weekly `digest` (Monday 05:00 Tallinn, after the watch) now says, in one INFO
message: nights clean out of 7 and the others by date and verdict; the newest backup set's age, set count and
sizes; free space; the checks still WARN/CRIT; the update watch's counts; the host's Unraid and Docker versions.
Counts, dates and names only (docs/alerts.md, «What no message may carry»).

**The channel stays pluggable.** Every message still goes through `MONITOR_NOTIFY` (Unraid's `notify`, which
fans out to whatever agents are configured: Telegram today, e-mail if the owner adds the agent). Update findings
also arrive by GitHub e-mail. No account is created.

## 3. What this does not do

* **It never updates anything**: no lock bump, no pin change, no pull request, no image pull, no restart. A bump
  remains a reviewed change; an image change waits for a maintenance window (as #789).
* It does not check the host's Unraid or Docker Engine against upstream: Unraid's own update notification does
  that (an owner setting); the digest names the installed versions next to it.
* No Haldus page: the issue is the view. One can be added later if the owner wants it inside Juristid.
* No external dead-man's switch: `MONITOR_HEARTBEAT_URL` remains the owner's decision (docs/alerts.md).

## 4. To switch it on (owner)

1. Merge; the workflow runs on the next Monday, or start it once from Actions → Update watch.
2. On the host, at the next release: set `MONITOR_UPDATE_WATCH_URL` in `config/monitor.env` (the example line is
   in `deploy/unraid-main/cron/juristid-monitor.env.example`). The cron lines are unchanged.
3. Optional: Unraid → Settings → Notifications → turn on the OS/Docker update notice.

## Amendment, 10.12.2026: vendored browser files, and a failed lookup turns the run red (audit A-29)

**What was missing.** htmx is committed as `static/vendor/htmx.min.js` and runs in every browser, yet neither
Dependabot nor this watch looked at it. A lookup that failed was listed under «Could not check» but the run stayed
green, so an upstream that stopped answering read as «nothing new».

**Decision.**

* `tools/vendored.toml` records each vendored file: name, path, version, sha256, the npm package and upstream
  file, homepage and licence. htmx 2.0.4's recorded hash equalled the upstream `htmx.org@2.0.4/dist/htmx.min.js`
  (checked 10.12.2026); its licence is 0BSD. Bumped to 2.0.11 the same way: the npm tarball's sha512 matched the
  registry's integrity and its `dist/htmx.min.js` is the recorded hash (10.12.2026).
* Every week the watch checks that the committed file still has that hash (a mismatch is listed: the file was
  changed without its record) and asks the npm registry for releases up to the `latest` dist-tag. A newer
  release in the same major line is listed as a minor update, a newer major separately. A version only under
  another dist-tag (htmx 4.x is `next`) is not offered. The findings count in the issue title like any update,
  so the host monitor's title format is unchanged.
* Any check that could not run (PyPI, a registry, npm, an unreadable audit report, a hash mismatch) is still
  listed under «Could not check», is now also a workflow error annotation, and makes the run exit 2, so the run
  is red and GitHub mails it. An open advisory still exits 1.

**Not done here.** No version bump. Moving to a newer 2.x is a separate reviewed pull request that replaces the
file and its `tools/vendored.toml` entry together, with the browser and visual suites as the check.
