"""Reading a record or a file for an answer, and what is never read (docs/adr/0260, 27.12.2026).

The readers are the MCP server's own (`fetch`, `get_matter`, `get_matter_documents`) and
decide first what the person asking may open. A file's text goes to the model provider with
the question, so this module narrows further:

* nothing «Piiratud» is in any tool's answer, a figure's included, whoever asks (owner,
  27.12.2026: «Küsi should leave out piiratud»);
* a file locked by the virus check is not read (ADR 0270 leaves its text alone; this is
  «Küsi»'s own rule);
* a file that may hold survey answers is read (owner, 27.12.2026), but its e-mail addresses
  and phone numbers are taken out first and the model is told to sum it up without naming a
  private person. That is any spreadsheet, and any file that stands on a Kaasamine or on an
  answer to one, in whichever copy or as an attachment of such an e-mail. A file nobody linked
  to its Kaasamine and which is no spreadsheet cannot be told from another one.

`search_everything` returns short extracts of files, so its extracts follow the last two rules.
It also names the other words a subject goes by (`_SAME_SUBJECT`): the shared search looks for
the words it is given, and koda's opinions on «alampalk» are called «töötasu alammäär».
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Mapping
from typing import Any

from django.db.models import Q

from app.mcp_server import ids

FETCH = "fetch"
DOCUMENTS = "get_matter_documents"
SEARCH = "search_everything"

#: What all the texts read for one question may take together, in characters, and what one
#: reading takes at most (`MCP_FETCH_MAX_CHARS`): none starts that could pass the first.
TOTAL_CHARS = 120_000
PART_CHARS = 20_000

CLOSED = (
    "Files held by the virus check are not read here. Say that the file has to be opened in "
    "Juristid, and use other sources."
)
ANSWERS = (
    "May hold survey answers. Sum them up. Name no private person, in a sentence or in a quote, "
    "and give nothing by which one could be known."
)
FULL = (
    "Reading limit reached for this question: answer with what you have read, and say that "
    "not everything was read."
)
CHANGED = "The file changed while it was read. Fetch it again."

_SPREADSHEET_ENDINGS = (
    ".xls",
    ".xlsx",
    ".xlsm",
    ".xlsb",
    ".xlt",
    ".xltx",
    ".xltm",
    ".ods",
    ".csv",
    ".tsv",
)
_SPREADSHEET_TYPES = ("spreadsheet", "ms-excel", "csv", "tab-separated")
#: Words for one subject, everyday and official: the beginnings that show a search is about it,
#: and the searches that find it. Short on purpose, and only what is the same thing.
_SAME_SUBJECT: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("alampal", "miinimumpal", "töötasu alammäär"),
        ("töötasu alammäär", "alampalga", "miinimumpalk"),
    ),
    (("automaks", "mootorsõidukimaks"), ("mootorsõidukimaks", "automaks")),
    (("suhkrumaks", "magustatud joo"), ("magustatud joogi maks", "suhkrumaks")),
    (("kliimaseadus", "kliimakindla"), ("kliimakindla majanduse seadus", "kliimaseadus")),
    (("palgalõhe", "palkade läbipaist", "palga läbipaist"), ("palkade läbipaistvus", "palgalõhe")),
    (("haigusraha", "haigushüvit", "töövõimetuse hüvit"), ("töövõimetuse hüvitis", "haigusraha")),
    (("teine sammas", "teise samba", "kogumispension"), ("kogumispension", "teine sammas")),
    (("gdpr", "isikuandmete kaits"), ("isikuandmete kaitse", "GDPR")),
)
_ON_A_CONSULTATION = ("engagement__isnull", "external_position__engagement__isnull")


class ClosedFile(Exception):
    """The person may open this file; its text is not sent to the model."""


class ChangedFile(Exception):
    """A newer version came between the reading and the check."""


def scope() -> contextlib.AbstractContextManager[None]:
    """What every tool's reader runs in: nothing «Piiratud» (docs/adr/0282)."""
    from app.core.authorization import without_restricted

    return without_restricted()


def _is_spreadsheet(version: Any) -> bool:
    from app.documents.containers import parsing_mime_type

    if str(version.original_filename).lower().endswith(_SPREADSHEET_ENDINGS):
        return True
    kind = parsing_mime_type(version).lower()
    return any(part in kind for part in _SPREADSHEET_TYPES)


def _consultation_contents(contents: Iterable[str]) -> set[str]:
    """Those of the contents (SHA-256) that stand on a Kaasamine in any copy, or came
    attached to an e-mail that does."""
    from app.documents.derivatives import EmailAttachmentLink
    from app.documents.links import DocumentLink
    from app.documents.models import DocumentVersion

    linked = Q()
    for path in _ON_A_CONSULTATION:
        linked |= Q(**{path: False})
    documents = DocumentLink.objects.filter(linked).values("document_id")
    contents = list(contents)
    found = set(
        DocumentVersion.objects.filter(sha256__in=contents, document_id__in=documents).values_list(
            "sha256", flat=True
        )
    )
    found.update(
        EmailAttachmentLink.objects.filter(
            attachment_version__sha256__in=contents, parent_version__document_id__in=documents
        ).values_list("attachment_version__sha256", flat=True)
    )
    return found


def closed_versions(version_ids: Iterable[Any]) -> set[Any]:
    """Those of the file versions whose text is not sent to the model."""
    from app.documents.file_scan import locked_contents
    from app.documents.models import DocumentVersion

    wanted = set(version_ids)
    if not wanted:
        return set()
    return set(
        DocumentVersion.objects.filter(pk__in=wanted, sha256__in=locked_contents()).values_list(
            "pk", flat=True
        )
    )


def answer_versions(version_ids: Iterable[Any]) -> set[Any]:
    """Those of the file versions that may hold survey answers."""
    from app.documents.models import DocumentVersion

    versions = list(DocumentVersion.objects.filter(pk__in=set(version_ids)))
    linked = _consultation_contents({v.sha256 for v in versions}) if versions else set()
    return {v.pk for v in versions if v.sha256 in linked or _is_spreadsheet(v)}


def _without_contacts(text: Any) -> str:
    from app.ai_helpers.koda_said import scrub

    return scrub(str(text or ""))


def _versions(source_ids: Iterable[Any]) -> dict[str, Any]:
    """The file version behind each `doc:` and `frag:` id; the other ids are not files."""
    from app.documents.derivatives import DocumentTextFragment
    from app.documents.models import Document

    documents: dict[Any, list[str]] = {}
    fragments: dict[Any, list[str]] = {}
    for value in source_ids:
        try:
            source = ids.parse_source_id(value)
        except ids.MalformedSourceId:
            continue
        if source.prefix == ids.DOCUMENT:
            documents.setdefault(source.pk, []).append(value)
        elif source.prefix == ids.FRAGMENT:
            fragments.setdefault(source.pk, []).append(value)
    found: dict[str, Any] = {}
    for wanted, rows in (
        (
            documents,
            Document.objects.filter(pk__in=documents).values_list("pk", "current_version_id"),
        ),
        (
            fragments,
            DocumentTextFragment.objects.filter(pk__in=fragments).values_list(
                "pk", "derivative__version_id"
            ),
        ),
    ):
        if not wanted:
            continue
        for pk, version_id in rows:
            for value in wanted[pk]:
                found[value] = version_id
    return found


def narrowed(tool: str, answer: Any, user: Any) -> Any:
    """The reader's answer without what is not sent to the model.

    After the reader, so somebody who may not open a file learns nothing from the refusal.
    """
    if not isinstance(answer, Mapping):
        return answer
    if tool == FETCH:
        return _narrowed_fetch(dict(answer))
    if tool == DOCUMENTS:
        return _narrowed_documents(dict(answer))
    if tool == SEARCH:
        return _narrowed_search(dict(answer), user)
    return answer


def _narrowed_fetch(answer: dict[str, Any]) -> dict[str, Any]:
    from app.documents.models import DocumentVersion

    version_id = _versions([answer.get("id")]).get(str(answer.get("id")))
    if version_id is None:
        return answer
    if closed_versions([version_id]):
        raise ClosedFile
    metadata = dict(answer.get("metadata") or {})
    # A page of an earlier version keeps that version; the reader names the current one's number.
    if metadata.get("is_current_version", True):
        number = DocumentVersion.objects.values_list("version_number", flat=True).get(pk=version_id)
        if number != metadata.get("version_number"):
            raise ChangedFile
    # The exact version read: what an answer's quote is checked against, then and later.
    metadata["version_id"] = str(version_id)
    if answer_versions([version_id]):
        metadata["survey_answers"] = ANSWERS
        answer["text"] = _without_contacts(answer.get("text"))
    return {**answer, "metadata": metadata}


def _narrowed_documents(answer: dict[str, Any]) -> dict[str, Any]:
    rows = [dict(row) for row in answer.get("documents") or []]
    versions = _versions(row.get("id") for row in rows)
    closed = closed_versions(versions.values())
    for row in rows:
        if versions.get(str(row.get("id"))) in closed:
            row["fetch_id"] = None
            row["not_read_here"] = CLOSED
    return {**answer, "documents": rows}


def _narrowed_search(answer: dict[str, Any], user: Any) -> dict[str, Any]:
    rows = [dict(row) for row in answer.get("results") or []]
    versions = _versions(row.get("id") for row in rows)
    closed = closed_versions(versions.values())
    answers = answer_versions(versions.values())
    for row in rows:
        version = versions.get(str(row.get("id")))
        if version in closed:
            row["snippet"] = ""
        elif version in answers:
            row["snippet"] = _without_contacts(row.get("snippet"))
    found = {**answer, "results": rows}
    asked = _asked(answer)
    others = _other_words(asked)
    if others:
        found["search_also"] = others
    named = opinions_named(user, [asked, *others])
    if named:
        found["sent_opinions"] = {
            "about": "Koda's sent opinions with these words in the title, the Teema or the summary",
            "total": len(named),
            "newest": [
                {
                    "id": ids.format_source_id(ids.SUBMISSION, row.pk),
                    "title": row.title,
                    "sent": _day(row).isoformat(),
                }
                for row in named[:NEWEST]
            ],
        }
    return found


def _asked(answer: Mapping[str, Any]) -> str:
    return str(answer.get("relaxed_from") or answer.get("query") or "")


#: The sent opinions one search names, and how many make its words too common to be a subject.
NEWEST = 10
TOO_COMMON = 60


def _day(submission: Any) -> Any:
    from django.utils import timezone

    return timezone.localtime(submission.sent_at).date()


def _stems(query: str) -> list[str]:
    """What of each word an Estonian ending leaves: «alampalk» and «alampalga» are «alampal».

    One letter less of a word that ends in a consonant and two of one that ends in a vowel. Not
    more: «automa» would find «automaatne» for «automaks» (real titles, 27.12.2026).
    """
    words = [word.strip(".,;:!?()«»\"'") for word in query.split()]
    return [
        w if w.isdigit() else w[: max(4, len(w) - (2 if w[-1].lower() in "aeiouõäöü" else 1))]
        for w in words
        if len(w) > 2
    ]


def opinions_named(user: Any, queries: Iterable[str]) -> list[Any]:
    """Koda's sent opinions that are about one of these by name, newest first.

    By the words of the title, the Teema's title and the summary, every word of a query: an
    opinion whose text only mentions them is not «about» them. The person's own access, without
    «Piiratud».
    """
    from app.submissions.models import Submission

    wanted = Q()
    for query in queries:
        stems = _stems(query)
        if not any(len(stem) > 3 or stem.isdigit() for stem in stems):
            continue
        every = Q()
        for stem in stems:
            every &= (
                Q(title__icontains=stem)
                | Q(matter__title__icontains=stem)
                | Q(summary__icontains=stem)
            )
        wanted |= every
    if not wanted:
        return []
    with scope():
        rows = list(
            Submission.objects.visible_to(user)
            .historically_sent()
            .filter(wanted, matter__deleted_at__isnull=True)
            .order_by("-sent_at", "pk")[: TOO_COMMON + 1]
        )
    return rows if len(rows) <= TOO_COMMON else []


def unread_opinions(
    user: Any, searches: Iterable[Mapping[str, Any]], opened: Iterable[str]
) -> list[str]:
    """The opinions the searches named and the answer did not open, by their own ids.

    ``opened`` are the source ids read or quoted; an opinion opened as its file counts as read.
    """
    from app.submissions.models import Submission

    named: set[Any] = set()
    for asked in {_asked(result) for result in searches if result.get("sent_opinions")}:
        named.update(row.pk for row in opinions_named(user, [asked, *_other_words(asked)]))
    if not named:
        return []
    documents, submissions = set(), set()
    for value in opened:
        try:
            source = ids.parse_source_id(value)
        except ids.MalformedSourceId:
            continue
        if source.prefix == ids.DOCUMENT:
            documents.add(source.pk)
        elif source.prefix == ids.SUBMISSION:
            submissions.add(source.pk)
    rows = Submission.objects.filter(pk__in=named).exclude(pk__in=submissions)
    left = rows.exclude(
        pk__in=Submission.objects.filter(
            Q(final_version__document__in=documents)
            | Q(sent_file_rows__version__document__in=documents),
            pk__in=named,
        ).values("pk")
    )
    return [str(pk) for pk in left.order_by("-sent_at", "pk").values_list("pk", flat=True)]


def opinions_shown(user: Any, stored: Any) -> dict[str, Any] | None:
    """The unread opinions as this person may see them now: the newest, and how many more."""
    from app.submissions.models import Submission
    from app.submissions.opinions import opinions_url

    if not isinstance(stored, list) or not stored:
        return None
    with scope():
        rows = list(
            Submission.objects.visible_to(user)
            .historically_sent()
            .filter(pk__in=stored, matter__deleted_at__isnull=True)
            .select_related("matter")
            .order_by("-sent_at", "pk")
        )
    if not rows:
        return None
    return {
        "total": len(rows),
        "more": max(len(rows) - NEWEST, 0),
        "rows": [
            {"title": row.title, "url": opinions_url(row.matter), "day": _day(row)}
            for row in rows[:NEWEST]
        ],
    }


def _other_words(query: str) -> list[str]:
    """The searches that find the same subject under its other names."""
    asked = " ".join(query.lower().split())
    for beginnings, searches in _SAME_SUBJECT:
        if any(beginning in asked for beginning in beginnings):
            return [words for words in searches if words.lower() != asked]
    return []


#: Which of a file's pages or sheets one reading gave, as the reader says it (`covered`).
_PARTS = re.compile(r"\(parts (\d+)–(\d+) of (\d+)\)")


def in_part(readings: Iterable[Mapping[str, Any]]) -> bool:
    """Whether these readings of one file leave some of its text unread."""
    about = [(str(one.get("id")), one.get("metadata") or {}) for one in readings]
    given = {source_id for source_id, _ in about}
    seen: set[int] = set()
    total = 0
    for _, metadata in about:
        if metadata.get("fragment_cut") and str(metadata.get("next_id")) not in given:
            return True
        covered = _PARTS.search(str(metadata.get("covered") or ""))
        if covered:
            first, last, total = (int(number) for number in covered.groups())
            seen.update(range(first, last + 1))
    return len(seen) < total


def characters(result: Any) -> int:
    """How much of the question's reading limit a tool's result took."""
    text = result.get("text") if isinstance(result, Mapping) else None
    return len(text) if isinstance(text, str) else 0


def kept(result: dict[str, Any]) -> dict[str, Any]:
    """A fetched source as the question keeps it: what was read, never the text itself."""
    return {
        **{key: value for key, value in result.items() if key != "text"},
        "text_chars": characters(result),
    }
