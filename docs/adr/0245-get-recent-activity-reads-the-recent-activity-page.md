# 0245 — `get_recent_activity` reads the «Viimased tegevused» page, not a second feed

Date: 2026-12-07 · Status: **Proposed** (owner's request of 7.12.2026: a sixth MCP read tool that uses the same
data source and logic as «Viimased tegevused» on Minu asjad). Read-only: no migration, no database-role change.
Builds on 0243 (the three rules every added tool keeps) and 0185 §2.

## 1. What it answers

«What happened in my topics this week?», «did anything move on 2026_225?», «what did the department do since
Monday?». Each row carries the topic, the date, an event type and the actor.

## 2. Same list, one builder

`app.matters.recent_activity.build_recent_activity` is the page's builder. The tool calls it and never recomputes
it, so the page and the tool cannot disagree. Two small additions, neither changing the page:

* `limit` and `department` parameters (defaults reproduce the page exactly).
* `ActivityRow.kinds`: the machine codes of the `ActivityBasis` values a row groups, so the tool can filter by
  event type without parsing the printed label.

## 3. Scope and authorization

* `scope="mine"` (default): the caller's own topics, as on the page.
* `scope="department"`: every topic the caller may see, **head of department only** (`candidate_notices.is_head`,
  the page's own audience rule). A specialist or reader asking for it gets `InvalidArgument`, not an empty list.
* The reader requires business-content access first (`_require_reader`; an administrator gets NotFound).
* Defence in depth: every row is re-checked against `Matter.objects.visible_to(user)`, the rule `get_matter` uses,
  so the tool never returns a topic `get_matter` would refuse. Authorship does not authorize: a collaborator removed
  from a restricted topic loses its rows.
* TEST data is excluded unless `include_test_data` is set (master specification 18.9).
* The detail text of an event is omitted; the row says what happened and where, `get_matter` says the rest.

## 4. Filters and paging

`since`/`until` (dates) or `days` (1–400, not together with `since`), `kinds` (the eleven basis codes), and
`page` (20 rows a page, five pages). The builder reads at most 100 rows; when that bound is reached the answer
says `read_limit_reached` so a model does not take the end of the list for the end of the history.

## 5. Consequences

Tool count 18 read → 19. The first eight tools' `tools/list` digest does not move. The release kit's read-count
gates go from 18 to 19 when this ships.

## Amendment 2026-12-16: `matters_total`

The answer also says how many different Teemad the filtered activities are on, over every page
(`matters_total`, next to `total`). The owner asked «Küsi» which Teemad were active in two weeks
and got «umbes kolmekümnel teemal»: the tool gave 39 activities on two pages and no count of
Teemad, so the model tallied rows and hedged. The data held 28. A count a client needs is the
tool's to give.
