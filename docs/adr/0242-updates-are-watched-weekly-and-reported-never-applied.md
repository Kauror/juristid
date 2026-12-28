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

## Amendment, 12.12.2026: why the owner heard nothing, and what changes (daily, by name, held lines)

**What went wrong.** The owner (12.12.2026): «I haven't heard back from any of the workers who tell me when to
update, what to update.» The watch ran and the monitor read it, but:

1. **A fix in the locked line was hidden.** Each package was compared with PyPI's newest release only. Django
   5.2.20 (a security release of the 5.2 LTS, Dependabot #802 on 7.12) never appeared: the watch said «django
   5.2.19 → 6.1.4, major», a move the owner had already decided against (stay on 5.2 LTS, 5.12.2026).
2. **Plain updates were never a message.** They were one clause, «updates: 0 security, 3 available», inside the
   weekly digest's single line, with no names. A notice of what to update never reached Telegram.
3. **The Monday run came late.** GitHub started the 02:30 UTC schedule of 7.12 at 11:50 UTC, after the monitor's
   Monday 05:00 digest had read the previous week's issue.

**Decision.**

* **Three candidates per package** (`candidates`): the newest release in the locked line (same major.minor,
  reported as `patch`), the newest in the same major (`minor`) and the newest overall (`major`), each only when
  newer. Yanked releases are not offered.
* **Decisions are written down.** `tools/update_policy.toml` lists the lines the project stays on (today: Django
  on 5.2 until 6.2, both LTS). A release between them is listed under «Held by decision» with the reason and is
  not counted; a fix in the held line, and the next LTS, count as usual.
* **Daily, 02:30 UTC.** A comment is still added only when the findings change, so the issue is no louder; the
  monitor's «stopped» threshold becomes 3 days.
* **The issue carries two machine lines**, both HTML comments that render as nothing: `update-watch-summary` (one
  ASCII line of names and versions, at most 600 characters) and `update-watch-data` (the whole result as JSON,
  with `>` escaped, including an `inventory` of everything checked, current or not). The title is unchanged.
* **The monitor names what is new.** The daily tier sends one INFO `update_watch_new`, «the update watch of DATE:
  N security, M updates: django 5.2.19->5.2.20; …», once per change of the findings' fingerprint (state file
  `update-watch-announced`), through the same `notify` → Telegram channel. The weekly digest repeats the
  summary while anything is waiting: that is the reminder.

Still nothing updates itself. What leaves the runner and the host is unchanged: package and image names and
versions, already public in this repository.

## Amendment, 22.12.2026: the projects' own advisories, and every vendored file

**What was missing.** The version check of 22.12.2026 found two pypdf advisories and three extract-msg ones that
the watch had not reported: pip-audit's databases did not have them yet, while both projects had published them
on GitHub days before. And `static/vendor/html2canvas-pro.min.js` (docs/adr/0263) was not in `tools/vendored.toml`,
so nothing looked at it.

**Decision.**

* The watch also asks each locked package's own GitHub repository (the source link on PyPI) for its published
  advisories, direct dependency or not, and lists one whose range covers the locked version. One that pip-audit
  reported under any of its ids is not repeated. A range that cannot be read is decided by the fixed release.
  Where a range has no end, the fixed release ends it; a range with an end decides alone. A package whose project is not on GitHub is covered by pip-audit alone. What leaves is the public package name.
* `ci.yml`'s dependency gate is unchanged: it stays on pip-audit, so a pull request is not blocked by an advisory
  its author could not have seen there.
* An advisory without a fix that was read and does not apply here is written down in `tools/update_policy.toml`
  (`[[assessed]]`, with the reason): named in the report, not counted, and only until a fixed release exists.
  Today: anyio GHSA-g36m-r6gw-cj73 and, since 28.12.2026, pillow GHSA-rr9w-vmjp-9cg9.
* html2canvas-pro is recorded in `tools/vendored.toml`, and a test holds every file in `static/vendor/` to a record.
