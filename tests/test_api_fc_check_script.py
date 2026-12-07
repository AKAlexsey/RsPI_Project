"""app/scripts/api_fc_check.py against the fake fc service (and with nothing running)."""

import importlib.util
import pathlib
import re

from fake_services import FakeFc, run_dir  # noqa: F401

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "scripts"


def load():
    spec = importlib.util.spec_from_file_location("api_fc_check", SCRIPTS / "api_fc_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_prints_mode_armed_guided_yaw_and_ages(run_dir, capsys):
    with FakeFc() as fc:
        fc.publish_all()
        assert load().main(["--wait-s", "1"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    out = lines[0]
    assert len(lines) == 2 and re.fullmatch(r"last event: \[info\] EKF3 IMU0 is using GPS \[snapshot\] \(age_s=\d+\.\d\)", lines[1]), lines
    assert re.fullmatch(
        r"mode=\S+ armed=(True|False) guided=(True|False) connected=True yaw=-?\d+\.\d deg \| status age_s=\d+\.\d\d stale=False \| attitude age_s=\d+\.\d\d stale=False",
        out,
    ), out


def test_nothing_running_exits_2_with_a_hint(run_dir, capsys):
    assert load().main(["--wait-s", "0.1"]) == 2
    assert "is swarm-fc running" in capsys.readouterr().out
