"""The MCP read budget: how many read-tool calls one connection may make (J-16, INTB-08).

Per-call limits — the worker pool, the call timeout, the result and fetch
caps — bound one request. Before r104 nothing bounded *many*: a valid token
could page through everything its person may read, at the pool's
concurrency, for as long as it liked. This counts read-tool calls and refuses
the ones over budget (docs/adr/0185 §11).

**Whose budget.** One per *token family* — one authorization of one person
and every token rotated from it (`VerifiedAccess.family_id`). A refresh keeps
the family, so a client that refreshes every hour keeps spending the same
budget; another person, or another connection of the same person (a new
authorization on Juristid's own page, behind personal sign-in), has its own.
A `VerifiedAccess` without a family (only ever built by hand) is counted per
user. Never a token, a token id or anything a client chose.

**Limits** (settings, defaults here): `MCP_READ_CALLS_PER_10M` = 600 and
`MCP_READ_CALLS_PER_DAY` = 5,000 calls of the thirteen read tools. The write
tools are not counted here: the write gateway budgets them (docs/adr/0234 §4).
A call is counted when it is admitted, whatever its outcome (not found, an
invalid argument and a timeout all cost the database a read); a refused call
is not counted, so waiting the time the refusal names is always enough.
A research session is 20–60 calls a question; 600 in 10 minutes is one call a
second for ten minutes.

**Windows are rolling** (sliding logs): a call is admitted when fewer than
the limit were admitted in the last 600 seconds *and* in the last 86,400
seconds. A fixed window would let a client spend 2 × 600 across a boundary;
a rolling one never admits more than the limit in any 10 minutes, and its
``retry_after_seconds`` is exact — when the oldest call still counted ages
out, rounded up to a whole second. Memory is bounded by the limits: at most
5,000 timestamps per family, a family whose day is empty is forgotten.

**Process-local, by design (owner decision 30.11, alternative b).** The
counts live in this process's memory, so: they start from zero when `mcp`
restarts (a restart is an operator's act, not a client's); and with *N*
`mcp` processes behind one hostname the effective ceiling is *N* × the
limits. Production runs one `mcp` container with one uvicorn worker
(`run_mcp_server`, ``workers=1``), so the limits are exact there. Nothing
here writes to the database: the reader role stays SELECT-only and read-only
(ADR 0185 §1, juristid.E047).

**Thread safety.** One lock around each check-and-count, so concurrent calls
of one family can never both take the last place. Tool calls run on the event
loop and the lock is never held across an await.
"""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.conf import settings

#: The defaults of the two settings of the same name (config/settings.py).
DEFAULT_PER_10M = 600
DEFAULT_PER_DAY = 5000

TEN_MINUTES = 600.0
ONE_DAY = 86400.0

#: `app.mcp_access.verification.NO_FAMILY`, restated so this module imports
#: nothing from the access app (the server's tests replace that module).
NO_FAMILY = uuid.UUID(int=0)

#: Families forgotten at most this often (an empty day log is dropped).
SWEEP_SECONDS = 300.0


@dataclass(frozen=True)
class Refusal:
    """Over budget: which window, its limit, and how long until a call fits again."""

    window: str  # "10m" or "1d"
    limit: int
    retry_after_seconds: int
    #: The first refusal since this key's last admitted call: logged as a warning once.
    first: bool = True


def budget_key(access: Any) -> str:
    """The family the call is counted for; the user only for a hand-built access."""
    family = getattr(access, "family_id", None)
    if family is not None and family != NO_FAMILY:
        return f"family:{family}"
    return f"user:{getattr(access, 'user_id', None)}"


class ReadBudget:
    """Rolling 10-minute and one-day call budgets per key, in this process."""

    def __init__(
        self,
        *,
        per_10m: int,
        per_day: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if per_10m < 1 or per_day < 1:
            raise ValueError("read budget limits must be at least 1")
        self.per_10m = int(per_10m)
        self.per_day = int(per_day)
        self._clock = clock
        self._lock = threading.Lock()
        #: key -> monotonic times of the calls admitted in the last day, oldest first.
        self._calls: dict[str, deque[float]] = {}
        #: Keys refused since their last admitted call.
        self._refused: set[str] = set()
        self._swept_at = clock()

    @classmethod
    def from_settings(cls) -> ReadBudget:
        return cls(
            per_10m=int(getattr(settings, "MCP_READ_CALLS_PER_10M", DEFAULT_PER_10M)),
            per_day=int(getattr(settings, "MCP_READ_CALLS_PER_DAY", DEFAULT_PER_DAY)),
        )

    def admit(self, key: str) -> Refusal | None:
        """Count one call for ``key`` and answer None, or refuse it (counting nothing)."""
        with self._lock:
            now = self._clock()
            self._sweep(now)
            calls = self._calls.get(key)
            if calls is None:
                calls = self._calls[key] = deque()
            while calls and calls[0] <= now - ONE_DAY:
                calls.popleft()
            in_10m = self._count_since(calls, now - TEN_MINUTES)
            refusal = self._refusal(calls, in_10m, now)
            if refusal is not None:
                first = key not in self._refused
                self._refused.add(key)
                return Refusal(refusal.window, refusal.limit, refusal.retry_after_seconds, first)
            self._refused.discard(key)
            calls.append(now)
            return None

    def used(self, key: str) -> tuple[int, int]:
        """(calls in the last 10 minutes, calls in the last day) for ``key``."""
        with self._lock:
            now = self._clock()
            calls = self._calls.get(key) or deque()
            day = sum(1 for moment in calls if moment > now - ONE_DAY)
            return self._count_since(calls, now - TEN_MINUTES), day

    def _refusal(self, calls: deque[float], in_10m: int, now: float) -> Refusal | None:
        waits: list[tuple[float, str, int]] = []
        if len(calls) >= self.per_day:
            # The call that must age out for one more to fit.
            oldest = calls[len(calls) - self.per_day]
            waits.append((oldest + ONE_DAY - now, "1d", self.per_day))
        if in_10m >= self.per_10m:
            oldest = calls[len(calls) - self.per_10m]
            waits.append((oldest + TEN_MINUTES - now, "10m", self.per_10m))
        if not waits:
            return None
        wait, window, limit = max(waits)
        return Refusal(window=window, limit=limit, retry_after_seconds=max(1, math.ceil(wait)))

    @staticmethod
    def _count_since(calls: deque[float], since: float) -> int:
        count = 0
        for moment in reversed(calls):
            if moment <= since:
                break
            count += 1
        return count

    def _sweep(self, now: float) -> None:
        if now - self._swept_at < SWEEP_SECONDS:
            return
        self._swept_at = now
        stale = [
            key for key, calls in self._calls.items() if not calls or calls[-1] <= now - ONE_DAY
        ]
        for key in stale:
            del self._calls[key]
            self._refused.discard(key)


def refusal_text(refusal: Refusal) -> str:
    """What the client is told: the limit, the window and when to try again. No data."""
    span = "10 minutes" if refusal.window == "10m" else "24 hours"
    return (
        f"Rate limited: this Juristid connection has used its read budget of "
        f"{refusal.limit} calls per {span}. Retry after {refusal.retry_after_seconds} "
        "seconds; do not retry sooner."
    )


def refusal_meta(refusal: Refusal) -> dict[str, Any]:
    """The machine-readable form, in the result's ``_meta``."""
    return {
        "juristid/rate_limited": {
            "error": "rate_limited",
            "window": refusal.window,
            "limit": refusal.limit,
            "retry_after_seconds": refusal.retry_after_seconds,
        }
    }
