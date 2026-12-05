"""swarm.tof.geometry: zone directions, body-frame points, sectors (contract §5.1)."""

import math

import pytest

from swarm.tof import geometry as geo


@pytest.fixture(autouse=True)
def pinned_conventions(monkeypatch):
    """The tests pin the conventions they rely on; test_conventions_have_the_documented_values guards the module values."""
    monkeypatch.setattr(geo, "ZONE_COLUMNS_MIRRORED", True)
    monkeypatch.setattr(geo, "ZONE_ROWS_FLIPPED", False)
    monkeypatch.setattr(geo, "DISTANCE_IS_RADIAL", False)
    geo.model_for.cache_clear()


def model(yaw=0.0, pitch=0.0, roll=0.0, pos=(0.0, 0.0, 0.0), res=4, fov=(60.0, 60.0)):
    return geo.ZoneModel(pos, yaw, pitch, roll, res, fov)


def centre_zones(res):
    """Raw indexes of the 2x2 (or 4x4) zones around the grid centre."""
    lo, hi = res // 2 - 1, res // 2
    return [r * res + c for r in (lo, hi) for c in (lo, hi)]


def mean(vectors):
    return tuple(sum(v[i] for v in vectors) / len(vectors) for i in range(3))


def centre_direction(m, res=4):
    return mean([m.scales[i] for i in centre_zones(res)])


def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


@pytest.mark.parametrize("res", [4, 8])
@pytest.mark.parametrize(
    ("yaw", "pitch", "expected"),
    [(0, 0, (1, 0, 0)), (90, 0, (0, 1, 0)), (180, 0, (-1, 0, 0)), (-90, 0, (0, -1, 0)), (0, 90, (0, 0, 1)), (0, -90, (0, 0, -1))],
)
def test_centre_zones_point_along_the_sensor_axis(res, yaw, pitch, expected):
    assert close(centre_direction(model(yaw, pitch, res=res), res), expected)


def test_axes_are_orthonormal_for_any_pose():
    for yaw in (-170, -45, 0, 33, 120):
        for pitch in (-80, -10, 0, 25, 89):
            for roll in (-90, 0, 17, 90, 200):
                a, r, u = geo.sensor_axes(yaw, pitch, roll)
                dot = lambda x, y: sum(p * q for p, q in zip(x, y))  # noqa: E731
                assert close((dot(a, a), dot(r, r), dot(u, u)), (1, 1, 1))
                assert close((dot(a, r), dot(a, u), dot(r, u)), (0, 0, 0))


def test_grid_orientation_scene_top_is_up_and_scene_left_is_the_sensors_left():
    m = model()  # front sensor: right = +y (body right), up = +z
    top_left = geo.scene_row_col(0, 4)  # raw index 0 -> (row 0, col 3 mirrored)
    assert top_left == (0, 3)
    raw = {geo.scene_row_col(i, 4): i for i in range(16)}
    scene_top_left, scene_bottom_right = raw[(0, 0)], raw[(3, 3)]
    assert m.scales[scene_top_left][1] < 0 < m.scales[scene_top_left][2]  # left and up
    assert m.scales[scene_bottom_right][1] > 0 > m.scales[scene_bottom_right][2]  # right and down


def test_raw_buffer_order_follows_the_documented_mirroring(monkeypatch):
    # raw col 0 is the scene's right-most column when mirrored ...
    assert model().scales[0][1] > 0
    # ... and the left-most one when the convention is switched off
    monkeypatch.setattr(geo, "ZONE_COLUMNS_MIRRORED", False)
    assert model().scales[0][1] < 0
    monkeypatch.setattr(geo, "ZONE_ROWS_FLIPPED", True)
    assert model().scales[0][2] < 0  # raw row 0 is then the bottom row


def test_roll_90_rotates_the_grid_clockwise_seen_from_behind():
    flat = model(roll=0)
    rolled = model(roll=90)
    raw = {geo.scene_row_col(i, 4): i for i in range(16)}
    top_row_zone = raw[(0, 1)]
    assert flat.scales[top_row_zone][2] > 0 and abs(flat.scales[top_row_zone][1]) < 0.5
    up_before = flat.scales[top_row_zone][2]
    assert rolled.scales[top_row_zone][1] == pytest.approx(up_before)  # the top of the grid now points to the right
    assert abs(rolled.scales[top_row_zone][2]) < 0.2
    # the sensor axis does not move
    assert close(centre_direction(rolled), (1, 0, 0))


def test_roll_180_flips_the_grid():
    flat, flipped = model(roll=0), model(roll=180)
    for i in range(16):  # forward stays, right and up change sign
        assert close(flipped.scales[i], (flat.scales[i][0], -flat.scales[i][1], -flat.scales[i][2]))


def test_perpendicular_distance_puts_every_zone_on_the_plane_in_front_of_the_sensor(monkeypatch):
    m = model(res=8, fov=(61, 61))
    for i in range(64):
        assert m.point(i, 2.0)[0] == pytest.approx(2.0)  # forward component = measured distance for all zones


def test_radial_distance_puts_every_zone_on_the_sphere_around_the_sensor(monkeypatch):
    monkeypatch.setattr(geo, "DISTANCE_IS_RADIAL", True)
    m = model(res=8, fov=(61, 61), pos=(0.1, 0.0, 0.0))
    for i in range(64):
        p = m.point(i, 2.0)
        assert math.dist(p, (0.1, 0.0, 0.0)) == pytest.approx(2.0)


def test_corner_zone_angles_match_the_field_of_view():
    m = model(res=4, fov=(60, 60))
    raw = {geo.scene_row_col(i, 4): i for i in range(16)}
    corner = m.scales[raw[(0, 3)]]  # top right: tan(az) = 0.75 * tan(30 deg)
    assert corner[1] / corner[0] == pytest.approx(0.75 * math.tan(math.radians(30)))
    assert corner[2] / corner[0] == pytest.approx(0.75 * math.tan(math.radians(30)))


def test_position_offsets_add_up():
    base = model().point(5, 1.5)
    moved = model(pos=(0.1, -0.2, 0.3)).point(5, 1.5)
    assert close(moved, (base[0] + 0.1, base[1] - 0.2, base[2] + 0.3))


def test_side_sensor_points_are_in_front_of_its_own_axis():
    p = model(yaw=90, pos=(0.0, 0.05, 0.0)).point(centre_zones(4)[0], 1.0)
    assert p[1] == pytest.approx(1.05) and abs(p[0]) < 0.3


def test_points_keep_only_valid_zones_inside_the_range():
    m = model(res=4)
    dist = [1000] * 16
    status = [5] * 16
    status[0], status[1], status[2], status[3] = 255, 13, 6, 9  # no target, suspect, valid(6), valid(9)
    assert len(m.points(dist, status, 0.02, 4.0)) == 14
    dist[4], dist[5] = 5, 4001  # below min range, above max range
    assert len(m.points(dist, status, 0.02, 4.0)) == 12


@pytest.mark.parametrize(("status", "ok"), [(5, True), (6, True), (9, True), (0, False), (1, False), (10, False), (13, False), (255, False)])
def test_valid_statuses(status, ok):
    assert geo.valid_zone(status, 1000, 0.02, 4.0) is ok


def test_valid_zone_range_edges():
    assert geo.valid_zone(5, 20, 0.02, 4.0) and geo.valid_zone(5, 4000, 0.02, 4.0)
    assert not geo.valid_zone(5, 19, 0.02, 4.0) and not geo.valid_zone(5, 4001, 0.02, 4.0)


def test_horizontal_and_vertical_classification():
    assert geo.is_horizontal(0) and geo.is_horizontal(45) and geo.is_horizontal(-45)
    assert not geo.is_horizontal(45.1) and not geo.is_horizontal(-90)
    assert [geo.vertical_kind(p) for p in (0, 45, 46, 90, -46, -90)] == [None, None, "up", "up", "down", "down"]


def test_sector_min_uses_the_horizontal_distance_and_the_height_band():
    points = [(1.0, 0.0, 0.0), (0.6, 0.8, 0.1), (0.3, 0.0, 0.9), (0.2, 0.0, -0.6), (2.0, 0.0, 0.5)]
    # (0.6, 0.8) is 1.0 m away horizontally; (0.3, 0, 0.9) and (0.2, 0, -0.6) are outside the +-0.5 m band
    assert geo.sector_min_m(points, 0.5) == pytest.approx(1.0)
    assert geo.sector_min_m(points, 1.0) == pytest.approx(0.2)
    assert geo.sector_min_m([(1.0, 0.0, 2.0)], 0.5) is None
    assert geo.sector_min_m([], 0.5) is None


def test_vertical_min():
    assert geo.vertical_min_m([(0, 0, 1.2), (0.1, 0, 0.8), (0, 0, -0.4)], "up") == pytest.approx(0.8)
    assert geo.vertical_min_m([(0, 0, -1.2), (0.1, 0, -0.8), (0, 0, 0.4)], "down") == pytest.approx(0.8)
    assert geo.vertical_min_m([(0, 0, -1.0)], "up") is None
    assert geo.vertical_min_m([], "down") is None


def test_horizontal_width_follows_the_roll():
    assert geo.horizontal_width_deg(0, (45, 60)) == 45
    assert geo.horizontal_width_deg(180, (45, 60)) == 45
    assert geo.horizontal_width_deg(90, (45, 60)) == 60
    assert geo.horizontal_width_deg(-90, (45, 60)) == 60


def test_frame_points_builds_the_same_points_from_a_frame_payload():
    frame = {
        "res": 4, "distance_mm": [1000] * 16, "status": [5] * 16, "fov_deg": [60, 60], "max_range_m": 4.0, "min_range_m": 0.02,
        "pose": {"pos_m": [0.05, 0.0, 0.0], "yaw_deg": 90, "pitch_deg": 0, "roll_deg": 0},
    }  # fmt: skip
    pts = geo.frame_points(frame)
    expected = model(yaw=90, pos=(0.05, 0.0, 0.0)).points([1000] * 16, [5] * 16, 0.02, 4.0)
    assert len(pts) == 16 and all(close(a, b) for a, b in zip(pts, expected))
    assert all(p[1] > 0.9 for p in pts)  # a right-hand sensor sees things to the right


def test_conventions_have_the_documented_values(monkeypatch):
    monkeypatch.undo()
    assert geo.ZONE_COLUMNS_MIRRORED is True and geo.ZONE_ROWS_FLIPPED is False
    assert isinstance(geo.DISTANCE_IS_RADIAL, bool)
    assert geo.DISTANCE_NOTE and geo.ZONE_ORDER_NOTE
