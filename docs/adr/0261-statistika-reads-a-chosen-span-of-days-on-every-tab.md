# 0261 — Statistika reads a chosen span of days on every tab, and one period set

Date: 2026-12-18 · Status: **Accepted** (owner's request and decisions of 18.12.2026: «every single one of those also
needs a select period selection … maybe you want some specific quarter»; one shared set of quick periods on every tab,
«this year, last 12 months, last 5 years, all years, plus choose a year and choose a period»; no pre-made quarters; in
a chosen span, Teemad count «by the day they arrived»). No migration.

## Context

Ülevaade (`/statistika/`) reads its period as days (`app/reporting/opinion_stats.py`): last 3/6/12 months, a calendar
year, or two chosen days. Seis, Teemad and Tegevus read `app/reporting/context.Period`, which was whole years only
(this year, last year, last 5 years, all, one year), because a Teema's reporting identity is its register year. A
reader who wanted a quarter could not ask for one there.

## Decision

1. `context.Period` may be a span of days (`first_day`, `last_day`). It travels as one URL value,
   `periood=YYYY-MM-DD..YYYY-MM-DD`, so every link, chip, CSV and drill-through that already carries `periood` carries
   the days unchanged. «Vali periood» submits `periood=vali&alates=…&kuni=…`, read once in `from_request` into that
   key. Days are ISO or Estonian, in order, inside the years every dated form accepts; anything else is the default
   period, as an unreadable year always was.
2. «Viimased 12 kuud» (`periood=12kuud`) is the twelve months ending today, a span of days.
3. **Register-year figures count by arrival day inside a span of days.** A register year cannot be cut at a day.
   `selectors.base.in_reporting_year` narrows on `received_date` for a span of days, and `register_url` opens the
   register with `saabus_alates`/`saabus_kuni`, so the list holds the rows the figure counted. A Teema with no
   arrival day is outside every span of days. Whole-year periods are unchanged.
4. Facts with their own day (sent opinions, archive letters) are held to the day: `Period.contains_day`.
5. The quick set on every tab is «Käesolev aasta», «Viimased 12 kuud», «Viimased 5 aastat», «Kõik aastad», plus «Vali
   aasta» and «Vali periood». «Eelmine aasta» leaves the set; a link or MCP call that names it still reads.
6. Moving between Ülevaade and the other tabs keeps the span: a year or whole years as before, the last 12 months as
   `12kuud`, any other span of days as its days.

## Consequences

- A figure over «1.1.2026–31.3.2026» on Teemad and the same days on Ülevaade now answer for the same days.
- A span of days that ends inside a register year counts Teemad that arrived then, whatever year the register filed
  them under; the ⓘ definitions keep naming the register year, which is what whole-year periods still read.

## Amendment, 2026-12-31: buttons say what they do

KO, 31.12.2026: «let's fix them all», on a check of every button's name and effect.

Ajalugu, Andmekvaliteet and Definitsioonid (Haldus) have no period: none of their figures follow one, so a choice changed
the heading alone. The person and «+ Filter» stay on the first two, whose figures they narrow; Definitsioonid has neither.
