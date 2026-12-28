"""«Teiste seisukohad» and «Mis eelnõus muutus» of one Teema, for ChatGPT and «Küsi» alike.

Two read tools over what the Teema's «AI» tab shows (docs/adr/0243, amendment 27.12.2026), chosen
by the tab's own functions (`positions.teema_bills`, `bill_changes.latest`,
`register_drafts.for_matter`): a position somebody set aside is not here, and a helper that is
switched off is «not available», never an empty list.

* `positions` keeps apart what the organisation wrote (``organisation_words``, found word for word
  in its opinion) and how the AI read it (``ai_reading``), and says of each whether a lawyer has
  confirmed it.
* `changes` gives each changed provision before and after. The change is found by comparing the two
  texts; only its explanation is the AI's, and nobody confirms one.

An analysis that compared others with an opinion of koda's which this reader may not open is
answered as one that has not been made: every line of it was written beside that opinion.
"""

from __future__ import annotations

from typing import Any

from app.ai_helpers import bill_changes, outcomes, positions, register_drafts, teema
from app.ai_helpers.enums import Helper
from app.mcp_server import links
from app.riigikogu.enums import AnalysisStatus

#: Rows on one page. Each answer is paid for by its length, so a long list is read in parts.
POSITIONS_PER_PAGE = 20
CHANGES_PER_PAGE = 15
WORDS_CHARS = 600
LINE_CHARS = 400

FOUND, NOT_AVAILABLE, NOTHING_READ = "found", "not_available", "nothing_compared"
NOTHING_SHOWN = "compared_nothing_to_show"
CONFIRMED, BY_AI = "confirmed", "ai"
#: koda's own sent opinion as an analysis names it (`positions._sent_source`).
KODA_SENT = "arvamus-"

RELATIONS = {
    "SAME": "same as koda's",
    "PARTIAL": "partly the same as koda's",
    "DIFFERENT": "different from koda's",
    "ADDITIONAL": "an argument koda did not make",
    "NO_POSITION": "no position on this issue",
    "INSUFFICIENT": "not enough evidence to compare",
}
KINDS = {"added": "added", "removed": "removed", "moved": "renumbered"}

SWITCHED_OFF = "This is not available at the moment. Say so; never say that there is nothing."
NO_POSITIONS = (
    "No other organisation's opinion has been read and compared for this matter. That does not "
    "mean nobody gave one: say that none has been read."
)
NONE_SHOWN = (
    "Other organisations' opinions have been read and compared for this matter, and no position "
    "stands on its «AI» tab: the AI found none, or a lawyer set aside what it found. Say that; "
    "never say that nobody gave an opinion."
)
NO_CHANGES = (
    "No two versions of a draft have been compared for this matter. That does not mean the draft "
    "did not change: say that it has not been compared."
)
POSITIONS_NOTE = (
    "organisation_words are the organisation's own; everything in ai_reading is an AI's reading of "
    "them, so never give it as the organisation's words. basis «confirmed»: a lawyer has confirmed "
    "the reading; «ai»: nobody has, so say «AI hinnangul». Only the opinions listed at the "
    "Riigikogu that could be read are here, never all that exist."
)
CHANGES_NOTE = (
    "before and after are the drafts' own words, found by comparing the two versions named in "
    "versions. ai_explanation is an AI's and no lawyer has confirmed it: say «AI hinnangul». With "
    "uncertain true the AI was not sure. A draft is not law in force."
)


def _paged(rows: list[Any], page: Any, per_page: int) -> tuple[list[Any], dict[str, Any]]:
    from app.mcp_server import readers

    number = readers._page_number(page)
    return rows[(number - 1) * per_page : number * per_page], {
        "total": len(rows),
        "page": number,
        "per_page": per_page,
        "has_more": readers._has_more(number, per_page, len(rows)),
    }


def _mark(bill: Any) -> str:
    return f"{bill.mark} {bill.type_code}".strip()


def _kodas_opinions(analyses: list[Any]) -> dict[Any, set[str]]:
    """Per analysis the ids of koda's own sent opinions it read."""
    return {
        row.pk: {
            str(source.get("document"))[len(KODA_SENT) :]
            for source in row.sources or []
            if str(source.get("document") or "").startswith(KODA_SENT)
        }
        for row in analyses
    }


def _open_opinions(user: Any, wanted: set[str]) -> set[str]:
    """Those of koda's opinions this reader may open, the sent file included."""
    from app.documents.models import Document
    from app.submissions.models import Submission

    if not wanted:
        return set()
    found = (
        Submission.objects.visible_to(user)
        .not_deleted()
        .filter(pk__in=wanted, final_version__document__in=Document.objects.visible_to(user))
    )
    return {str(pk) for pk in found.values_list("pk", flat=True)}


def _bills(user: Any, matter: Any) -> list[dict[str, Any]]:
    """`positions.teema_bills`; an analysis that rests on what the reader may not open is none."""
    rows = positions.teema_bills(matter)
    analyses = [row["analysis"] for row in rows if row["analysis"] is not None]
    read = _kodas_opinions(analyses)
    may_open = _open_opinions(user, set().union(*read.values()))
    out = []
    for row in rows:
        made = row["analysis"]
        if (
            made is None
            or made.status != AnalysisStatus.DONE
            or not read.get(made.pk, set()) <= may_open
        ):
            row = {**row, "analysis": None, "issues": []}
        out.append(row)
    return out


def _position_rows(bills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.mcp_server.readers import _clip

    out = []
    for row in bills:
        for group in row["issues"]:
            issue = group["issue"]
            for item in group["positions"]:
                said = item["position"]
                relation = str(said.get("relation") or "")
                out.append(
                    {
                        "bill": _mark(row["bill"]),
                        "organisation": said.get("organisation"),
                        "organisation_words": _clip(said.get("quote"), WORDS_CHARS) or None,
                        "basis": CONFIRMED if item["confirmed"] else BY_AI,
                        "ai_reading": {
                            "issue": issue.get("issue"),
                            "provision": issue.get("provision") or None,
                            "stance": _clip(said.get("stance"), LINE_CHARS) or None,
                            "argument": _clip(said.get("argument"), LINE_CHARS) or None,
                            "beside_koda": RELATIONS.get(relation, RELATIONS["INSUFFICIENT"]),
                        },
                    }
                )
    return out


def run_positions(user: Any, *, matter: str, page: int = 1) -> dict[str, Any]:
    """`get_matter_positions`."""
    from app.mcp_server import readers

    found_in = readers.resolve_matter(user, matter)
    if Helper.POSITIONS not in teema.switched_on():
        return {"status": NOT_AVAILABLE, "note": SWITCHED_OFF}
    bills = _bills(user, found_in)
    rows = _position_rows(bills)
    shown, paging = _paged(rows, page, POSITIONS_PER_PAGE)
    # A comparison this reader may not have is None here, so it reads as one never made.
    made_any = any(row["analysis"] is not None for row in bills)
    status, note = (
        (FOUND, POSITIONS_NOTE)
        if rows
        else (NOTHING_SHOWN, NONE_SHOWN)
        if made_any
        else (NOTHING_READ, NO_POSITIONS)
    )
    confirmed = sum(1 for row in rows if row["basis"] == CONFIRMED)
    return {
        "status": status,
        "matter": readers._matter_ref(found_in),
        "url": links.matter_ai_url(found_in.pk),
        "bills": [
            {
                "bill": _mark(row["bill"]),
                "title": row["bill"].title,
                "url": row["bill"].url or None,
                "compared_on": readers._iso(row["analysis"].created_at)
                if row["analysis"] is not None
                else None,
            }
            for row in bills
        ],
        "totals": {"confirmed": confirmed, "ai_unconfirmed": len(rows) - confirmed},
        "positions": shown,
        **paging,
        "note": note,
    }


def _comparisons(matter: Any) -> list[tuple[dict[str, Any], Any]]:
    """What was compared, the Riigikogu's bills first: its heading and its analysis, or None."""
    out: list[tuple[dict[str, Any], Any]] = []
    for bill in outcomes.bills_of(matter):
        head = {
            "draft": _mark(bill),
            "title": bill.title,
            "from": "Riigikogu",
            "url": bill.url or None,
        }
        out.append((head, bill_changes.latest(bill)))
    for made in register_drafts.for_matter(matter):
        title = str(made.result.get("title") or "")
        head = {
            "draft": title,
            "title": title,
            "from": str(getattr(made, "register_name", "") or "") or None,
            "url": str(made.result.get("url") or "") or None,
        }
        out.append((head, made))
    return [
        (head, made if made is not None and made.status == AnalysisStatus.DONE else None)
        for head, made in out
    ]


def _change_rows(compared: list[tuple[dict[str, Any], Any]]) -> list[dict[str, Any]]:
    from app.mcp_server.readers import _clip

    return [
        {
            "draft": head["draft"],
            "provision": change.get("provision"),
            "change": KINDS.get(str(change.get("kind") or ""), "changed"),
            "before": _clip(change.get("before"), WORDS_CHARS) or None,
            "after": _clip(change.get("after"), WORDS_CHARS) or None,
            "ai_explanation": _clip(change.get("explanation"), LINE_CHARS) or None,
            "uncertain": bool(change.get("uncertain")),
        }
        for head, made in compared
        if made is not None
        for change in made.result.get("changes") or []
    ]


def run_changes(user: Any, *, matter: str, page: int = 1) -> dict[str, Any]:
    """`get_matter_draft_changes`."""
    from app.mcp_server import readers

    found_in = readers.resolve_matter(user, matter)
    if Helper.BILL_CHANGES not in teema.switched_on():
        return {"status": NOT_AVAILABLE, "note": SWITCHED_OFF}
    compared = _comparisons(found_in)
    rows = _change_rows(compared)
    shown, paging = _paged(rows, page, CHANGES_PER_PAGE)
    made_any = any(made is not None for _, made in compared)
    return {
        "status": FOUND if made_any else NOTHING_READ,
        "matter": readers._matter_ref(found_in),
        "url": links.matter_ai_url(found_in.pk),
        "drafts": [
            {
                **head,
                "compared_on": readers._iso(made.created_at) if made is not None else None,
                "versions": {
                    "older": made.result.get("from_label") or None,
                    "newer": made.result.get("to_label") or None,
                }
                if made is not None
                else None,
                "changes": len(made.result.get("changes") or []) if made is not None else None,
                "comparison_reliable": bool(made.result.get("reliable"))
                if made is not None
                else None,
                "comparison_note": str(made.result.get("note") or "") or None
                if made is not None
                else None,
            }
            for head, made in compared
        ],
        "changes": shown,
        **paging,
        "note": CHANGES_NOTE if made_any else NO_CHANGES,
    }


def still_said(user: Any, matter: str, helper: str, words: str) -> bool:
    """Whether the Teema's «AI» tab still shows these words to this reader: what an answer
    quoted from here is checked against each time it is shown."""
    from app.mcp_server import readers

    if helper not in (Helper.POSITIONS, Helper.BILL_CHANGES) or helper not in teema.switched_on():
        return False
    try:
        found_in = readers.resolve_matter(user, matter)
    except readers.ReaderError:
        return False
    if helper == Helper.POSITIONS:
        texts = [row["organisation_words"] for row in _position_rows(_bills(user, found_in))]
    else:
        rows = _change_rows(_comparisons(found_in))
        texts = [row[side] for row in rows for side in ("before", "after")]
    wanted = words.strip("…")
    return any(wanted in " ".join(str(text or "").replace("\u00ad", "").split()) for text in texts)
