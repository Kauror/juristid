"""«Küsi andmetelt» asks no model in a test instance (docs/adr/0271, docs/adr/0260)."""

from __future__ import annotations

import pytest

from app.core.outbound import OutboundClosed
from app.stats_chat import loop


@pytest.mark.parametrize("role", ["test", "tset"])
def test_no_client_is_made_outside_the_live_instance(settings, role) -> None:
    settings.JURISTID_INSTANCE_ROLE = role
    with pytest.raises(OutboundClosed):
        loop._make_client(1.0, None)
