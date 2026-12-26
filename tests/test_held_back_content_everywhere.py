"""Content the virus check holds back is not served from the archive's own addresses either."""

from __future__ import annotations

import hashlib

import pytest
from django.contrib.messages import get_messages

from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.documents.file_scan import LOCKED_FILE
from app.documents.models import FileScan
from app.documents.scan_models import FileScanState
from tests.test_onenote_shared_dossiers import (  # noqa: F401  (fixtures)
    _fresh_package_cache,
    enabled,
    world,
)
from tests.test_pa_c_byte_routes_head import reading, routes  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("route", ["archive_inline", "archive_attachment", "held_original"])
def test_held_back_content_is_not_served(routes, reading, route):  # noqa: F811
    url, content = routes[route]["url"], routes[route]["bytes"]
    FileScan.objects.create(
        sha256=hashlib.sha256(content).hexdigest(), state=FileScanState.FOUND, detail="Näide"
    )

    head = reading.head(url)
    assert head.status_code == 302
    assert not SecurityAuditEvent.objects.filter(
        event_type=SecurityEventType.DOCUMENT_DOWNLOADED
    ).exists()

    response = reading.get(url)
    assert response.status_code == 302
    assert [str(message) for message in get_messages(response.wsgi_request)] == [LOCKED_FILE]
    event = SecurityAuditEvent.objects.get(event_type=SecurityEventType.DOCUMENT_DOWNLOADED)
    assert not event.succeeded
    assert event.detail["outcome"] == "locked_by_virus_check"

    page = reading.get(response["Location"])
    assert page.status_code == 200
    assert LOCKED_FILE in page.content.decode()
