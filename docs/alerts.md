# Alert catalogue — what `juristid-monitor.sh` sends, and what to do

`scripts/deploy/juristid-monitor.sh` (docs/adr/0196) turns the read-only checks
the runbooks already name into Unraid notifications, once per transition. This
is the list of what can arrive, with the first move for each. The thresholds
are in the monitor's environment file
(`deploy/unraid-main/cron/juristid-monitor.env.example`); the ones marked
*decision* have no default in the repository.

Severity: **CRIT** — the register is unreachable, unwritable or a copy is
missing; act now. **WARN** — degraded, stale or suspicious; act within a
working day. **INFO** — a digest; read it.

| Key | Tier | Severity | What it means | First move |
| --- | --- | --- | --- | --- |
| `containers` | fast | CRIT | an expected container is not running or is unhealthy (the MCP trio only while `MONITOR_MCP_PROFILE_ON=1`, the virus scanner pair only while `MONITOR_SCANNER_PROFILE_ON=1`); a tunnel the monitor restarted shows as `(restarted)` until it is healthy | `docker compose -p juristid-main -f … ps`; README "Everyday operations"; for `mcp-tunnel`, OPERATIONS.md "After recreating mcp" |
| `instance_role` | fast, daily | CRIT | `JURISTID_INSTANCE_ROLE` in `config/juristid.env` is neither `live` nor `test`, or the file cannot be read (docs/adr/0271); the nightly cycle and the sync refuse to run, the backup and these checks go on | correct the line: the word alone, no comment after it |
| `healthz` | fast | CRIT | the public `/healthz` did not answer 200 ok | 503 = database (RECOVERY.md Scenario B); no answer = tunnel or web (RECOVERY.md "Cloudflare tunnel recovery") |
| `db` | fast | CRIT | `pg_isready` failed inside the db container | RECOVERY.md Scenario B |
| `intake_reader` | fast | WARN | the reader of files chosen on `Uus teema` has not turned for 15 minutes: the form fills nothing in, though its container runs | the reader's log (README "Everyday operations"); restart `intake-reader` alone |
| `space` | fast | WARN / CRIT | free space on the data or backup root below the thresholds (default 20 / 5 GiB) | the deploy preflight refuses below 2 GiB; do not free space by deleting Docker objects |
| `backup_age` | daily | WARN / CRIT | the newest complete set is older than the RPO (*decision*, `MONITOR_RPO_HOURS`) / there is no complete set | RECOVERY.md "Has a backup been taken lately?"; take a set by hand if the schedule did not |
| `partials` | daily | WARN | unfinished `.partial` runs under `sets/` | look at them; they are not backups and nothing removes them |
| `dump_age` | daily | WARN | the host's nightly `pg_dump` is older than 26 h | the host's own dump job log (RECOVERY.md "Host-level copies") |
| `lovable` | daily | WARN | the newest scheduled night that ran failed or did not finish, or none ran in 26 h (a not-due firing is not a night; a paused or off sync is `ok`) | Haldus → Lovable sünkroonimine; the night's log under `l100/sync/logs/` |
| `nightly` | daily | WARN | the night's coordinated cycle (ADR 0229) never started, was refused (a release or restore held the cycle lock, or the instance role is wrong), was interrupted or is overdue (started, not completed after 4 h), or completed with a PARTIAL, FAILED, INTERRUPTED or SKIPPED_UNEXPECTED step (a step stopped at its execution budget, not started because its previous run was alive, or not verified gone is named `(TIMEOUT)`, `(BUSY)`, `(STUCK)`; an uncleared `<night>.stuck` is reported first, ADR 0231), each with the reason the cycle recorded; a paused cycle or an authorised manual recovery is `ok` | `nightly/last-cycle.txt`, `nightly/state/<night>.*` and `nightly/logs/`; recover by hand with `juristid-nightly-cycle.sh --manual`, never by re-running cron |
| `lovable_left_out` | daily | INFO | topics Lovable has and no followed cohort holds were newly left out of the synchronisation this night (docs/adr/0213 §18): how many are new and how many have no decision; counts only. Sent for the night they appear, whatever the night's verdict; the first run that keeps the list counts all of it as new | Haldus → Lovable, «Väljaspool sünkroonitavaid»: a person decides each one |
| `first_night` | daily | INFO / WARN | once per release, after the first night it served from beginning to end: the steps that had a problem or «every step fine», the newest backup set and whether it is verified, the checks still WARN/CRIT, and the release's own check if its kit left one (`releases/<commit>/first-night-check.py`, read-only). WARN when that check failed or did not finish (docs/adr/0229) | INFO: nothing. WARN: `first-night-check.txt` in the same folder |
| `status-<row>` | daily | WARN | that row of `production_status` fails, each row by itself, so a new one is told although another is red already | run the row's own command (docs/production-readiness.md §4) |
| `status` | daily | WARN | `production_status` could not be read; the rows keep the state they had | run it by hand (docs/production-readiness.md §4) |
| `errors` | daily | WARN | more ERROR/CRITICAL lines than `MONITOR_ERRORS_WARN` in a container's last 24 h (counts only), read from the kept logs so a release does not reset them; the web container's lines that Haldus → Vead also holds are left out while that list can be read and stores without trouble (docs/adr/0279) | `MONITOR_APP_LOG_DIR` (default `appdata/juristid-main/app-logs/<service>-<day>.log`, 30 days) |
| `new_errors` | daily | INFO | a kind of failure was met for the first time, or («back or frequent») a known one came back after 7 days or happened 20 times or more since the last message (docs/adr/0279): an error no page caught, or a press whose AI or outside service failed. Reasons, pages, buttons and counts, at most five of each named | Haldus → Vead: the place in the code, the days, the Teema and the version |
| `auth` | daily | WARN | gate failures, lockouts or step-up failures over the thresholds; any MCP refresh-token reuse, grant suspension, emergency disablement or refused write commit | `manage.py audit_failures --since 24h`; docs/incident-response.md scenarios 1 and 5 |
| `appdata_backup` | daily | WARN | the last Unraid Appdata Backup run is flagged failed | the plugin's log; its retention cleanup did not run |
| `evidence` | weekly | WARN | `check_evidence_integrity` found a problem | RECOVERY.md Scenario C |
| `verify_newest` | weekly | WARN | the newest set fails level-2 verification | RECOVERY.md "Checking a backup" |
| `updates` | daily | WARN | only when `MONITOR_UPDATE_WATCH_URL` is set (docs/adr/0242): the daily update watch lists a security advisory, has not run for more than 3 days, or its issue could not be read | the GitHub issue labelled `update-watch` (the run's summary has the table); a bump is a reviewed pull request, an image only in a maintenance window. Nothing updates itself |
| `update_watch_new` | daily | INFO | only when `MONITOR_UPDATE_WATCH_URL` is set: the update watch's findings changed and something is available (docs/adr/0242, amendment 12.12.2026); names and versions only, from the issue's summary line | read it; decide which bumps to make (a reviewed pull request each). Sent once per change, repeated in the weekly digest while waiting |
| `update_assessment` | daily | INFO | only with `MONITOR_AI_ENV_FILE` set and the assessment switched on in Haldus → Tarkvara versioonid (docs/adr/0256 amendment): the model judged new findings; names the updates to take now and with the next release | advice only: read the reasons on the page, then decide |
| `digest` | weekly | INFO | the week in one message: the nightly jobs' clean nights out of 7 and the others by date with the steps that had a problem or the number of Lovable topics left out without a decision (the backup is not one of these jobs), the newest backup set's age, set count and sizes, free space, the checks still WARN/CRIT, the update watch's counts, the host's Unraid and Docker versions | read it; growth is the trend the 90 % cliff cannot show; a host version older than Unraid's own update notice is the owner's maintenance window |
| `restarted` | fast | INFO | `mcp-tunnel` or `tunnel` was unhealthy for two checks in a row and the monitor restarted it (at most once in six hours each) | if it stays unhealthy, docs/mcp/OPERATIONS.md; the restart itself needs nothing |
| `monitor` | any | CRIT | the monitor could not start: its environment file is missing or open, or a required setting is absent (at most once in six hours) | fix `config/monitor.env` (root, 600); until then no other alert is sent |

What no message may carry: a Matter, a person, an address, a user agent, a
secret, a path under the evidence tree, a traceback body. The audit counts
come from `audit_failures`, which never prints a row.

What the monitor cannot see: itself. Every finished run writes
`monitor-state/last-run-<tier>`; the host watchdog
(`<host-backup-dir>/watchdog.sh`, every 15 minutes, independent of
this script) alerts when `last-run-fast` is older than 45 minutes (quality audit
2026-11, QA26-OPS-05). A refusal to start sends `monitor` itself.

What the host cannot see: itself. A dead host sends nothing. The cheapest
independent probes are a Cloudflare *Tunnel Health* notification (free plan)
and a dead-man's-switch ping from the fast tier (`MONITOR_HEARTBEAT_URL`, a
UUID and the host's address leave the host, nothing else). Both are owner
decisions.

Updates: `.github/workflows/update-watch.yml` checks every day at 02:30 UTC
which Python packages, advisories and pinned images have moved (docs/adr/0242),
and keeps the result in one open GitHub issue labelled `update-watch`. A known
advisory makes that run red, so GitHub mails it the same morning; the issue
gets a comment whenever the findings change. The host reads only that public
issue (`MONITOR_UPDATE_WATCH_URL`): its title for the verdict, and its summary
line for the `update_watch_new` message that names what is newly available. The host's own Unraid and Docker Engine are
outside it: turn on Unraid's update notification (Settings → Notifications).
Nothing here installs an update.

Recipient: Unraid's `notify` reaches a person only through a configured
notification agent (Settings → Notifications). Without one, every message here
ends in the WebGUI bell.

What was sent: every notification the monitor hands to `notify` is one line in
`monitor-state/sent.log` (UTC time, severity, key, `notify_rc=N` or
`notify_missing`; never the message; the newest 500–1000 lines are kept). Cron
discards the monitor's own output, so this file is the only record on the host
of what went out and when. **`notify_rc=0` means Unraid stored the message, not
that a person received it**: `notify` runs its agents (Telegram) and ignores
their result, and the agent keeps no log of Telegram's answer. Delivery is
proven only on the phone (TQ-D1-04, tech-quality review r108).
