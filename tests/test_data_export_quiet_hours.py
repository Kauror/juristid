"""Outside the export's hours the application is asked once an hour, not every five minutes.

Each question starts Django. Exports past their days are still deleted at night.
"""

from __future__ import annotations

import pytest

from tests.test_data_export_host_script import EVENING, NOON, Host

FIRINGS = range(4 * 60, 60 * 60, 5 * 60)  # cron's own: 4-59/5


@pytest.fixture
def asked(tmp_path) -> Host:
    host = Host(tmp_path)
    folder = host.out / "eksport"
    folder.mkdir()
    (host.fake / "mount").write_text(folder.as_posix() + "\n")
    (host.fake / "answer").write_text("NOTHING\n")
    return host


@pytest.mark.parametrize(("hour", "questions"), [(NOON, len(FIRINGS)), (EVENING, 1)])
def test_how_often_an_hour_the_application_is_asked(asked: Host, hour: int, questions: int) -> None:
    for seconds in FIRINGS:
        result = asked.run(requested=True, now=hour + seconds)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert asked.docker().count("data_export_requests poll") == questions
