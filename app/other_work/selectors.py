"""What the «Muud tööd» pages read (docs/adr/0290)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from django.db.models import Count, Max, Prefetch, Q, QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone

from app.documents.models import Document
from app.matters.models import Matter
from app.other_work.models import OtherWorkFile, OtherWorkRow, OtherWorkYear


def visible_works(user: Any) -> QuerySet[Matter]:
    """Every page this person may open. The one way the product reads them."""
    return Matter.with_other_work.other_work().visible_to(user)


@dataclass(frozen=True)
class WorkLine:
    """One row of the list."""

    work: Matter
    years: str
    files: int
    last: date | None


def _span_of_years(labels: list[str]) -> str:
    if len(labels) < 2:
        return "".join(labels)
    return f"{labels[-1]}–{labels[0]}"


def work_lines(user: Any, query: str = "") -> list[WorkLine]:
    """The list: work that goes on first, then by the newest date on the page."""
    works = (
        visible_works(user)
        .select_related("owner")
        .prefetch_related(Prefetch("other_work_years", queryset=OtherWorkYear.objects.all()))
    )
    for word in query.split():
        works = works.filter(
            Q(title__icontains=word)
            | Q(owner__display_name__icontains=word)
            | Q(other_work_years__label__icontains=word)
            | Q(other_work_rows__text__icontains=word)
            | Q(
                other_work_rows__files__document__removed_at__isnull=True,
                other_work_rows__files__document__versions__original_filename__icontains=word,
            )
        )
    found = list(works.distinct())
    ids = [work.pk for work in found]
    files = dict(
        _files_of(user, ids)
        .values("row__matter")
        .annotate(number=Count("pk"))
        .values_list("row__matter", "number")
    )
    last = dict(
        OtherWorkRow.objects.filter(matter__in=ids)
        .order_by()
        .values("matter")
        .annotate(day=Max("happened_on"))
        .values_list("matter", "day")
    )
    lines = [
        WorkLine(
            work=work,
            years=_span_of_years([year.label for year in work.other_work_years.all()]),
            files=files.get(work.pk, 0),
            last=last.get(work.pk),
        )
        for work in found
    ]
    lines.sort(key=lambda line: line.work.title.casefold())
    lines.sort(key=lambda line: line.last or date.min, reverse=True)
    lines.sort(key=lambda line: not line.work.is_open)
    return lines


def _files_of(user: Any, work_ids: Iterable[Any]) -> QuerySet[OtherWorkFile]:
    return OtherWorkFile.objects.filter(
        row__matter__in=work_ids, document__in=Document.objects.visible_to(user)
    ).order_by()


@dataclass(frozen=True)
class RowFile:
    document: Document

    @property
    def version(self) -> Any:
        return self.document.current_version

    @property
    def name(self) -> str:
        return self.version.original_filename if self.version else self.document.title


@dataclass
class RowLine:
    row: OtherWorkRow
    files: list[RowFile] = field(default_factory=list)

    @property
    def link_label(self) -> str:
        """The address as a person reads it: no scheme, no «www.»."""
        return self.row.url.split("://", 1)[-1].removeprefix("www.").rstrip("/")


@dataclass
class Section:
    """«Kõik aastad» (no year), one year, or the whole list of a page without years."""

    year: OtherWorkYear | None
    rows: list[RowLine] = field(default_factory=list)
    is_open: bool = False

    @property
    def key(self) -> str:
        return str(self.year.pk) if self.year is not None else "koik"

    @property
    def files(self) -> int:
        return sum(len(line.files) for line in self.rows)

    @property
    def span(self) -> str:
        """«13.7–3.11.2026»: the first and the last day, the year once when it is one."""
        days = [line.row.happened_on for line in self.rows if line.row.happened_on]
        if not days or self.year is None:
            return ""
        first, last = min(days), max(days)
        end = f"{last.day}.{last.month}.{last.year}"
        if first == last:
            return end
        start = f"{first.day}.{first.month}"
        return f"{start}–{end}" if first.year == last.year else f"{start}.{first.year}–{end}"


@dataclass(frozen=True)
class WorkPage:
    work: Matter
    sections: list[Section]
    has_years: bool
    last: date | None
    next_year: str
    #: Anything on the page at all, whatever a filename search left of it.
    has_rows: bool


def next_year_label(labels: Iterable[str]) -> str:
    """What «+ Uus aasta» offers: the year after the newest, or this one."""
    numbers = [int(label) for label in labels if label.isdigit() and len(label) == 4]
    return str(max(numbers) + 1 if numbers else timezone.localdate().year)


def work_page(work: Matter, user: Any, *, filename: str = "", opened: str = "") -> WorkPage:
    """The page's sections: «Kõik aastad», then the years from the newest.

    The newest year is open, the one being worked on (``opened``) and, in a filename
    search, every section that has a hit.
    """
    years = list(OtherWorkYear.objects.filter(matter=work))
    lines = {row.pk: RowLine(row) for row in OtherWorkRow.objects.filter(matter=work)}
    documents = (
        Document.objects.visible_to(user)
        .filter(matter=work, other_work_file__isnull=False)
        .select_related("current_version", "other_work_file")
        .order_by("other_work_file__created_at", "other_work_file__pk")
    )
    for document in documents:
        lines[document.other_work_file.row_id].files.append(RowFile(document))
    has_rows = bool(lines)
    last = max(
        (line.row.happened_on for line in lines.values() if line.row.happened_on), default=None
    )

    sections = {None: Section(None, is_open=True)} | {year.pk: Section(year) for year in years}
    wanted = filename.casefold()
    for line in lines.values():
        if wanted:
            line.files = [file for file in line.files if wanted in file.name.casefold()]
            if not line.files:
                continue
        sections[line.row.year_id].rows.append(line)
    if years:
        sections[years[0].pk].is_open = True
    for section in sections.values():
        section.is_open = section.is_open or section.key == opened or bool(wanted)
    shown = [section for section in sections.values() if section.rows or not wanted]
    return WorkPage(
        work=work,
        sections=shown,
        has_years=bool(years),
        last=last,
        next_year=next_year_label(year.label for year in years),
        has_rows=has_rows,
    )


def related_topics(work: Matter, user: Any) -> list[Matter]:
    from app.related_materials.selectors import confirmed_relations

    return [item.other for item in confirmed_relations(work, user)]


def page_text(work: Matter) -> str:
    """What search knows of a page beside its name: its years and what was done."""
    years = OtherWorkYear.objects.filter(matter=work).values_list("label", flat=True)
    texts = OtherWorkRow.objects.filter(matter=work).exclude(text="").values_list("text", flat=True)
    return " ".join([*years, *texts])


def redirect_to_other_work(request: HttpRequest, pk: Any) -> HttpResponse:
    """The page a Teema address turned out to name, or the 404 it would have been.

    Every record's address is built as a Teema's (`app.search.links`, the MCP answers, a
    related material); `?dokument=` keeps its file, in the year that holds it.
    """
    work = get_object_or_404(visible_works(request.user), pk=pk)
    address = reverse("other_work:detail", kwargs={"pk": work.pk})
    try:
        document_id = uuid.UUID(request.GET.get("dokument") or "")
    except ValueError:
        return redirect(address)
    row = OtherWorkRow.objects.filter(matter=work, files__document=document_id).first()
    if row is None:
        return redirect(address)
    year = f"?ava={row.year_id}" if row.year_id else ""
    return redirect(f"{address}{year}#dokument-{document_id}")
