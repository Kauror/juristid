"""The one place that says whether this instance may reach the world outside (docs/adr/0271).

Juristid runs as the live instance or as a test instance, and the test instance holds a copy
of the live data. A test copy that read the older register, asked a model or sent an e-mail
would do it with real people's data and beside the live instance doing the same, so
``JURISTID_INSTANCE_ROLE=test`` closes every way out.

It is closed twice:

* `config/settings.py` starts a test instance with every outside reading switched off, so a
  page or a nightly step says «off» in its ordinary words instead of reporting a fault;
* the code that opens a connection asks `require_open` right before it does, so a switch
  turned on by hand, in Haldus or in a test's settings, still reaches nobody.

`tests/test_outbound_doors.py` reads the whole application for code that can open a
connection and fails on a file it does not know, so a new way out cannot be added unseen.

Sign-in is not a way out in this sense: a test instance that could not read the identity
provider's public keys would let nobody in (`app/accounts/cloudflare_access.py`).
"""

from __future__ import annotations

from django.conf import settings

LIVE = "live"
TEST = "test"
ROLES = frozenset({LIVE, TEST})


class OutboundClosed(RuntimeError):
    """This instance does not reach outside. Carries the door's name, never an address."""


def instance_role() -> str:
    """``live``, ``test``, or whatever was typed; empty when nothing was."""
    return str(getattr(settings, "JURISTID_INSTANCE_ROLE", "") or "").strip().lower()


def instance_name() -> str:
    """The role as the health answer says it: ``live``, ``test`` or ``unknown``.

    ``unknown`` when nothing was set or the word is neither: the answer never repeats a
    setting's text, and never calls an unnamed instance the live one.
    """
    role = instance_role()
    return role if role in ROLES else "unknown"


def is_closed() -> bool:
    """Closed for ``test`` and for a role nobody knows: a typing mistake must not open it.

    An empty role is the live instance until every deployment names its own (ADR 0271 §2).
    """
    return instance_role() not in ("", LIVE)


def require_open(door: str) -> None:
    """Raise `OutboundClosed` unless this instance may reach outside."""
    if is_closed():
        raise OutboundClosed(f"{door}: closed, this is not the live instance")
