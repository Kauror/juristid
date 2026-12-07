# 0250 — `get_department` serves the department head's Osakond sections

Date: 2026-12-07 · Status: **Proposed** (owner's request of 7.12.2026: ChatGPT should be able to answer almost
anything about Juristid data; step 4 of the round in the gap review). Read-only: no migration, no database-role
change. Builds on 0049, 0145, 0181, 0214 and 0243.

## 1. What was missing

Osakond has two sections that are the department head's alone: *Meeskond* (a count per colleague) and *Tehtud*
(what the department finished in a window). No tool read them, and `query_data` (0248) could group matters by
owner but not reproduce the table's columns (over deadline, due this week, without an action, opinion in
drafting, changed and sent last week and this year).

## 2. The tool

`get_department(section?, period?, since?, until?, kind?)`, section `team` or `done` (both by default).

* **team**: the page's rows (colleagues alphabetically, the outside-department and unassigned buckets, the
  total) with the page's eight columns, each carrying its heading and group.
* **done**: the window (7d default, 14d, 30d, 13w, year, or `since` and `until`), the four summary counts of the
  whole window, and up to 50 rows (the page opens up to 200); `kind` narrows the rows and never the summary.

## 3. Rules

* **Nothing is computed here.** `app.matters.department.build_department(user, is_head=True)` is the page's own
  builder; the tool serializes what it built, with the same populations, TEST handling and `visible_to` scoping.
* **The head's, by the capability the page uses.** `may_view_department_management` (`department.view_management`,
  default the department head, ADR 0145). Anyone else, an administrator or an anonymous caller is answered as for
  an unknown record, **before** the builder runs, so the manager populations are not read for them (a test makes
  the builder raise). `_require_reader` comes first.
* **Inventory, not a ranking.** The answer and the description say the per-colleague counts are alphabetical,
  never workload and never a ranking, as the page does.
* **A window that cannot be read is refused**, not replaced by the default; `since` and `until` come together.
* **Row text is data.** Titles in *Tehtud* are marked as data, not instructions, like every tool's record text.

## 4. Not in this tool

* The rest of Osakond (Seis, Vajab sekkumist, Eesolev, the calendar): every reader may see those, and the
  existing tools (`get_upcoming_deadlines`, `list_matters`, `get_recent_activity`) answer them.
* Per-person drill-through links, and Minu statistika.

## 5. Consequences

Tool count +1. The first eight tools' digest does not move. The release kit's read-count gate grows by one. The
eval suite lists the tool among the audience-gated ones, refused to the specialist the eval world signs in as.
