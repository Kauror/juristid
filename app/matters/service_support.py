"""Named use cases for Matters.

Every business state change lives in the services of `app/matters`, the
`*_services.py` files beside this one. Views, forms and templates call these
functions; they never write model fields themselves. That is what makes the
audit trail complete, the invariants testable, and the same operation reusable
later from an importer or a scheduled job (master specification 12.4).

This file holds what more than one of them needs: the marker for "leave this
field alone", the one-legal-instrument rule, and how an address, a date's
precision and a list of sending organisations are put into the shape they are
stored in. It imports none of the other service files, so any of them may import
it.
"""

from __future__ import annotations

from typing import Any

from app.core.errors import DomainError
from app.core.web_addresses import normalize_web_address
from app.matters.models import (
    ENGAGEMENT_URL_MAX_LENGTH,
    EXTERNAL_POSITION_URL_MAX_LENGTH,
)
from app.workflow.enums import DatePrecision

#: Distinguishes "leave this field alone" from "set this field to None".
_UNSET: Any = object()


#: A Matter created or reclassified here names at most one `Õigusakt` (the
#: owner's decision of 2026-10-09, docs/adr/0070's amendment of that date).
#: The relation stays many-to-many, so a Matter that already holds several —
#: filed before the rule, or imported from a register cell naming two — keeps
#: them until somebody deliberately chooses one.
ONE_LEGAL_INSTRUMENT_REFUSAL = "Teemal saab olla üks õigusakt. Vali üks."


def refuse_several_legal_instruments(instruments: Any) -> None:
    """The one-instrument rule, for the two writers a person reaches.

    ``instruments`` is whatever the caller is about to store; duplicates of one
    row are one answer, as `.set()` treats them.
    """
    distinct = {getattr(item, "pk", item) for item in (instruments or [])}
    if len(distinct) > 1:
        raise DomainError(ONE_LEGAL_INSTRUMENT_REFUSAL)


def normalize_source_organisations(value: Any) -> list[Any]:
    """Turn whatever a caller offered into a list of distinct Organisations.

    Accepts a single Organisation, any iterable of them, or ``None`` — which
    means *no senders*, the same thing an empty list means. Order is discarded
    on purpose: which sender was ticked first is not a fact about the Matter,
    so two inputs that name the same institutions are the same input (brief 21).
    """
    from app.organisations.models import Organisation

    if value is None:
        return []
    if isinstance(value, Organisation):
        candidates: list[Any] = [value]
    else:
        try:
            candidates = list(value)
        except TypeError as error:
            raise DomainError("Saatjate loend ei ole loetelu.") from error

    seen: dict[Any, Any] = {}
    for candidate in candidates:
        if candidate is None:
            continue
        if not isinstance(candidate, Organisation):
            raise DomainError("Saatja peab olema organisatsioon.")
        if candidate.pk is None:
            raise DomainError("Saatja peab olema salvestatud organisatsioon.")
        seen.setdefault(candidate.pk, candidate)
    return list(seen.values())


def normalize_engagement_url(
    value: str | None, *, stored: str | None = None, historical: bool = False
) -> str:
    """Trim it, allow it to be empty, refuse anything not http(s), bound it.

    The one door every writer of the three engagement link columns passes
    through — `add_engagement`, `update_engagement`, the composer, the
    correction form, and `app.legacy_import.register_outreach` — so it is where
    the column's own width has to be enforced.

    **Refused, never truncated** (red-team finding F-1). A link cut off at a
    thousand characters is a link that no longer resolves, and storing one
    leaves a reader following a dead address in the belief that it is what was
    recorded — a stored pointer that is quietly wrong is worse than a refusal
    naming the row. Without this the value reached PostgreSQL, which answered
    `StringDataRightTruncation`: a `DataError` with no row reference that aborts
    the surrounding transaction, so an importer lost a whole batch to one long
    URL and a route answered 500 where every other bad link on it answers 400.

    **A host, not merely an authority.** `https://user:pw@/path` has a
    non-empty `netloc` and no host at all, which is not an address anybody can
    follow and is the one shape whose «host» is nothing but credentials
    (red-team finding F-2, and `app.core.web_addresses.display_host` is its other half).

    **Userinfo is refused** (owner decision D10, 2026-10-17): `Ülevaate link`,
    `Smaily link` and `Alchemer link` are pasted *now*, from a page somebody has
    open, so a credential there is one more credential in an audit payload, a
    rendered `href` and a browser history, with no history to accommodate.
    ``historical`` is the importer's door and nobody else's —
    `app.legacy_import.register_outreach` records addresses out of a register
    this department did not choose and cannot re-issue, and keeps accepting
    them as they stand. ``stored`` is the value a correction found on the row:
    an unchanged historical address is kept, a newly typed one is refused
    (docs/adr/0085 §2, amendment of 2026-10-17).
    """
    return normalize_web_address(
        value,
        max_length=ENGAGEMENT_URL_MAX_LENGTH,
        reject_credentials=not historical,
        stored=stored,
    )


def normalize_external_position_url(value: str | None, *, stored: str | None = None) -> str:
    """The same rule, for the address a `Väline seisukoht` points at.

    Its own function rather than a call to `normalize_engagement_url` at every
    site, because the two are different product decisions that agree today: an
    engagement link is a pointer to whatever campaign tool Koda used, and this
    one is somebody else's published page. What they must never disagree about
    is the safety half — `http` and `https` only, a parsed host rather than a
    substring, refused rather than truncated — and that half is shared rather
    than copied (docs/adr/0084 §3).

    **No host allow-list**, deliberately, and for the reason
    `normalize_overview_news_url` now gives as well: this records where another
    organisation published its position, and the set of those is every
    institution in Estonia and the EU. A list would be a list somebody has to
    maintain, and the day a ministry moves domain the file would refuse to
    record what actually happened.

    **Userinfo is refused**, as it is on every box a person pastes into (owner
    decision D10, 2026-10-17). This one used to tolerate it for the historical
    register; no importer writes positions, and the `LEGACY` rows that came
    out of that register are protected by ``stored`` instead: a correction that
    leaves the address it found untouched still saves, and only a newly typed
    or changed address is refused (docs/adr/0085 §2, amendment of 2026-10-17).

    Empty is not a refusal here either. A position may carry a document and no
    address at all, and which of the two it has is decided by
    :func:`record_external_position`, where both halves are visible.
    """
    return normalize_web_address(
        value, max_length=EXTERNAL_POSITION_URL_MAX_LENGTH, reject_credentials=True, stored=stored
    )


#: `Entry.url`'s column width; a longer address is refused, never truncated.
ENTRY_URL_MAX_LENGTH = 1000

#: A link belongs to a `+ Lisa · Muu` entry only. Every other kind keeps an
#: empty `url` — refused here, in `edit_entry`, and by the
#: `matters_entry_url_only_other` constraint (docs/adr/0097, amendment of
#: 2026-10-15).
ENTRY_URL_ONLY_FOR_OTHER = "Linki saab lisada ainult «Muu» sissekandele."


def normalize_entry_url(value: str | None) -> str:
    """The rule for the link a `+ Lisa · Muu` entry carries (docs/adr/0097).

    Empty is allowed; otherwise `http`/`https` with a real host, refused rather
    than truncated — the safety half every stored address in this module shares
    through `normalize_web_address`, with no host allow-list for the same reason
    `normalize_external_position_url` gives: supporting material lives anywhere.

    **Userinfo is refused** (`reject_credentials=True`), for the reason
    `normalize_overview_news_url` and `normalize_procedural_link_url` give: this
    address is pasted *now*, from a page somebody has open, so there is no
    historical value to accommodate, and a credential on the file would be a
    credential in an audit payload, a revision row and a rendered `href`. The
    same rule on creation (`add_entry`) and on correction (`edit_entry`).
    """
    return normalize_web_address(value, max_length=ENTRY_URL_MAX_LENGTH, reject_credentials=True)


def _normalised_precision(day: Any, value: Any) -> str:
    """How exactly a recorded day is known, normalised and vouched for.

    One rule for every dated record this module writes: `Kaasamise kuupäev`,
    `Seisukoha kuupäev`, a development's and a timeline step's `Kuupäev`. They
    were three byte-identical helpers, each pointing at the previous one.

    Two rules, and both are about a value a form or an importer can get wrong.

    **A date nobody knows has no precision.** `NULL` + `MONTH` is not «an
    approximate consultation», it is a period with nothing to qualify — and
    every surface reading it would have to guess whether to print a period or
    «kuupäev teadmata». So a missing date forces `EXACT`, which is what the
    column holds for every undated row today.

    **The vocabulary is checked here rather than by the database.** The
    `CheckConstraint` is the backstop; a `DomainError` from the service names
    what was wrong, where an `IntegrityError` out of a composer transaction
    that has already written a note and a next step names a constraint. Same
    reasoning as `_engagement_kind` and `_engagement_response_count`.
    """
    if day is None:
        return DatePrecision.EXACT.value
    precision = value or DatePrecision.EXACT.value
    if precision not in DatePrecision.values:
        raise DomainError(f"Tundmatu kuupäeva täpsus {precision!r}.")
    return precision
