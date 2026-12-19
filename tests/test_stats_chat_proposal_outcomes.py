"""«Küsi andmetelt» has no tool for «Koja ettepanekute arvestamine» (docs/adr/0264).

The proposal ledger is shown on the Teema's «AI» tab and in the Statistika block only. This
lives with the module's own tests because nothing outside them may import it
(tests/test_stats_chat_boundary.py).
"""

from __future__ import annotations

import json

from app.stats_chat import tools

WORDS = ("arvestamine", "proposal_outcome", "kodaproposal", "ettepanekud/")


def test_no_tool_names_the_proposal_ledger():
    defined = json.dumps(tools.definitions(), default=str).lower()
    for word in WORDS:
        assert word not in defined, word
