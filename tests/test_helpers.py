"""Small pure helpers: config, serialline, i2c, tofstatus."""

import pytest

from swarm import config, i2c, serialline, tofstatus


class FakeSerial:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.in_waiting = 0

    def read(self, size=1):
        return self.chunks.pop(0) if self.chunks else b""


class FakeBus:
    def __init__(self, present=(), mux=0x70):
        self.present = set(present)
        self.mux = mux
        self.written = []

    def _check(self, addr):
        if addr not in self.present:
            raise OSError(121, "Remote I/O error")

    def write_quick(self, addr):
        self._check(addr)

    def read_byte(self, addr):
        self._check(addr)
        return 0

    def write_byte(self, addr, value):
        self._check(addr)
        self.written.append((addr, value))


def test_parse_env_file(tmp_path):
    f = tmp_path / "drone.env"
    f.write_text("# comment\nDRONE_ID=DRONE_1\n\nESP32_PORT=\"/dev/serial0\"\nbroken line\nEMPTY=\n")
    assert config.parse_env_file(f) == {"DRONE_ID": "DRONE_1", "ESP32_PORT": "/dev/serial0", "EMPTY": ""}


def test_parse_env_file_missing(tmp_path):
    assert config.parse_env_file(tmp_path / "nope") == {}


def test_config_get_prefers_environment(tmp_path, monkeypatch):
    f = tmp_path / "drone.env"
    f.write_text("DRONE_ID=FROM_FILE\nOTHER=file\n")
    monkeypatch.setenv("DRONE_ID", "FROM_ENV")
    monkeypatch.delenv("OTHER", raising=False)
    assert config.get("DRONE_ID", env_file=f) == "FROM_ENV"
    assert config.get("OTHER", env_file=f) == "file"
    assert config.get("MISSING_KEY_XYZ", "dflt", env_file=f) == "dflt"


def test_parse_json_line():
    assert serialline.parse_json_line('{"evt":"hello","fw":"1.0"}') == {"evt": "hello", "fw": "1.0"}
    assert serialline.parse_json_line("ets Jun  8 2016 00:22:57") is None   # ROM banner
    assert serialline.parse_json_line("3# ESP32 heartbeat") is None
    assert serialline.parse_json_line('{"truncated":') is None
    assert serialline.parse_json_line("[1, 2]") is None
    assert serialline.parse_json_line("") is None


def test_decode_line_survives_garbage():
    assert serialline.decode_line(b"\xff\xfe{\"a\":1}\r\n").endswith('{"a":1}')


def test_line_reader_reassembles_split_lines():
    reader = serialline.LineReader(FakeSerial([b'{"evt":"he', b'llo"}\r\nsecond', b" line\n\n", b""]))
    assert reader.poll() == []
    assert reader.poll() == ['{"evt":"hello"}']
    assert reader.poll() == ["second line"]
    assert reader.poll() == []


def test_i2c_probe_and_scan():
    bus = FakeBus(present={0x29, 0x50, 0x70})
    assert i2c.probe(bus, 0x29) and i2c.probe(bus, 0x50) and not i2c.probe(bus, 0x40)
    assert i2c.scan(bus) == [0x29, 0x50, 0x70]
    assert i2c.scan(bus, skip=[0x70]) == [0x29, 0x50]


def test_select_channel_is_a_bit_mask():
    bus = FakeBus(present={0x70})
    i2c.select_channel(bus, 0x70, 0)
    i2c.select_channel(bus, 0x70, 5)
    i2c.disable_all(bus, 0x70)
    assert bus.written == [(0x70, 0x01), (0x70, 0x20), (0x70, 0x00)]


@pytest.mark.parametrize("channel", [-1, 8, 100])
def test_select_channel_rejects_out_of_range(channel):
    with pytest.raises(ValueError):
        i2c.select_channel(FakeBus(present={0x70}), 0x70, channel)


def test_parse_channels():
    assert i2c.parse_channels("0-5") == [0, 1, 2, 3, 4, 5]
    assert i2c.parse_channels("0, 2,4") == [0, 2, 4]
    assert i2c.parse_channels("7") == [7]
    for bad in ("", "8", "0-9", "a"):
        with pytest.raises(ValueError):
            i2c.parse_channels(bad)


def test_tofstatus_semantics():
    assert tofstatus.is_usable(5) and tofstatus.is_usable(6) and tofstatus.is_usable(9)
    assert not tofstatus.is_usable(13) and not tofstatus.is_usable(255)
    assert "INCONSISTENT" in tofstatus.describe(13)
    assert "no target" in tofstatus.describe(255)
