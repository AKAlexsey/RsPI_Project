"""D6 (N5 phase 1): `tof.obstacles` -> OBSTACLE_DISTANCE. The conversion, the feed, the settings and the service on a simulated FC."""

import logging

import pytest
from fake_fc_stream import FakeClock, Rig, SimFC, make_settings, tof_payload

from swarm.fc import obstacles
from swarm.fc import settings as fc_settings
from swarm.fc.obstacles import UNKNOWN, ObstacleError, ObstacleFeed, distances_cm

OBSTACLE = "obstacle_distance_send"


def sector(yaw, width=60.0, min_m=1.0, valid=True):
    return {"sensor": 0, "yaw_deg": yaw, "width_deg": width, "min_m": min_m if valid else None, "valid": valid, "max_m": 3.5}


def payload(sectors, **fields):
    return {"v": 1, "ts_ms": 1_700_000_000_000, "sectors": sectors, "min_range_m": 0.1, "max_range_m": 3.5, "band_m": 0.1,
            "up_min_m": None, "down_min_m": None, **fields}


def bins(result, value):
    return {i for i, d in enumerate(result) if d == value}


# ---- the conversion ---------------------------------------------------------------------------------------------------------------


def test_drone1_four_sensors_give_exact_bin_sets_and_65535_in_the_gaps():
    result = distances_cm(payload([sector(0, min_m=0.8), sector(90, min_m=1.2), sector(180, min_m=2.0), sector(-90, min_m=0.5)]))
    assert len(result) == 72
    assert bins(result, 80) == {*range(66, 72), *range(0, 7)}                  # -30..30 degrees, inclusive
    assert bins(result, 120) == set(range(12, 25))                             # 60..120
    assert bins(result, 200) == set(range(30, 43))                             # 150..210
    assert bins(result, 50) == set(range(48, 61))                              # 240..300
    assert bins(result, UNKNOWN) == {*range(7, 12), *range(25, 30), *range(43, 48), *range(61, 66)}   # the 30 degree gaps


def test_the_edges_of_a_sector_are_inclusive():
    assert bins(distances_cm(payload([sector(0, width=10.0)])), 100) == {71, 0, 1}                # -5, 0, 5
    assert bins(distances_cm(payload([sector(0, width=9.9)])), 100) == {0}


def test_a_sector_across_the_180_degree_wrap():
    result = distances_cm(payload([sector(180, width=10.0, min_m=1.5), sector(-170, width=20.0, min_m=2.0)]))
    assert bins(result, 150) == {35, 36, 37}                                  # 175..185
    assert bins(result, 200) == {38, 39, 40}                                  # 180..200 minus the bins the nearer sector owns
    assert distances_cm(payload([sector(-180, width=10.0)])) == distances_cm(payload([sector(180, width=10.0)]))
    assert bins(distances_cm(payload([sector(350, width=20.0)])), 100) == {68, 69, 70, 71, 0}        # a yaw outside -180..180 still wraps


def test_where_sectors_overlap_the_smaller_distance_wins():
    result = distances_cm(payload([sector(0, min_m=2.0), sector(20, min_m=0.6), sector(-20, min_m=3.0)]))
    assert (result[4], result[0], result[68], result[64]) == (60, 60, 200, 300)       # 20, 0, -20 and -40 degrees
    assert distances_cm(payload([sector(-20, min_m=3.0), sector(20, min_m=0.6), sector(0, min_m=2.0)])) == result      # the order does not matter


def test_an_obstacle_nearer_than_min_range_is_sent_as_min_distance_and_a_far_one_as_max_distance():
    result = distances_cm(payload([sector(0, min_m=0.03), sector(180, min_m=9.0)]))
    assert result[0] == 10 and result[36] == 350
    assert distances_cm(payload([sector(0, min_m=0.0)]))[0] == 10


def test_a_zero_min_range_never_produces_a_zero_bin():
    result = distances_cm(payload([sector(0, min_m=0.0)], min_range_m=0.0))
    assert result[0] == 1 and 0 not in result                                 # ArduPilot drops a bin of 0


def test_centimetres_are_rounded_half_up_without_float_noise():
    assert distances_cm(payload([sector(0, min_m=0.29)]))[0] == 29
    assert distances_cm(payload([sector(0, min_m=0.1234)]))[0] == 12 and distances_cm(payload([sector(0, min_m=1.2351)]))[0] == 124


def test_an_invalid_sector_is_unknown_even_with_a_number_in_it():
    result = distances_cm(payload([{**sector(0, min_m=1.0), "valid": False}, sector(90, valid=False)]))
    assert result == [UNKNOWN] * 72


def test_one_sector_only_and_no_sectors():
    assert bins(distances_cm(payload([sector(90, min_m=0.7)])), 70) == set(range(12, 25))
    assert distances_cm(payload([])) == [UNKNOWN] * 72


def test_a_sector_as_wide_as_the_circle_covers_every_bin():
    assert distances_cm(payload([sector(33, width=360.0, min_m=1.0)])) == [100] * 72


def test_frame_carries_the_range_in_cm_and_the_timestamp_in_microseconds():
    frame = obstacles.convert(payload([sector(0)], min_range_m=0.12, max_range_m=3.5))
    assert (frame.min_cm, frame.max_cm, frame.time_usec) == (12, 350, 1_700_000_000_000_000)
    assert len(frame.distances) == 72


GOOD = payload([sector(0)])


def bad(**changes):
    return {**GOOD, **changes}


def without(key):
    return {k: v for k, v in GOOD.items() if k != key}


@pytest.mark.parametrize("broken", [
    None, [], "text", 7,
    bad(v=2), bad(v=None), bad(v="1"), without("v"),
    bad(ts_ms=None), bad(ts_ms=True), bad(ts_ms=1.5), bad(ts_ms=-1), without("ts_ms"),
    bad(sectors=None), bad(sectors="x"), without("sectors"), bad(sectors=[None]), bad(sectors=["x"]),
    bad(min_range_m=None), bad(max_range_m=None), without("min_range_m"), bad(min_range_m="0.1"), bad(min_range_m=True),
    bad(min_range_m=float("nan")), bad(max_range_m=float("inf")),
    bad(min_range_m=3.5), bad(min_range_m=4.0), bad(min_range_m=-0.1), bad(max_range_m=700.0),
    bad(sectors=[{**sector(0), "valid": 1}]), bad(sectors=[{**sector(0), "valid": None}]), bad(sectors=[{"yaw_deg": 0, "width_deg": 60}]),
    bad(sectors=[{**sector(0), "yaw_deg": "0"}]), bad(sectors=[{**sector(0), "yaw_deg": None}]), bad(sectors=[{**sector(0), "width_deg": 0}]),
    bad(sectors=[{**sector(0), "width_deg": -5.0}]), bad(sectors=[{**sector(0), "min_m": None}]), bad(sectors=[{**sector(0), "min_m": -1.0}]),
    bad(sectors=[{**sector(0), "min_m": float("nan")}]), bad(sectors=[sector(0), {**sector(90), "min_m": "near"}]),
])
def test_a_malformed_payload_is_rejected(broken):
    with pytest.raises(ObstacleError):
        distances_cm(broken)


# ---- the feed -----------------------------------------------------------------------------------------------------------------------


def test_the_feed_is_fresh_for_stale_s_after_receipt_and_not_before_the_first_payload():
    clock = FakeClock()
    feed = ObstacleFeed(0.5, 10.0, clock)
    assert not feed.fresh(clock.t) and feed.frame is None
    feed.offer(GOOD)
    assert feed.fresh(clock.t) and feed.fresh(clock.t + 0.5) and not feed.fresh(clock.t + 0.51)
    feed.offer(GOOD, now=clock.t + 10.0)                                        # a new payload restarts the clock
    assert feed.fresh(clock.t + 10.4) and not feed.fresh(clock.t + 10.6)


def test_a_malformed_payload_does_not_replace_the_last_good_one_or_refresh_it():
    clock = FakeClock()
    feed = ObstacleFeed(0.5, 10.0, clock)
    feed.offer(GOOD, now=100.0)
    with pytest.raises(ObstacleError):
        feed.offer({"v": 9}, now=100.3)
    assert feed.fresh(100.4) and not feed.fresh(100.6) and feed.frame == obstacles.convert(GOOD)


def test_the_schedule_is_a_fixed_grid_so_loop_jitter_does_not_change_the_rate():
    feed = ObstacleFeed(0.5, 10.0, FakeClock())
    times = [5000.0 + 0.01 * n for n in range(1, 301)]                          # a 10 ms loop for 3 s
    assert sum(1 for t in times if feed.due(t)) == 30
    jittery = ObstacleFeed(0.5, 10.0, FakeClock())
    assert sum(1 for n in range(1, 61) if jittery.due(n * 0.05 + (0.012 if n % 3 else 0.0))) == pytest.approx(30, abs=1)
    late = ObstacleFeed(0.5, 10.0, FakeClock())
    assert late.due(10.0) and not late.due(10.05) and late.due(20.0) and not late.due(20.05)    # after a long gap: one now, no burst
    assert late.next_due() == pytest.approx(20.1)


# ---- the settings -------------------------------------------------------------------------------------------------------------------


def test_the_defaults():
    st = make_settings()
    assert (st.obstacles_enabled, st.obstacle_rate_hz, st.obstacle_stale_s) == (True, 10.0, 0.5)


@pytest.mark.parametrize("name,attr,low,high", [("FC_OBSTACLE_RATE_HZ", "obstacle_rate_hz", 1.0, 20.0), ("FC_OBSTACLE_STALE_S", "obstacle_stale_s", 0.1, 2.0)])
def test_the_obstacle_knobs_accept_their_bounds_and_reject_everything_else(name, attr, low, high):
    for value in (low, high, (low + high) / 2):
        assert getattr(make_settings(**{name: str(value)}), attr) == value
    for value in (low - 0.01, high + 0.01, "0", "-1", "nan", "inf", "fast", "true"):
        with pytest.raises(fc_settings.SettingsError, match=name):
            make_settings(**{name: str(value)})


@pytest.mark.parametrize("text,expected", [("true", True), ("True", True), ("1", True), ("false", False), ("False", False), ("0", False), ("off", False)])
def test_the_switch_is_a_real_boolean(text, expected):
    assert make_settings(FC_OBSTACLES_ENABLED=text).obstacles_enabled is expected


@pytest.mark.parametrize("text", ["maybe", "2", "nan"])
def test_a_bad_switch_value_is_rejected_with_the_variable_name(text):
    with pytest.raises(fc_settings.SettingsError, match="FC_OBSTACLES_ENABLED"):
        make_settings(FC_OBSTACLES_ENABLED=text)


# ---- the service on a simulated FC ---------------------------------------------------------------------------------------------------


def sent_obstacles(rig):
    return [args for name, args in rig.sent() if name == OBSTACLE]


def obstacle_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("obstacles:")]


def feed_for(rig, seconds, payload_fn=None):
    """A tof.obstacles message every 0.1 s (swarm-tof's 10 Hz) for `seconds`."""
    for _ in range(round(seconds / 0.1)):
        rig.tof.push((payload_fn or tof_payload)(rig.clock))
        rig.run(0.1)


@pytest.fixture
def rig():
    clock = FakeClock()
    return Rig(clock, SimFC(clock))


def test_fresh_data_is_sent_at_10_hz_with_the_expected_bins_and_pymavlinks_keyword_names(rig):
    rig.run(1)                                                                  # connect
    before = len(sent_obstacles(rig))
    feed_for(rig, 3)
    assert len(sent_obstacles(rig)) - before == pytest.approx(30, abs=1)
    expected = distances_cm(tof_payload(rig.clock))
    name, kwargs = [item for item in rig.conn.kwargs if item[0] == OBSTACLE][-1]
    assert kwargs == {"time_usec": kwargs["time_usec"], "sensor_type": 0, "distances": expected, "increment": 5, "min_distance": 10,
                      "max_distance": 350, "increment_f": 5.0, "angle_offset": 0.0, "frame": 12}
    assert kwargs["time_usec"] % 1000 == 0 and kwargs["time_usec"] > 0
    assert bins(expected, 80) == {*range(66, 72), *range(0, 7)} and bins(expected, 120) == set(range(12, 25))
    assert rig.service.sent["OBSTACLE_DISTANCE"] == len(sent_obstacles(rig))
    assert rig.pub.last("fc.service")["sent"]["OBSTACLE_DISTANCE"] <= rig.service.sent["OBSTACLE_DISTANCE"]


def test_nothing_is_sent_before_the_first_payload(rig):
    rig.run(3)
    assert sent_obstacles(rig) == [] and rig.service.sent["OBSTACLE_DISTANCE"] == 0


def test_sending_stops_when_the_data_ages_past_the_stale_time_and_resumes_with_new_data(rig, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.run(1)
    feed_for(rig, 1)
    rig.run(0.5)                                                                # the last payload is 0.5 s old: still fresh
    during = len(sent_obstacles(rig))
    rig.run(0.2)                                                                # now stale: at most one more period of sends
    stopped = len(sent_obstacles(rig))
    assert stopped - during <= 1
    rig.run(2)
    assert len(sent_obstacles(rig)) == stopped                                  # silence, not all-unknown
    feed_for(rig, 1)
    assert len(sent_obstacles(rig)) > stopped + 8
    assert obstacle_lines(caplog) == ["obstacles: sending to the FC", "obstacles: stopped (no fresh tof.obstacles)", "obstacles: sending to the FC"]


def test_nothing_is_sent_while_the_fc_is_not_connected_and_it_resumes_after_it_connects_again(rig, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.sim.alive = False
    feed_for(rig, 2)
    assert sent_obstacles(rig) == [] and obstacle_lines(caplog) == []
    rig.sim.alive = True
    rig.sim.next_beat = rig.clock.t
    feed_for(rig, 2)
    assert len(sent_obstacles(rig)) >= 15
    rig.sim.alive = False                                                       # the FC goes silent: connected = false after 3 s
    feed_for(rig, 4)
    count = len(sent_obstacles(rig))
    feed_for(rig, 2)
    assert len(sent_obstacles(rig)) == count
    rig.sim.alive = True
    rig.sim.next_beat = rig.clock.t
    feed_for(rig, 2)
    assert len(sent_obstacles(rig)) > count + 10
    assert obstacle_lines(caplog) == ["obstacles: sending to the FC", "obstacles: stopped (FC not connected)", "obstacles: sending to the FC"]


def test_disabled_creates_no_subscriber_and_never_sends(caplog):
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock), make_settings(FC_OBSTACLES_ENABLED="false"))
    feed_for(rig, 3)
    assert rig.tof_created == 0 and rig.tof.reads == 0 and sent_obstacles(rig) == []
    assert rig.service.sent["OBSTACLE_DISTANCE"] == 0
    rig.service.close()


def test_the_real_subscriber_is_created_at_start_on_the_tof_bus_and_closed_at_the_end(monkeypatch):
    made = []

    class Sub:
        def __init__(self, name, topics):
            made.append((name, list(topics)))
            self.closed = False

        def recv(self, timeout_ms=None):
            return None

        def close(self):
            self.closed = True

    from swarm import bus
    from swarm.fc.service import FcService

    monkeypatch.setattr(bus, "Subscriber", Sub)
    service = FcService(make_settings(), lambda topic, body: None)
    assert made == [("tof", ["tof.obstacles"])]
    sub = service._obstacle_sub
    service.close()
    assert sub.closed and service._obstacle_sub is None
    service.close()                                                             # closing twice is harmless


def test_a_failing_close_does_not_raise():
    clock = FakeClock()
    rig = Rig(clock, SimFC(clock))

    def boom():
        raise OSError("closed")

    rig.tof.close = boom
    rig.service.close()


def test_sent_in_stabilize_disarmed_and_in_guided_armed_with_a_lease_and_the_setpoint_stream_keeps_its_rate():
    def run(with_obstacles):
        clock = FakeClock()
        rig = Rig(clock, SimFC(clock))
        rig.sim.custom_mode, rig.sim.armed, rig.sim.system_status = 0, False, 3          # STABILIZE, disarmed
        rig.run(1)
        for _ in range(20):
            if with_obstacles:
                rig.tof.push(tof_payload(clock))
            rig.run(0.1)
        disarmed = len(sent_obstacles(rig))
        rig.sim.custom_mode, rig.sim.armed, rig.sim.system_status = 4, True, 4           # GUIDED, armed, lease held, flying
        rig.sim.give_position(0.5)
        rig.sim.next_beat = clock.t
        rig.run(1)
        token = rig.service.lease.acquire("t", 2.0)["lease"]
        start = len(rig.sim.setpoints)
        for _ in range(15):
            rig.service.stream.set_velocity({"forward": 0.2, "right": 0.0, "up": 0.0, "yaw_rate": 0.0}, clock.t)
            if with_obstacles:
                rig.tof.push(tof_payload(clock))
            rig.run(0.1)
            assert rig.service.wait_s() <= 0.05
        rig.service.lease.release(token)
        return disarmed, len(sent_obstacles(rig)) - disarmed, len(rig.sim.setpoints) - start

    disarmed, armed, setpoints_with = run(True)
    assert disarmed >= 18 and armed >= 13
    _, none, setpoints_without = run(False)
    assert none == 0 and setpoints_with == setpoints_without and setpoints_with >= 12      # the stream is not slowed down


def test_a_burst_of_queued_payloads_uses_only_the_newest_and_never_blocks(rig):
    rig.run(1)
    for number in range(20):
        rig.tof.push(tof_payload(rig.clock, [sector(0, min_m=0.5 + number / 100.0)]))
    rig.tof.push({"v": 7})                                                      # an unusable newest one does not replace the good one
    reads_before = rig.tof.reads
    rig.run(0.05)
    assert rig.tof.reads - reads_before <= 22 + 5 and not rig.tof.queue
    _, kwargs = [item for item in rig.conn.kwargs if item[0] == OBSTACLE][-1]
    assert kwargs["distances"][0] == 69                                         # 0.5 + 19 / 100: the newest valid payload
    assert len(sent_obstacles(rig)) >= 1


def test_a_burst_larger_than_the_per_step_limit_is_finished_in_the_next_steps(rig):
    rig.run(1)
    for number in range(450):
        rig.tof.push(tof_payload(rig.clock, [sector(0, min_m=1.0 + number / 1000.0)]))
    rig.run(0.25)
    assert not rig.tof.queue
    assert [item for item in rig.conn.kwargs if item[0] == OBSTACLE][-1][1]["distances"][0] == 145


def test_other_topics_on_the_subscriber_are_ignored(rig):
    rig.run(1)
    rig.tof.push(tof_payload(rig.clock), topic="tof.health")
    rig.run(1)
    assert sent_obstacles(rig) == []


def test_malformed_payloads_are_not_used_and_logged_once_and_never_raise(rig, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.run(1)
    for _ in range(50):
        rig.tof.push({"v": 1, "sectors": "x"})
        rig.run(0.1)
    assert sent_obstacles(rig) == []
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "tof.obstacles not used" in r.getMessage()]
    assert len(warnings) == 1


def test_a_failing_subscriber_is_logged_once_and_the_loop_goes_on(rig, caplog):
    caplog.set_level(logging.INFO, logger="test.fc")
    rig.tof.fail = ValueError("bad frame")
    rig.run(10)
    assert len([r for r in caplog.records if "cannot read tof.obstacles" in r.getMessage()]) == 1
    rig.tof.fail = None
    feed_for(rig, 1)
    assert sent_obstacles(rig)


def test_a_send_failure_is_a_link_failure_not_a_crash(rig):
    rig.run(1)

    def broken(**kwargs):
        raise OSError("socket closed")

    rig.service.link.conn.mav.obstacle_distance_send = broken       # type: ignore[method-assign]
    rig.tof.push(tof_payload(rig.clock))
    rig.run(0.2)
    assert rig.service.link is None or rig.service.health()[0] == "degraded"
    feed_for(rig, 4)                                                            # reconnects and goes on
    assert rig.service.connected


def test_obstacles_do_not_change_the_other_topics_or_the_status(rig):
    rig.run(1)
    feed_for(rig, 5)
    assert rig.pub.last("fc.status")["connected"] is True and rig.pub.count("fc.service") >= 5
