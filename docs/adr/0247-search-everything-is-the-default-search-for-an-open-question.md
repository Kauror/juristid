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
* **Range and order before the cut.** The date range and the date order are SQL conditions on the authorized
  ranked queryset (`search_pool`, `record_day_expression`), so the best 100 are taken *after* them: «everything
  about X since October» cannot lose a newer, less relevant record, and `sort=date` is truly newest first. Pages
  are 20, five of them. When more than 100 match in a source, `pool_limit_reached` and a note say so and name the
  way out (`kinds`, a narrower range or query, `search_records` for the full ranked list).
* **Dates are the record's own** (`_source_dates`): an entry's day, a sent opinion's send date, a document's
  acquisition, an engagement's day, and so on. A record with no date of its own is left out when a date filter is
  given and sorts last under `sort=date`.
* **Three kinds the index does not hold**, each found by title words, each in its page's own audience, each with
  the same range and order in SQL: `DRAFT_CANDIDATE` and `RIIGIKOGU_INVITATION` (Monitooring «Uued eelnõud» and
  «Riigikogu»; `candidate_notices.may_see`: the head, or everybody once the head opened the pages) and
  `REGISTER_FINDING` (pending findings on open Teemad the caller may open: `watch.pending_for`, the population
  `get_matter` lists, labelled `is_fact: false`; ones the model judged unrelated are left out). Anyone outside the
  audience gets none and is not told any exist. The model's judgement is labelled `model_assessment`.
* **Access.** `_require_reader` first (an administrator gets NotFound). Every indexed hit passes the index's
  authorization; nothing here widens it.

## 3. Choosing between the tools (said in the descriptions)

`search_everything` is the default for «what do we have on X?»; `search_records` is for one kind, one matter or the
full ranked list; `query_data` (0248) is for counts and groupings.

## 4. Consequences

Tool count 19 → 20. The first eight tools' digest does not move. The release kit's read-count gates go from 19 to
20 when this ships.

## Amendment 27.12.2026: one subject under its several names

`search_everything` says two things beside its rows, for ChatGPT as for «Küsi», which had them of its own
(`mcp_server.subjects`):

- **`search_also`**: the subject's other names, from a short fixed list.
- **`sent_opinions`**: koda's own sent opinions on the subject, ten newest and how many in all. They are found by the
  title, the Teema's title and the summary, and by the subject words an AI gave the opinion (ADR 0255, amendment of the
  same day). When those words name more than 60, only the opinion's own words count. The answer says that being listed
  is no evidence of what an opinion says.

### 28.12.2026: the ordinary search box too

Owner, 28.12.2026: the box «should also find [opinions] by meaning if it doesn't use AI, meaning that it's indexed».

- The words are in the opinion's own row of the search index, in a column of their own (`subject_text`), and in its three
  word vectors at the lowest weight. The box, the search in Teemad and `search_everything` therefore find the opinion
  through the index they already use. No search asks a model: the words were stored beforehand.
- They come after the opinion's title, addressees and names. No excerpt quotes them.
- Words of a letter since replaced or made «Piiratud» are not indexed, and leave the index when that happens.
- `INDEX_VERSION` does not move and no rebuild is owed: no opinion had such words before, so the rows already written
  hold what a rebuild would give them. Loading the words writes the opinions' own rows again.
