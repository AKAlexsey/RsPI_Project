"""swarm.esp32.protocol: JSON lines, frame builder, CRC (contract sections 2 and 5.3)."""

import json
import struct

import pytest

from swarm.esp32 import protocol


def test_crc32_test_vector_from_the_contract():
    assert protocol.crc32(b"123456789") == 0xCBF43926


def test_frame_layout_and_crc():
    frame = protocol.build_frame(7, b"abc")
    assert frame[0] == 0xA5
    assert struct.unpack("<IH", frame[1:7]) == (7, 3)
    assert frame[7:10] == b"abc"
    assert struct.unpack("<I", frame[10:14])[0] == protocol.crc32(frame[1:10])  # over seq | len | data, not the start byte
    assert len(frame) == protocol.FRAME_OVERHEAD + 3


@pytest.mark.parametrize("seq,data", [(-1, b"x"), (2**32, b"x"), (0, b""), (0, b"x" * 70000)])
def test_frame_rejects_out_of_range_values(seq, data):
    with pytest.raises(protocol.ProtocolError):
        protocol.build_frame(seq, data)


def test_encode_cmd_is_one_compact_json_line():
    line = protocol.encode_cmd("ota_begin", size=10, sha256="ab", baud=460800, chunk=1024)
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert json.loads(line) == {"cmd": "ota_begin", "size": 10, "sha256": "ab", "baud": 460800, "chunk": 1024}


def test_encode_cmd_enforces_the_512_byte_limit_terminator_included():
    protocol.encode_cmd("x", pad="a" * (512 - len(protocol.encode_cmd("x", pad=""))))  # exactly 512 bytes: allowed
    with pytest.raises(protocol.ProtocolError, match="512"):
        protocol.encode_cmd("x", pad="a" * 600)


def test_decode_line_accepts_json_objects_and_crlf():
    assert protocol.decode_line('{"evt":"pong","uptime_ms":5}\r') == {"evt": "pong", "uptime_ms": 5}
    assert protocol.decode_line(b'{"evt":"pong"}') == {"evt": "pong"}


@pytest.mark.parametrize("line", ["", "ets Jun  8 2016 00:22:57", "[1,2]", '"text"', "{broken", "\xff\xfe\x00junk", "123"])
def test_decode_line_ignores_anything_that_is_not_a_json_object(line):
    assert protocol.decode_line(line) is None


def test_decode_line_drops_over_long_lines():
    ok = '{"evt":"x","p":"' + "a" * 400 + '"}'
    assert protocol.decode_line(ok) is not None
    too_long = '{"evt":"x","p":"' + "a" * 600 + '"}'
    assert protocol.decode_line(too_long) is None
    edge = '{"evt":"x","p":"' + "a" * (511 - len('{"evt":"x","p":""}')) + '"}'
    assert len(edge) == 511 and protocol.decode_line(edge) is not None  # 511 + newline = 512
    assert protocol.decode_line(edge + "b") is None


@pytest.mark.parametrize("value,expected", [("DRONE_1", True), ("A", True), ("A" * 16, True), ("A" * 17, False), ("", False),
                                             ("drone_1", False), ("DRONE 1", False), ("DRONE-1", False), ("DRONE_1\n", False)])
def test_id_pattern(value, expected):
    assert protocol.valid_id(value) is expected


# ---- UART v2 command encoding (track E: N7) ------------------------------------------------------------------------------


def test_encode_cmd_utf8_is_the_same_as_encode_cmd_for_ascii_and_keeps_utf8_raw():
    assert protocol.encode_cmd_utf8("set_id", id="DRONE_1") == protocol.encode_cmd("set_id", id="DRONE_1")
    wire = protocol.encode_cmd_utf8("send", to="*", data={"t": "é€"}, rid=3)
    assert wire == '{"cmd":"send","to":"*","data":{"t":"é€"},"rid":3}\n'.encode()
    assert b"\\u" in protocol.encode_cmd("send", to="*", data={"t": "é"})  # the v1 encoder escapes: not for `data`


def test_encode_cmd_utf8_enforces_the_line_limit_and_rejects_nan():
    with pytest.raises(protocol.ProtocolError):
        protocol.encode_cmd_utf8("send", to="*", data={"t": "x" * 600})
    with pytest.raises(ValueError):
        protocol.encode_cmd_utf8("send", to="*", data={"t": float("nan")})
