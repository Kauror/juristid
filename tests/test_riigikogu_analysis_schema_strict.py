"""The Riigikogu analysis schemas are accepted by the model API's structured output.

The API refuses a JSON schema whose objects do not set ``additionalProperties`` to
false (400 «For 'object' type, 'additionalProperties' must be explicitly set to
false»): every «Mis eelnõus muutus» request failed so on production, 16.12.2026.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.riigikogu.analysis import SCHEMAS


def _objects(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            found.append(node)
        for value in node.values():
            found.extend(_objects(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_objects(value))
    return found


@pytest.mark.parametrize("analysis_type", sorted(SCHEMAS))
def test_every_object_in_the_schema_closes_its_properties(analysis_type: str) -> None:
    objects = _objects(SCHEMAS[analysis_type])
    assert objects
    assert all(o.get("additionalProperties") is False for o in objects)
