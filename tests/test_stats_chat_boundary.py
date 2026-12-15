"""«Küsi andmetelt» is an add-on: nothing outside it imports it (docs/adr/0260 §7).

The core may name it only by string (the installed app, the URL include, the Haldus item
and the Statistika tab hook), so deleting ``app/stats_chat`` and those lines leaves a
working application. This test is what keeps that true.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_IMPORT = re.compile(r"^\s*(from|import)\s+app\.stats_chat\b", re.MULTILINE)
#: Where the module's own code and its tests live; nothing else may import it.
ALLOWED = ("app/stats_chat/", "tests/test_stats_chat")


def test_nothing_outside_the_module_imports_it() -> None:
    offenders = []
    for folder in ("app", "config", "tests", "scripts", "e2e"):
        for path in (ROOT / folder).rglob("*.py"):
            relative = path.relative_to(ROOT).as_posix()
            if relative.startswith(ALLOWED):
                continue
            if _IMPORT.search(path.read_text(encoding="utf-8", errors="replace")):
                offenders.append(relative)
    assert offenders == [], f"imports app.stats_chat from outside the module: {offenders}"
