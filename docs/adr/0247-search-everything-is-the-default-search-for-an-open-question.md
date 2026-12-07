# 0247 — `search_everything` is the default search for an open question

Date: 2026-12-07 · Status: **Proposed** (owner's request of 7.12.2026: ChatGPT should be able to answer almost
anything about Juristid data; step 1 of the round in the gap review). Read-only: no migration, no database-role
change. Builds on 0185 §2, 0243 and 0245.

## 1. What was missing

`search` and `search_records` already search every indexed kind of record, each hit authorized in the index's own
queryset (the projection stores no visibility; docs/adr/0005, 0013). What an open question needed and neither had:
a **date range**, a **sort by date**, and the **Monitooring draft candidates**, which are not in the projection.
Adding arguments to `search_records` would move the pinned digest of the first eight tools, so this is a tool of
its own.

## 2. The tool

`search_everything(query, kinds?, since?, until?, sort?, page?)`.

* **Same rows as `search_records`.** One shared row builder (`_record_rows`), so a record is described in the same
  words by both tools.
* **Ranked pool.** The 100 best matches are read in one statement; `since`, `until` and `sort=date` act on those,
  20 a page, five pages. When more than 100 records match, `pool_limit_reached` and a note say so, and name the
  way out (`kinds`, a more specific query, or `search_records` for the full ranked list).
* **Dates are the record's own** (`_source_dates`): an entry's day, a sent opinion's send date, a document's
  acquisition, an engagement's day, and so on. A record with no date of its own is left out when a date filter is
  given and sorts last under `sort=date`.
* **Draft candidates** (`kinds` includes `DRAFT_CANDIDATE`, or `kinds` omitted) are found by title words, only for
  a caller `candidate_notices.may_see` allows (the head, or everybody once the head opened the page). Anyone else
  gets none and is not told any exist. The model's judgement on a candidate is labelled `model_assessment`.
* **Access.** `_require_reader` first (an administrator gets NotFound). Every indexed hit passes the index's
  authorization; nothing here widens it.

## 3. Choosing between the tools (said in the descriptions)

`search_everything` is the default for «what do we have on X?»; `search_records` is for one kind, one matter or the
full ranked list; `query_data` (0248) is for counts and groupings.

## 4. Consequences

Tool count 19 → 20. The first eight tools' digest does not move. The release kit's read-count gates go from 19 to
20 when this ships.
