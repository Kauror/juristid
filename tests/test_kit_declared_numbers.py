"""The release kit's acceptance part declares what the kit's state file declares.

`ops/kit/acceptance/r104_part_repinned.py` is pasted into a check that runs inside the web
container, where the state file is not, so it carries the numbers itself.
"""

from __future__ import annotations

import runpy
import shlex
from pathlib import Path

from django.conf import settings

KIT = Path(settings.BASE_DIR) / "ops" / "kit"


def test_the_acceptance_part_and_the_state_file_declare_the_same() -> None:
    state = {}
    for line in (KIT / "expected-state" / "r108.state").read_text(encoding="utf-8").splitlines():
        name, equals, value = line.partition("=")
        if (equals and name.startswith("KIT_READER_")) or name == "KIT_PUBLIC_TABLES":
            state[name] = " ".join(shlex.split(value, comments=True))
    declared = runpy.run_path(str(KIT / "acceptance" / "r104_part_repinned.py"))["DECLARED"]
    assert declared["withheld"] == set(state["KIT_READER_WITHHELD"].split())
    assert declared["public_tables"] == int(state["KIT_PUBLIC_TABLES"])
    assert declared["readable_tables"] == int(state["KIT_READER_READABLE_TABLES"])
    assert declared["readable_views"] == set(state["KIT_READER_VIEWS"].split())
    assert "|".join(map(str, declared["relations"])) == state["KIT_READER_RELATIONS"]
