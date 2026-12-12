# 0256 — Every component and its updates are shown in Haldus → Tarkvara versioonid

Date: 2026-12-12 · Status: **Proposed** (owner, 12.12.2026: «in the settings … the updates section where it
shows different components that we have, the underlying technology, if it has updates or not … and it should
remind me»). Builds on 0242 (the update watch) and its amendment of the same day.

## Decision

* **A page.** Haldus → Süsteem ja õigused → **Tarkvara versioonid** (`haldus:software`, `/haldus/tarkvara/`),
  for a verified technical administrator (`may_open_system`, like Süsteemi seis). It lists every component:
  the Python interpreter and the PostgreSQL server this instance runs; every direct Python dependency (Django
  among them) with the version **running here**, the version **locked in the repository** and the newest
  release; every pinned container image; the vendored browser files (htmx); the host's Unraid and Docker
  Engine. Above the list: security advisories, the updates available (patch / minor / major) and the lines
  held by decision (`tools/update_policy.toml`) with the reason. A package whose locked version differs from
  the running one is marked «koodis teine versioon, paigaldamata».
* **The application fetches nothing.** As in 0242, the host reads the public `update-watch` issue. The
  monitor's daily tier now also pipes what it fetched (empty when GitHub did not answer) into
  `docker exec -i <web> python manage.py record_update_watch --unraid … --docker …`. The command stores one
  `WatchReading` (migration `software_updates 0001`, the newest 60 kept): the verdict from the title, the
  fingerprint, the `update-watch-data` block trimmed to names and versions (the issue is public and editable
  by anyone with write access, so nothing in it is trusted or rendered unescaped), the host's versions, and
  why a reading could not be understood. A failed hand-over is noted in the monitor's log, not alerted: the
  page then shows an old reading as old.
* **Never shown as current when it is not.** No reading, a hand-over older than 36 hours, an unreadable one, or
  a watch whose last run is more than 3 days old is said in one sentence at the top, and the overview line is
  «teadmata».
* **The reminder.** Haldus → Ülevaade gets a «Tarkvara versioonid» line: an advisory or any waiting update
  needs attention («Uuendusi saadaval 9 (anthropic, django, django-stubs…); turvateateid pole.»), all current
  is OK. Telegram carries the same news through the monitor's `update_watch_new` (0242 amendment).

## Not done here

Nothing is updated from the page. The latest Unraid and Docker versions are not looked up: Unraid's own update
notice says that. The optional model assessment of whether an update is needed is a separate decision.

## Amendment, 12.12.2026: an optional model assessment, off by default

The owner: «the internal API Claude could actually analyze if we need changes or if we need those updates».

* **One switch, off.** `AssessmentSetting` (migration `software_updates 0002`, one row created **off**), switched
  on the same page by a verified technical administrator; the change and its actor are kept. «Küsi uus
  hinnang» asks again for an unchanged reading.
* **Where the model is asked.** Not from the page: the model's key lives only in `config/register-watch.env`.
  The monitor's daily tier, with `MONITOR_AI_ENV_FILE` set to that file, runs
  `docker exec --env-file … <web> python manage.py assess_software_updates` right after the hand-over. The
  command does nothing while the switch is off, when nothing is waiting, or when the newest findings were
  already assessed and no new assessment was asked for. So at most one request per change of the findings.
* **What is sent.** Component names, versions, update kinds, advisory ids, the held lines with their reasons and
  the project's standing rules (Django 5.2 LTS until 6.2; images only in a maintenance window; development
  tools never reach production). No business data, no host detail, no secret. The request is recorded in the AI
  usage ledger as service `software_assessment` (migration `ai_usage 0002`, choices only).
* **What comes back** is one item per update and a «Kokkuvõte»: verdict (now / next release / can wait / do not),
  why, what it would change, risk. It is stored with the reading it judged, shown on the page as Claude's
  advice with its date and model, and one INFO `update_assessment` names what to take now and next. Nothing is
  updated because of it. An unusable answer is kept as a failure and the next run tries again.
