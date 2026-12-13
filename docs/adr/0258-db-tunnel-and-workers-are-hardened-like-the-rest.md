# 0258 — db, tunnel and the workers are hardened like the rest (security audit H-02)

Date: 2026-12-13 · Status: **Accepted** (owner, 13.12.2026: «add the container hardening to the release», on the
CIS Docker finding H-02 in `_worklogs/security-eu-baseline-2026-12-13/REPORT-ASVS-CIS-ISO.md`).

## Context

The MCP services and the parsers already ran with a read-only root filesystem, no capabilities,
`no-new-privileges` and process and memory ceilings. `db` and `tunnel` had none of it, and `db`, `web`,
`searchindex`, `notifications` and the intake reader and sweeper had no memory ceiling (CIS Docker 5.3, 5.10,
5.12, 5.25, 5.28; ISO 27001 A.8.9). The r130 incident (11.12.2026) showed what an unbounded process does to the
host.

## Decision

* **db**: `cap_drop: [ALL]` and back only `CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID`, the five the image's
  entrypoint uses to give the data and log directories to postgres and step down with gosu;
  `no-new-privileges`; `pids_limit: 512`; `mem_limit`/`memswap_limit: 4g` (it uses ≈230 MB).
* **tunnel**: as `mcp-tunnel`: the image's nonroot user, `read_only` with an 8 MB `/tmp`, `cap_drop: [ALL]`,
  `no-new-privileges`, `pids_limit: 64`, `256m` (≈25 MB used).
* **searchindex, notifications, intake-reader, intake-sweeper**: `read_only` with a 64 MB `/tmp` (their heartbeat
  and Python's temporary files), `768m` (≈120 MB used each).
* **web**: `3g` (≈370 MB used; exports, uploads and the nightly jobs run here). **migrate**: `2g`.
* Every memory ceiling has `memswap_limit` equal to it, so a container cannot spill into swap instead.

## Not in this step

`web` and `migrate` keep a writable root filesystem: matter exports and uploads over 10 MB go through `/tmp`,
and a tmpfs for them has to be sized against the largest export first. `pg_hba.conf`'s `trust` for local
sockets (H-04) is a separate step.

## Consequences

* The release recreates `db`, `tunnel` and the workers (a maintenance step; the compose rehearsal accepts the
  change to `db` only when production's definition with this release's image, command, volumes and hardening
  keys equals this release's). `tests/test_deployment_unraid_main.py` holds the settings.
* A worker that writes outside `/tmp` or its mounted directories now fails loudly instead of filling the image
  layer.
