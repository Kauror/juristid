"""The MCP call log (docs/adr/0252): recording a tool call, what is kept, and the retention.

`record` is what the write gateway runs for `POST /v1/record-call` — one INSERT, nothing else;
`sanitise_arguments` is what lets it keep the model's search words and filters and nothing
that could be a secret or a document; `purge_expired` is the retention, run by `web` (the
gateway's role may not delete). Nothing here reads a token or an answer.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import uuid
from typing import Any

from django.utils import timezone

from app.mcp_writes.models import McpToolCall

#: How long a call is kept. The page says so, and the ADR; `purge_expired` enforces it.
RETENTION_DAYS = 90

#: The outcome words `app.mcp_server.server.call_tool` uses.
OUTCOMES = frozenset(
    {
        "ok",
        "not_found",
        "invalid_argument",
        "reader_error",
        "rate_limited",
        "timeout",
        "unauthorized",
        "error",
    }
)

_TOOL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_KEYS = 30
MAX_KEY_CHARS = 40
MAX_TEXT_CHARS = 300
MAX_LIST_ITEMS = 20
MAX_JSON_CHARS = 4000
MAX_DURATION_MS = 3_600_000


class InvalidRecord(ValueError):
    """The request was not a call record this log accepts."""


#: What PostgreSQL's jsonb or UTF-8 refuses: NUL and half of a surrogate pair.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


def _storable(text: str) -> str:
    return _UNSTORABLE.sub("", text)


def _scalar(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return " ".join(_storable(value).split())[:MAX_TEXT_CHARS]
    return None


def _plain(value: Any) -> Any:
    """A validated argument model as the dict the caller sent; anything else as it is."""
    dump = getattr(value, "model_dump", None)
    return dump(by_alias=True, exclude_none=True) if callable(dump) else value


def _flat(item: dict[Any, Any]) -> dict[str, Any]:
    """A dict's scalars and short lists of scalars, as `sanitise_arguments` keeps them."""
    kept: dict[str, Any] = {}
    for key, value in list(item.items())[:MAX_KEYS]:
        value = _plain(value)
        if isinstance(value, list):
            kept[_storable(str(key))[:MAX_KEY_CHARS]] = [
                _scalar(v) for v in value[:MAX_LIST_ITEMS] if not isinstance(v, (dict, list))
            ]
        elif not isinstance(value, dict):
            kept[_storable(str(key))[:MAX_KEY_CHARS]] = _scalar(value)
    return kept


def sanitise_arguments(arguments: Any) -> dict[str, Any]:
    """The arguments as they are kept: scalars and short lists of scalars or of flat objects
    (a filter), texts clipped.

    A nested object at the top, anything deeper than one level, a long list or anything
    else is dropped; the whole is bounded, and a
    too-large result is replaced by a marker rather than stored.
    """
    if not isinstance(arguments, dict):
        return {}
    kept: dict[str, Any] = {}
    for key, value in list(arguments.items())[:MAX_KEYS]:
        name = _storable(str(key))[:MAX_KEY_CHARS]
        if isinstance(value, list):
            items = []
            for item in value[:MAX_LIST_ITEMS]:
                item = _plain(item)
                if isinstance(item, dict):
                    # One level: a query_data filter or metric ({field, op, value}) is the
                    # model's own choice and is kept flat; anything deeper is dropped. Before
                    # 19.12.2026 these were stored as null, so a call could not be checked
                    # again (accuracy audit A-5).
                    items.append(_flat(item))
                elif not isinstance(item, list):
                    items.append(_scalar(item))
            kept[name] = items
        elif isinstance(value, dict):
            continue
        else:
            kept[name] = _scalar(value)
    if len(json.dumps(kept, ensure_ascii=False)) > MAX_JSON_CHARS:
        return {"_truncated": True}
    return kept


def parse(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate one record request body; raises `InvalidRecord` with a fixed sentence."""
    unexpected = set(payload) - {
        "tool",
        "outcome",
        "result_count",
        "duration_ms",
        "arguments",
        "anonymous",
    }
    if unexpected:
        raise InvalidRecord("Unexpected fields in the request.")
    tool = payload.get("tool")
    if not isinstance(tool, str) or not _TOOL.match(tool):
        raise InvalidRecord("tool must be a tool name.")
    outcome = payload.get("outcome")
    if outcome not in OUTCOMES:
        raise InvalidRecord("outcome is not a known outcome.")
    count = payload.get("result_count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
        raise InvalidRecord("result_count must be a whole number or null.")
    duration = payload.get("duration_ms", 0)
    if (
        isinstance(duration, bool)
        or not isinstance(duration, int)
        or not 0 <= duration <= MAX_DURATION_MS
    ):
        raise InvalidRecord("duration_ms must be a whole number of milliseconds.")
    anonymous = payload.get("anonymous", False)
    if not isinstance(anonymous, bool):
        raise InvalidRecord("anonymous must be true or false.")
    return {
        "anonymous": anonymous,
        "tool": tool,
        "outcome": outcome,
        "result_count": min(count, 2_000_000_000) if count is not None else None,
        "duration_ms": duration,
        "arguments": sanitise_arguments(payload.get("arguments")),
    }


def record(*, user_id: Any, correlation_id: uuid.UUID | None, fields: dict[str, Any]) -> None:
    """Append one row (the only statement the gateway's role needs for this)."""
    McpToolCall.objects.create(user_id=user_id, correlation_id=correlation_id, **fields)


def purge_expired(*, now: dt.datetime | None = None) -> int:
    """Delete the calls older than the retention; how many went. Run by `web`, never the gateway."""
    cutoff = (now or timezone.now()) - dt.timedelta(days=RETENTION_DAYS)
    deleted, _ = McpToolCall.objects.filter(created_at__lt=cutoff).delete()
    return int(deleted)
