# 0257 — PostgreSQL logs its connections, and Haldus shows them (security audit H-03)

Date: 2026-12-13 · Status: **Proposed** (owner, 13.12.2026, on the CIS / ISO audit finding that the database
logged no connections: «We can do that. Add this to the Haldus settings area»). Builds on 0256 (a Haldus page
for the technical administrator) and the database-role cutover (DATABASE-ROLE-CUTOVER.md).

## Decision

* **The database logs its sessions.** `db` starts with `logging_collector=on`, `log_destination=stderr,jsonlog`,
  `log_connections=authorization` (one line per session that got in; PostgreSQL 18's list form) and
  `log_disconnections=on`. A refused sign-in (wrong password, no `pg_hba.conf` entry, unknown role or database,
  too many connections) is a FATAL line PostgreSQL writes anyway. `log_timezone=UTC`.
* **Bounded.** The collector writes into `/var/log/juristid-db` (host `${JURISTID_DATA_ROOT}/db-log`), one file
  per weekday (`postgresql-%a.log` / `.json`), `log_rotation_age=1d`, `log_rotation_size=0`,
  `log_truncate_on_rotation=on`: a weekday's file is overwritten seven days later, so the directory never holds
  more than a week. With `CONN_MAX_AGE=60` and the long-running workers that is a few MB a day.
* **Haldus → Süsteem ja õigused → «Andmebaasi ühendused»** (`haldus:db_connections`, `/haldus/andmebaasi-uhendused/`),
  for a verified technical administrator (`may_open_system`), GET only. It shows the client sessions open now
  (`pg_stat_activity`: login, application, address, since when, state; never the query), the refused sign-ins in
  the last 24 hours and 7 days and by login, and up to 300 of the newest events. `app.haldus.db_connections`
  reads at most 4 MB from the end of each file and keeps only the three kinds of line; a line's statement,
  detail or query is never read into the result, because an ordinary ERROR line in the same file may quote a
  statement with business text.
* **Least access.** The log directory is outside PGDATA. Its files are `postgres:postgres 0640`; `web` mounts it
  read-only and gets the group `999` (`group_add`), which gives it these files and nothing else of the database.
  `JURISTID_DB_LOG_DIR` names the directory; empty (laptops, CI) the page says the log is off.

## Consequences

* **`db` prepares its own log directory on every start.** A collector that cannot open its file stops the server,
  so `db`'s command first runs `install -d -o postgres -g postgres -m 0750 /var/log/juristid-db` as root (the
  image's entrypoint runs any command other than `postgres` as root) and then `exec`s the image's entrypoint with
  the server settings, which initialises or starts the cluster as postgres exactly as before. A missing or
  root-owned host directory therefore cannot keep the database down. The release recreates `db` (a maintenance
  step, like any change of `db`'s definition) and `web`; the compose rehearsal accepts that change only when
  production's definition with this release's image, command and volumes equals this release's.
* `docker logs juristid-main-db` shows only start-up from then on; the server's messages are in
  `db-log/postgresql-<Day>.log`.
* After the database-role cutover the runtime login is no longer superuser and sees only its own sessions in
  `pg_stat_activity`; grant it `pg_read_all_stats` in the cutover step so the page keeps showing all of them.
* No migration, no new dependency. The log falls under the nightly backup of `juristid-main` (a week, small).

## Not done

pgaudit (statement-level auditing) needs `shared_preload_libraries` and a policy of what to audit; it is not part
of this change. Alerts on refused sign-ins belong to the monitor (audit S-06) and can read the same files.
