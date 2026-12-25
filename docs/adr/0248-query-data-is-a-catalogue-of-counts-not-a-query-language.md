# 0248 — `query_data` is a catalogue of counts, not a query language

Date: 2026-12-07 · Status: **Proposed** (owner's request of 7.12.2026: ChatGPT should be able to answer almost
anything about Juristid data; step 2 of the round in the gap review). Read-only: no migration, no database-role
change, no raw SQL. Builds on 0185, 0243, 0245 and 0247.

## 1. What was missing

Questions of the form «how many…», «per lawyer / year / month / valdkond», «which matters are…» need counts,
groupings and comparisons over any condition. The existing tools answer a fixed question each; a list tool
returns rows, and counting rows by paging through them is slow and wrong at the edges.

## 2. The tool and what it is not

`query_data(entity?, filters?, group_by?, metrics?, order_by?, limit?, include_test_data?)`.

It is **not SQL and not a generic ORM bridge.** The caller names an *entity* from a catalogue written in code
(`app/mcp_server/query_data.py`): `matters`, `opinions`, `important_dates`, `engagements`, `draft_candidates`,
`register_findings`. Each entity lists its fields, each with a kind (text, enum, int, date, bool), the operators
that kind accepts, and, for enums, the allowed values. A call with no entity returns that catalogue, so the model
learns the vocabulary from the tool. Anything not in it (an entity, a field, an operator, an enum value, a
granularity, a metric) is refused with the catalogue's own words before a query is built.

Operators: `eq ne in contains gt gte lt lte is_null` (by kind). Group by up to two fields; a date field may be cut
`:year`, `:month` or `:day`. Metrics: `count` (distinct records), `count_distinct`, `min`, `max`, and `sum`/`avg`
only on a field marked as a quantity (today: an engagement's response count).

## 3. Rules

* **Rows are scoped first.** Each entity starts from the queryset the app reads that record through:
  `Matter.objects.visible_to(user)` (every record mode since the 19.12.2026 accuracy audit, A-1: the FULL-only base
  left the register archive out of counts Statistika includes; `record_mode` is a field to filter or group by), `Submission.objects.visible_to(user).historically_sent()`,
  `MatterImportantDate`/`MatterEngagement .visible_to(user)` (removed rows excluded), `watch.pending_for(user)`
  for register findings, and the Monitooring audience rule (`candidate_notices.may_see`) for draft candidates;
  a caller outside that audience is answered as for an unknown record. Filters, groups and counts are applied to
  that queryset, so a count never includes a record `get_matter` would refuse. `_require_reader` comes first.
* **Aggregates only.** The answer is group values and numbers; it holds no titles, notes or document text. A
  text field can be filtered by a word (`contains`, two characters or more) but is not returned, and `title` cannot
  be grouped. For rows use `search_everything`, `list_matters` or `get_matter`.
* **Bounded.** At most 8 filters, 2 group-by fields, 4 metrics, 50 values in an `in`, 100 groups, and an 8-second
  statement timeout, tighter than the `mcp` role's own 60 s (a client can call the tool in a loop on a shared
  database). The timeout is set by `bounded_statement_timeout` (`app.core.statement_timeout` since ADR 0281), a context manager in the database-role
  module, the one place in the server package the raw-SQL guard allows; `query_data` itself speaks no SQL. A cut-off
  query is refused with a hint to narrow it. The transport's read budget and call timeout still apply.
* **Logged.** Every call writes one structured line to the `app.mcp_server.queries` logger (user id, entity, the
  filters with their values, grouping, metrics, matching records, groups returned, database and total time). The
  transport already logs the tool call itself (`app.mcp_server.calls`). No new table, so no migration; the line
  is in the application log the nightly retention already covers.
* **TEST data is off** unless `include_test_data` is true.
* **A count is a count of records as stored.** Statistika applies its own population rules (`app.reporting`;
  master specification 18.9). Every answer says so and names `get_opinion_statistics` and `get_metric` for the
  official figures, so the tool never competes with them.
* **Many-to-many fields are honest.** Grouping by a multi-valued field (sender, valdkond, silt, recipient) counts
  a record once in each of its groups; the answer says the groups can add up to more than `matching_records`.
  `sum`/`avg` are refused together with such a field.
* **A filter on a many-to-many field tests the record** (amended 10.12.2026, audit A-14). `eq`, `in` and
  `contains` keep a record with at least one matching value; `ne` keeps a record with no such value (one
  with no values at all included); `is_null` true keeps a record with no values. Each filter is its own
  `EXISTS`/`NOT EXISTS` over the already-scoped record, so two filters on one field mean «has X and has Y»,
  and a record tagged X and Y no longer survives «not X» through its Y row. Grouping by the field still shows
  every value of a kept record.

## 4. Not in this tool

* People as an entity: «matters per lawyer» is `matters` grouped by `owner`; a list of accounts adds nothing and
  exposes more.
* Statistika's own figures (`get_metric`, the next PR) and the Osakond head's read model (a PR after).
* Anything administrative (Haldus, sign-in, tokens, AI usage, notifications): the `mcp` database role can read
  those tables, so the catalogue's silence is the control, and a test pins the entity list.

## 5. Consequences

Tool count +1. The first eight tools' digest does not move. The release kit's read-count gate grows by one.
The catalogue grows by adding an entity or a field in one file, with its access rule, in a reviewed PR.
