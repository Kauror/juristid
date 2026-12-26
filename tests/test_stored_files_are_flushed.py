"""A stored file is on the disk before anything is told that it was stored."""

from __future__ import annotations

import os

import pytest
from django.core.files.storage import FileSystemStorage

from app.documents import upload_body
from app.documents.upload_body import BytesBody, store_body


def test_the_file_is_flushed_before_it_is_reported_stored(tmp_path, monkeypatch):
    flushed = []
    real = os.fsync

    def note(descriptor):
        flushed.append(os.fstat(descriptor).st_size)
        real(descriptor)

    monkeypatch.setattr(upload_body.os, "fsync", note)

    store_body(FileSystemStorage(location=tmp_path), "a/b/kiri.txt", BytesBody(b"sisu"))

    # The file first; then, where folders can be flushed, its three folders.
    assert flushed[0] == len(b"sisu")
    assert len(flushed) == (1 if os.name == "nt" else 4)


def test_a_file_that_could_not_be_flushed_is_not_kept(tmp_path, monkeypatch):
    def full(_descriptor):
        raise OSError("ketas")

    monkeypatch.setattr(upload_body.os, "fsync", full)
    storage = FileSystemStorage(location=tmp_path)

    with pytest.raises(OSError, match="ketas"):
        store_body(storage, "a/kiri.txt", BytesBody(b"sisu"))
    assert not storage.exists("a/kiri.txt")
