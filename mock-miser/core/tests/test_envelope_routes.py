"""Tests for the envelope-inference endpoints (/api/audit/envelope/*)."""
import random
import struct

import pytest
from fastapi.testclient import TestClient

from tests.test_api import _make_app


@pytest.fixture
def client(tmp_path):
    with TestClient(_make_app(tmp_path), raise_server_exceptions=True) as c:
        yield c


def _audit_bytes(blocks: int = 30, block_size: int = 2048, seed: int = 4) -> tuple[bytes, list[list[int]]]:
    """16-byte block header; records [kind][len BE 2][seq BE 4][00][payload] packed inside blocks."""
    rng = random.Random(seed)
    out, spans, seq = bytearray(), [], 1
    for b in range(blocks):
        blk = bytearray(struct.pack(">I", b + 1) + b"\xAB\xCD" + bytes(10))
        while True:
            n = 8 + rng.randrange(10, 300)
            if len(blk) + n > block_size:
                break
            payload = bytearray(rng.randbytes(n - 8))
            payload[0] |= 0x80
            spans.append([len(out) + len(blk), n])
            blk += bytes([rng.choice((0x11, 0x22, 0x33))]) + struct.pack(">H", n) + struct.pack(">I", seq) + b"\x00" + payload
            seq += 1
        out += blk + bytes(block_size - len(blk))
    return bytes(out), spans


def test_upload_finds_the_boundaries(client):
    data, spans = _audit_bytes()
    resp = client.post("/api/audit/envelope/analyze", files={"file": ("MISER_AUDIT_0001", data)},
                       data={"block_size": "2048"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["found_boundaries"] is True
    assert body["input"] == {"file_name": "MISER_AUDIT_0001", "bytes": len(data), "block_size": 2048, "known_text": []}
    assert body["analysis"]["framing"] == {"block_size": 2048, "block_header_size": 16, "block_trailer_size": 0}
    assert body["analysis"]["record_spans"] == spans
    assert "boundary rule: block header 16 bytes" in body["report"]


def test_hex_gives_the_same_answer_as_upload_and_ignores_formatting(client):
    data, spans = _audit_bytes()
    hex_text = data.hex()
    pretty = "\n".join(" ".join("0x" + hex_text[i:i + 2] for i in range(j, min(j + 32, len(hex_text)), 2))
                       for j in range(0, len(hex_text), 32))
    resp = client.post("/api/audit/envelope/analyze-hex", json={"hex_data": pretty, "block_size": 2048})
    assert resp.status_code == 200
    body = resp.json()
    assert body["input"]["bytes"] == len(data)
    assert body["analysis"]["record_spans"] == spans


def test_hex_rejects_bad_input(client):
    assert client.post("/api/audit/envelope/analyze-hex", json={"hex_data": "01 0G"}).status_code == 400
    assert client.post("/api/audit/envelope/analyze-hex", json={"hex_data": "010"}).status_code == 400
    assert client.post("/api/audit/envelope/analyze-hex", json={"hex_data": "   "}).status_code == 400
    assert client.post("/api/audit/envelope/analyze-hex", json={"hex_data": "00", "block_size": 1}).status_code == 422


def test_upload_rejects_empty_file_and_bad_block_size(client):
    assert client.post("/api/audit/envelope/analyze", files={"file": ("empty", b"")}).status_code == 400
    assert client.post("/api/audit/envelope/analyze", files={"file": ("x", b"\x01")},
                       data={"block_size": "8"}).status_code == 422


def test_noise_is_reported_as_no_boundaries_not_an_error(client):
    data = random.Random(1).randbytes(2048 * 20)
    resp = client.post("/api/audit/envelope/analyze-hex", json={"hex_data": data.hex(), "block_size": 2048})
    assert resp.status_code == 200
    assert resp.json()["found_boundaries"] is False
    assert "no boundary rule found" in resp.json()["report"]


def test_known_text_is_comma_separated_and_blanks_are_ignored(client):
    data, _ = _audit_bytes()
    resp = client.post("/api/audit/envelope/analyze", files={"file": ("f", data)},
                       data={"block_size": "2048", "known_text": " , "})
    assert resp.json()["input"]["known_text"] == []
    resp = client.post("/api/audit/envelope/analyze", files={"file": ("f", data)},
                       data={"block_size": "2048", "known_text": "SMITH, 1 MAIN ST ,"})
    assert resp.json()["input"]["known_text"] == ["SMITH", "1 MAIN ST"]
