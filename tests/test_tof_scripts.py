"""app/scripts/tof_config.py and tof_watch.py (no hardware, no bus)."""

import importlib.util
import pathlib

import yaml

from tof_fakes import cfg_dict

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tof_config_script_prints_a_valid_file_and_exits_0(tmp_path, capsys):
    path = tmp_path / "tof.yaml"
    path.write_text(yaml.safe_dump(cfg_dict()))
    assert load("tof_config").main(["--file", str(path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("valid:") and "6 sensors, 5 enabled" in out and "NO" in out  # the disabled one is marked


def test_tof_config_script_lists_every_problem_and_exits_1(tmp_path, capsys):
    data = cfg_dict()
    data["sensors"][0]["res"] = 5
    data["sensors"][1]["typo_key"] = 1
    path = tmp_path / "tof.yaml"
    path.write_text(yaml.safe_dump(data))
    assert load("tof_config").main(["--file", str(path)]) == 1
    err = capsys.readouterr().err
    assert "INVALID" in err and "res" in err and "typo_key" in err


def test_tof_config_script_reports_a_missing_file(tmp_path, capsys):
    assert load("tof_config").main(["--file", str(tmp_path / "nope.yaml")]) == 1
    assert "does not exist" in capsys.readouterr().err


def test_tof_watch_renders_service_sectors_up_and_health():
    watch = load("tof_watch")
    now = 10_000
    latest = {
        "tof.service": {"ts_ms": now - 200, "state": "degraded", "detail": "bottom missing"},
        "tof.obstacles": {
            "ts_ms": now - 100, "band_m": 0.5, "up_min_m": 1.234, "down_min_m": None,
            "sectors": [
                {"sensor": 0, "yaw_deg": 0, "width_deg": 60, "min_m": 0.25, "valid": True},
                {"sensor": 1, "yaw_deg": 90, "width_deg": 60, "min_m": None, "valid": False},
            ],
        },
        "tof.health": {
            "ts_ms": now - 300, "loop_ms_avg": 3.2, "loop_ms_max": 40.0,
            "sensors": [
                {"sensor": 0, "channel": 0, "name": "front", "state": "ok", "rate_hz": 14.9, "res": 4, "hz": 15},
                {"sensor": 1, "channel": 1, "name": "right", "state": "missing", "rate_hz": 0.0, "res": 4, "hz": 15, "detail": "no ACK"},
            ],
        },
    }  # fmt: skip
    text = watch.render(latest, now_ms=now)
    assert "degraded" in text and "bottom missing" in text
    assert "up_min_m 1.234" in text and "down_min_m --" in text
    assert "sector front" in text and "0.250" in text
    assert "sector right" in text and "--" in text
    assert "sensor right" in text and "missing" in text and "no ACK" in text
    assert "14.9 Hz of 15 (4x4)" in text and "loop 3.2 ms avg" in text


def test_tof_watch_renders_before_any_topic_arrived():
    text = load("tof_watch").render({}, now_ms=1)
    assert "tof.service ?" in text and "(none yet)" in text


def test_tof_watch_exits_2_when_nothing_is_published(tmp_path, monkeypatch, capsys):
    from swarm import bus

    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path))
    watch = load("tof_watch")
    monkeypatch.setattr(watch, "FIRST_DATA_WAIT_S", 0.3)
    assert watch.main(["--once", "--interval", "0.1"]) == 2
    assert "is swarm-tof running" in capsys.readouterr().err


def test_tof_watch_grid_shows_raw_and_scene_order():
    watch = load("tof_watch")
    frame = {"name": "front", "res": 4, "distance_mm": list(range(100, 116)), "status": [5] * 15 + [255]}
    text = watch.render_grid(frame)
    lines = text.splitlines()
    assert lines[0].startswith("grid of front") and "raw buffer order" in text and "scene order" in text
    assert "  115x" in text or " 115x" in text  # the invalid zone is marked
    assert lines[2].split()[:4] == ["100", "101", "102", "103"]  # raw row 0 as delivered
    assert watch.render_grid(None).startswith("grid: no tof.frame")
