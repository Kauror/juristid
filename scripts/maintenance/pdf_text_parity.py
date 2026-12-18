"""Compare the PDF parser's native text before and after the PDFium switch (W4-03).

Read only. For every PDF under the given roots it reads the text layer twice:

* **before**: pypdf alone, page by page, exactly as `app/documents/extraction/pdf.py`
  did up to parser version 1;
* **after**: `pdf._native_text_per_page`, PDFium first with pypdf as the fallback;

normalises both as the parser stores them (`normalise`, `storable_text`), and
counts the pages that are identical, the pages that differ only in whitespace,
and the pages that differ in characters. It prints numbers and file digests
only, never document text, so its output can leave the host even though the
files cannot.

It writes nothing, needs no database and no network, and does not import Django
settings. On the production host run it from the new image, in a throwaway
container with the evidence tree mounted read-only (see the pull request).

    python scripts/maintenance/pdf_text_parity.py ROOT [ROOT ...] [--limit N] [--offset N]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

#: The thin-page threshold in production settings (EXTRACTION_OCR_MIN_NATIVE_CHARACTERS).
THIN_PAGE_CHARACTERS = 120
MAX_PAGES = 500


def pdf_files(roots: list[str]) -> Iterator[Path]:
    for root in roots:
        base = Path(root)
        candidates = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        for path in candidates:
            try:
                with path.open("rb") as handle:
                    if b"%PDF-" in handle.read(1024):
                        yield path
            except OSError:
                continue


def _pypdf_reader(content: bytes):  # type: ignore[no-untyped-def]
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(content))
    if reader.is_encrypted and not reader.decrypt(""):
        return None
    return reader


def _before(content: bytes, page_count: int) -> list[str]:
    reader = _pypdf_reader(content)
    texts: list[str] = []
    for index in range(page_count):
        try:
            texts.append(reader.pages[index].extract_text() or "")
        except Exception:
            texts.append("")
    return texts


def compare(content: bytes, *, max_pages: int = MAX_PAGES) -> dict[str, object]:
    """One file's parity record: counts and timings, no text."""
    from app.documents.extraction.base import normalise, storable_text
    from app.documents.extraction.pdf import _native_text_per_page

    record: dict[str, object] = {"sha256": hashlib.sha256(content).hexdigest()[:16]}
    try:
        reader = _pypdf_reader(content)
        if reader is None:
            return record | {"skipped": "encrypted"}
        page_count = len(reader.pages)
    except Exception as error:
        return record | {"skipped": f"unreadable: {type(error).__name__}"}
    if page_count == 0 or page_count > max_pages:
        return record | {"skipped": f"pages={page_count}"}

    started = time.perf_counter()
    before_raw = _before(content, page_count)
    before_seconds = time.perf_counter() - started

    started = time.perf_counter()
    after_raw = _native_text_per_page(
        content, _pypdf_reader(content), page_count, short_page_characters=THIN_PAGE_CHARACTERS
    )
    after_seconds = time.perf_counter() - started

    identical = whitespace_only = differing = thin_changed = 0
    before_chars = after_chars = 0
    differing_pages: list[dict[str, int]] = []
    for number, (old_raw, new_raw) in enumerate(zip(before_raw, after_raw, strict=True), 1):
        old, new = storable_text(normalise(old_raw)), storable_text(normalise(new_raw))
        before_chars += len(old)
        after_chars += len(new)
        if (len(old_raw) < THIN_PAGE_CHARACTERS) != (len(new_raw) < THIN_PAGE_CHARACTERS):
            thin_changed += 1
        if old == new:
            identical += 1
        elif "".join(old.split()) == "".join(new.split()):
            whitespace_only += 1
        else:
            differing += 1
            differing_pages.append({"page": number, "before": len(old), "after": len(new)})
    return record | {
        "pages": page_count,
        "identical": identical,
        "whitespace_only": whitespace_only,
        "differing": differing,
        "thin_decision_changed": thin_changed,
        "before_chars": before_chars,
        "after_chars": after_chars,
        "before_seconds": round(before_seconds, 4),
        "after_seconds": round(after_seconds, 4),
        "differing_pages": differing_pages[:20],
    }


def summarise(records: list[dict[str, object]]) -> dict[str, object]:
    compared = [r for r in records if "skipped" not in r]

    def total(key: str) -> float:
        return sum(float(r[key]) for r in compared)  # type: ignore[arg-type]

    before, after = total("before_seconds"), total("after_seconds")
    return {
        "files": len(records),
        "compared": len(compared),
        "skipped": len(records) - len(compared),
        "files_identical": sum(1 for r in compared if r["differing"] == 0),
        "pages": int(total("pages")),
        "pages_identical": int(total("identical")),
        "pages_whitespace_only": int(total("whitespace_only")),
        "pages_differing": int(total("differing")),
        "pages_thin_decision_changed": int(total("thin_decision_changed")),
        "before_chars": int(total("before_chars")),
        "after_chars": int(total("after_chars")),
        "before_seconds": round(before, 2),
        "after_seconds": round(after, 2),
        "speed_up": round(before / after, 1) if after else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("roots", nargs="+")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many PDFs")
    parser.add_argument("--offset", type=int, default=0, help="skip this many PDFs first")
    parser.add_argument("--jsonl", help="also write one record per file here")
    args = parser.parse_args(argv)

    import pypdf  # noqa: F401  # imported before the clock starts, for both readers
    import pypdfium2  # noqa: F401

    records: list[dict[str, object]] = []
    out = open(args.jsonl, "w", encoding="utf-8") if args.jsonl else None
    try:
        for position, path in enumerate(pdf_files(args.roots)):
            if position < args.offset:
                continue
            if args.limit and len(records) >= args.limit:
                break
            try:
                content = path.read_bytes()
            except OSError as error:
                record: dict[str, object] = {"skipped": f"unreadable: {error.errno}"}
            else:
                record = compare(content)
            records.append(record)
            if out:
                out.write(json.dumps(record) + "\n")
            if record.get("differing"):
                print(json.dumps(record), file=sys.stderr)
    finally:
        if out:
            out.close()
    print(json.dumps(summarise(records), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
