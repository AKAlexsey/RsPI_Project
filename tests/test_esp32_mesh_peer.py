"""app/scripts/esp32_mesh_peer.py: the laptop mesh peer tool, against the simulated v2 board (no hardware)."""

import importlib.util
import json
import pathlib
import threading
import time

import pytest
from fake_esp32 import FakeEsp32, Mode, fake_device  # noqa: F401

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts"
MAC = "24:6F:28:AA:BB:CC"


@pytest.fixture
def peer(monkeypatch):
    spec = importlib.util.spec_from_file_location("esp32_mesh_peer", SCRIPTS / "esp32_mesh_peer.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "REQUEST_S", 0.5)
    monkeypatch.setattr(module, "BOOT_WAIT_S", 0.3)
    return module


def lines(out):
    """The JSON of every output line (the time prefix is cut)."""
    return [json.loads(line[line.index("{"):]) for line in out.splitlines() if "{" in line]


def test_the_check_of_the_architect_info_set_id_status_peers(peer, fake_device, capsys):
    fake = fake_device(Mode(), mesh=True, drone_id="SMOKE_TEST", peers=("DRONE_2", "DRONE_3"))
    rc = peer.main(["--port", fake.port, "--expect-mac", MAC.lower(), "--set-id", "LAPTOP_A", "--status", "--peers"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    events = lines(out.out)
    assert [e["evt"] for e in events] == ["info", "id", "info", "status", "peers"]
    assert events[0]["id"] == "SMOKE_TEST" and events[2]["id"] == "LAPTOP_A" and fake.id == "LAPTOP_A"
    assert {p["id"] for p in events[4]["peers"]} == {"DRONE_2", "DRONE_3"} and events[3]["peers"] == 2
    assert [c["cmd"] for c in fake.commands] == ["info", "set_id", "info", "status", "peers"]
    assert all(isinstance(c["rid"], int) for c in fake.commands)


def test_a_usb_board_that_resets_when_the_port_opens_is_waited_for(peer, fake_device, capsys):
    fake = fake_device(Mode(reset_on_open_s=0.4), mesh=True, drone_id="LAPTOP_A")  # ignores everything for 0.4 s, then says hello
    assert peer.main(["--port", fake.port, "--boot-wait", "2", "--expect-mac", MAC, "--peers", "--json"]) == 0
    events = lines(capsys.readouterr().out)
    assert [e["evt"] for e in events] == ["hello", "info", "peers"] and events[0]["reset"] == "ext"


def test_a_board_that_boots_slower_than_the_boot_wait_is_still_found_by_the_info_retries(peer, fake_device, capsys):
    fake = fake_device(Mode(silent_info_count=2), mesh=True, drone_id="LAPTOP_A")  # the first two infos are lost, like a board still booting
    assert peer.main(["--port", fake.port, "--json"]) == 0
    assert [c["cmd"] for c in fake.commands] == ["info", "info", "info"] and lines(capsys.readouterr().out)[0]["evt"] == "info"


def test_an_empty_peer_table_is_fine(peer, fake_device, capsys):
    fake = fake_device(Mode(), mesh=True, drone_id="LAPTOP_A")
    assert peer.main(["--port", fake.port, "--set-id", "LAPTOP_A", "--peers", "--json"]) == 0
    events = lines(capsys.readouterr().out)
    assert [e["evt"] for e in events] == ["info", "peers"] and events[1]["peers"] == [] and "set_id" not in [c["cmd"] for c in fake.commands]


def test_a_table_in_several_parts_is_printed_merged(peer, fake_device, capsys):
    fake = fake_device(Mode(peers_per_line=1), mesh=True, drone_id="LAPTOP_A", peers=("DRONE_2", "DRONE_3", "DRONE_4"))
    assert peer.main(["--port", fake.port, "--peers", "--json"]) == 0
    table = lines(capsys.readouterr().out)[1]
    assert sorted(p["id"] for p in table["peers"]) == ["DRONE_2", "DRONE_3", "DRONE_4"]  # three lines of one entry each, merged


def test_a_board_with_another_mac_is_refused_before_anything_is_written(peer, fake_device, capsys):
    fake = fake_device(Mode(), mesh=True, drone_id="SMOKE_TEST")
    rc = peer.main(["--port", fake.port, "--expect-mac", "8C:94:DF:8F:36:08", "--set-id", "LAPTOP_A", "--state", '{"sv":1}'])
    assert rc == 3
    assert "expected 8C:94:DF:8F:36:08" in capsys.readouterr().err
    assert [c["cmd"] for c in fake.commands] == ["info"] and fake.id == "SMOKE_TEST"


def test_the_mesh_knobs_are_sent_as_mesh_config_and_the_effective_values_printed(peer, fake_device, capsys):
    fake = fake_device(Mode(), mesh=True, drone_id="LAPTOP_A")
    assert peer.main(["--port", fake.port, "--channel", "6", "--tx-power", "16", "--state-hz", "10", "--json"]) == 0
    reply = lines(capsys.readouterr().out)[1]
    assert reply["evt"] == "mesh_config" and reply["channel"] == 6 and reply["tx_power_dbm"] == 15 and fake.mesh_cfg["state_hz"] == 10
    config = fake.commands[1]
    assert config["cmd"] == "mesh_config" and config["tx_power_dbm"] == 16 and "announce_ms" not in config


def test_no_mesh_config_without_a_knob(peer, fake_device):
    fake = fake_device(Mode(), mesh=True, drone_id="LAPTOP_A")
    assert peer.main(["--port", fake.port, "--json"]) == 0
    assert [c["cmd"] for c in fake.commands] == ["info"]


def test_sends_print_the_sent_line_and_go_out_as_utf8(peer, fake_device, capsys):
    fake = fake_device(Mode(), mesh=True, drone_id="LAPTOP_A", peers=("DRONE_1",))
    rc = peer.main(["--port", fake.port, "--json", "--send", "DRONE_1", '{"hello":"from laptop","t":"é€"}', "--send", "*", '{"hello":"all"}',
                    "--send", "DRONE_9", "{}"])  # fmt: skip
    assert rc == 0
    sent = [e for e in lines(capsys.readouterr().out) if e["evt"] == "sent"]
    assert [(e["ok"], e["reason"]) for e in sent] == [(True, None), (True, None), (False, "no_peer")]
    assert fake.sends[0]["data"] == {"hello": "from laptop", "t": "é€"}
    assert "é€".encode() in [raw for raw in fake.raw_lines if b'"cmd":"send"' in raw][0]


def test_watch_prints_the_events_with_a_time_and_sends_the_state_at_state_hz(peer, fake_device, capsys):
    fake = fake_device(Mode(status_every_s=0.2), mesh=True, drone_id="LAPTOP_A", peers=("DRONE_1",))

    def emit_once_the_tool_talks():
        # The tool drains the port right after opening it (stale input is dropped on purpose), so events emitted before
        # that are lost: wait for its first command (`info`), which comes after the drain.
        deadline = time.monotonic() + 5
        while not fake.commands and time.monotonic() < deadline:
            time.sleep(0.005)
        fake.emit_rx("DRONE_1", {"hello": "back"}, to="LAPTOP_A")
        fake.emit_peer_state("DRONE_1", {"sv": 1, "id": "DRONE_1", "fc": False})
        fake.lose_peer("DRONE_1")

    emitter = threading.Thread(target=emit_once_the_tool_talks, daemon=True)
    emitter.start()
    rc = peer.main(["--port", fake.port, "--state", '{"sv":1,"id":"LAPTOP_A"}', "--state-hz", "10", "--watch", "0.8"])
    emitter.join(5)
    assert rc == 0
    out = capsys.readouterr().out
    events = lines(out)
    kinds = [e["evt"] for e in events]
    assert {"rx", "peer_state", "peer", "status"} <= set(kinds)
    assert next(e for e in events if e["evt"] == "rx")["to"] == "LAPTOP_A"
    assert all(line.split()[0].replace(".", "").isdigit() for line in out.splitlines())  # every line starts with the seconds since start
    assert 5 <= len(fake.states) <= 10 and fake.last_state() == {"sv": 1, "id": "LAPTOP_A"}


def test_a_board_without_the_mesh_is_reported(peer, fake_device, capsys):
    fake = fake_device(Mode(), mesh=False, drone_id="DRONE_1")
    assert peer.main(["--port", fake.port, "--peers"]) == 1
    assert "no mesh" in capsys.readouterr().err and [c["cmd"] for c in fake.commands] == ["info"]


def test_a_silent_board_is_exit_1_and_a_missing_port_too(peer, fake_device, capsys, tmp_path):
    fake = fake_device(Mode(silent=True), mesh=True, drone_id="DRONE_1")
    assert peer.main(["--port", fake.port]) == 1 and "no answer to info" in capsys.readouterr().err
    assert peer.main(["--port", str(tmp_path / "missing")]) == 1 and "cannot open" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--state", "not json"], ["--state", "[1]"], ["--send", "*", "7"], ["--set-id", "bad id"], ["--watch", "-1"], []])
def test_bad_arguments_are_a_usage_error(peer, capsys, argv):
    with pytest.raises(SystemExit) as exc:
        peer.main(["--port", "/dev/null", *argv] if argv else [])
    assert exc.value.code == 2
    capsys.readouterr()


def test_the_tool_opens_only_the_port_it_was_given_and_never_flashes(peer):
    source = (SCRIPTS / "esp32_mesh_peer.py").read_text()
    for forbidden in ("ota_", "reboot", "gpio", "import serial"):  # no flashing, no reset line, no second port
        assert forbidden not in source
