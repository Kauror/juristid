"""The parser service starts whatever is lying at its socket's path."""

from __future__ import annotations

from app.documents.extraction.isolation_server import clear_path


def test_whatever_is_at_the_socket_path_is_cleared(tmp_path) -> None:
    path = tmp_path / "parser.sock"
    clear_path(path)
    path.write_text("x")
    clear_path(path)
    path.mkdir()
    (path / "sees").write_text("x")
    clear_path(path)
    assert list(tmp_path.iterdir()) == []
