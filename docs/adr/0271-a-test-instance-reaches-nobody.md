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
2. **Naming the role is required in two steps.** Empty means live for now, so this change alters nothing where it
   lands; on real data it is the deploy warning `juristid.W063`. The first release carrying this sets `live` in the
   environment files; the release after it makes an empty role an error on a real-data instance.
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

Sign-in stays: reading the identity provider's public keys is not a way out, and without it nobody could sign in.

## Alternatives

* *A list of settings in the test instance's environment file.* Nothing notices a missing line, and a switch in the
  database, copied from the live instance, would still be on.
* *Only a network without a route out.* Worth having as well, but it belongs to the host, it also stops sign-in, and
  each step would report a fault every night instead of «off».

## Consequences

**The first release carrying this must set `JURISTID_INSTANCE_ROLE=live` in `juristid.env`, `juristid-mcp.env` and
`juristid-mcp-writer.env` before the containers are recreated.**

The host's scripts (the nightly cycle, the monitor, the backups) do not read the role yet; that is the next change, and
until then a test instance must not have them scheduled. The role is a statement in a file, so it protects against
mistakes, not against somebody who may edit that file. Reversible: remove the setting.
