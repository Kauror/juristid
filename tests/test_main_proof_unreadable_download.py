"""A download the proof cannot read is no proof: the full run is started, not skipped."""

from __future__ import annotations

import zipfile

from tests.test_main_proof import harness, proof, run_main  # noqa: F401 (the fixture)


def test_a_damaged_download_starts_the_whole_of_ci(harness, monkeypatch) -> None:  # noqa: F811
    def _damaged(*_args: object, **_kwargs: object) -> None:
        raise zipfile.BadZipFile("File is not a zip file")

    monkeypatch.setattr(proof, "prove", _damaged)
    assert run_main("--dispatch") == 0
    assert harness["dispatched"]
