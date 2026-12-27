"""The OneNote export's token goes to the address that was checked and to no other."""

from __future__ import annotations

import urllib.request
from email.message import Message
from io import BytesIO

import pytest

from tools.onenote_export.graph import GRAPH_ROOT, GraphClient, GraphError


def test_an_answer_that_points_elsewhere_is_not_followed() -> None:
    asked = []

    class Pointing(urllib.request.BaseHandler):
        handler_order = 100

        def https_open(self, request):
            asked.append(request.full_url)
            headers = Message()
            headers["Location"] = "https://elsewhere.invalid/page"
            answer = urllib.request.addinfourl(BytesIO(b""), headers, request.full_url, 302)
            answer.msg = "Found"
            return answer

    client = GraphClient("synthetic-token")
    client._opener.add_handler(Pointing())
    with pytest.raises(GraphError, match="302"):
        client.get(f"{GRAPH_ROOT}/me/onenote/notebooks")
    assert asked == [f"{GRAPH_ROOT}/me/onenote/notebooks"]
