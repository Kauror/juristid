"""pg_stat_statements is created in its own schema, never in `public` (r154, 17.12.2026).

Created in `public`, the extension's two views are readable by PUBLIC: `mcp-writer`'s
least-privilege check (juristid.E050) refuses to start, and `mcp_db_role --apply` grants
the MCP reader the statement texts. Every instruction in the repository that creates it
must name `SCHEMA pgstats`.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CREATE = re.compile(
    r"CREATE\s+EXTENSION\s+(IF\s+NOT\s+EXISTS\s+)?pg_stat_statements\b[^\"`;\n]*", re.I
)


def _sources() -> list[Path]:
    paths: list[Path] = []
    for folder in ("deploy", "scripts", "docs", "app"):
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and path.suffix in {".md", ".sh", ".py", ".sql", ".yml", ".yaml"}:
                paths.append(path)
    return paths


def test_every_create_extension_names_the_pgstats_schema() -> None:
    seen = 0
    for path in _sources():
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in CREATE.finditer(text):
            seen += 1
            assert re.search(r"\bSCHEMA\s+pgstats\b", match.group(0), re.I), (
                f"{path.relative_to(ROOT)}: «{match.group(0).strip()}» does not name SCHEMA pgstats"
            )
    assert seen >= 1, "no CREATE EXTENSION line found: the guard would pass silently"
