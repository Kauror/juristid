# 0214 — Statistika opens on Koda's opinions, read from Juristid's own records

Status: Accepted (owner, 2026-11-16)

## Context

After the Lovable register replaced the pilot data (r43/r44) and the nightly
synchronisation went to APPLY (14.11.2026), Statistika's first page counted
almost nothing a lawyer recognises. For 2026 it showed «Uued teemad kuude
kaupa: 0», every Teema «Klassifitseerimata» by Valdkond and 248 of 264 with
«Menetlusliik määramata». Its metrics were written for Teemad created inside
Juristid and for `Submission` rows with a file; production holds 2 369 Teemad
from the register and no `Submission` at all.

The department's working statistics are the ones on the Lovable register's
«Statistika» page: opinions sent in a period and its comparison, month by
month and by lawyer, and the long view from 2011 (sent per year, days given to
answer, share sent by the deadline, share of EU topics, Koda's own
initiatives) with records.

The owner's conditions:

* the same statistics, built on Juristid's own structure of data;
* **nothing may depend on Lovable** — the register is being phased out;
* Valdkond and «who asked» are not in the register's data and wait.

## Decision

1. **`/statistika/` is a new page about Koda's opinions**
   (`reporting:dashboard`, `templates/reporting/dashboard.html`). The page it
   replaced there — counts of Teemad, the rail, «Inimesed» — is unchanged at
   `/statistika/seis/` under its old route name `reporting:overview` and the
   tab «Seis».

2. **One reader of sent opinions** — `app.reporting.opinions.opinion_facts`.
   It is the only place that knows where a sent opinion is recorded, and it
   reads three records, all of them tables of this application:
   a sent `Submission`; an `Arvamuse tähtaeg` a person ended as answered
   without a document; and the imported statement «välja saadetud»
   (`LovableOpinionOutcome`, current row, SENT). The synchronisation's own
   endings are left out so one act is one fact. Nothing queries Lovable; when
   it is switched off the imported rows remain as history and new opinions
   arrive as `Submission`s through the same reader.

   The owner chose this over converting the 2 330 imported statements into a
   new native record now: no data conversion and no change to the live
   synchronisation. The conversion stays possible later behind the same
   function.

3. **This amends two earlier rules, for this page only.**
   * `ResponseDeadlineOutcome.ANSWERED` and the imported outcome «count in no
     statistic» (ADR 0213 §10): they are now counted by `opinion_facts`. The
     catalogued metric `SUBMISSIONS_SENT` is unchanged and still counts
     `Submission`s only.
   * «No chart, no target, no comparison with a colleague» (02-EKRAANID §E,
     master specification 18.8): the page draws column charts and lists sent
     opinions by lawyer, because that is the statistic the department reads
     today. It ranks nobody and sets no target: a lawyer's row is a count, in
     the order every breakdown uses.

4. **Definitions** (`app.reporting.opinion_stats`), the register's restated on
   Juristid's fields: an opinion counts on the day it went out; periods are
   rolling 3/6/12 months (default 12), a calendar year or two dates, compared
   with the span before (3, 6, custom) or the same dates a year earlier (12,
   year); the long-term trends group by the Teema's reference year — days
   given = `Arvamuse tähtaeg` − `Matter.received_date`, EU = the Teema's
   legal instrument is one of the four EU types, own initiative =
   `Track.KODA_INITIATIVE`; the lawyer is the Teema's `owner`, else its
   `former_owner_name`.

5. **Charts are server-rendered markup**, like every chart before them
   (`app/reporting/charts.py`): a column is an element with a height and each
   month's column links to the opinions it counted
   (`reporting:opinion_rows`). No chart library and no script.

6. **Every count of sent opinions reads the one reader** (owner, 2026-11-19;
   quality audit Q1, QA26-DATA-01 and QA26-DUP-01). §3's «for this page only»
   left Seis and Tegevus, Osakond and Minu asjad counting `Submission`s alone, so
   one question had two answers under one label (2026: 227 on this page, 96 on
   Seis and Tegevus). Now every «arvamusi välja» count — Seis's strip and
   «Aruandlus» rail, Tegevus's trend, same-period comparison and month × year
   table (`SUBMISSIONS_SENT*`, version raised), Osakond's week figure, team
   table and rail, Minu asjad's person figures — reads
   `reporting.selectors.sent_opinions` / `opinions.sent_between` and links to
   `reporting:opinion_rows`, which holds exactly what it counted (the list
   narrows by period and owner, `?vastutaja=<id>`; a figure under any other
   filter carries no link). The reader keeps TEST Teemad out (`real_data`) and
   «no comments» answers out (ADR 0174 §4); a withdrawn opinion went out on its
   day and stays counted (ADR 0092 §3). What only a `Submission` has stays on
   `Submission`: recipients, kind, file, `/statistika/arvamused/` and its CSV,
   Osakond's Tehtud list and «Muudatused» — lists of documents registered in
   Juristid, not this count.

7. **Each panel has one chart spec, and a record opens what explains it**
   (*Proposed — overnight development 25.11.2026, subject to owner review*;
   UX-008). `app.reporting.chart_spec` describes every panel — title, period,
   active filters, categories, series with their values and units, legend,
   coverage notes, the unfinished year, unknown values kept as `None` — built
   from the `opinion_stats` results the page already has; it counts nothing
   again. The page takes its panel titles, legends and anchors from the spec,
   and the downloads (§8 when it lands) draw and tabulate the same spec, so
   the page and a file cannot disagree. `opinion_views.figures` works the
   results out once per URL state for the page and for any download of it.
   A record card is a link: the record year of sent opinions opens that
   calendar year on the page (`#stat-kuud`), the record month opens the
   opinions it counted (the month columns' own `opinion_rows` link), and a
   record read from a long-term trend opens the trend with that year's column
   marked (`#trend-<key>-<year>`). The lawyer, the period and the trend range
   travel with the link. **A tie links every tied period** — the first three in
   the card, the rest behind «+N» — and no tied year or month is chosen for
   the reader. No definition, count or rounding changed; `Record.when` reads
   as before.

   **Zero and unknown** (*Accepted by the owner 25.11.2026 with the r93 release; developed in the corrections round 25.11.2026*). `opinion_stats.records` used to drop every falsy year
   (`if bar.value`), so a measured 0 was treated like «andmed puuduvad». It
   now drops only unknown years (`None`); each metric was checked against its
   definition, and no definition changed:
   * *Lühima tähtajaga aasta* (`days`, lowest median of deadline − arrival,
     complete years) — a median of **0 days** is a measured value (the
     deadline fell on the day the topic arrived; `_days_given` keeps `>= 0`),
     so a 0-day year now holds the record. This is the only record whose
     result changes, and only when such a year exists.
   * *Rekordaasta* (`sent`), *Koja omaalgatuste rekordaasta* (`koda`),
     *tähtaegsete osakaal* (`ontime`), *ELiga seotud osakaal* (`eu`) — highest
     values. A 0 is a measured value and is printed as 0 in the trend, in the
     SVG/PNG and in Excel, but a highest value of 0 means no year achieved
     anything, so no record is named (as before). A year without data
     (`None`) is never compared.
   * *Rekordkuu* (`month`) counts sent opinions per month; a month without
     one never outranks a month with one, so it is unchanged.
   Monthly column charts print no label over an empty (0) column, on the page
   and in the SVG alike; the column's title, the hidden text and the Excel
   cell hold the 0. Monthly counts are never unknown.

8. **Each chart panel can be downloaded, from its spec** (*Proposed — overnight
   development 25.11.2026, subject to owner review*; UX-005). A small «↓» menu
   in each panel head offers PNG, PNG (läbipaistev), SVG and Excel; the three
   tables (liik, valdkond, saatja) offer Excel only. `reporting:chart_svg` and
   `reporting:chart_xlsx` (`/statistika/joonis/<paneel>.svg|.xlsx`, GET) read
   the page's own URL state through `opinion_views.figures`, so a file holds
   exactly the reader's scope and the panel's numbers. The SVG
   (`app/reporting/chart_svg.py`) is self-contained — no script, link, font or
   CSS variable — in neutral print colours, white or (`taust=puudub`) with no
   background, and carries the title, period, filters, legend, values, notes
   and «Allikas»; an unknown value is no column and «—». A PNG is that SVG drawn
   on a canvas at 2× in the browser (`static/js/chart-download.js`, loaded as a
   same-origin image under the existing CSP; no server image library, no native
   dependency). The workbook (`app/reporting/chart_workbook.py`, through
   `app.core.xlsx_safety`) has «Andmed» — the spec's values, a blank cell for
   unknown, never 0 — and «Teave» — title, period, filters, notes, scope and
   time. Every file is recorded with `record_export` (`reporting.chart.<key>`,
   format svg, png or xlsx). No migration, no new dependency.

## Alternatives considered

* **Convert the imported statements to a native record now** — cleaner end
  state, but a production data conversion plus a change to the synchronisation
  two days after APPLY began. Deferred, not rejected.
* **Read Lovable's own statistics** — refused by the owner's condition.
* **Extend the metric catalogue** — its `ReportingContext` (period by
  reference year, record mode, provenance) does not express rolling months or
  a comparison period; forcing these figures into it would have changed every
  catalogued metric's filter contract.

## Consequences

* Figures match the register's for the Teemad Juristid holds; 154 historical
  register topics that were never imported are not counted.
* `opinion_facts` reads every visible Teema's facts on each request (a handful
  of queries, ~2 400 rows). Acceptable now; a cache or a snapshot is the next
  step if the page slows.
* Valdkond, «who asked» and semantic analysis are not on the page: the data
  does not exist yet.

## Reversibility

The old first page is intact at `/statistika/seis/`. Pointing the navigation
back at `reporting:overview` restores the previous behaviour; nothing was
migrated and no data was written.

## Amendment 2026-11-29 (r101 candidate, *subject to owner review*) — §6 applied where it was missed

The r99 audit (J-01: DATA-01, DATA-02, DATA-05, CODE-02, CODE-03) found «arvamust välja»
figures still counting `Submission` rows: Osakond *Tehtud*'s summary and *Muudatused*' KPI and
per-Vastutaja column (production 29.11: 0 this week beside the strip's 5; 2026: 102 vs 233),
Tegevus's CSV, the report builder and the MCP Teema snapshot. No rule changes; §6 is applied:

* *Tehtud*'s «N arvamust välja» and *Muudatused*' «Välja saadetud arvamused» (KPI and the
  per-Vastutaja column, still by the Teema's current owner) count `opinion_facts` for the
  window. *Tehtud*'s «Arvamus välja» **rows** stay the documents registered in Juristid, as
  this section says, so a period can count more opinions than it lists rows of.
* Tegevus's «Laadi CSV» is the facts its «Saadetud arvamusi» card counts
  (`reporting:export`, slug `saadetud-arvamused`, with an `allikas` column); the registered
  documents' CSV stays on «Arvamuste loend» (`arvamused`). «Teemad arvamuste arvu järgi»
  keeps counting registered documents and its zero bucket now says so («Juristidis
  registreeritud arvamust ei ole»).
* The MCP Teema snapshot's `counts.opinions_sent` is the Teema's facts, with
  `opinions_sent_by_source`; the report builder proposes the non-document facts as its
  fifth source (ADR 0199, amendment of the same day).
* Each page builds the department-wide facts once per request and passes them down (audit
  PERF-01; tested on Osakond, Muudatused, Minu asjad, Minu statistika, the week records page
  and Statistika). No cache outlives the request.
* «Välja saadetud arvamused» shows each row's record (`OpinionFact.source_label`).

What counts (note-only answers, answered-then-registered, the Postipoiss join) and whose an
opinion is on Osakond and Minu asjad (current owner, §4 and ADR 0223 §9, vs the sender) are
unchanged and left to the owner (`_worklogs/overnight-2026-11-29-30/decisions/J-05.md`,
`J-04.md`).

## Amendment 2026-11-30 (r104, owner decisions J-04 and J-05 approved 30.11.2026)

Owner policy: `_worklogs/r103/OWNER-DECISIONS.md` J-04 option A, J-05 FUNB-01 alternative 2,
FUNB-03 alternative 3, FUNB-07 alternative 2, and an audited correction of a mistaken
registration. Every figure still reads `opinion_facts` and nothing else (§6). No retrospective
correction and no re-import: each rule governs what is recorded from r104 on.

1. **§2–§3, source 2 — a note-only «Vastatud» says how and when (FUNB-01).** Ending a request
   «Vastatud» without naming a sent `Koja arvamus` asks «Kuidas vastati» (kirjalikult ·
   suuliselt) and «Millal vastus läks» (default today, never in the future). Stored on
   `MatterResponseDeadline.answer_kind` / `answered_on` (migration `matters 0054`, additive,
   `db_default=''` so code without the columns still inserts). A **written** answer is a sent
   opinion dated `answered_on`; an **oral** one (meeting, call, hearing) ends the request, reads
   «Vastatud suuliselt» in its history and is **not** an opinion. A row with neither (written
   before r104, or by the synchronisation, an importer or an API caller that does not ask) keeps
   this ADR's original rule: the ending day. Production had 0 such rows on 29.11.
2. **One answer, one opinion (FUNB-03).** `+ Koja arvamus` offers each request on the Teema
   ended «Vastatud» without a document (not oral, not the synchronisation's) as «See arvamus oli
   vastus tähtajale …». Ticked, the request names the new submission
   (`response_deadlines.link_answer_to_opinion`, `RESPONSE_DEADLINE_ANSWER_LINKED` event), so
   source 2 drops it and source 1 carries its deadline: one fact. The two records must lie within
   seven days (§ADR 0216 §5's window) or the link is refused; nothing is linked by date alone.
   An unticked pair stays two opinions.
3. **A Postipoiss letter never joins a «märkusteta» answer (FUNB-07).**
   `legacy_import.postipoiss._same_act` ignores `NOT_AN_OPINION_KINDS`, so such a letter
   registers its own `Submission`. Letters joined before r104 stay joined.
4. **§6 — an audited correction removes a mistaken registration.** A withdrawal still keeps a
   letter counted on its day. A registration that was wrong (the letter did not go, or it is a
   second record of one already registered) is corrected with «Registreeriti ekslikult»
   (`submissions.services.void_mistaken_registration`): status `IN_ERROR`
   («Registreeriti ekslikult», not historically sent, so out of every count and list), a required
   reason, and a `SUBMISSION_REGISTRATION_VOIDED` event with actor, time, reason and the previous
   status, drawn as its own line in `Teema käik` (words and line superseded by docs/adr/0120,
   amendment of 2026-12-22: «Kustutatud», in the change log only). The `SUBMISSION_SENT` event, the file and its
   evidence stay. Migrations `submissions 0012` and `audit 0044` change choices only (no SQL).
5. **Labels (FUNB-02 remainder).** A registered opinion that is a Postipoiss letter
   (`channel = "Postipoiss"`) reads «Postipoissi ajalooline kiri», and a registered row in
   «Välja saadetud arvamused» links to its opinion on the Teema. Counts unchanged.
   **Amended 2026-12-28 (owner):** the list no longer writes «Postipoissi ajalooline kiri» or
   «Registri ajalugu (imporditud)» on a row; the CSV still names the record.
6. **§4 — attribution labelled (J-04 option A).** Unchanged rules; Osakond's Meeskond says under
   the table that ARVAMUSI VÄLJA counts by the Teema's current owner, the Minu asjad foldout says
   the same, and Minu statistika's ⓘ says a later hand-over does not move its figure.

Still open for the owner: a source filter on «Välja saadetud arvamused», a source column in the
chart workbooks (they hold aggregates, not rows), offering the FUNB-03 link at the other
registration doors (Dokumendid «Registreeri saatmine», «Märgi saadetuks»), asking how and when in
the MCP write tool, and enforcing `earliest_reliable_period` in `selectors.base`.

## Amendment, 2026-12-24: the turn of the year

- **§7 — the *ELiga seotud osakaal* record waits for the year to end**, as the on-time share and
  the days do. It is a share: the first Teemad of January could make it 100%. *Rekordaasta* and
  *Koja omaalgatuste rekordaasta* are counts, which only grow, and may still name this year.
- **«Viimased 3/6 kuud» on a month's last day are whole months**, and so are the months they are
  compared with: on 31.12.2026 the six months are 1.7–31.12 and the earlier ones 1.1–30.6 (the
  earlier side began on 31.12.2025).
- **`NEW_NATIVE_MATTERS_YOY_CHANGE` answers `INSUFFICIENT_DATA`** until Teemad have been created in
  Juristid all through the earlier period, and `get_metric` gives no comparison without a value.

## Amendment 2026-12-29 — «Seis» ends, its column stands on Ülevaade; «Kokku» rows; fewer filters

Owner, 29.12.2026 (feedback given in the application, and his answer that the column stands there for every period).
Amends §1.

- **The tab «Seis» is gone.** Its right-hand column («Praegu», «Aruandlus <aasta>», «Inimesed», «Laadi CSV») stands
  beside Ülevaade's tiles and first month panel, whatever the period (`opinion_views.side_column`,
  `templates/reporting/_side_column.html`; under 1100 px it follows them). The populations, definitions and links are
  the ones it had: «Praegu» is today, «Aruandlus» this calendar year, «Inimesed» the page's period, all narrowed by the
  page's person. A person who left before Juristid has no account to ask the register's lists for, so no column.
- Its strip of four figures and its tables are not carried over: Ülevaade, Teemad and Tegevus hold those counts.
- `/statistika/seis/` (`reporting:overview`) redirects to Ülevaade with the period and the person it can show.
- **«Kokku» is the last row** of the act-type, Valdkond and sender tables and of the two month tables, when there is
  more than one row. In the first three it is the period's own figures (the tiles), never the rows added up, because a
  Teema may stand in two rows; shares and days are the period's share and median. In the month tables it is the sum.
- The titles «Kui palju aega vastamiseks anti» and «Saadetud ja saatmata jäetud» are now «Aega vastamiseks» and
  «Saadetud ja saatmata».
- The filter panel offers no «Kirje liik», «Päritolu» or «Silt» on Teemad and Tegevus; Haldus's data pages keep the first
  two. A link that carries one still narrows, and its chip still removes it.
