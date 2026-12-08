"""swarm.fc.service on a simulated FC (tests/fake_fc_stream.py): connection, stream requests, topic rates, validity, robustness.

Time is fake: `rig.run(seconds)` advances a fake clock in 10 ms steps, so the tests are instant and deterministic.
"""

import logging

import pytest
from fake_fc_stream import ID, FakeClock, Rig, SimFC, make_settings, rad, write_mode

from swarm.fc import settings as fc_settings

INTERVAL_US = {"ATTITUDE": 100_000, "LOCAL_POSITION_NED": 100_000, "SYS_STATUS": 1_000_000, "DISTANCE_SENSOR": 100_000,
               "OPTICAL_FLOW": 200_000, "GPS_RAW_INT": 1_000_000, "EKF_STATUS_REPORT": 500_000}


def rig_with(settings=None, **sim_attrs):
    clock = FakeClock()
    sim = SimFC(clock)
    for key, value in sim_attrs.items():
        setattr(sim, key, value)
    return Rig(clock, sim, settings)


def intervals(sim):
    return {(c, int(p1)): p2 for c, p1, p2 in sim.commands if c == 511}


# ---- connection and the first messages ---------------------------------------------------------------------------------------------


def test_before_the_first_heartbeat_the_service_is_degraded_and_says_why():
    rig = rig_with()
    rig.sim.alive = False
    rig.run(2.5)
    status, service = rig.pub.last("fc.status"), rig.pub.last("fc.service")
    assert status["connected"] is False and status["armed"] is False and status["guided"] is False and status["mode"] == "UNKNOWN"
    assert service["state"] == "degraded" and "waiting for the FC heartbeat (sysid 1)" in service["detail"]
    assert rig.pub.count("fc.attitude") == 0


def test_a_heartbeat_connects_and_requests_the_streams_once():
    rig = rig_with()
    rig.run(3)
    assert rig.pub.last("fc.status")["connected"] is True
    assert rig.pub.last("fc.service")["state"] == "ok"
    sent = intervals(rig.sim)
    assert {mid: us for (_c, mid), us in sent.items()} == {ID[name]: us for name, us in INTERVAL_US.items()}
    assert [c for c, p1, _ in rig.sim.commands if c == 512] == [512] and (512, ID["AUTOPILOT_VERSION"], 0.0) in rig.sim.commands
    assert len(rig.sim.commands) == len(INTERVAL_US) + 1                       # nothing is re-sent while the FC stays connected
    assert "ArduPilot 4.7.3" in rig.pub.last("fc.service")["detail"]


def test_the_intervals_follow_the_settings():
    st = make_settings(FC_RATE_ATTITUDE_HZ="4", FC_RATE_BATTERY_HZ="0.5", FC_RATE_FLOW_HZ="0", FC_EKF_RATE_HZ="1")
    rig = rig_with(st)
    rig.run(2)
    sent = {mid: us for (_c, mid), us in intervals(rig.sim).items()}
    assert sent[ID["ATTITUDE"]] == 250_000 and sent[ID["SYS_STATUS"]] == 2_000_000 and sent[ID["EKF_STATUS_REPORT"]] == 1_000_000
    assert ID["OPTICAL_FLOW"] not in sent                                       # a rate of 0 switches the topic and its stream off


def test_the_service_sends_its_own_heartbeat_at_1_hz_as_an_onboard_computer():
    rig = rig_with()
    rig.run(10)
    beats = [args for name, args in rig.sent() if name == "heartbeat_send"]
    assert 9 <= len(beats) <= 11 and all(args == (18, 8, 0, 0, 4) for args in beats)


def test_the_status_reports_mode_armed_state_limits_and_control_mode():
    rig = rig_with(custom_mode=4, armed=True, system_status=4)
    rig.run(2)
    status = rig.pub.last("fc.status")
    assert status["v"] == 1 and 0 < status["ts_ms"] <= int(rig.clock.t * 1000)
    assert (status["mode"], status["guided"], status["armed"], status["system_status"]) == ("GUIDED", True, True, "ACTIVE")
    assert status["control_mode"] == "pilot" and status["lease"] is None
    assert status["limits"] == {"max_speed_mps": 0.5, "max_climb_mps": 0.3, "max_alt_m": 1.5, "max_yaw_rate_dps": 45.0}


# ---- fc.status: 2 Hz and on change ----------------------------------------------------------------------------------------------------


def test_the_status_is_published_at_2_hz():
    rig = rig_with()
    rig.run(2)
    rig.pub.clear()
    rig.run(10)
    assert 19 <= rig.pub.count("fc.status") <= 21


def test_the_status_is_published_at_once_when_armed_or_the_mode_changes(caplog):
    rig = rig_with()
    rig.run(3)
    rig.pub.clear()
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.sim.custom_mode = 4
    rig.sim.next_beat = rig.clock.t + 0.01                                       # the FC's next heartbeat carries the new mode
    rig.run(0.1)
    assert rig.pub.count("fc.status") == 1 and rig.pub.last("fc.status")["mode"] == "GUIDED"
    rig.pub.clear()
    rig.sim.armed = True
    rig.sim.next_beat = rig.clock.t + 0.01
    rig.run(0.1)
    assert rig.pub.count("fc.status") == 1 and rig.pub.last("fc.status")["armed"] is True
    messages = [r.getMessage() for r in caplog.records]
    assert "FC mode STABILIZE -> GUIDED" in messages and "FC ARMED" in messages


def test_an_unknown_mode_number_is_reported_as_mode_n():
    rig = rig_with(custom_mode=12)
    rig.run(2)
    assert rig.pub.last("fc.status")["mode"] == "MODE_12" and rig.pub.last("fc.status")["guided"] is False


def test_a_state_change_is_logged_once_not_per_message(caplog):
    rig = rig_with()
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.run(30)
    lines = [r.getMessage() for r in caplog.records]
    assert sum("FC connected" in line for line in lines) == 1
    assert len(lines) == 6                                                        # link open, connected, requested, 2 acks, firmware


# ---- heartbeat loss and reconnect -----------------------------------------------------------------------------------------------------


def test_connected_turns_false_after_3_s_without_a_heartbeat(caplog):
    rig = rig_with()
    rig.run(5)
    assert rig.pub.last("fc.status")["connected"] is True
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.sim.alive = False
    last_heartbeat = rig.service._last_hb
    rig.pub.clear()
    rig.run(2.5)
    assert rig.pub.last("fc.status")["connected"] is True                        # not yet: the last heartbeat was at most 1 s before
    rig.run(1.7)
    assert rig.pub.last("fc.status")["connected"] is False
    first_false = next(p for p in rig.pub.of("fc.status") if not p["connected"])
    assert 2.99 <= first_false["ts_ms"] / 1000 - last_heartbeat <= 3.1          # 3 s after the LAST heartbeat
    service = rig.pub.last("fc.service")
    assert service["state"] == "degraded" and "FC heartbeat lost" in service["detail"]
    assert sum("heartbeat lost" in r.getMessage() for r in caplog.records) == 1


def test_the_status_on_change_is_immediate_when_the_heartbeat_is_lost():
    rig = rig_with()
    rig.run(5)
    rig.sim.alive = False
    rig.run(4.2)
    changes = [p for p in rig.pub.of("fc.status")]
    flips = [i for i in range(1, len(changes)) if changes[i]["connected"] != changes[i - 1]["connected"]]
    assert len(flips) == 1


def test_topics_go_quiet_when_the_fc_goes_silent_instead_of_repeating_old_values():
    rig = rig_with()
    rig.run(5)
    rig.sim.alive = False
    rig.run(1)
    rig.pub.clear()
    rig.run(10)
    assert rig.pub.count("fc.attitude") == 0 and rig.pub.count("fc.local_position") == 0 and rig.pub.count("fc.battery") == 0


def test_the_intervals_are_requested_again_when_the_fc_comes_back():
    rig = rig_with()
    rig.run(5)
    first = len(rig.sim.commands)
    rig.sim.alive = False                                                        # the FC reboots: silent for a while, streams forgotten
    rig.run(6)
    rig.sim.reboot()
    rig.sim.alive = True
    rig.sim.next_beat = rig.clock.t
    rig.pub.clear()
    rig.run(3)
    assert len(rig.sim.commands) == 2 * first
    assert {mid for (_c, mid) in intervals(rig.sim)} == {ID[n] for n in INTERVAL_US}
    assert rig.pub.last("fc.status")["connected"] is True and rig.pub.count("fc.attitude") > 20       # and the data flows again


def test_a_short_gap_below_the_timeout_does_not_re_request():
    rig = rig_with()
    rig.run(5)
    first = len(rig.sim.commands)
    rig.sim.alive = False
    rig.run(2)
    rig.sim.alive = True
    rig.sim.next_beat = rig.clock.t
    rig.run(3)
    assert len(rig.sim.commands) == first


# ---- topic rates -------------------------------------------------------------------------------------------------------------------------


def all_sensors(rig):
    rig.sim.sensors |= {"DISTANCE_SENSOR", "OPTICAL_FLOW", "GPS_RAW_INT"}
    rig.sim.down_lidar = True


def test_every_topic_is_published_at_its_rate():
    rig = rig_with()
    all_sensors(rig)
    rig.run(2)
    rig.pub.clear()
    rig.run(20)
    expected = {"fc.attitude": 10, "fc.local_position": 10, "fc.lidar_altitude": 10, "fc.flow": 5, "fc.battery": 1, "fc.gps": 1,
                "fc.status": 2, "fc.service": 1}
    for topic, hz in expected.items():
        assert rig.rate(topic, 20) == pytest.approx(hz, rel=0.06), topic


def test_a_topic_never_runs_faster_than_its_rate_even_when_the_fc_floods_it():
    rig = rig_with(force_interval=0.02)                                          # the FC sends everything at 50 Hz
    rig.run(2)
    rig.pub.clear()
    rig.run(10)
    assert rig.rate("fc.attitude", 10) == pytest.approx(10, rel=0.12)
    assert rig.rate("fc.local_position", 10) == pytest.approx(10, rel=0.12)
    assert rig.rate("fc.battery", 10) == pytest.approx(1, rel=0.12)


def test_the_publish_rates_follow_the_settings():
    st = make_settings(FC_RATE_ATTITUDE_HZ="4", FC_RATE_LOCAL_POSITION_HZ="20", FC_RATE_BATTERY_HZ="2", FC_RATE_STATUS_HZ="5")
    rig = rig_with(st)
    rig.run(2)
    rig.pub.clear()
    rig.run(20)
    assert rig.rate("fc.attitude", 20) == pytest.approx(4, rel=0.06)
    assert rig.rate("fc.local_position", 20) == pytest.approx(20, rel=0.06)
    assert rig.rate("fc.battery", 20) == pytest.approx(2, rel=0.06)
    assert rig.rate("fc.status", 20) == pytest.approx(5, rel=0.06)


def test_a_topic_with_rate_0_is_not_published_even_if_the_fc_sends_it():
    rig = rig_with(make_settings(FC_RATE_BATTERY_HZ="0"), force_interval=0.05)
    rig.sim.streams[ID["SYS_STATUS"]] = 0.05                                     # sent anyway (a pilot's GCS asked for it)
    rig.run(5)
    assert rig.pub.count("fc.battery") == 0 and rig.pub.count("fc.attitude") > 0


def test_every_payload_has_v_and_a_monotonic_ts_ms():
    rig = rig_with()
    all_sensors(rig)
    rig.run(5)
    for topic, payload in rig.pub.items:
        assert payload["v"] == 1 and isinstance(payload["ts_ms"], int), topic
    for topic in ("fc.attitude", "fc.status", "fc.service"):
        stamps = [p["ts_ms"] for p in rig.pub.of(topic)]
        assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps)


def test_the_service_topic_is_1_hz_with_a_sequence_and_uptime():
    rig = rig_with()
    rig.run(10.5)
    service = rig.pub.of("fc.service")
    assert 10 <= len(service) <= 11
    assert [p["seq"] for p in service] == list(range(1, len(service) + 1))
    assert service[-1]["uptime_s"] == pytest.approx(10.5, abs=1.1) and service[-1]["state"] == "ok"


# ---- payload content -----------------------------------------------------------------------------------------------------------------------


def test_attitude_and_battery_values_reach_the_bus_in_contract_units():
    rig = rig_with(attitude=(rad(10), rad(-5), rad(-90)))
    rig.run(3)
    att = rig.pub.last("fc.attitude")
    assert (att["roll"], att["pitch"], att["yaw"]) == (10.0, -5.0, 270.0)
    assert att["roll_rate"] == pytest.approx(5.73, abs=0.01) and att["yaw_rate"] == pytest.approx(17.19, abs=0.01)
    assert rig.pub.last("fc.battery") == {**rig.pub.last("fc.battery"), "voltage_v": 11.1, "current_a": 2.5, "remaining_pct": 77}


def test_local_position_altitude_is_minus_z():
    rig = rig_with(position=(1.0, -2.0, -0.8))
    rig.run(3)
    pos = rig.pub.last("fc.local_position")
    assert (pos["x"], pos["y"], pos["z"], pos["alt_m"]) == (1.0, -2.0, -0.8, 0.8)


def test_local_position_is_not_valid_indoors_without_gps_or_flow():
    rig = rig_with(ekf_flags=128 | 32)                                           # constant position mode: what the bench FC reports
    rig.run(4)
    assert rig.pub.count("fc.local_position") > 0 and all(p["valid"] is False for p in rig.pub.of("fc.local_position"))


def test_local_position_is_valid_with_a_horizontal_and_a_vertical_estimate():
    rig = rig_with(ekf_flags=1 | 2 | 4 | 8 | 32)
    rig.run(4)
    assert rig.pub.last("fc.local_position")["valid"] is True
    rig.sim.ekf_flags = 128 | 32                                                 # the estimate is lost again
    rig.run(2)
    assert rig.pub.last("fc.local_position")["valid"] is False


def test_local_position_is_not_valid_without_fresh_ekf_flags():
    rig = rig_with(ekf_flags=8 | 32)
    rig.run(3)
    assert rig.pub.last("fc.local_position")["valid"] is True
    rig.sim.streams.pop(ID["EKF_STATUS_REPORT"])                                 # the EKF report stops, positions keep coming
    rig.run(3)
    assert rig.pub.last("fc.local_position")["valid"] is False


def test_the_lidar_topic_exists_only_with_a_downward_sensor():
    rig = rig_with()
    rig.sim.sensors.add("DISTANCE_SENSOR")                                       # a forward-facing sensor only (orientation 0)
    rig.run(4)
    assert rig.pub.count("fc.lidar_altitude") == 0
    rig.sim.down_lidar = True
    rig.run(2)
    assert rig.pub.last("fc.lidar_altitude") == {**rig.pub.last("fc.lidar_altitude"), "altitude_m": 0.45, "min_m": 0.1, "max_m": 12.0, "valid": True}


def test_flow_and_gps_appear_only_when_the_fc_sends_them():
    rig = rig_with()
    rig.run(4)
    assert rig.pub.count("fc.flow") == 0 and rig.pub.count("fc.gps") == 0
    all_sensors(rig)
    rig.run(3)
    assert rig.pub.last("fc.flow")["quality"] == 200 and rig.pub.last("fc.flow")["valid"] is True
    gps = rig.pub.last("fc.gps")
    assert (gps["fix_type"], gps["satellites"], gps["lat"], gps["lon"], gps["alt_msl_m"], gps["hdop"]) == (3, 9, 47.397742, 8.545594, 488.0, 1.21)


# ---- fc.event ------------------------------------------------------------------------------------------------------------------------------


def test_statustext_becomes_an_event_with_the_severity_name():
    rig = rig_with()
    rig.run(2)
    rig.sim.statustext("PreArm: Compass not healthy", 4)
    rig.run(0.1)
    assert rig.pub.of("fc.event") == [{**rig.pub.of("fc.event")[0], "severity": "warning", "text": "PreArm: Compass not healthy"}]


def test_identical_statustext_is_limited_to_one_per_5_s():
    rig = rig_with()
    rig.run(2)
    for _ in range(20):
        rig.sim.statustext("Bad Gyro Health", 3)
        rig.run(0.1)                                                             # 2 s of the same text, 10 per second
    assert rig.pub.count("fc.event") == 1
    rig.run(4)
    rig.sim.statustext("Bad Gyro Health", 3)
    rig.run(0.1)
    assert rig.pub.count("fc.event") == 2                                        # more than 5 s after the first
    rig.sim.statustext("Another text", 6)
    rig.run(0.1)
    assert rig.pub.count("fc.event") == 3                                        # a different text is not limited


def test_the_event_table_stays_bounded():
    rig = rig_with()
    rig.run(2)
    for number in range(500):
        rig.sim.statustext(f"text {number}", 6)
        rig.run(0.01)
    assert len(rig.service._event_times) <= 65


# ---- COMMAND_ACK ---------------------------------------------------------------------------------------------------------------------------


def test_each_command_ack_result_is_logged_once(caplog):
    rig = rig_with()
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.run(3)
    acks = [r for r in caplog.records if "COMMAND_ACK" in r.getMessage()]
    assert [r.getMessage() for r in acks] == ["COMMAND_ACK SET_MESSAGE_INTERVAL: ACCEPTED", "COMMAND_ACK REQUEST_MESSAGE: ACCEPTED"]
    assert all(r.levelno == logging.INFO for r in acks)


def test_an_unsupported_or_refused_ack_is_a_warning_and_never_a_crash(caplog):
    rig = rig_with(ack_result={511: 3, 512: 2})
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.run(6)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2 and "SET_MESSAGE_INTERVAL: UNSUPPORTED" in warnings[0] and "REQUEST_MESSAGE: DENIED" in warnings[1]
    assert rig.pub.last("fc.service")["state"] == "ok" and rig.pub.count("fc.status") > 0


def test_acks_for_other_commands_are_ignored(caplog):
    rig = rig_with()
    rig.run(2)
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.sim.queue.append(rig.sim.msg("COMMAND_ACK", command=400, result=4))      # somebody else's arm command
    rig.run(0.1)
    assert not [r for r in caplog.records if "COMMAND_ACK" in r.getMessage()]


# ---- who is the FC -------------------------------------------------------------------------------------------------------------------------


def test_heartbeats_of_other_systems_and_components_are_ignored_and_reported():
    rig = rig_with()
    rig.sim.sysid = 7                                                            # an FC with another vehicle id
    rig.run(3)
    status, service = rig.pub.last("fc.status"), rig.pub.last("fc.service")
    assert status["connected"] is False and "heard other sysid 7" in service["detail"]
    assert rig.pub.count("fc.attitude") == 0


def test_only_the_autopilot_component_is_trusted():
    rig = rig_with()
    rig.run(3)
    rig.sim.streams.clear()                                                      # from now on only what the test injects arrives
    rig.pub.clear()
    rig.sim.extra_heartbeats = [(1, 191, 18, 8), (1, 194, 18, 8), (255, 190, 6, 8)]     # our own and the other Pi clients' beats, a GCS
    rig.sim.queue.append(rig.sim.msg("ATTITUDE", roll=0.5, pitch=0.0, yaw=0.0, rollspeed=0.0, pitchspeed=0.0, yawspeed=0.0))
    rig.sim.queue[-1].compid = 100                                               # a gimbal on the same system
    rig.sim.queue.append(rig.sim.msg("ATTITUDE", roll=0.25, pitch=0.0, yaw=0.0, rollspeed=0.0, pitchspeed=0.0, yawspeed=0.0))
    rig.sim.queue[-1].sysid = 9                                                  # another vehicle
    rig.run(3)
    assert rig.pub.count("fc.attitude") == 0
    assert rig.pub.last("fc.status")["connected"] is True and "heard other" not in rig.pub.last("fc.service")["detail"]
    rig.sim.queue.append(rig.sim.msg("ATTITUDE", roll=0.25, pitch=0.0, yaw=0.0, rollspeed=0.0, pitchspeed=0.0, yawspeed=0.0))
    rig.run(0.2)
    assert rig.pub.count("fc.attitude") == 1                                     # the same message from the autopilot is accepted


# ---- link failures -------------------------------------------------------------------------------------------------------------------------


def test_a_link_error_degrades_the_service_and_the_link_is_reopened(caplog):
    rig = rig_with()
    rig.run(4)
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.conn.fail_recv = ConnectionRefusedError("[Errno 111] Connection refused")
    rig.pub.clear()
    rig.run(1)
    assert rig.pub.last("fc.status")["connected"] is False
    assert rig.pub.last("fc.service")["state"] == "degraded" and "Connection refused" in rig.pub.last("fc.service")["detail"]
    assert rig.conn.closed is True and len(rig.opened) == 1
    rig.run(3)                                                                   # reopened after RECONNECT_S, the FC answers again
    assert len(rig.opened) == 2 and rig.pub.last("fc.status")["connected"] is True and rig.pub.last("fc.service")["state"] == "ok"
    assert sum("receive failed" in r.getMessage() for r in caplog.records) == 1


def test_opening_the_link_can_fail_without_crashing(caplog):
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))

    def broken(_st):
        raise ImportError("No module named 'pymavlink'")

    rig.service._open_link = broken
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.run(10)
    assert rig.pub.last("fc.service")["state"] == "degraded" and "pymavlink" in rig.pub.last("fc.service")["detail"]
    assert sum("cannot open the MAVLink link" in r.getMessage() for r in caplog.records) == 1       # logged once, not every retry
    assert rig.pub.count("fc.status") > 10


def test_a_message_that_cannot_be_mapped_does_not_stop_the_service(caplog):
    rig = rig_with()
    rig.run(2)
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.sim.queue.append(rig.sim.msg("ATTITUDE", roll="not a number"))
    rig.run(1)
    assert rig.pub.last("fc.service")["state"] == "ok" and rig.pub.last("fc.attitude")["yaw"] == 0.0


def test_wait_time_is_bounded_so_commands_and_sigterm_are_answered_quickly():
    rig = rig_with()
    rig.run(2)
    assert 0.0 <= rig.service.wait_s() <= 0.05


# ---- settings are really used -----------------------------------------------------------------------------------------------------------------


def test_the_control_mode_from_its_file_and_the_limits_from_the_settings_are_reported(tmp_path):
    st = make_settings(FC_CONTROL_MODE_FILE=write_mode(tmp_path / "mode", "follower"), FC_MAX_SPEED_MPS="0.8", FC_MAX_CLIMB_MPS="0.2", FC_MAX_ALT_M="2", FC_MAX_YAW_RATE_DPS="30")
    rig = rig_with(st)
    rig.run(2)
    status = rig.pub.last("fc.status")
    assert status["control_mode"] == "follower"
    assert status["limits"] == {"max_speed_mps": 0.8, "max_climb_mps": 0.2, "max_alt_m": 2.0, "max_yaw_rate_dps": 30.0}


def test_the_heartbeat_timeout_is_a_setting():
    rig = rig_with(make_settings(FC_HEARTBEAT_TIMEOUT_S="1.5"))
    rig.run(4)
    rig.sim.alive = False
    rig.run(2.8)
    assert rig.pub.last("fc.status")["connected"] is False


def test_settings_rejects_a_bad_value():
    with pytest.raises(fc_settings.SettingsError):
        make_settings(FC_MAX_SPEED_MPS="fast")
