"""«Saadetud arvamused» (KO 10.12.2026): the last column is «Fail», and the Olek filter offers
only the states that happen: Saadetud (the default), Koostamisel and «Kõik olekud».

Tagasi võetud, Asendatud and Registreeriti ekslikult are not offered; the statuses, their rows
and their counts are unchanged, and a link that already names one still filters by it.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from app.submissions.enums import SubmissionStatus
from tests import factories

pytestmark = pytest.mark.django_db

URL_NAME = "submissions:sent"


def _options(html: str) -> list[str]:
    select = html.split('name="olek"', 1)[1].split("</select>", 1)[0]
    return [
        re.sub(r"\s+", " ", label).strip() for label in re.findall(r">([^<]+)</option>", select)
    ]


def test_the_filter_offers_saadetud_koostamisel_and_all(signed_in):
    html = signed_in.get(reverse(URL_NAME)).content.decode()
    assert _options(html) == ["Saadetud", "Koostamisel", "Kõik olekud"]
    assert '<option value="SENT" selected>' in html


def test_the_last_column_is_fail(signed_in):
    factories.SubmissionFactory()  # a draft: shown under «Koostamisel», needs no file yet
    html = signed_in.get(reverse(URL_NAME), {"olek": SubmissionStatus.DRAFT}).content.decode()
    headers = re.findall(r'<th scope="col">([^<]+)</th>', html)
    assert headers[-1] == "Fail"
    assert "Tõend" not in headers


def test_a_link_naming_a_status_no_longer_offered_still_filters(signed_in):
    html = signed_in.get(reverse(URL_NAME), {"olek": SubmissionStatus.WITHDRAWN}).content.decode()
    assert _options(html) == ["Saadetud", "Koostamisel", "Tagasi võetud", "Kõik olekud"]
    assert f'<option value="{SubmissionStatus.WITHDRAWN}" selected>' in html
