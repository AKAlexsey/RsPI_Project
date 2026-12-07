"""track E: U5 - swarm-comm and UWB (docs/contracts/uwb_ranging.md §6, §7; plan U5 §2) against the simulated firmware, mode by mode."""

import dataclasses
import logging

import pytest
from comm_rig import FAST, Rig, make_rig
from fake_esp32 import Mode, fake_device  # noqa: F401

from swarm.comm import uart as uart_mod
from swarm.comm.settings import UwbConfig

UWB_FAST = dataclasses.replace(FAST, uwb_try_s=0.15, late_info_s=0.4)
MESH_PEERS = ("DRONE_2", "DRONE_3")


def kinds(fake):
    return [c["cmd"] for c in fake.commands]


def uwb_rig(fake_device, uwb="present", *, mode=None, cfg=None, require=False, timings=UWB_FAST, uwb_peers=("DRONE_2", "DRONE_3"), **fake_kwargs):
    fake = fake_device(mode or Mode(status_every_s=0.1), mesh=True, drone_id="DRONE_1", peers=MESH_PEERS, uwb=uwb, uwb_peers=uwb_peers, **fake_kwargs)
    return Rig(fake, uwb=cfg, uwb_require=require, timings=timings)


def uwb_commands(rig):
    return [c for c in rig.fake.commands if c["cmd"] == "uwb_config"]


# ---- uwb_config is sent ------------------------------------------------------------------------------------------


def test_uwb_config_follows_mesh_config_with_every_field_from_the_settings(fake_device):
    cfg = UwbConfig(enable=True, channel=5, slot_ms=20, guard_ms=3, sched_ms=500, reply_delay_us=2000, ant_delay=16100, filter_n=7, gate_m=0.5,
                    max_range_m=30.0, report_hz=2)  # fmt: skip
    rig = uwb_rig(fake_device, cfg=cfg)
    rig.up()
    rig.until(lambda: rig.service.uwb_effective is not None, what="the uwb_config reply")
    assert kinds(rig.fake)[:3] == ["info", "mesh_config", "uwb_config"]
    sent = uwb_commands(rig)[0]
    assert {k: v for k, v in sent.items() if k not in ("cmd", "rid")} == cfg.as_fields() and isinstance(sent["rid"], int)
    assert rig.fake.uwb_cfg == cfg.as_fields()  # the firmware accepted exactly that
    assert rig.service.uwb_effective == cfg.as_fields() and len(uwb_commands(rig)) == 1
    assert rig.service_state() == "ok"


def test_uwb_config_is_sent_again_after_an_esp32_reset(fake_device):
    rig = uwb_rig(fake_device)
    rig.up()
    rig.until(lambda: rig.service.uwb_effective is not None)
    rig.fake.uwb_cfg = {**rig.fake.uwb_cfg, "channel": 5}  # something else, to see the reset undo it
    rig.fake.reset()
    rig.until(lambda: len(uwb_commands(rig)) == 2 and rig.service.uwb_effective is not None, what="the second uwb_config")
    assert rig.fake.uwb_cfg["channel"] == 9 and kinds(rig.fake).count("mesh_config") == 2


def test_the_effective_values_are_logged_once_at_info(fake_device, caplog):
    caplog.set_level(logging.INFO, logger="swarm.comm")
    rig = uwb_rig(fake_device)
    rig.up()
    rig.until(lambda: rig.service.uwb_effective is not None)
    rig.run(0.3)
    logged = [r for r in caplog.records if "uwb_config effective" in r.getMessage()]
    assert len(logged) == 1 and logged[0].levelno == logging.INFO


@pytest.mark.parametrize("fw", ["absent"])
def test_old_firmware_gets_no_uwb_traffic_and_no_new_topic(fake_device, fw):
    rig = uwb_rig(fake_device, fw, mode=Mode(status_every_s=0.1))
    rig.up()
    rig.until(lambda: rig.pub.last("esp32.status") is not None)
    rig.run(0.5)
    assert "uwb_config" not in kinds(rig.fake) and "uwb_status" not in kinds(rig.fake) and "info" in kinds(rig.fake)
    assert rig.pub.topic("esp32.ranges") == [] and "uwb" not in rig.pub.last("esp32.status")
    assert "uwb" not in rig.pub.last("esp32.link")["caps"] and rig.service_state() == "ok"
    assert "uwb" not in rig.state()[1]


def test_a_bad_uwb_setting_stops_uwb_config_not_the_mesh(fake_device):
    fake = fake_device(Mode(), mesh=True, drone_id="DRONE_1", peers=MESH_PEERS, uwb="present", uwb_peers=("DRONE_2",))
    bad = UwbConfig(slot_ms=10, guard_ms=6)
    rig = Rig(fake, uwb=bad, problems=tuple(f"uwb settings: {p}" for p in bad.problems()), timings=UWB_FAST)
    rig.up()
    rig.run(0.4)
    assert uwb_commands(rig) == [] and rig.service.phase == "up"
    state, detail = rig.state()
    assert state == "degraded" and "uwb settings" in detail


# ---- the late capability ----------------------------------------------------------------------------------------------


def test_the_late_capability_triggers_one_info_then_uwb_config_and_the_new_link(fake_device):
    rig = uwb_rig(fake_device, "late", uwb_late_after_s=0.5)
    rig.up()
    assert "uwb" not in rig.pub.last("esp32.link")["caps"] and uwb_commands(rig) == []
    rig.until(lambda: rig.service.uwb_effective is not None, 5, "uwb_config after the late capability")
    assert "uwb" in rig.pub.last("esp32.link")["caps"]
    assert kinds(rig.fake).count("info") == 2 and len(uwb_commands(rig)) == 1  # the start-up info and the late one
    assert rig.service.phase == "up" and rig.service_state() == "ok"
    assert rig.fake.uwb_cfg["channel"] == 9


def test_the_late_info_is_rate_limited(fake_device):
    """A firmware that says ready/ranging in every status but never adds the capability costs one info per `late_info_s`."""
    fake = fake_device(Mode(status_every_s=0.05), mesh=True, drone_id="DRONE_1", peers=MESH_PEERS, uwb="late", uwb_late_after_s=3600)
    fake.uwb_ready = True  # a contract-violating firmware: `status.uwb.state` is ready, the capability never appears
    rig = Rig(fake, timings=dataclasses.replace(FAST, late_info_s=0.5))
    rig.up()
    before = kinds(fake).count("info")
    rig.run(1.3)  # about 26 statuses with uwb.state ready
    asked = kinds(fake).count("info") - before
    assert 1 <= asked <= 3, asked  # 0.5 s apart, never one per status
    assert uwb_commands(rig) == [] and rig.service_state() == "ok"


# ---- the answers -----------------------------------------------------------------------------------------------------


def test_bad_arg_with_a_field_makes_the_service_degraded_and_keeps_the_mesh(fake_device):
    rig = uwb_rig(fake_device, cfg=UwbConfig(ant_delay=17500), mode=Mode(status_every_s=0.1))
    from fake_esp32 import UWB_RANGES  # the fake validates: make it refuse a legal-looking value by tightening its range

    UWB_RANGES["ant_delay"] = (15000, 17000)
    try:
        rig.up()
        rig.until(lambda: rig.service.uwb_problem is not None, what="the rejection")
    finally:
        UWB_RANGES["ant_delay"] = (15000, 17500)
    state, detail = rig.state()
    assert state == "degraded" and "uwb_config rejected (field ant_delay)" in detail
    rig.fake.add_peer("DRONE_4")
    rig.run(0.4)
    assert rig.service.phase == "up" and rig.pub.last("esp32.peers") is not None and len(uwb_commands(rig)) == 1  # no retry loop, no re-init


def test_no_uwb_is_a_warning_and_a_note_not_a_problem(fake_device, caplog):
    caplog.set_level(logging.INFO, logger="swarm.comm")
    rig = uwb_rig(fake_device, "no_uwb")
    rig.up()
    rig.until(lambda: any("no_uwb" in r.getMessage() for r in caplog.records), what="the warning")
    assert [r.levelno for r in caplog.records if "no_uwb" in r.getMessage()] == [logging.WARNING]
    rig.until(lambda: rig.service.uwb_state == "absent")
    state, detail = rig.state()
    assert state == "ok" and "uwb: absent" in detail and rig.service.phase == "up"
    assert kinds(rig.fake).count("mesh_config") == 1 and len(uwb_commands(rig)) == 1


def test_no_uwb_is_degraded_when_uwb_is_required(fake_device):
    rig = uwb_rig(fake_device, "no_uwb", require=True)
    rig.up()
    rig.until(lambda: rig.service.uwb_state == "absent")
    state, detail = rig.state()
    assert state == "degraded" and "UWB is required" in detail and "absent" in detail


def test_required_uwb_on_old_firmware_is_degraded_and_otherwise_ok(fake_device):
    rig = uwb_rig(fake_device, "absent", require=True)
    rig.up()
    state, detail = rig.state()
    assert state == "degraded" and "no uwb capability" in detail
    rig = uwb_rig(fake_device, "present", require=True)
    rig.up()
    rig.until(lambda: rig.service.uwb_state == "ranging")
    assert rig.state()[0] == "ok"


def test_a_silent_firmware_gets_one_retry_then_degraded_and_the_mesh_goes_on(fake_device):
    rig = uwb_rig(fake_device, "silent")
    rig.up()
    rig.until(lambda: rig.service.uwb_problem is not None, 5, "uwb_config not answered")
    assert len(uwb_commands(rig)) == 2  # the first try and one retry
    assert rig.service.uwb_problem == "uwb_config not answered" and rig.state()[0] == "degraded" and "uwb_config not answered" in rig.state()[1]
    rig.run(0.5)
    assert len(uwb_commands(rig)) == 2 and kinds(rig.fake).count("info") == 1 and kinds(rig.fake).count("mesh_config") == 1  # nothing restarted
    assert rig.service.phase == "up"
    rig.fake.add_peer("DRONE_4")
    rig.until(lambda: any(p["id"] == "DRONE_4" for p in (rig.pub.last("esp32.peers") or {}).get("peers", [])), what="the mesh still serving peers")


def test_the_uwb_state_is_only_a_note_when_nothing_is_wrong(fake_device):
    rig = uwb_rig(fake_device)
    rig.up()
    rig.until(lambda: rig.service.uwb_state == "ranging")
    state, detail = rig.state()
    assert state == "ok" and detail.endswith("uwb: ranging")


# ---- esp32.ranges ----------------------------------------------------------------------------------------------------


def test_ranges_are_published_exactly_with_the_effective_stale_after(fake_device):
    rig = uwb_rig(fake_device, cfg=UwbConfig(report_hz=4))
    rig.up()
    message = rig.until(lambda: rig.pub.last("esp32.ranges"), what="a ranges message")
    assert {k: v for k, v in message.items() if k not in ("v", "ts_ms")} == {
        "ranges": [{"peer": "DRONE_2", "distance_m": 1.5, "quality": 90, "age_ms": 20}, {"peer": "DRONE_3", "distance_m": 2.0, "quality": 90, "age_ms": 20}],
        "stale_after_ms": 750,  # 3000 // 4
    }
    assert message["v"] == 1 and isinstance(message["ts_ms"], int)


def test_the_stale_after_uses_the_setting_until_the_reply_arrives(fake_device):
    rig = uwb_rig(fake_device, "silent", cfg=UwbConfig(report_hz=2))
    rig.up()
    rig.fake.emit_ranges([{"peer": "DRONE_2", "distance_m": 3.0, "quality": 80, "age_ms": 5}])
    message = rig.until(lambda: rig.pub.last("esp32.ranges"))
    assert message["stale_after_ms"] == 1500 and rig.service.uwb_effective is None


def test_one_message_per_line_and_an_empty_list_is_published(fake_device):
    rig = uwb_rig(fake_device, uwb_peers=())  # no peer: the fake sends nothing by itself
    rig.up()
    rig.fake.emit_ranges([])
    rig.fake.emit_ranges([{"peer": "DRONE_2", "distance_m": 1.0, "quality": 50, "age_ms": 0}])
    rig.until(lambda: len(rig.pub.topic("esp32.ranges")) == 2)
    assert [m["ranges"] for m in rig.pub.topic("esp32.ranges")][0] == [] and len(rig.pub.topic("esp32.ranges")[1]["ranges"]) == 1


def test_bad_entries_are_dropped_and_the_good_ones_kept(fake_device, caplog):
    rig = uwb_rig(fake_device, uwb_peers=())
    rig.up()
    good = {"peer": "DRONE_2", "distance_m": 2.0, "quality": 100, "age_ms": 0}
    bad = [
        {**good, "peer": ""}, {**good, "peer": 7}, {**good, "distance_m": "far"}, {**good, "distance_m": None},
        {**good, "quality": 101}, {**good, "quality": -1}, {**good, "quality": 50.5}, {**good, "quality": True}, {**good, "age_ms": -1},
        {"peer": "DRONE_9"}, "x", 5,
    ]  # fmt: skip
    lines = [bad[i : i + 3] for i in range(0, len(bad), 3)]  # a UART line is at most 512 bytes
    for chunk in lines:
        rig.fake.emit_ranges([chunk[0], good, *chunk[1:]])
    rig.until(lambda: len(rig.pub.topic("esp32.ranges")) == len(lines))
    assert [m["ranges"] for m in rig.pub.topic("esp32.ranges")] == [[good]] * len(lines)
    assert rig.service.dropped["malformed"] == len(bad)


def test_a_ranges_line_without_a_list_is_malformed_and_not_published(fake_device):
    rig = uwb_rig(fake_device, uwb_peers=())
    rig.up()
    rig.fake.emit({"evt": "ranges", "t": 1, "r": "nope"})
    rig.run(0.3)
    assert rig.pub.topic("esp32.ranges") == [] and rig.service.dropped["malformed"] == 1


def test_ranges_are_ignored_before_the_link_is_up_and_during_an_ota(fake_device):
    rig = uwb_rig(fake_device, uwb_peers=())
    line = {"evt": "ranges", "t": 1, "r": [{"peer": "DRONE_2", "distance_m": 1.0, "quality": 50, "age_ms": 0}]}
    for phase in ("closed", "info"):  # the mesh is paused (OTA) or not known yet: like the stray peer_state
        rig.service.phase = phase
        rig.service._handle(dict(line), 0.0)
    assert rig.pub.topic("esp32.ranges") == [] and rig.service.dropped["early"] == 2
    rig.up()
    rig.fake.emit(line)
    rig.until(lambda: rig.pub.topic("esp32.ranges"))


def test_the_uart_helpers(fake_device):
    assert uart_mod.has_uwb({"caps": ["ota", "mesh", "uwb"]}) and not uart_mod.has_uwb({"caps": ["ota"]}) and not uart_mod.has_uwb({})
    assert uart_mod.ranges_payload({"r": []}, 5) == ({"ranges": [], "stale_after_ms": 600}, 0)
    assert uart_mod.ranges_payload({"r": None}, 5) == (None, 0)
    assert uart_mod.ranges_payload({"r": []}, 1)[0]["stale_after_ms"] == 3000
    assert uart_mod.uwb_status({"uwb": {"state": "ready", "x": 1}}) == {"state": "ready", "x": 1} and uart_mod.uwb_status({"uwb": None}) is None
    assert uart_mod.uwb_status({}) is None
    nan, inf = float("nan"), float("inf")  # (not sendable on the wire, but the converter must not trust its input)
    assert uart_mod.range_entry({"peer": "D", "distance_m": nan, "quality": 1, "age_ms": 0}) is None
    assert uart_mod.range_entry({"peer": "D", "distance_m": inf, "quality": 1, "age_ms": 0}) is None
    assert uart_mod.range_entry({"peer": "D", "distance_m": 1, "quality": 1, "age_ms": nan}) is None


# ---- esp32.status.uwb --------------------------------------------------------------------------------------------------


def test_status_carries_the_uwb_object_as_received(fake_device):
    rig = uwb_rig(fake_device)
    rig.up()
    status = rig.until(lambda: (rig.pub.last("esp32.status") or {}).get("uwb") and rig.pub.last("esp32.status"))
    assert status["uwb"] == {"state": "ranging", "dev_id": "0xDECA0302", "participants": 3, "ok": 0, "fail": 0, "outlier": 0, "sched_age_ms": 0}
    assert status["tx_ok"] == 0 and status["channel"] == 1  # the counters are unchanged


def test_status_has_no_uwb_key_with_old_firmware(fake_device):
    rig = uwb_rig(fake_device, "absent")
    rig.up()
    status = rig.until(lambda: rig.pub.last("esp32.status"))
    assert set(status) == {"v", "ts_ms", "tx_ok", "tx_fail", "rx", "uart_drops", "state_stale", "channel", "tx_power_dbm"}


# ---- UWB never breaks the mesh -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fw", ["present", "late", "no_uwb", "silent"])
def test_the_mesh_works_in_every_uwb_mode(fake_device, fw):
    rig = uwb_rig(fake_device, fw, uwb_late_after_s=0.3)
    rig.up()
    rig.fake.emit_rx("DRONE_2", {"a": 1}, to="*")
    rig.until(lambda: rig.pub.topic("esp32.rx"), what="an rx")
    rig.until(lambda: rig.pub.last("esp32.peers") and len(rig.pub.last("esp32.peers")["peers"]) == 2)
    assert rig.command("send", {"to": "DRONE_2", "data": {"b": 2}})["ok"] is True
    assert rig.fake.states and rig.service_state() in ("ok", "degraded")
