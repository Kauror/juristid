# 0262 — Statistika remembers each reader's chart views on the server

Date: 2026-12-18 · Status: **Accepted** (owner's request of 18.12.2026: «make the interface remember the choice of the
user in statistics. When the user clicks on … a pie, it has to stay a pie graph until the user changes it. Without any
save buttons … I think we have the same thing for accordions»). Migration `accounts.0009`.

## Context

Every Statistika block can be shown as a table, bars, a ring, lines, stacked or side-by-side bars (17.12.2026, and on
Ülevaade's panels since 18.12.2026). The choice was kept in the browser's localStorage: lost on another device or
browser, and not reset by «Taasta plokkide vaikeseaded». The remembered accordions (docs/adr/0194) already keep a
reader's choice on the server.

## Decision

1. `accounts.ChartViewPreference` holds one row per person and block: `key`, `view`. Keyed to the person the request
   is signed in as (the persona under the shared gate), like `DisclosurePreference`; never read by authorization.
2. **Bounded.** `app.reporting.view_choices.is_known` accepts a metric of the catalogue (Seis, Teemad, Tegevus) or an
   Ülevaade panel (`ulevaade-*`); a view must be one of `charts.VIEW_LABELS`. `POST /konto/vaated/` refuses anything
   else with a 400 before writing; 204 is the only success. Last write wins, one upsert.
3. Only a click is stored. A block nobody switched has no row and opens in its own default.
4. Statistika pages carry the person's views as JSON (`{% chart_views %}`, read once per request); `stat-views.js`
   shows the saved view and posts a new one on click, one request per block at a time, the last choice winning.
   A view kept in localStorage before this release is moved to the server once and then forgotten locally.
5. «Taasta plokkide vaikeseaded» deletes these rows too.

## Consequences

- The view a reader chose follows them to every device and browser.
- The saved view is applied by the script after the page is drawn, as the localStorage choice was; without script
  every block shows its default.
- The table is presentation state with no secret: readable to the MCP role like `accounts_disclosurepreference`, and
  left untouched by a register replacement (`lovable_pilot.OUTSIDE_DATASET`).
