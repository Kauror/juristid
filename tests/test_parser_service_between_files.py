"""One file's processes cannot reach the parser service or the next file (docs/adr/0230).

The service runs as its own process, as in the container. Linux only: ``prctl`` and
``/proc`` are what is tested.
"""

from __future__ import annotations

import json

import pytest

from app.documents.extraction import (
    isolation,
    isolation_server,
    parsers,  # noqa: F401 - registers them
)
from app.documents.extraction.errors import ExtractionFailed
from tests.test_r96_parser_service_end_to_end import (
    HOOK,
    assert_normal_file_still_read,
    linux_only,
    read,
    service,  # noqa: F401 - the running service
    sleepers,
)


@linux_only
def test_a_child_cannot_open_the_service_and_is_still_first_to_go(service):  # noqa: F811
    with pytest.raises(ExtractionFailed) as answered:
        read(f"{HOOK}secrets.txt")
    found = json.loads(answered.value.detail)
    assert found["parent_environ_readable"] is False
    # The service's own protection must not cost the child its place in the OOM order.
    assert found["oom_score_adj"] == "1000"
    assert_normal_file_still_read(service)


@linux_only
def test_a_process_with_a_session_of_its_own_ends_with_its_file(service):  # noqa: F811
    before = sleepers(service)
    pid = service.process.pid
    with pytest.raises(ExtractionFailed) as answered:
        read(f"{HOOK}leave-running.txt")
    assert answered.value.code == "test_hook"
    # Already gone when the answer arrives, not some time after it.
    assert sleepers(service) - before == set()
    assert service.process.poll() is None and service.process.pid == pid
    assert_normal_file_still_read(service)


def _service(tmp_path):
    return isolation_server.Service(
        socket_path=tmp_path / "s" / "p.sock",
        scratch=tmp_path / "scratch",
        ceiling=None,
        max_input=1024,
    )


def test_a_kernel_that_refuses_the_protection_does_not_stop_reading(tmp_path, monkeypatch, caplog):
    def refused() -> None:
        raise OSError("not permitted")

    monkeypatch.setattr(isolation, "protect_process", refused)
    monkeypatch.setattr(isolation, "adopt_orphans", refused)
    _service(tmp_path).contain()
    assert caplog.text.count("reading on") == 2


def test_a_leftover_that_will_not_end_gives_the_answer_and_then_restarts(tmp_path, monkeypatch):
    sent = []
    reading = _service(tmp_path)
    reading.ceiling = isolation.ChildLimits(1.0, 1, 1, 1, 1, 1)
    run = isolation.ChildRun({"status": "failed"})
    monkeypatch.setattr(isolation, "receive_request", lambda *a, **k: ({"op": "parse"}, b""))
    monkeypatch.setattr(isolation.ChildLimits, "from_dict", lambda raw: reading.ceiling)
    monkeypatch.setattr(isolation, "run_child", lambda **k: run)
    monkeypatch.setattr(reading, "_reply", lambda connection, response: sent.append(response))
    monkeypatch.setattr(reading, "stop_leftovers", lambda: False)

    class Connection:
        def settimeout(self, seconds: float) -> None: ...

    with pytest.raises(SystemExit):
        reading.handle(Connection())
    assert sent == [isolation.run_response(run)]
