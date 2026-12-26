"""Helper 3, part two: what changed in a ministry draft between two register documents.

KO 17.12.2026: «Build it for the ministry documents as well, document registers.»
The nightly register watch already finds, for an open Teema, the documents the
ministries' registers (adr.rik.ee and the two PDR registers) hold about its law;
a draft sent out for consultation, sent round again and sent to the Government
shows up there as a document of its own each time. This module groups those
documents into the versions of one draft and compares the newest two exactly as
`bill_changes` compares a Riigikogu bill's readings: provision by provision
without a model (`versions.compare`), the model only explaining what that found
(`versions.explain`, ADR 0227 §4).

**Which documents are a draft's versions.** A finding counts when its title says
«eelnõu», its title is not a reply, feedback or proposal about one
(`NOT_A_DRAFT`), and one of its files is named as a draft («…Õigusakti
eelnõu.asice», «…eelnõu … esitamine.asice»). Versions of one draft share a key:
on adr.rik.ee the register's own file series («8-15425-52» and «8-15425-55» are
the same draft), elsewhere the title without its stage words («teisele
kooskõlastusringile esitamine», «Vabariigi Valitsusele esitamine»).

**Where the text is.** Ministries file a draft as a signed ASiC-E container; the
draft text is the container's file that is not a memo, annex or list of amendments,
the one with the most provisions (a cover letter named «… eelnõu … esitamine» has
none), preferring `.docx` over `.pdf`. The container is checked like every ZIP this
code opens (`guard_office_container`) and nothing is written to disk. A version
without a readable draft text is skipped and named in the night's notes.

**Nothing is paid for twice.** A pair already compared is not fetched again, and
`analysis.run` caches by the texts' digests. Rows carry ``bill=None``; the two
documents (``<source>:<external id>#<file>``) in ``sources`` tie a row to the
Teemad whose findings name them, so no migration is needed.
"""

from __future__ import annotations

import io
import logging
import posixpath
import re
import time
import zipfile
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from app.core import failures
from app.riigikogu import analysis, documents, versions
from app.riigikogu.enums import AnalysisStatus, AnalysisType, TextStatus
from app.riigikogu.models import Analysis

logger = logging.getLogger(__name__)

#: At most this many draft pairs a night: never-compared first.
PAIRS_MAX = 40
#: Seconds one pair may spend on the registers, listing and files together.
FETCH_BUDGET_SECONDS = 60.0
#: Titles about a draft that are not a version of it.
NOT_A_DRAFT = (
    "vastus",
    "vastuskiri",
    "tagasiside",
    "muudatusettepanek",
    "ettepanek",
    "seisukoh",
    "arvamus",
    "päring",
    "selgitustaotlus",
    "edastamine",
)
#: Stage words a ministry adds to a draft's title, longest first.
STAGE_WORDS = (
    "esitamine kooskõlastamiseks ja arvamuse avaldamiseks",
    "kooskõlastamiseks ja arvamuse avaldamiseks",
    "teisele kooskõlastusringile esitamine",
    "kolmandale kooskõlastusringile esitamine",
    "kordusele kooskõlastusringile esitamine",
    "kooskõlastamiseks esitamine",
    "vabariigi valitsusele esitamine",
    "arvamuse avaldamiseks",
    "arvamuse andmiseks",
    "valitsusele esitamine",
    "kooskõlastamiseks",
    "esitamine",
)
_ADR_SERIES = re.compile(r"^(\d[\d.]*(?:-\d+)*)-\d+\s+\d{2}\.\d{2}\.\d{4}\s+õigusakti eelnõu")
_BILL_MARK = re.compile(r"\(\s*\d+\s*se\s*\)")
_NOT_WORD = re.compile(r"[^\wõäöüšž]+")
PREFERRED = (".docx", ".pdf")
#: Words in a container file's name that make it a memo, table or letter, never the draft.
NOT_THE_DRAFT = ("tabel", "seletuskir", "kaaskiri", "märkus", "kiri.", "mõjuanalüüs")
#: Files of one container read in search of the draft.
MAX_INNER = 8
#: A text with fewer provisions than this is a letter about the draft, not the draft.
MIN_PROVISIONS = 2
_PROVISION = re.compile(r"(?m)^\s*§\s*\d+[¹²³⁴⁵⁶⁷⁸⁹\d]*\.")
NO_TEXT = "eelnõu teksti ei leitud"


@dataclass(frozen=True)
class Version:
    """One register document that holds a version of a draft."""

    source: str
    external_id: str
    title: str
    occurred_on: Any
    url: str
    matters: frozenset[int]

    @property
    def document(self) -> str:
        return f"{self.source}:{self.external_id}"


@dataclass(frozen=True)
class Pair:
    key: str
    old: Version
    new: Version

    @property
    def matters(self) -> frozenset[int]:
        return self.old.matters | self.new.matters


def _draft_file(files: Any) -> str:
    """The name of the finding's file that is named as a draft, or ``""``."""
    for one in files or []:
        name = str((one or {}).get("name") or "") if isinstance(one, dict) else ""
        folded = name.casefold()
        if ("eelnõu" in folded or "eelnou" in folded) and folded.endswith(
            (".asice", ".bdoc", *PREFERRED)
        ):
            return name
    return ""


def is_version(title: str, files: Any) -> bool:
    folded = (title or "").casefold()
    if "eelnõu" not in folded and "eelnou" not in folded:
        return False
    # «… arvamuse avaldamiseks» says why the draft was sent; it is not an opinion about it.
    for words in STAGE_WORDS:
        folded = folded.replace(words, " ")
    if any(word in folded for word in NOT_A_DRAFT):
        return False
    return bool(_draft_file(files))


def key_of(source: str, title: str, files: Any) -> str:
    """What versions of one draft share: the register's file series, else the bare title."""
    name = _draft_file(files).casefold()
    series = _ADR_SERIES.match(name)
    if series:
        return f"{source}:sari:{series.group(1)}"
    bare = _BILL_MARK.sub(" ", (title or "").casefold())
    for words in STAGE_WORDS:
        bare = bare.replace(words, " ")
    bare = " ".join(_NOT_WORD.sub(" ", bare).split())
    return f"{source}:pealkiri:{bare}"


def pairs() -> list[Pair]:
    """The newest two versions of every draft an open, sendable Teema's register finds hold."""
    from app.register_watch import outbound
    from app.register_watch.models import WatchFinding, WatchSource

    rows = (
        WatchFinding.objects.filter(target__active=True, matter__in=outbound.sendable_topics())
        .exclude(target__source=WatchSource.RIIGIKOGU)
        .exclude(files=None)
        .select_related("target")
        .order_by("occurred_on", "created_at")
    )
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        if not is_version(row.title, row.files):
            continue
        key = key_of(row.target.source, row.title, row.files)
        held = groups.setdefault(key, {}).setdefault(
            f"{row.target.source}:{row.external_id}",
            {
                "source": row.target.source,
                "external_id": row.external_id,
                "title": row.title,
                "occurred_on": row.occurred_on,
                "url": row.url,
                "matters": set(),
            },
        )
        held["matters"].add(row.matter_id)
    found: list[Pair] = []
    for key, held in groups.items():
        if len(held) < 2:
            continue
        old, new = list(held.values())[-2:]
        found.append(
            Pair(
                key=key,
                old=Version(**{**old, "matters": frozenset(old["matters"])}),
                new=Version(**{**new, "matters": frozenset(new["matters"])}),
            )
        )
    return found


def _documents_of(row: Analysis) -> set[str]:
    return {str(s.get("document") or "").split("#", 1)[0] for s in row.sources or []}


def compared() -> list[Analysis]:
    """The register-draft comparisons: never a simulated one in production."""
    rows = Analysis.objects.filter(
        bill__isnull=True, analysis_type=AnalysisType.VERSION_CHANGES
    ).exclude(status=AnalysisStatus.SUPERSEDED)
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        rows = rows.filter(mocked=False)
    return [r for r in rows.order_by("-updated_at") if r.result.get("register")]


def waiting(limit: int = PAIRS_MAX) -> list[Pair]:
    """`pairs` not yet compared (DONE), at most ``limit``."""
    done = {
        frozenset(_documents_of(r))
        for r in Analysis.objects.filter(
            bill__isnull=True,
            analysis_type=AnalysisType.VERSION_CHANGES,
            status=AnalysisStatus.DONE,
        )
        .exclude(result__has_key="part")
        .only("sources")
    }
    return [p for p in pairs() if frozenset({p.old.document, p.new.document}) not in done][:limit]


def for_matter(matter: Any) -> list[Analysis]:
    """The comparisons of drafts this Teema's register findings hold, newest first."""
    from app.register_watch.models import WatchFinding, WatchSource

    mine = {
        f"{source}:{external_id}"
        for source, external_id in WatchFinding.objects.filter(matter=matter)
        .exclude(target__source=WatchSource.RIIGIKOGU)
        .values_list("target__source", "external_id")
    }
    if not mine:
        return []
    found = [r for r in compared() if _documents_of(r) & mine]
    for row in found:
        source = str(row.result.get("register") or "")
        row.register_name = (  # type: ignore[attr-defined]
            WatchSource(source).label if source in WatchSource.values else ""
        )
    return found


def _inner_files(raw: bytes) -> list[tuple[str, bytes]]:
    """The text files inside a signed container that may hold the draft, guarded like
    every ZIP: never the memo, an annex or a list of amendments."""
    from app.documents.extraction.limits import current_limits, guard_office_container

    handle = io.BytesIO(raw)
    skip = {versions.ROLE_MEMO, versions.ROLE_ANNEX, versions.ROLE_AMENDMENTS}
    try:
        infos = guard_office_container(handle, current_limits())
        with zipfile.ZipFile(handle) as archive:
            names = [
                i.filename
                for i in infos
                if not i.is_dir()
                and not i.filename.upper().startswith("META-INF/")
                and i.filename.casefold().endswith(PREFERRED)
                and versions.document_role(posixpath.basename(i.filename)) not in skip
                and not any(w in i.filename.casefold() for w in NOT_THE_DRAFT)
            ]
            return [(posixpath.basename(n), archive.read(n)) for n in names[:MAX_INNER]]
    except Exception:  # a broken or oversized container is a missing text, not a failed night
        return []


def _provisions(text: str) -> int:
    """Provision headings («§ 3.» at a line's start): a letter or a table that only
    quotes provisions has few or none."""
    return len(_PROVISION.findall(text or ""))


def _source(version: Version, deadline: float) -> analysis.Source | None:
    """The version's draft text: of the files it may be in, the one with the most
    provisions (a cover letter named «… eelnõu … esitamine» has none)."""
    from app.register_watch import register_files
    from app.register_watch.sources.http import FetchError, get_bytes

    try:
        files = register_files.locate(version.source, version.external_id, deadline=deadline)
        named = [f for f in files if _draft_file([{"name": f.name}])]
        if not named:
            return None
        remote = named[0]
        raw = get_bytes(remote.host, remote.path, deadline=deadline)
    except FetchError as error:
        failures.note(error=error, service="register")
        return None
    if remote.name.casefold().endswith((".asice", ".bdoc")):
        candidates = _inner_files(raw)
    else:
        candidates = [(remote.name, raw)]
    best: tuple[int, int, str, Any] | None = None
    for name, content in candidates:
        text = documents.read(content, name)
        if text.status != TextStatus.READ or not text.text.strip():
            continue
        rank = (_provisions(text.text), 1 if name.casefold().endswith(".docx") else 0)
        if best is None or rank > best[:2]:
            best = (*rank, name, text)
    if best is None or best[0] < MIN_PROVISIONS:
        return None
    name, text = best[2], best[3]
    day = version.occurred_on
    when = f"{day.day}.{day.month}.{day.year}" if day else ""
    return analysis.Source(
        document=f"{version.document}#{name}",
        text=text.text,
        digest=text.digest,
        label=f"{version.title} ({when})" if when else version.title,
    )


def compare_one(pair: Pair, model: Any, result: Any) -> None:
    """Compare one pair into ``result`` (a `runner.Result`)."""
    deadline = time.monotonic() + FETCH_BUDGET_SECONDS
    old = _source(pair.old, deadline)
    new = _source(pair.new, deadline) if old is not None else None
    if old is None or new is None:
        result.notes.append(f"{pair.new.title[:80]}: {NO_TEXT}")
        return
    result.sent += 1
    row = versions.explain(bill=None, old=old, new=new, model=model, authorised=True)
    if row.status == AnalysisStatus.DONE:
        if not row.result.get("register"):
            row.result = {
                **row.result,
                "register": pair.new.source,
                "title": pair.new.title,
                "url": pair.new.url,
            }
            row.save(update_fields=["result", "updated_at"])
        result.kept += 1
    elif row.status == AnalysisStatus.REJECTED:
        result.rejected += 1
    else:
        result.failed += 1
