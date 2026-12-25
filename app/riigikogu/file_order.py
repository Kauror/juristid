"""Which of a document's files is read, the same whatever order the Riigikogu's API gives.

The API lists a document's files (and a bill's documents) in an order that changes from one
answer to the next. A reader that took the first one read now a cover letter, now the
annex with the content (991 SE, 25.12.2026), and each change looked like a new document,
so the model was asked, and paid, again. Everything here orders by what the register says
about a file and, last, by the file's own id: never by the place it was listed in.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

#: A cover letter or an e-mail notice: names the content, holds none of it.
COVER = ("kaaskiri", "e-teade", "teile on saabunud kiri")
#: A table of comments or a ministry's explanations: the answers themselves.
TABLE = ("tabel", "selgitus")
OPINION = ("arvamus", "seisukoh", "ettepanek")


def _content(name: str, title: str) -> int:
    words = f"{name} {title}".casefold().replace("_", " ")
    if any(w in words for w in COVER):
        return 3
    if any(w in words for w in TABLE):
        return 0
    return 1 if any(w in title.casefold() for w in OPINION) else 2


def suffix_rank(name: str, suffixes: tuple[str, ...]) -> int:
    lowered = name.casefold()
    return next((i for i, s in enumerate(suffixes) if lowered.endswith(s)), len(suffixes))


def in_order(
    files: Iterable[dict[str, Any]], suffixes: tuple[str, ...], *, read: Collection[str] = ()
) -> list[dict[str, Any]]:
    """The files, the one to read first first: a table or explanations, the opinion itself,
    any other file, a cover letter last; then by ``suffixes``. Between equals, a file
    already ``read`` stays the one read, and otherwise the file's id decides."""

    def key(one: dict[str, Any]) -> tuple[int, int, bool, str]:
        name = str(one.get("fileName") or "")
        uuid = str(one.get("uuid") or "")
        return (
            _content(name, str(one.get("fileTitle") or "")),
            suffix_rank(name, suffixes),
            uuid not in read,
            uuid,
        )

    return sorted(files, key=key)
