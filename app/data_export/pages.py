"""The pages a person reads: one per Teema, one per loose letter, and the list.

Plain HTML with nothing outside the file, so a page opens in any browser from
any folder in twenty years. Every value is escaped here, at the one place
markup is made; a link is only made of an http(s) address.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from html import escape
from typing import Any
from urllib.parse import quote

from django.utils import timezone

from app.core.dates import format_estonian_date
from app.core.richtext import sanitize_entry_html
from app.workflow.dates import format_at_precision

_STYLE = (
    "body{font:16px/1.5 system-ui,sans-serif;max-width:70rem;margin:2rem auto;padding:0 1rem;"
    "color:#1a1a1a;background:#fff}table{border-collapse:collapse;width:100%}"
    "td,th{text-align:left;vertical-align:top;padding:.35rem .75rem .35rem 0;"
    "border-bottom:1px solid #ddd}th{font-weight:600}dl{display:grid;"
    "grid-template-columns:max-content 1fr;gap:.25rem 1.5rem}dt{font-weight:600}dd{margin:0}"
    ".tekst{white-space:pre-wrap;overflow-wrap:anywhere}h2{margin-top:2.5rem}"
)

Row = dict[str, Any]


def day(value: Any, precision: str | None = None) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        value = timezone.localtime(value).date()
    if precision:
        return format_at_precision(value, precision)
    return format_estonian_date(value)


def text(value: Any) -> str:
    return escape(str(value or ""))


def paragraph(value: Any) -> str:
    return f'<div class="tekst">{text(value)}</div>' if str(value or "").strip() else ""


def rich(value: Any) -> str:
    """A stored fragment of markup, cleaned again rather than trusted for having been once."""
    cleaned = sanitize_entry_html(str(value or ""))
    return f"<div>{cleaned}</div>" if cleaned.strip() else ""


def link(address: Any, label: Any = "") -> str:
    shown = text(label or address)
    if str(address or "").lower().startswith(("http://", "https://")):
        return f'<a href="{escape(str(address), quote=True)}">{shown}</a>'
    return shown


def file_link(path: str, label: Any) -> str:
    """`path` is relative to the page. Quoted, so «#» and «%» in a name still open."""
    return f'<a href="{escape(quote(path), quote=True)}">{text(label)}</a>'


def page(title: str, parts: Iterable[str]) -> str:
    return (
        f'<!doctype html>\n<html lang="et">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{text(title)}</title>\n<style>{_STYLE}</style>\n</head>\n<body>\n"
        + "\n".join(part for part in parts if part)
        + "\n</body>\n</html>\n"
    )


def facts(pairs: Iterable[tuple[str, str]]) -> str:
    """Label and ready markup; a fact nobody recorded has no line."""
    lines = "".join(f"<dt>{text(name)}</dt><dd>{value}</dd>" for name, value in pairs if value)
    return f"<dl>{lines}</dl>" if lines else ""


def table(headings: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    body = "\n".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    if not body:
        return ""
    head = "".join(f"<th>{text(name)}</th>" for name in headings)
    return f"<table>\n<thead><tr>{head}</tr></thead>\n<tbody>\n{body}\n</tbody>\n</table>"


def section(heading: str, body: str) -> str:
    return f"<h2>{text(heading)}</h2>\n{body}" if body else ""


@dataclass(frozen=True)
class Dated:
    """How one kind of record reads as a line of «Teema käik»."""

    group: str
    name: str
    when: str
    precision: str = ""
    kind: str = ""
    titles: tuple[str, ...] = ()
    bodies: tuple[str, ...] = ()
    links: tuple[str, ...] = ()
    #: The bodies are the application's own sanitised HTML, not plain text.
    markup: bool = False
    #: The column of `DocumentLink` that ties a file to this record.
    linked_by: str = ""


#: In the order two records of one day are read.
CHRONOLOGY: tuple[Dated, ...] = (
    Dated(
        "menetluse_arengud",
        "Menetluse areng",
        "occurred_on",
        "occurred_on_precision",
        titles=("title",),
        bodies=("note",),
        linked_by="procedural_development_id",
    ),
    Dated(
        "sissekanded",
        "Sissekanne",
        "occurred_at",
        kind="kind_nimi",
        titles=("organisation_nimi",),
        bodies=("body",),
        links=("url",),
        markup=True,
        linked_by="entry_id",
    ),
    Dated(
        "kaasamised",
        "Kaasamine",
        "occurred_on",
        "occurred_on_precision",
        kind="kind_nimi",
        titles=("title",),
        bodies=("note", "feedback_received"),
        links=("url", "smaily_url", "alchemer_url"),
        linked_by="engagement_id",
    ),
    Dated(
        "valised_seisukohad",
        "Väline seisukoht",
        "stated_on",
        "stated_on_precision",
        titles=("organisation_nimi", "source_label"),
        bodies=("summary", "lawyer_note"),
        links=("url",),
        linked_by="external_position_id",
    ),
    Dated(
        "arvamused",
        "Koja arvamus",
        "sent_at",
        "sent_at_precision",
        kind="status_nimi",
        titles=("title",),
        bodies=("summary", "notes"),
        linked_by="submission_id",
    ),
    Dated(
        "ylevaated",
        "Ülevaade / uudis",
        "published_on",
        kind="status_nimi",
        titles=("title",),
        links=("url",),
    ),
    Dated(
        "olulised_tahtajad",
        "Oluline tähtaeg",
        "date_value",
        "date_precision",
        kind="status_nimi",
        titles=("title",),
        bodies=("note",),
        linked_by="important_date_id",
    ),
    Dated(
        "joustumised",
        "Jõustumine",
        "date_value",
        "date_precision",
        kind="status_nimi",
        titles=("description",),
        bodies=("note",),
        links=("source_url",),
        linked_by="effective_date_id",
    ),
    Dated(
        "toovoidud",
        "Töövõit",
        "period_date",
        "date_precision",
        kind="status_nimi",
        titles=("title",),
        bodies=("detail", "note"),
        links=("source_url",),
        linked_by="work_victory_id",
    ),
    Dated(
        "jargmised_tegevused",
        "Järgmine tegevus",
        "target_date",
        "date_precision",
        kind="status_nimi",
        titles=("text",),
    ),
)


def _sortable(value: Any) -> tuple[int, date]:
    if value is None:
        return (1, date.max)
    return (0, timezone.localtime(value).date() if isinstance(value, datetime) else value)


def _chronology(records: dict[str, list[Row]], links_of: Callable[[str, Any], str]) -> str:
    lines: list[tuple[tuple[int, date], list[str]]] = []
    for spec in CHRONOLOGY:
        for row in records[spec.group]:
            # Taken off the Teema by a lawyer. Kept in `teema.json`, with who and when.
            if row.get("removed_at"):
                continue
            when = row[spec.when]
            kind = text(row.get(spec.kind)) if spec.kind else ""
            body = [
                f"<strong>{text(row.get(name))}</strong>" for name in spec.titles if row.get(name)
            ]
            if spec.group == "arvamused":
                saajad = [
                    r["organisation_nimi"]
                    for r in records["arvamuste_saajad"]
                    if r["submission_id"] == row["id"] and r.get("organisation_nimi")
                ]
                body.append(text("Saaja: " + "; ".join(saajad)) if saajad else "")
            body += [(rich if spec.markup else paragraph)(row.get(name)) for name in spec.bodies]
            body += [link(row.get(name)) for name in spec.links if row.get(name)]
            body.append(links_of(spec.linked_by, row["id"]))
            lines.append(
                (
                    _sortable(when),
                    [
                        text(day(when, row.get(spec.precision) if spec.precision else None)),
                        text(spec.name) + (f"<br>{kind}" if kind else ""),
                        "<br>".join(part for part in body if part),
                    ],
                )
            )
    lines.sort(key=lambda line: line[0])
    return table(("Kuupäev", "Mis", "Sisu"), [cells for _, cells in lines])


def names(rows: Iterable[Row], key: str) -> str:
    """Several names in one cell, in an order that does not drift. Not escaped."""
    return "; ".join(sorted(str(row[key]) for row in rows if row.get(key)))


def teema_page(bundle: dict[str, Any]) -> str:
    """The page for what `teema.json` holds: the same bundle, so the two agree."""
    teema: Row = bundle["teema"]
    records: dict[str, list[Row]] = bundle["kirjed"]
    files: list[Row] = bundle["failid"]
    by_document: dict[Any, list[Row]] = {}
    for item in files:
        if not item["eemaldatud"]:  # as under «Failid»: not those taken off the Teema
            by_document.setdefault(item.get("dokument_id"), []).append(item)
    versions = {row["id"]: row["document_id"] for row in records["dokumentide_versioonid"]}

    def links_of(column: str, pk: Any) -> str:
        """The files tied to one record, each once."""
        if not column:
            return ""
        documents = [r["document_id"] for r in records["dokumentide_seosed"] if r[column] == pk]
        if column == "submission_id":
            sent = [r["version_id"] for r in records["arvamuste_failid"] if r[column] == pk]
            sent += [r["final_version_id"] for r in records["arvamused"] if r["id"] == pk]
            documents += [versions[version] for version in sent if version in versions]
        found = [item for d in dict.fromkeys(documents) for item in by_document.get(d, ())]
        return "<br>".join(file_link(item["tee"], item["nimi"]) for item in found if item["tee"])

    reference = bundle["viide"]
    head = facts(
        (
            ("Vastutaja", text(teema.get("owner_nimi") or teema.get("former_owner_name"))),
            ("Kaasvastutajad", text(names(records["kaasvastutajad"], "user_nimi"))),
            ("Avatud", "jah" if teema["is_open"] else "ei"),
            ("Hetkeseis", text(teema.get("stage_nimi"))),
            ("Lõpetamise põhjus", text(teema.get("disposition_nimi"))),
            ("Lõpetamise selgitus", text(teema.get("disposition_reason"))),
            ("Jätkub teemana", text(teema.get("superseded_by_nimi"))),
            ("Menetlusliik", text(teema.get("track_nimi"))),
            ("Õigusakti liik", text(names(records["oigusaktid"], "legalinstrumenttype_nimi"))),
            ("Muu õigusakti liik", text(teema.get("legal_instrument_other"))),
            ("Valdkond", text(names(records["valdkonnad"], "policyarea_nimi"))),
            ("Muu valdkond", text(teema.get("policy_area_other"))),
            ("Saatja", text(names(records["saatjad"], "organisation_nimi"))),
            ("Adressaat", text(teema.get("addressee_organisation_nimi"))),
            ("Saabus", text(day(teema["received_date"]))),
            ("Arvamuse tähtaeg", text(day(teema["response_deadline"]))),
            ("Suletud", text(day(teema["closed_at"]))),
            ("Sildid", text(names(records["sildid"], "tag_nimi"))),
            ("Muud pealkirjad", text("; ".join(teema["alternate_titles"] or ()))),
            ("Tuntud ka kui", text("; ".join(teema["aliases"] or ()))),
            ("Nähtavus", text(teema.get("visibility_nimi"))),
        )
    )
    related = [
        (text(row["matter_b_nimi" if row["matter_a_id"] == teema["id"] else "matter_a_nimi"]),)
        for row in records["seotud_teemad"]
    ]
    # One line per file: not those taken off the Teema, nor a second mention of
    # content already listed.
    live = [item for item in files if not item["eemaldatud"] and not item["sama_sisu"]]
    return page(
        f"{reference} {teema['title']}",
        (
            f"<p>{file_link('../../../index.html', 'Kõik teemad')}</p>",
            f"<h1>{text(reference)} · {text(teema['title'])}</h1>",
            head,
            section("Lühikokkuvõte", paragraph(teema["brief_summary"])),
            section("Koja seisukoht", paragraph(teema["position_summary"])),
            section("Põhjendus", paragraph(teema["rationale_summary"])),
            section("Teema käik", _chronology(records, links_of)),
            section("Postipoisi kirjad", "".join(letter_body(x, 3) for x in bundle["kirjad"])),
            section("OneNote'i lehed", "".join(note_body(x, 3) for x in bundle["onenote"])),
            section(
                "Menetluse lingid",
                table(
                    ("Liik", "Link"),
                    [
                        (text(r.get("kind_nimi")), link(r["url"], r["label"]))
                        for r in records["menetluse_lingid"]
                        if not r["removed_at"]
                    ],
                ),
            ),
            section("Seotud teemad", table(("Teema",), related)),
            section("Failid", files_table(live)),
        ),
    )


def files_table(files: Iterable[Row]) -> str:
    return table(
        ("Fail", "Liik", "Saadud"),
        [
            (
                file_link(item["tee"], item["nimi"]) if item["tee"] else text(item["nimi"]),
                text(item["liik"]) if item["tee"] else text(f"puudu: {item['markus']}"),
                text(day(item.get("saadud"))),
            )
            for item in files
        ],
    )


def letter_body(letter: dict[str, Any], level: int = 1) -> str:
    row = letter["kiri"]
    return (
        f"<h{level}>{text(row['title'])}</h{level}>"
        + facts(
            (
                ("Kirja ID", text(row["kirja_id"])),
                ("Kirja kuupäev", text(day(row["letter_date"]))),
                ("Registreeritud", text(day(row["registered_on"]))),
                ("Saaja", text(row["recipient"])),
                ("Osakond", text(row["department"])),
                ("Failid", _file_links(letter["failid"])),
            )
        )
        + paragraph(row["body"])
    )


def note_body(note: dict[str, Any], level: int = 1) -> str:
    row = note["leht"]
    place = " → ".join(
        part
        for part in (row["source_section_group"], row["source_section"], row["source_parent_page"])
        if part
    )
    return (
        f"<h{level}>{text(row['title'])}</h{level}>"
        + facts(
            (
                ("Asukoht", text(place)),
                ("Loodud", text(day(row["source_created_at"]))),
                ("Muudetud", text(day(row["source_modified_at"]))),
                ("Failid", _file_links(note["failid"])),
            )
        )
        + paragraph(row["derived_text"])
    )


def _file_links(files: Iterable[Row]) -> str:
    return "<br>".join(
        file_link(item["tee"], item["nimi"])
        if item["tee"]
        else text(f"{item['nimi']} (puudu: {item['markus']})")
        for item in files
    )


def index_page(
    rows: Iterable[Row], *, when: datetime, loose: Sequence[tuple[str, str, int]]
) -> str:
    listing = table(
        ("Viide", "Pealkiri", "Vastutaja", "Hetkeseis", "Avatud", "Saabus", "Faile"),
        [
            (
                text(row["viide"]),
                file_link(f"{row['kaust']}/teema.html", row["pealkiri"]),
                text(row["vastutaja"]),
                text(row["hetkeseis"]),
                "jah" if row["avatud"] else "ei",
                text(day(row["saabus"])),
                str(row["faile"]),
            )
            for row in rows
        ],
    )
    return page(
        "Juristidi eksport",
        (
            f"<h1>Juristidi eksport {text(day(when))}</h1>",
            section(
                "Ilma teemata",
                table(
                    ("Mis", "Arv"),
                    [(file_link(path, name), str(count)) for path, name, count in loose if count],
                ),
            ),
            section("Teemad", listing),
        ),
    )
