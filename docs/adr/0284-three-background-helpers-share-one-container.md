# 0284 — Three background helpers share one container

Date: 2026-12-30 · Status: **Accepted** (owner, 30.12.2026: «Can you merge them? Do what you proposed?»). No migration.
Amends where 0041, 0177 and 0188 run, not what they decide.

## Context

Fourteen containers run on the host and the owner wants fewer before the move to Koda's servers. Each has a job. Three are
small loops on the release image with the same environment file, the same role and the same network: `searchindex`
(ADR 0041), `intake-sweeper` (0177) and `notifications` (0188). They were apart because each arrived on its own.

## Decision

1. **One service, `worker`, in place of the three.** The helpers keep their names and their commands.
2. **Three processes, not one loop.** `app/core/worker_processes.py` starts the three `manage.py` commands, starts again
   one that ends (after one second, growing to a minute) and passes a stop on to all. It never loads Django and holds
   no connection. One loop taking turns would have saved about 260 MB, and a long search rebuild would have held up
   the reminders.
3. **Each is asked its own question.** `check_worker` is the container's healthcheck: the three earlier checks, all asked
   every time, the ones not well named. It is also red when a helper has failed to stay up three times in a row.
4. **The monitor watches the helpers too** (`check_worker` in `juristid-monitor.sh`, every 15 minutes). A helper that keeps
   ending used to be a container that keeps restarting; now the container stays up, so it has to be asked.
5. **What the container reaches is what the sweeper reached:** PostgreSQL, and the staging volume read-write. No evidence,
   no derivatives, no corpus. The search and notification helpers can now reach the staging volume, which they could
   not before; that is the one widening.
6. **The memory ceiling is 1.5 GB for the three** (768 MB each before). At the ceiling the kernel ends the largest process,
   and only that helper is started again.

`intake-reader` stays out: it mounts the staged files read-only on purpose (ADR 0072). So does `file-scanner`, which reads
evidence and reaches the scanner's network (ADR 0270).

## Consequences

- Two containers fewer, and almost no memory: each helper is still a whole process of about 130 MB.
- The three share one log. The logger's name says which helper a line is from.
- Compose does not remove a container whose service has left the file. The first release removes the three old ones by
  name, and a way back over it removes `worker` (deploy/unraid-main/README.md, «Deploying a release»).
- An older `compose.yml` works with a newer image, because the three commands are unchanged. The reverse does not.
- On the host, outside this repository: the container watchdog's list and the appdata backup's `skip` setting name the
  old containers.

## Alternatives

- **One process taking turns:** above.
- **supervisord or s6:** a further dependency for what is a hundred lines here.
- **`mcp-writer` dropped as well:** it writes the log of ChatGPT's calls (ADR 0252), so it has a job every day.
- **The two parsers made one:** each opens one file at a time, and a nightly file may take twenty minutes in front of
  somebody's «Uus teema» (ADR 0230).

## Reversibility

Put the three services back in `compose.yml`; nothing is stored in the container and no data changes.
