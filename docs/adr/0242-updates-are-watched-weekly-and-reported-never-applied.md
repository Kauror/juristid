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
