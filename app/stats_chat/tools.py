"""The read tools the model may call, run here in-process as the person asking (docs/adr/0260 §2).

The tools are the MCP server's own (`app.mcp_server.server.tool_specs`): the same names,
descriptions, argument models and readers, so the chat cannot know or show more than
ChatGPT's connector does for the same person. The one exception is the module's own
`get_opinion_outcomes` (`outcome_tool`; amendment 25.12.2026): Statistika's figures of how
many opinions and Teemad were taken into account, which the connector does not have. Each call:

* validates the model's arguments with the tool's own argument model (an invalid one is
  answered with the field names at fault, never the value);
* runs the reader as the signed-in person, inside a transaction whose statements stop
  after `STATEMENT_TIMEOUT_MS`, and labels the answer for sensitivity (`read_labelled`);
* leaves out what is not sent to the model (`reading`: closed files, «Piiratud» records);
* returns the answer as plain JSON, or a short refusal the model may read.

Only `ALLOWED` tools are offered. None of them writes; there are no write tools here.
"""

from __future__ import annotations

import copy
import datetime as dt
import decimal
import importlib
import json
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.core import failures
from app.stats_chat import reading

logger = logging.getLogger(__name__)

#: The v1 set (ADR 0260 §2). `get_department` answers «not found» to anybody but the head,
#: as it does over MCP, so it is offered to everybody and refused by its own reader.
#: `get_opinion_outcomes` is the module's own; the rest are the MCP server's.
ALLOWED: tuple[str, ...] = (
    "get_metric",
    "get_opinion_statistics",
    "get_opinion_outcomes",
    "get_koda_proposals",
    "query_data",
    "list_matters",
    "search_everything",
    "get_matter",
    "get_matter_documents",
    "fetch",
    "get_matter_positions",
    "get_matter_draft_changes",
    "get_upcoming_deadlines",
    "get_upcoming_commencements",
    "list_draft_candidates",
    "get_draft_candidate",
    "get_recent_activity",
    "get_data_freshness",
    "get_department",
)
READERS_MODULE = "app.mcp_server.readers"
#: Tighter than the web role's own limit: a question may call several tools.
STATEMENT_TIMEOUT_MS = 10_000
#: What one tool result may take of the model's context; the rest is cut and said so.
RESULT_MAX_CHARS = 32_000

NOT_FOUND = "Nothing with this id or reference is available to this person in Juristid."
FAILED = "Juristid could not answer this call. Try other arguments."
#: The one list with an audience of its own (ADR 0218 §6). It takes no id, so its reader's
#: «not found» only ever means that the page is closed to the person.
NOT_OPEN = {
    "list_draft_candidates": (
        "The list «Uued eelnõud» in Monitooring is not open to this person. Say that it is not "
        "open to them, never that there are no new drafts or that none was found."
    )
}
UNKNOWN_TOOL = "Unknown tool."


@dataclass
class ToolRun:
    """One call as the module keeps it: what was asked, what came back, how long it took."""

    name: str
    arguments: dict[str, Any]
    outcome: str  # ok | invalid_argument | not_found | reader_error | closed | error | unknown_tool
    result: dict[str, Any] | None
    error: str
    duration_ms: int

    def for_model(self) -> str:
        """What the model reads back: the JSON result, cut to `RESULT_MAX_CHARS`, or the refusal."""
        if self.result is None:
            return self.error
        text = json.dumps(self.result, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= RESULT_MAX_CHARS:
            return text
        return (
            text[:RESULT_MAX_CHARS]
            + f"\n[cut: the result is {len(text)} characters; "
            + "ask for fewer rows or a narrower filter]"
        )

    def as_step(self) -> dict[str, Any]:
        return {
            "tool": self.name,
            "arguments": self.arguments,
            "outcome": self.outcome,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "result": self._kept(),
        }

    def _kept(self) -> dict[str, Any] | None:
        """The result as the question stores it: a fetched text is not copied out of its record."""
        if self.name != reading.FETCH or self.result is None:
            return self.result
        return reading.kept(self.result)


def _specs() -> dict[str, Any]:
    from app.mcp_server.server import tool_specs
    from app.stats_chat import outcome_tool

    offered = (*tool_specs(), outcome_tool.SPEC)
    return {spec.name: spec for spec in offered if spec.name in ALLOWED}


def _inline(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema with its ``$defs`` written in place, and no titles: what the API is given."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = copy.deepcopy(defs[ref.removeprefix("#/$defs/")])
                rest = {k: v for k, v in node.items() if k != "$ref"}
                return walk({**target, **rest})
            return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    return walk(schema)


def definitions() -> list[dict[str, Any]]:
    """The tools as the Messages API takes them, in `ALLOWED` order."""
    specs = _specs()
    out: list[dict[str, Any]] = []
    for name in ALLOWED:
        spec = specs.get(name)
        if spec is None:
            continue
        out.append(
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": _inline(spec.arguments.model_json_schema(by_alias=True)),
            }
        )
    return out


def _jsonable(value: Any) -> Any:
    def default(item: Any) -> Any:
        if isinstance(item, dt.datetime | dt.date | dt.time):
            return item.isoformat()
        if isinstance(item, uuid.UUID | decimal.Decimal):
            return str(item)
        if isinstance(item, set | frozenset | tuple):
            return list(item)
        raise TypeError(f"not JSON-serializable: {type(item).__name__}")

    return json.loads(json.dumps(value, default=default))


def _problems(error: ValidationError) -> str:
    fields = sorted(
        {".".join(str(p) for p in item["loc"]) or "arguments" for item in error.errors()}
    )
    return "Invalid arguments: " + ", ".join(fields) + ". See the tool's input schema."


def run(user: Any, name: str, raw: Any) -> ToolRun:
    """Call one tool as ``user`` with the model's ``raw`` arguments."""
    from app.core.statement_timeout import bounded_statement_timeout
    from app.mcp_server.server import read_labelled, reader_refusal
    from app.reporting import facts_cache

    started = time.monotonic()
    arguments = dict(raw) if isinstance(raw, Mapping) else {}

    def done(outcome: str, result: Any = None, error: str = "") -> ToolRun:
        return ToolRun(
            name,
            arguments,
            outcome,
            result,
            error,
            round((time.monotonic() - started) * 1000),
        )

    spec = _specs().get(name)
    if spec is None:
        return done("unknown_tool", error=UNKNOWN_TOOL)
    try:
        validated = spec.arguments.model_validate(arguments).model_dump_one_level()
    except ValidationError as exc:
        return done("invalid_argument", error=_problems(exc))
    readers = importlib.import_module(READERS_MODULE)
    try:
        # The block only bounds the readers' statements: the kept opinion facts
        # may serve them (QA w3-04).
        with facts_cache.reading_only(), bounded_statement_timeout(STATEMENT_TIMEOUT_MS):
            with reading.scope():
                answer = read_labelled(spec, readers, user, validated)
            answer = reading.narrowed(name, answer, user)
    except reading.ClosedFile:
        return done("closed", error=reading.CLOSED)
    except reading.ChangedFile:
        return done("reader_error", error=reading.CHANGED)
    except Exception as exc:
        refusal = reader_refusal(
            exc, readers, not_found=NOT_OPEN.get(name, NOT_FOUND), invalid=FAILED, failed=FAILED
        )
        if refusal is not None:
            return done(refusal[0], error=refusal[1])
        # The exception's text can carry data; its type cannot.
        logger.error("stats chat tool %s failed: %s", name, type(exc).__name__)
        failures.note(error=exc)
        return done("error", error=FAILED)
    if not isinstance(answer, Mapping):
        return done("error", error=FAILED)
    return done("ok", result=spec.project(_jsonable(dict(answer))))
