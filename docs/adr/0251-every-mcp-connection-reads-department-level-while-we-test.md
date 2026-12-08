# 0251 — Every MCP connection gets the department-level reads while we test (`MCP_OPEN_READ`)

Date: 2026-12-08 · Status: **Proposed** (owner's request of 8.12.2026, in the thread: "since we are in
development … let's make it free for all, except changing a topic, assigning a task, basically writing to the
app"). Read-only: no migration, no database-role change, no write-tool change. Builds on 0049, 0145, 0181,
0185, 0189, 0243, 0245 and 0250.

## 1. What was wrong for the testing phase

Three read paths follow the head's rules, which is right for the web pages and wrong for what the owner wants to
test through ChatGPT. «What did the whole department do last week?» (`get_department`, `scope=department` on
`get_recent_activity`) is the head's alone. The Monitooring candidates («Uued eelnõud», the Riigikogu invitations)
answer only once the head opened the page to everyone. And «what did Marko do last?» could not be asked at all:
the activity feed had no actor filter.

## 2. The switch

`MCP_OPEN_READ` (environment, default **off**, read through `settings.MCP_OPEN_READ`). One module,
`app/mcp_server/access.py`, holds the two questions every reader asks:

* `may_read_department(user)`: the switch, or `department.view_management` (the head). Used by
  `get_department` and by `get_recent_activity` with `scope=department`.
* `may_read_candidates(user)`: the page's own audience rule (`candidate_notices.may_see`), or the switch for a
  caller who reads business content. Used by `list_draft_candidates`, `get_draft_candidate`, the candidate
  and invitation hits of `search_everything` and `search_records`, and `query_data`'s `draft_candidates`.

Off, nothing changes. Restoring role tiers later is removing the variable from `juristid-mcp.env` and
restarting `mcp`; the code keeps the page's own rules as the default.

## 3. What the switch does not touch

* **Writes.** The write tools, the write scope, the grant, the approval page and the gateway never read it
  (a test pins that). Nobody gets a write tool because of this; the owner connects those people one by one.
* **Who may read at all.** Every reader still starts with `_require_reader` (business-content roles only); an
  administrator without a business role gets nothing either way.
* **The Teema visibility rule** (`visible_to`, 0181): rows and records are the same ones `get_matter` opens.
* **The opinion archive.** Archive metrics keep their own access rule (0175); this decision does not widen it.
* **The head's rows are not a ranking.** `get_department`'s answer still says a count per colleague is
  inventory, not workload.

## 4. The actor filter

`get_recent_activity(actor=…)`: part of a colleague's name, at least two characters, every word must be in the
display name, case and accents ignored. It narrows the page's own rows by the person the record names
(an entry's author, a step's creator …); a row with no actor (an arrival date) never matches. It applies after
the 400-row read cap, as `kinds` and the dates do, and the answer already says so.

## 5. Risk, and how it ends

Every connected account can now read colleagues' counts and activity. That is the owner's decision for the
testing phase, taken knowing the connections are the owner's own colleagues'. The follow-up is role tiers:
the switch is replaced by a per-grant level before the connector is offered beyond the testing group.
