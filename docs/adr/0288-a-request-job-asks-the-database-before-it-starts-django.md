# 0288 — A request job asks the database before it starts Django

Date: 2027-01-02 · Status: **Proposed** (asked for by the owner, 02.01.2027: lighter checks, every 20 minutes). No migration.
Amends how often 0213 §9.6 and 0268 §10 ask and what an idle firing costs, not what they run.

## Context

Two jobs on the host look for something an administrator asked for in Haldus: a synchronisation or OneNote import, and an
export. Each fired every five minutes. A firing of the first with nothing to do started two whole containers, one per
lane, each of which loaded Django to run one query; a firing of the second loaded Django inside `web`.

## Decision

1. **One question first.** `quick_ask` (`scripts/deploy/lib.sh`) puts one SQL statement to the database container that is
   already running. Only the exact answer `NOTHING` ends a firing. Any other answer, an error or no answer at all goes
   on to the application as before, and a failed question is logged. A fault can cost time, never a request.
2. **The heartbeat is still written.** With no open request and both heartbeats already saying what this firing would
   say, the statement writes their time. A missing heartbeat, or a host problem that began or ended, is the
   application's to record.
3. **The export's clean-up is still done.** The answer names the folders finished exports own; an export past its days,
   one being made, or any other folder on the disk goes to the application's `tidy`.
4. **Every 20 minutes:** the synchronisation at 17, 37 and 57, the export at 9, 29 and 49. Never on a quarter hour and never
   together.
5. **The runner is silent after 45 minutes** instead of 15: one missed firing is not silence, two are. At 15 the page
   would have said «Vaikib» for five minutes of every twenty.
6. **Outside the export's hours the hour's first firing asks**, which is now one before minute 20 instead of minute 5.

## Consequences

- A request waits up to 20 minutes, ten on average, instead of up to five.
- The SQL names two tables and their states outside the ORM. `tests/test_quick_request_checks.py` puts the script's own
  text to the real tables, so a rename fails there.
- The statement runs as the database's bootstrap user over the container's local socket, as the backup and the
  preflight do. The export's runs read-only; the synchronisation's writes two times and nothing else.
- The cron lines are installed by hand, after the release that carries the new threshold.

## Alternatives

- **A flag file the page writes:** `web` would need a writable place on the host, and a lost or stale flag loses a request.
- **A loop in `worker`:** the host would still have to be told, and the heartbeat would no longer prove that cron runs.
- **Only a longer interval:** a quarter of the starts, each as heavy as before.

## Reversibility

Put the two five-minute cron lines back: the scripts work at any interval. Without the release, the older scripts also do.
