"""How many audit rows one lockout of the shared gate writes."""

from __future__ import annotations

import pytest
from django.test import Client
from django.urls import reverse

from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from tests.gate import apply_shared_gate


@pytest.mark.django_db
def test_a_lockout_writes_a_bounded_number_of_audit_rows(settings):
    apply_shared_gate(settings)
    settings.SHARED_GATE_MAX_ATTEMPTS = 2
    browser = Client()
    for _ in range(40):
        browser.post(reverse("accounts:shared_gate"), {"password": "vale"})
    rows = SecurityAuditEvent.objects.filter(event_type=SecurityEventType.AUTHENTICATION_FAILED)
    assert rows.filter(detail__reason="bad_password").count() == 2
    assert rows.filter(detail__reason="locked_out").count() == 20
