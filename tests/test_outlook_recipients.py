"""Everybody an Outlook message was sent to is read, however many there are."""

from __future__ import annotations

import io
import struct

import pytest

from app.documents.enums import DerivativeKind
from app.documents.extraction.base import SourceFile
from app.documents.extraction.email_msg import MsgParser

TO, CC = 1, 2
EXCHANGE = "/O=NAIDIS/OU=EXCHANGE/CN=RECIPIENTS/CN=MARI"


def _msg(recipients: list[tuple[int, str, str]], *, header: str = "", to_line: str = "") -> bytes:
    from extract_msg.ole_writer import OleWriter

    def store(folder: str, texts: dict[str, str], start: bytes, fixed: bytes = b"") -> None:
        properties = bytearray(start + fixed)
        for tag, text in texts.items():
            size = len(text.encode("utf-16-le")) + 2
            properties += struct.pack("<IIII", int(tag, 16), 6, size, 0)
        writer.addEntry(f"{folder}__properties_version1.0", bytes(properties))
        for tag, text in texts.items():
            writer.addEntry(f"{folder}__substg1.0_{tag}", text.encode("utf-16-le"))

    writer = OleWriter()
    texts = {"001A001F": "IPM.Note", "0037001F": "Kutse", "1000001F": "Tere"}
    if header:
        texts["007D001F"] = header
    if to_line:
        texts["0E04001F"] = to_line
    count = len(recipients)
    store("", texts, b"\x00" * 8 + struct.pack("<IIII", count, 0, count, 0) + b"\x00" * 8)
    writer.addEntry("__nameid_version1.0", storage=True)
    for tag in ("00020102", "00030102", "00040102"):
        writer.addEntry(f"__nameid_version1.0/__substg1.0_{tag}", b"")
    for index, (kind, name, address) in enumerate(recipients):
        folder = f"__recip_version1.0_#{index:08X}"
        writer.addEntry(folder, storage=True)
        store(
            f"{folder}/",
            {"3001001F": name, "3003001F": address},
            b"\x00" * 8,
            struct.pack("<IIII", 0x0C150003, 6, kind, 0),
        )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _metadata(content: bytes) -> dict:
    result = MsgParser().parse(
        SourceFile(content=content, filename="kiri.msg", mime_type="application/vnd.ms-outlook")
    )
    [payload] = [p for p in result.derivatives if p.kind == DerivativeKind.EMAIL_METADATA]
    return payload.metadata


PEOPLE = [
    (TO, "Tamm, Mari", "mari@naidis.invalid"),
    (TO, "Jaan Kask", "jaan@naidis.invalid"),
    (CC, "arhiiv@naidis.invalid", "arhiiv@naidis.invalid"),
    (CC, "Näidise Liit", "liit@naidis.invalid"),
]


@pytest.mark.parametrize(
    "header",
    [
        "",
        'To: "Tamm, Mari" <mari@naidis.invalid>, Jaan Kask <jaan@naidis.invalid>\r\n'
        "Cc: arhiiv@naidis.invalid, =?utf-8?q?N=C3=A4idise_Liit?= <liit@naidis.invalid>\r\n",
    ],
    ids=["sent", "received"],
)
def test_every_recipient_is_read_with_name_and_address(header) -> None:
    found = _metadata(_msg(PEOPLE, header=header))
    assert found["to"] == ["Tamm, Mari <mari@naidis.invalid>", "Jaan Kask <jaan@naidis.invalid>"]
    assert found["cc"] == ["arhiiv@naidis.invalid", "Näidise Liit <liit@naidis.invalid>"]


def test_an_internal_recipient_takes_the_address_from_the_header() -> None:
    people = [(TO, "Mari Tamm", EXCHANGE), PEOPLE[1]]
    header = "To: Mari Tamm <mari@naidis.invalid>, Jaan Kask <jaan@naidis.invalid>\r\n"
    assert _metadata(_msg(people, header=header))["to"] == [
        "Mari Tamm <mari@naidis.invalid>",
        "Jaan Kask <jaan@naidis.invalid>",
    ]
    # With no header there is only the name, and no address is made up.
    assert _metadata(_msg(people))["to"] == ["Mari Tamm", "Jaan Kask <jaan@naidis.invalid>"]


def test_a_message_without_a_recipient_list_is_read_from_its_header() -> None:
    header = 'To: "Tamm, Mari" <mari@naidis.invalid>, jaan@naidis.invalid\r\n'
    assert _metadata(_msg([], header=header))["to"] == [
        "Tamm, Mari <mari@naidis.invalid>",
        "jaan@naidis.invalid",
    ]
