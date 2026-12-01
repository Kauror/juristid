"""The ECB's USD reference rate, read once a night and stored insert-only (ADR 0236 amendment,
owner decision J-12 option C, 30.11.2026).

The one approved exception to «no new scheduled outbound integrations»: the nightly cycle's
``ecb-fx`` step (`manage.py fetch_ecb_rates`) reads the European Central Bank's public
reference-rate file and stores the USD rate through `prices.add_rate`, the same single writer
the operator's `set_ai_price --fx-per-eur` uses. Scope and rules:

* **Source.** Only `DAILY_URL` and, for a bounded catch-up, `HISTORY_URL` (the last ~90 days).
  Nothing else is fetched; no key, no other provider, no other currency.
* **Direction.** The ECB publishes «1 EUR = *rate* USD» (``<Cube currency='USD' rate='1.0957'/>``)
  and `AiFxRate.per_eur` is «units of the currency per 1 EUR» (`set_ai_price --fx-per-eur`); a
  USD price is converted as ``usd / per_eur``. The figure is stored as published, never inverted.
* **Date.** The rate's date is the file's own ``Cube time`` (the ECB publication day), never the
  day of the run. Weekends and TARGET holidays have no publication: nothing to store, not an error.
* **Insert-only.** A date already stored with the same value is a no-op; with a different value it
  is refused and reported (CONFLICT) — a stored rate is never modified. A run is idempotent.
* **Catch-up.** When publication days may have been missed since the newest stored rate (a weekday
  between them), the 90-day file is read and every published date after the newest stored one,
  within `CATCH_UP_DAYS`, is stored; if that file cannot be read, nothing is stored (the next night
  tries again) rather than leaving a hole behind a newer rate.
* **Strict reading.** The ECB's two namespaces, one ``Cube`` of dates, ISO dates, exactly one USD
  rate per date, a plain decimal of at most six places, inside `PLAUSIBLE`, no date in the future,
  no step of more than `MAX_STEP` from the neighbouring rate, the two files agreeing where both
  have a date, and no DTD. Anything else: nothing is stored (MALFORMED).
* **Bounded.** Each call `CALL_SECONDS`, the response at most `DAILY_MAX_BYTES` /
  `HISTORY_MAX_BYTES`, through the register watch's door (`sources.http.get_fixed`: no redirects,
  a whole-call watchdog, the nightly step's deadline).
* **Visible.** Every attempt, manual or nightly, is kept as the last attempt (`last_attempt`) and
  shown in Haldus → AI kasutus → «Arvestuse seis»; the nightly verdict is the cycle's ``ecb-fx``
  row (`app.core.nightly_outcome`). A failure stores nothing and leaves every other step alone; the
  existing five-day rule (`prices.STALE_RATE_DAYS`) then turns estimates «ligikaudu» visibly.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from app.ai_usage import prices
from app.ai_usage.models import AiFxRate

logger = logging.getLogger("app.ai_usage")

DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
HISTORY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
URLS = frozenset({DAILY_URL, HISTORY_URL})
CURRENCY = "USD"
GESMES = "http://www.gesmes.org/xml/2002-08-01"
EUROFXREF = "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"
#: One call's whole bound (name lookup, connect, TLS, headers and body).
CALL_SECONDS = 30.0
#: The daily file is about 2 KB, the 90-day file about 100 KB.
DAILY_MAX_BYTES = 64 * 1024
HISTORY_MAX_BYTES = 1024 * 1024
#: Missed publication days are caught up no further back than this before today.
CATCH_UP_DAYS = 90
#: USD per 1 EUR outside this range is not a reference rate (1999–2026: 0.83–1.60).
PLAUSIBLE = (Decimal("0.5"), Decimal("2.5"))
#: A rate more than this far from its neighbouring rate is refused (daily moves are ≲ 3 %).
MAX_STEP = Decimal("0.10")
_RATE = re.compile(r"^[0-9]{1,3}\.[0-9]{1,6}$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

#: The last attempt (the database cache, `core_cache`): what «Arvestuse seis» shows.
LAST_ATTEMPT_KEY = "ai-fx-ecb:last-attempt"
LAST_ATTEMPT_SECONDS = 60 * 24 * 3600
#: The machine line `manage.py fetch_ecb_rates --outcome-json` ends with (as the agenda's).
OUTCOME_PREFIX = "OUTCOME-JSON "

STORED = "stored"
NO_NEW = "no_new"
CONFLICT = "conflict"
UNAVAILABLE = "unavailable"
MALFORMED = "malformed"
OFF = "off"
#: Nothing was written in these.
NO_WRITE = frozenset({UNAVAILABLE, MALFORMED, OFF})

Fetch = Callable[[str, int], bytes]


class SourceError(Exception):
    """The ECB file could not be read (network, HTTP status, deadline): store nothing."""


class Malformed(Exception):
    """The ECB file was read but is not a reference-rate file this module accepts."""


@dataclass
class Result:
    status: str
    reason: str = ""
    stored: list[dt.date] = field(default_factory=list)
    already: int = 0
    conflicts: list[str] = field(default_factory=list)
    #: The newest publication date the source showed (``None`` when nothing was read).
    published: dt.date | None = None
    sources: list[str] = field(default_factory=list)

    @property
    def wrote(self) -> bool:
        return bool(self.stored)

    def counts(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason[:200],
            "stored": len(self.stored),
            "already": self.already,
            "conflicts": len(self.conflicts),
            "published": self.published.isoformat() if self.published else "",
        }

    def outcome_line(self) -> str:
        return OUTCOME_PREFIX + json.dumps(self.counts(), sort_keys=True)


def enabled() -> bool:
    """`settings.AI_FX_FETCH` (``JURISTID_AI_FX_FETCH``): on in production by default, off in
    the suite, CI and recovery rehearsals, like the register watch's reading."""
    return bool(getattr(settings, "AI_FX_FETCH", False))


def _https_get(url: str, max_bytes: int) -> bytes:
    from app.register_watch.sources import http

    try:
        return http.get_fixed(
            url,
            permitted=URLS,
            max_bytes=max_bytes,
            seconds=CALL_SECONDS,
            accept="application/xml, text/xml",
        )
    except http.FetchError as error:
        raise SourceError(str(error)) from None


# -- reading -----------------------------------------------------------------------------


def parse(raw: bytes, *, max_bytes: int) -> dict[dt.date, Decimal]:
    """{publication date: USD per 1 EUR}, or `Malformed`. Never partial: one bad date refuses
    the whole file."""
    if len(raw) > max_bytes:
        raise Malformed(f"vastus on suurem kui {max_bytes} baiti")
    if not raw.strip():
        raise Malformed("vastus on tühi")
    head = raw[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in raw.upper():
        raise Malformed("vastus sisaldab DTD-d")
    try:
        root = ET.fromstring(raw)  # noqa: S314 - DTDs refused above; size bounded
    except ET.ParseError as error:
        raise Malformed(f"vastus ei ole XML ({error})") from None
    if root.tag != f"{{{GESMES}}}Envelope":
        raise Malformed(f"tundmatu juurelement või nimeruum: {root.tag[:80]}")
    outer = root.findall(f"{{{EUROFXREF}}}Cube")
    if len(outer) != 1:
        raise Malformed("EKP kursifaili Cube-elementi ei leitud (vale nimeruum?)")
    found: dict[dt.date, Decimal] = {}
    days = list(outer[0])
    if not days:
        raise Malformed("failis pole ühtegi kuupäeva")
    for day in days:
        if day.tag != f"{{{EUROFXREF}}}Cube":
            raise Malformed(f"tundmatu element: {day.tag[:80]}")
        when = day.get("time", "")
        if not _DATE.match(when):
            raise Malformed(f"kuupäev puudub või on vigane: {when[:20]!r}")
        try:
            on_date = dt.date.fromisoformat(when)
        except ValueError:
            raise Malformed(f"vigane kuupäev: {when[:20]!r}") from None
        if on_date in found:
            raise Malformed(f"kuupäev {on_date} on failis kaks korda")
        usd = [c for c in day if c.get("currency") == CURRENCY]
        if any(c.tag != f"{{{EUROFXREF}}}Cube" for c in day):
            raise Malformed(f"{on_date}: tundmatu element")
        if len(usd) != 1:
            raise Malformed(f"{on_date}: USD kurss puudub või on mitu korda ({len(usd)})")
        text = usd[0].get("rate", "")
        if not _RATE.match(text):
            raise Malformed(f"{on_date}: USD kurss ei ole kümnendarv: {text[:20]!r}")
        try:
            rate = Decimal(text)
        except InvalidOperation:
            raise Malformed(f"{on_date}: USD kurss ei ole arv") from None
        low, high = PLAUSIBLE
        if not low <= rate <= high:
            raise Malformed(f"{on_date}: USD kurss {text} on väljaspool usutavat vahemikku")
        found[on_date] = rate
    return found


def _may_have_missed(newest: dt.date | None, published: dt.date) -> bool:
    """Whether a weekday lies strictly between the newest stored rate and the newest
    publication: then a publication may have been missed and the 90-day file is read. (A TARGET
    holiday reads it needlessly; the file simply has no rate for that day.)"""
    if newest is None:
        return True
    day = newest + dt.timedelta(days=1)
    while day < published:
        if day.weekday() < 5:
            return True
        day += dt.timedelta(days=1)
    return False


def _check_steps(rates: dict[dt.date, Decimal]) -> None:
    ordered = sorted(rates.items())
    for (before, previous), (day, rate) in itertools.pairwise(ordered):
        if abs(rate / previous - 1) > MAX_STEP:
            raise Malformed(
                f"{day}: USD kurss {rate} erineb eelmisest ({before}: {previous}) "
                f"üle {int(MAX_STEP * 100)}%"
            )


# -- storing -----------------------------------------------------------------------------


def retrieve(*, today: dt.date | None = None, fetch: Fetch | None = None) -> Result:
    """Read the ECB file(s) and store every new USD rate; see the module docstring.

    ``fetch(url, max_bytes)`` is the network (tests pass a fake). Never raises for a source or
    content problem: the `Result` says what happened, and the attempt is remembered."""
    if not enabled():
        result = Result(OFF, "EKP kursi automaatne laadimine on välja lülitatud")
        remember(result)
        return result
    today = today or timezone.localdate()
    fetch = fetch or _https_get
    try:
        result = _retrieve(today, fetch)
    except SourceError as error:
        result = Result(UNAVAILABLE, f"EKP allikas ei vastanud: {error}")
    except Malformed as error:
        result = Result(MALFORMED, f"EKP vastus lükati tagasi: {error}")
    if result.status in (UNAVAILABLE, MALFORMED):
        logger.warning("ecb rate: nothing stored (%s): %s", result.status, result.reason)
    elif result.status == CONFLICT:
        logger.warning("ecb rate: conflicting value refused: %s", "; ".join(result.conflicts))
    remember(result)
    return result


def _retrieve(today: dt.date, fetch: Fetch) -> Result:
    stored = dict(
        AiFxRate.objects.filter(
            currency=CURRENCY, on_date__gte=today - dt.timedelta(days=CATCH_UP_DAYS + 7)
        ).values_list("on_date", "per_eur")
    )
    newest = (
        AiFxRate.objects.filter(currency=CURRENCY)
        .order_by("-on_date")
        .values_list("on_date", flat=True)
        .first()
    )
    sources = [DAILY_URL]
    daily = parse(fetch(DAILY_URL, DAILY_MAX_BYTES), max_bytes=DAILY_MAX_BYTES)
    if len(daily) != 1:
        raise Malformed(f"päevafailis on {len(daily)} kuupäeva, oodati üht")
    published = max(daily)
    if published > today:
        raise Malformed(f"avaldamise kuupäev {published} on tulevikus")
    rates = dict(daily)
    if _may_have_missed(newest, published):
        sources.append(HISTORY_URL)
        history = parse(fetch(HISTORY_URL, HISTORY_MAX_BYTES), max_bytes=HISTORY_MAX_BYTES)
        for day, rate in history.items():
            if day in rates and rates[day] != rate:
                raise Malformed(f"{day}: päevafail ja 90 päeva fail annavad eri kursi")
            rates[day] = rate
        if max(rates) > today:
            raise Malformed(f"avaldamise kuupäev {max(rates)} on tulevikus")
    earliest = today - dt.timedelta(days=CATCH_UP_DAYS)
    window = {day: rate for day, rate in rates.items() if day >= earliest}
    if not window:
        raise Malformed(f"uusim avaldatud kurss ({published}) on vanem kui {CATCH_UP_DAYS} päeva")
    # The ECB's own sequence, and the step from the newest stored rate before it.
    _check_steps(window)
    new = {d: r for d, r in window.items() if d not in stored and (newest is None or d > newest)}
    if new:
        before = [d for d in stored if d < min(new)]
        if before:
            anchor = max(before)
            _check_steps({anchor: stored[anchor], min(new): new[min(new)]})
    result = Result(NO_NEW, published=published, sources=sources)
    for day, rate in sorted(window.items()):
        if day in stored:
            if stored[day] == rate:
                result.already += 1
            else:
                result.conflicts.append(f"{day}: salvestatud {stored[day]}, EKP {rate}")
    try:
        with transaction.atomic():
            for day, rate in sorted(new.items()):
                _, created = prices.add_rate(
                    currency=CURRENCY, on_date=day, per_eur=rate, source=_source_of(day, daily)
                )
                if created:
                    result.stored.append(day)
                else:
                    result.already += 1
    except (ValidationError, IntegrityError) as error:
        # Written by someone else between the read and the write: nothing of this run is kept.
        message = "; ".join(getattr(error, "messages", [str(error)]))
        raise SourceError(f"samaaegne kirjutus, midagi ei salvestatud ({message[:120]})") from None
    if result.conflicts:
        result.status = CONFLICT
        result.reason = "salvestatud kurss erineb EKP omast; kurssi ei muudetud: " + "; ".join(
            result.conflicts
        )
    elif result.stored:
        result.status = STORED
        days = ", ".join(d.isoformat() for d in result.stored)
        result.reason = f"salvestati {len(result.stored)} EKP kurssi ({days})"
    elif published < today:
        result.reason = (
            f"uut EKP kurssi pole (viimane avaldatud {published}; nädalavahetus, püha või "
            "tänane veel avaldamata)"
        )
    else:
        result.reason = f"EKP kurss {published} on juba salvestatud"
    return result


def _source_of(day: dt.date, daily: dict[dt.date, Decimal]) -> str:
    return DAILY_URL if day in daily else HISTORY_URL


# -- what Haldus shows -------------------------------------------------------------------


def remember(result: Result) -> None:
    """Keep ``result`` as the last attempt. Best effort: a cache failure only costs the line."""
    from django.core.cache import cache

    try:
        cache.set(
            LAST_ATTEMPT_KEY,
            {**result.counts(), "at": timezone.now().isoformat()},
            LAST_ATTEMPT_SECONDS,
        )
    except Exception:
        logger.warning("ecb rate: could not keep the last attempt")


@dataclass(frozen=True)
class Attempt:
    at: dt.datetime
    status: str
    reason: str
    stored: int

    @property
    def problem(self) -> bool:
        return self.status in (UNAVAILABLE, MALFORMED, CONFLICT)

    @property
    def label(self) -> str:
        return {
            STORED: "EKP kurss laaditud",
            NO_NEW: "EKP kurss ajakohane",
            CONFLICT: "EKP kursi vastuolu",
            UNAVAILABLE: "EKP kursi laadimine ebaõnnestus",
            MALFORMED: "EKP vastus tagasi lükatud",
            OFF: "Automaatne laadimine väljas",
        }.get(self.status, self.status)


def last_attempt() -> Attempt | None:
    """The last attempt, manual or nightly, or ``None`` (never tried, or the cache is gone)."""
    from django.core.cache import cache

    try:
        row = cache.get(LAST_ATTEMPT_KEY)
    except Exception:
        return None
    if not isinstance(row, dict):
        return None
    try:
        at = dt.datetime.fromisoformat(str(row.get("at")))
    except ValueError:
        return None
    return Attempt(
        at, str(row.get("status", "")), str(row.get("reason", "")), int(row.get("stored") or 0)
    )
