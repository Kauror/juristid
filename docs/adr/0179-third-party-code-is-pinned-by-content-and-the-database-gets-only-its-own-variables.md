# ADR 0179 — Third-party code is pinned by content, and the database gets only its own variables

- **Status:** proposed
- **Date:** 2026-10-22
- **Context:** Codex security scan of `4818203e`, findings
  `csf_b46bef0c0dcacd3af8255291` (mutable image and Action tags, LOW) and
  `csf_14aa9cd147aa48f44b141d39` (the database container receives the
  application's secrets, LOW). Not deployed with the change.

## Decision

### 1. Images: `repo:tag@sha256:<index digest>`

Every image this repository runs and did not build — every Compose file, every
CI service container, every Dockerfile `FROM` — names its tag *and* its digest.
The tag says which release a reader is looking at; the digest is what Docker
pulls, so a re-pushed tag changes nothing. The digest is the multi-platform
index digest, so the same line serves amd64 production and an arm64 laptop.

| Image | Digest | What it is | How it was checked |
| --- | --- | --- | --- |
| `postgres:18` | `sha256:06cad38a…dcd941` | PostgreSQL 18.6 (`PG_VERSION=18.6-1.pgdg13+2`), Debian 13, built 2026-08-13 | the index production was running on 2026-10-22 (`docker image inspect` RepoDigests, read-only); fetched by digest from `registry-1.docker.io/v2/library/postgres`, body hashed to the digest; its amd64 config read. The `18` tag has since moved to a rebuild of the same 18.6 (`sha256:edb0c08d…`); production's is kept so a deployment pulls nothing. |
| `cloudflare/cloudflared:2026.8.2` | `sha256:0aa26e28…89eb38` | cloudflared 2026.8.2, distroless, built 2026-08-14 | production's RepoDigest on 2026-10-22 and what the tag resolves to on Docker Hub today; the amd64 image's `CI_GIT_COMMIT=733bfb93…` is the commit GitHub's `2026.8.2` release tag names. |

**Moved 2026-11-04** (the procedure above, applied once): `postgres:18` →
`sha256:3a426452…144b81`, the 2026-10-28 Debian rebuild of the same 18.6
(`PG_VERSION=18.6-1.pgdg13+2`); `cloudflare/cloudflared` → `2026.10.7@sha256:4955524a…b9c5ba`
(built 2026-10-30, `CI_GIT_COMMIT=872b241f…` = the `2026.10.7` tag); and the
MCP tunnel client (ADR 0185) → `ghcr.io/openai/tunnel-client:v0.0.19@sha256:dcae53be…f43151`.
The table keeps the values this decision was taken on.

**Moved again 2026-11-20** (quality audit package J, #594 refreshed before it was deployed): `postgres:18` →
`sha256:eb63372c…841e1a`, PostgreSQL **18.7** (`PG_VERSION=18.7-1.pgdg13+5`, a security minor of 2026-11-12;
same on-disk format, its notes ask for REINDEX of btree-on-bpchar, GIN and `gist_trgm_ops` indexes where
affected); `cloudflare/cloudflared` → `2026.11.1@sha256:e613aadb…b35f2d` (`CI_GIT_COMMIT=518d7f79…`); the MCP
tunnel client → `ghcr.io/openai/tunnel-client:v0.0.21@sha256:983df88c…0cd154a` (revision 714f2d67…).

**Moved again 2026-12-03** (host update day): `postgres:18` → `sha256:64c8b0d3…ef9328`, still PostgreSQL
**18.7** (`PG_VERSION=18.7-1.pgdg13+5`, a Debian rebuild of 2026-11-24, same server package, so no REINDEX
beyond 2026-11-20's); `cloudflare/cloudflared` → `2026.11.2@sha256:55c7e3e8…9a3af6` (dependency bumps only);
the MCP tunnel client → `ghcr.io/openai/tunnel-client:v0.0.22@sha256:0a7c5308…dfb9` (revision a6b18209…;
upgrade guidance, MCP startup wait retries DNS «no such host»).

**Moved again 2026-12-05** (update watch, issue #796): `cloudflare/cloudflared` →
`2026.12.0@sha256:cfe98613…e0254` (`CI_GIT_COMMIT=735442ba…`; rate-limit error, supervisor and bootstrap
reconnect changes, websocket library bumps); the Dockerfile bases moved to their rebuilt index digests:
`python:3.13-slim-trixie` → `sha256:168d3a5d…e82a7` (Python 3.13.16 → 3.13.18) and
`ghcr.io/astral-sh/uv:python3.13-trixie-slim` → `sha256:9e39bc63…49e00`.

**Moved again 2026-12-22** (update watch, issue #796): `postgres:18` → `sha256:5bf055c7…fae579`, still PostgreSQL
**18.7** (`PG_VERSION=18.7-1.pgdg13+5`, the newest 18.x; a Debian rebuild of 2026-12-19 with OpenSSL 3.5.10, glibc
2.41-12+deb13u6 and zstd security fixes; same server package, no REINDEX); `cloudflare/cloudflared` →
`2026.12.2@sha256:1984c699…7087e4`; the MCP tunnel client →
`ghcr.io/openai/tunnel-client:v0.0.23@sha256:6142bf2c…25a1b7`; the Dockerfile bases →
`python:3.13-slim-trixie@sha256:608ead88…e36534` (still 3.13.18) and
`ghcr.io/astral-sh/uv:python3.13-trixie-slim@sha256:c6596cb2…8a23a6`.

The same name has the same digest in every file, so CI, the rehearsals and
production run one PostgreSQL. `aquasec/trivy` and both Dockerfile bases were
already pinned this way and are unchanged.

### 2. Actions: `owner/repo@<40-hex commit> # vX.Y.Z`

Each Action is pinned to the commit its major tag pointed at on 2026-10-22, so
behaviour is unchanged; the comment names the exact release with that commit.
Each was resolved with `gh api repos/<repo>/git/ref/tags/<tag>` (annotated tags
dereferenced) and matched to a published, non-draft release:

| Was | Now | Release |
| --- | --- | --- |
| `actions/checkout@v4` | `11d5960a326750d5838078e36cf38b85af677262` | v4.4.0 |
| `actions/upload-artifact@v4` | `ea165f8d65b6e75b540449e92b4886f43607fa02` | v4.6.2 |
| `actions/download-artifact@v4` | `d3f86a106a0bac45b974a628896c90dbdf5c8093` | v4.3.0 |
| `actions/cache@v4` | `0057852bfaa89a56745cba8c7296529d2fc39830` | v4.3.0 |
| `actions/setup-node@v4` | `49933ea5288caeca8642d1e84afbd3f7d6820020` | v4.4.0 |
| `astral-sh/setup-uv@v5` | `d4b2f3b6ecc6e67c4457f6d3e41ec42d3d0fcb86` | v5.4.2 |

### 3. The database receives `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` and nothing else

`db` no longer has `env_file:`. The application's environment file carries the
Django signing key, the shared-gate password and the mail/MFA settings, none of
which PostgreSQL reads. The image reads the password only to initialise an empty
cluster, so it is an interpolation, `${POSTGRES_PASSWORD:-}`: empty day to day
(the cluster holds it), and supplied by `--env-file <environment file>` on the
one runbook command that starts `db` on an empty `postgres/` (first install,
disaster recovery). `--env-file` feeds Compose's interpolation and passes nothing
into a container. Without it the image refuses to initialise — fail closed. No
new host file; no `.env` beside the Compose file (the preflight still refuses
one). The tunnel already had no environment and keeps none; its credential is
the locally managed file in its volume.

The application services keep the whole file: the system checks they run at
start need the gate and key settings. Narrowing the workers is not part of this.

## Consequences

- `tests/test_supply_chain_pinning.py` refuses an unpinned image, an Action by
  tag or short SHA, a pinned Action with no `# vX.Y.Z`, and one name with two
  digests or commits. `tests/test_service_secret_isolation.py` resolves the
  production file with a sentinel environment file in both invocation shapes;
  the compose smoke job in `ci.yml` makes the same assertion on
  `docker compose config` output.
- Updating an image or Action is an edit: resolve the new digest or commit from
  the upstream registry or repository, check it against the release, and change
  every occurrence (the tests keep them equal).
- **Deployment.** The `image:` strings and `db`'s environment changed, so Compose
  sees new definitions for `db` and `tunnel` even though the images are
  byte-identical to the running ones: any `up` or `run` that includes them
  recreates them (a few seconds of database outage; the bind-mounted cluster is
  untouched). Apply it as an announced maintenance step, not inside a code
  release; until then releases keep `--no-deps`.

## Status update 2026-10-29 — merged and deployed

This section records what happened after the decision; it does not amend the decision, and the status is unchanged (no formal acceptance was recorded).

- **Merged** in the security remediation integration (merge `9a2e834a, #514 = #506–#513, 2026-10-22`; #506).
- **Deployed** to production as `1270ca01` (2026-10-23, the release of #521, which carried the security baseline merged before it).
- **Not verified here**: the database container's own environment (§ on the database receiving only its variables) changes only when the `db` service is recreated, which releases deliberately avoid (`--no-deps` application services). Whether production's `db` container has been recreated on the new definition since is not recorded in this repository.
