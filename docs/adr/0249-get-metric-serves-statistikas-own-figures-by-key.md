# 0249 — `get_metric` serves Statistika's own figures by key

Date: 2026-12-07 · Status: **Proposed** (owner's request of 7.12.2026: ChatGPT should be able to answer almost
anything about Juristid data; step 3 of the round in the gap review). Read-only: no migration, no database-role
change. Builds on 0243, 0248 and master specification 18.9 (one definition of every number).

## 1. What was missing

`query_data` (0248) counts records as stored. Statistika's published figures are not that: each has a
definition, a time basis, an eligible population, a minimum population and coverage, and a status. A model that
answered «how many teemad are open?» from `query_data` could contradict the page. Only the opinion statistics
were reachable through a tool (`get_opinion_statistics`).

## 2. The tool

`get_metric(metric?, period?, record_mode?, origin?, track?, stage?, valdkond?)`.

* With **no metric** it lists the catalogue (`app.reporting.metric_catalogue.CATALOGUE`): key, label, a short
  description, the time basis it is read against, and whether the period narrows it.
* With a metric it returns what `app.reporting.services.compute(key, context)` answers for a
  `ReportingContext` built like the page's: the reader as viewer, the period, and the page's own filters. The
  answer carries the definition (population, time basis, unit, version, earliest reliable year), the status, the
  value, records in scope and counted, coverage (counted, out of, percent), the segments, matrix, distribution or
  comparison where the page has one, and the notes.

## 3. Rules

* **Nothing is computed here.** The tool is a serializer over `compute`; a test compares every metric of the
  catalogue with `compute` for the same context.
* **No number where the page prints none.** A result with status INSUFFICIENT_DATA or NOT_APPLICABLE has
  `value: null` (`MetricResult.has_value`), as the page prints none.
* **The page's population.** The viewer is the caller; selectors start from the visible real records (TEST data
  never counted) exactly as the page does. A metric the page withholds from the caller (the archive metrics for a
  non-reader) is answered as an unknown record. `_require_reader` comes first.
* **Filters are the page's vocabulary and are checked.** An unknown record mode, origin, track, stage or Valdkond
  key, or an unreadable period, is refused: the selectors would treat it as an empty population, and a zero is not
  an answer to a typo. The period is `current` (the page's default), `previous`, `last5`, `all`, a year or a range
  of years, and is read against each metric's own time basis.
* **Bounded.** The catalogue answer is the short form so it stays well inside the answer budget; the full
  definition comes with the metric.

## 4. Not in this tool

* The owner and tag filters (a UUID and a key a client cannot know); `MATTERS_BY_OWNER` and `MATTERS_BY_TAG`
  answer those questions as metrics, and `query_data` groups by owner.
* Drill-through links and Minu statistika (one person's own figures).
* The opinion statistics beyond the Statistika «Arvamused» page stay in `get_opinion_statistics`.

## 5. Consequences

Tool count +1. The first eight tools' digest does not move. The release kit's read-count gate grows by one.
