"""Outside the export's hours the question is asked once an hour, not at every firing.

Exports past their days are still deleted at night.
"""

from __future__ import annotations

import pytest

from tests.test_data_export_host_script import EVENING, NOON, Host

FIRINGS = range(9 * 60, 60 * 60, 20 * 60)  # cron's own: 9-59/20


@pytest.fixture
def asked(tmp_path) -> Host:
    host = Host(tmp_path)
    folder = host.out / "eksport"
    folder.mkdir()
    (host.fake / "mount").write_text(folder.as_posix() + "\n")
    (host.fake / "quick").write_text("ASK\n")
    (host.fake / "answer").write_text("NOTHING\n")
    return host


@pytest.mark.parametrize(("hour", "questions"), [(NOON, len(FIRINGS)), (EVENING, 1)])
def test_how_often_an_hour_the_application_is_asked(asked: Host, hour: int, questions: int) -> None:
    for seconds in FIRINGS:
        result = asked.run(requested=True, now=hour + seconds)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert asked.docker().count("data_export_requests poll") == questions
