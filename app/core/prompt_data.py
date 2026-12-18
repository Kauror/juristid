"""Untrusted text placed inside a model prompt's data tags (security audit S-05, 13.12.2026).

Every prompt that hands the model text it did not write wraps that text in tags
(``<opinion>``, ``<topic>``, ``<survey>``, ``<round>``, ``<source>``,
``<letter>``) and its
system prompt says that everything inside is data, never instructions. That only
holds if the text cannot close the tag itself: an opinion containing
``</opinion>`` would end the data block early, and whatever followed would read
as if it stood outside it, where instructions live.

`data` neutralises exactly those tag names: their ``<`` becomes ``‹`` (U+2039), so
``</opinion>`` arrives as ``‹/opinion>`` and closes nothing. Nothing else in the
text changes, so a passage the model quotes back still matches the original
word for word. `attribute` does the same for a value put inside a tag's
attribute, and also turns ``"`` into ``”`` so the value cannot end the attribute.
"""

from __future__ import annotations

import re
from typing import Any

#: The data tags the prompts use. A new prompt with a new tag adds it here;
#: `tests/test_prompt_data.py` fails a prompt module whose tag is missing (code QA w3-02).
PROMPT_TAGS = ("opinion", "topic", "survey", "round", "source", "letter")

_TAG = re.compile(r"<(?=\s*/?\s*(?:" + "|".join(PROMPT_TAGS) + r")\b)", re.IGNORECASE)
NEUTRAL_BRACKET = "\u2039"


def data(value: Any) -> str:
    """The text with every opening or closing prompt tag made inert."""
    return _TAG.sub(NEUTRAL_BRACKET, "" if value is None else str(value))


def attribute(value: Any) -> str:
    """A value for inside a tag's attribute: tags made inert and no straight double quote."""
    return data(value).replace('"', "\u201d")
