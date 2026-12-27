# 0271 — A test instance reaches nobody

Date: 2026-12-23 · Status: **Accepted** (owner's go for the move preparation, 23.12.2026). No migration, nothing
visible changes.

## Context

Juristid is to run in two places: the live instance, and a test instance where each version is proven first. The test
instance holds a copy of the live data. A copy that read the older register, asked a model or sent an e-mail would do
so with real people's data, beside the live instance doing the same. Switching off some twenty settings by hand is a
list somebody forgets one line of.

## Decision

1. **One setting, `JURISTID_INSTANCE_ROLE`:** `live` or `test`. In `test`, and for a value nobody knows, every way out
   is closed whatever the other settings and the switches in Haldus say.
2. **Naming the role is required, in two steps.** The first release carrying this set `live` in the environment files
   and only warned about an empty role. Since the change after it, an instance that may hold real data does not start
   without one (`juristid.E063`).
3. **Closed twice.** `config/settings.py` starts a test instance with each outside reading off, so pages and steps say
   «off» in their ordinary words. The code that opens a connection also asks `app/core/outbound.py` right before.
4. **Refused, not silenced:** the ChatGPT connector and e-mail delivery. They are off unless somebody turned them on,
   so finding one on in a test instance (`juristid.E062`) means it was given the live environment file. A mistyped role
   is `juristid.E061`.
5. **Switches kept in the database are left as copied.** The AI helpers of a restored copy arrive switched on, so the
   pages still show what the live instance found; running one answers «väljas», and the nightly step is a deliberate
   skip, not a failure.
6. **A new way out cannot be added unseen.** `tests/test_outbound_doors.py` reads the application for modules that
   open connections; a file it does not know fails.

7. **A copied database says it is a copy.** Restoring live data onto a test server ends with
   `manage.py instance_mark --set-test`: one row in `core_instancemark`. A process whose setting does not say `test`
   refuses a database that does (`juristid.E064`), which catches the forgotten setting. With real data, a database that
   does not answer stops the start as well (`juristid.E066`), until it does. `web` and the ChatGPT connector read it at
   start; the reminder worker and the sync's one-off commands, which start without the database checks, ask
   themselves. The command is refused unless the setting says `test`, and nothing takes the mark off.
8. **The host's scripts obey it.** They read the role from `juristid.env` (`scripts/deploy/lib.sh`, `instance_role`). In
   a test instance the nightly cycle, the older register's sync, the monitor (checks, alerts, heartbeat) and the nightly
   backup end at once and well. Still working there: `juristid-backup.sh`, the verification and the restore, which an
   update needs, and the monitor's `logs` tier, which copies the containers' logs aside before a release.
   A role that is neither word goes two ways. What reaches outside stays shut: the cycle and the sync refuse, as a
   failure the monitor reports. What protects the data goes on: the backup is made and the monitor checks everything,
   and both say the role is wrong. A mistake in that line must never stop the live instance's backups in silence.

9. **The health answer says which it is** (owner, 27.12.2026). `/healthz` carries `"instance"`: `live`, `test`, or
   `unknown` when the setting is empty or neither word.

Sign-in stays: reading the identity provider's public keys is not a way out, and without it nobody could sign in.

## Alternatives

* *A list of settings in the test instance's environment file.* Nothing notices a missing line, and a switch in the
  database, copied from the live instance, would still be on.
* *Only a network without a route out.* Worth having as well, but it belongs to the host, it also stops sign-in, and
  each step would report a fault every night instead of «off».
* *The mark as a setting of the database (`ALTER DATABASE … SET`) instead of a row.* A dump does not carry it, so a
  backup of the test copy, restored, would pass for a live one.

## Consequences

**The first release carrying this must set `JURISTID_INSTANCE_ROLE=live` in `juristid.env`, `juristid-mcp.env` and
`juristid-mcp-writer.env` before the containers are recreated.**

The role is a statement in a file, so it protects against mistakes, not against somebody who may edit that file.
Reversible: remove the setting. A marked database stays marked; its backups are a test copy's backups.
