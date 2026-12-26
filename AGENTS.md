# AGENTS.md — Juristid / Koda Õigusloome

## Authority

`docs/master-specification.md` is the authoritative product and architecture specification.

Read it before planning or modifying code.

If implementation pressure conflicts with the master specification:
1. do not silently change the product model;
2. document the conflict;
3. propose the smallest correction;
4. record an ADR for material architecture changes;
5. require explicit approval before proceeding with a material departure.

## Stage discipline

Work only on the currently authorized stage.

Do not implement later-stage features early unless they are a cheap schema hook explicitly required by the master specification to prevent a future rewrite.

Every numbered stage through 2A–2I is merged, and the Secure Pilot Gate is not signed off. The authorized scope is therefore the current written brief, not a stage number: `README.md` says where the product stands and `docs/adr/` records what is already decided. This line said "**Stage 0 only** at repository creation" for long enough to become the first thing a new reader got wrong — a sentence that is literally true and practically misleading is worse than a stale one, because nothing ever makes it false.

## Product principles

- The system owns the policy record, not every productivity activity around it.
- Routine work must be faster than Excel + OneNote double entry.
- Preserve uncertainty and provenance; never manufacture historical certainty.
- One canonical Matter model covers current and archive records.
- Stage, disposition and next action are separate concepts.
- Submission is first-class MVP data.
- Evidence binaries are immutable (Blob is the future target store; as built they live on the filesystem under `EVIDENCE_ROOT`); SharePoint may be referenced for mutable collaborative working documents.
- Search is a core product capability.
- Statistics must be drillable and coverage-aware.
- Advocacy outcome and attribution are separate concepts.
- Dark-mode-first Koda CVI is the production visual direction. Do not copy Lovable's UI.

## Architecture constraints

Preferred architecture characteristics are:
- Django modular monolith;
- supported PostgreSQL with required Estonian search capability;
- server-rendered HTML + HTMX by default;
- minimal isolated JavaScript/TypeScript islands only where UX requires client-side state;
- Docker portability;
- Azure production target — a *future* target. As built (2026-10-29) production
  runs on the department's Unraid host behind a Cloudflare tunnel
  (`deploy/unraid-main/`, README "Where this is");
- Entra identity — likewise future. As built, production authenticates with
  `AUTH_MODE=shared_gate`: one department password, then a persona
  (docs/adr/0004 as amended, docs/adr/0145);
- canonical relational data in PostgreSQL;
- immutable evidence binaries outside PostgreSQL (as built: the filesystem under
  `EVIDENCE_ROOT`, not Blob — docs/adr/0022).

Do not introduce without measured need and explicit approval:
- microservices;
- Kubernetes;
- React SPA/API split;
- Redis;
- Celery;
- Elasticsearch/OpenSearch;
- generic workflow/BPM engine;
- separate BI warehouse;
- generic CRM;
- custom web-based Office editor.

## Data and security

- Never commit secrets or `.env` files containing secrets.
- Never use real Koda/member/confidential data in local development before the Secure Pilot Gate.
- Use migrations for every schema change.
- Preserve immutable import provenance.
- Enforce authorization centrally, including search, exports, counts and statistics.
- «Piiratud» is a sensitivity label, not an access boundary (docs/adr/0181): a child record may be marked more sensitive than its Matter, never less, and every reader with business access still reads it in the application. The MCP connector (ChatGPT) leaves restricted records out of every answer and count (docs/adr/0282); a new read tool must go through `run_reader` and pass `tests/test_mcp_restricted_hidden.py`.
- Technical administration does not imply unrestricted business-content access.

## Engineering quality

- Prefer boring, explicit, well-tested code over clever abstractions.
- Keep domain rules in named services/use cases rather than views/templates.
- Do not make two apps import each other, and do not make `app.core` import
  another app: `tests/test_app_dependency_ratchet.py` records the pairs that
  already do and fails on a new one. An import moved inside a function still
  counts.
- Add tests for every material business rule.
- Add migration/import fixtures for historical edge cases.
- CI must run before merge.
- Keep commits focused and reviewable.
- Do not rewrite published Git history.
- Use feature branches and PRs for implementation work.

## CI tiers (docs/adr/0193)

CI runs **FAST** (~3 min, quality + focused tests) on a **draft** pull request and
**FULL** (the whole suite, ~10 min, ~120 runner-minutes) on a pull request that
is ready for review. Work so that FULL runs once per change:

1. Run the local checks first: `uv run python scripts/check_before_push.py`
   (format, lint, types and the database-free guard tests, about three
   minutes), plus the focused tests you touched.
2. Open the pull request **as a draft**: `gh pr create --draft …`. Iterate by
   pushing to the draft; each push runs FAST only. Never open it ready: of the
   94 FULL rounds that failed between 14 and 22.12.2026, 54 belonged to pull
   requests that had never been a draft (docs/ci-architecture.md, "Before a
   push").
3. When the change is complete, mark it ready **once**: `gh pr ready <N>`. That
   runs FULL. Do not push to a ready PR while its FULL run is in progress unless
   the new commit supersedes it — the push cancels the run and starts another.
4. If FULL fails on something you must iterate on, return to draft
   (`gh pr ready <N> --undo`), reproduce locally (docs/ci-architecture.md,
   "Reproducing a shard locally"), push fixes, and mark ready again. For a
   flaky, unrelated failure, re-run only the failed jobs:
   `gh run rerun <run-id> --failed` — not the whole run.
5. **FAST passing is never merge evidence.** A draft cannot be merged; a ready
   PR merges only on a green FULL run of its current head, which branch
   protection enforces by waiting on the six required checks. Never merge on
   the strength of a FAST run, and never try to work around an *Expected*
   required check.
6. A draft that changes `templates/`, `static/`, `e2e/`, a `templatetags/`
   module, `app/core/widgets.py`, `app/core/dates.py`,
   `app/core/context_processors.py` or the release notes also runs
   `Visual regression` in FAST (~4 more minutes on one runner). Take baseline
   candidates from that run's `test-report-visual` artifact, commit them to the
   draft, and mark ready only when the draft's visual job is green — so the
   FULL round does not fail on baselines. A red visual job on a draft blocks
   nothing; it is information for you.
7. `gh workflow run ci.yml --ref <branch>` runs FULL on any branch, draft or not
   — but after the merge `main-proof` does not reuse it (it reads only the pull
   request's own `pull_request` runs) and dispatches FULL again on main: two
   FULL rounds for one change. Prefer `gh pr ready` once; keep a manual
   dispatch for a branch with no pull request (docs/ci-architecture.md, "Main
   is proved by its pull request's run").
8. Browser tests: every `sign_in` resets the persona's remembered blocks; never
   click a remembered block's summary bare (`open_disclosure` /
   `close_disclosure` / `toggle_disclosure`), and wait for conditions, not
   durations — `tests/test_e2e_contracts.py` enforces both.

## UX quality

- Estonian UI.
- Fast and dense, but not cluttered.
- Every keyboard shortcut must have an obvious click equivalent.
- Avoid dashboard decoration without a decision-making use.
- Prefer actionable lists over vanity metrics.
- Do not make routine capture slower by requiring optional metadata.

## Standing owner decisions

Each of these has been "fixed" by a well-meaning change at least once. They are
decisions, not omissions. Do not reverse one without the owner's explicit word.

- **No text the owner has not approved.** Add no explanatory, helper, intro or
  disclaimer line to any page. Labels of real controls and empty-state lines
  are fine. When rewording, keep the existing wording rather than inventing
  new copy, and list every text a change adds or removes in its pull request.
- **An entry is edited or deleted, nothing else.** There is no third action
  and no label such as «Registreeriti ekslikult» or «Vale kanne». The code's
  `void_mistaken_registration` and `IN_ERROR` are what «Kustuta» does.
- **Every change a user can see gets a release note**
  (`docs/release-notes/uuendused.toml`), however small. A release note is not
  the unapproved text above.
- **«Piiratud» is kept and unused.** Nothing is restricted today and it is
  not on the roadmap. Keep the feature and its tests; a finding that touches
  only restricted data needs no fix (see "Data and security"), except where
  ChatGPT would be shown it (docs/adr/0282).
- **Ajalugu, Andmekvaliteet and Definitsioonid belong in Haldus**, not in
  Statistika's menu (docs/adr/0221). They were moved once and moved back the
  same day.
- **The browser tab name is the owner's choice** and has changed twice;
  `tests/test_page_titles.py` holds the current one. Do not "correct" it.
- **Dates are written two ways on purpose**: unpadded full dates, padded
  short dates in columns (`app/core/dates.py`).

`docs/adr/README.md` is the index of the recorded decisions, with the status
of each. Read the ADR a file's comments name before changing what it describes.

## Definition of done

A feature is not done because it renders. It is done when:
- business rules are correct;
- permissions are tested;
- happy path and important edge cases are tested;
- migrations are safe;
- accessibility basics are respected;
- failure/empty/loading states are handled;
- documentation/ADR is updated when applicable;
- CI is green.
