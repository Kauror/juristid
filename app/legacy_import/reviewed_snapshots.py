"""The register workbooks a person approved, by digest, and the name each is shown by.

The load they were approved for is finished and its code is gone (docs/adr/0021). The
digest is still what a `CurrentRegisterState` row and a source reference name, and
`register_display.snapshot_label` turns it back into the workbook's name.
"""

from __future__ import annotations

#: Digest to file name. An entry is never removed: a row naming a digest this list has
#: forgotten would be evidence without provenance.
REVIEWED_SNAPSHOTS: dict[str, str] = {
    "f38906c255f5ad6a58711ce833dd61da5fad7ce7ffd74fb8d2b057c6e8a58df2": (
        "Tööd eelnõudega 21.08.26.xlsx"
    ),
    "89495f825b8d48cbcb08fb5f6b4074c6c9f973888611433979b5a80fbe38a678": (
        "Tööd eelnõudega28.08.xlsx"
    ),
    "3db743ac9fe406e1cf837245895d07896d2fbf4e48d3eb80583fe7d244a86342": (
        "Tööd eelnõudega 01.09.xlsx"
    ),
}


def reviewed_label(sha256: str) -> str:
    """The workbook's name, or "" if nobody approved this digest."""
    return REVIEWED_SNAPSHOTS.get((sha256 or "").strip().lower(), "")
