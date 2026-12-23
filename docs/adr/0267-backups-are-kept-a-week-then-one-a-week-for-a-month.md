# 0267 — Backups are kept a week, then one a week for a month

Date: 2026-12-23 · Status: **Accepted** (owner, 23.12.2026: «Let's keep a week worth of updates, the backups, and
delete everything else. This is a policy decision right now»; the same day, on the month: «for the week we keep every
day, and then we fall back to the weeklies. So we delete the 6 out of 7 and keep the newest one»). No migration. Closes
the retention question ADR 0022 left open.

## Context

Every release and every night takes a backup set, and nothing deleted one: 363 sets (59 GB) and 291 entries in the
release folder (18 GB) on 23.12.2026. Those older than a week were deleted by hand that day, by a reviewed list, after
the newest set had been restored into a throwaway database. The weekly tier therefore fills up from that week on; the
host's nightly database dumps cover the weeks before it.

## Decision

1. **Sets, and the host's nightly Juristid dumps:** every one for seven days; from day 8 to day 30 the newest verified
   one of each ISO week (UTC); nothing older. The one kept is the newest verified of the whole week, so it does not
   change from night to night. A week in which nothing was verified keeps its newest.
2. **Release folders:** seven days, by the newest change inside.
3. **`scripts/deploy/juristid-retention.sh` does it**, a dry run unless `--apply`. The nightly backup runs it after a set
   is sealed, so no cron line changes. The host job that writes the dumps is shared with other applications and is not
   changed; only its Juristid folder is thinned.
4. **Kept whatever the age:** the three newest verified sets and dumps; every release Docker runs or still holds an
   image of; the releases and sets the running release's kit names, which is its way back; the two newest kits; any set or
   release folder a person put a file named `KEEP` in.
5. **Nothing is deleted** when the newest set is not verified or no longer hashes to its checksums, when the newest dump
   does not read to its end, when either is dated in the future, when Docker does not answer, or when no release runs.
6. **Only exact names.** One-off operation folders, `.partial` runs and reports are never touched.
7. **The byte pools stay whole.** They are the documents' second copy and every kept set restores from them. Removing
   what no kept set names would be a separate decision.

## Consequences

A mistake noticed after a week can be undone only to a weekly point, and after about a month not at all from this host.
Every deletion is one line in `backup-logs/retention.log`. The host's USB snapshots keep their own period.
