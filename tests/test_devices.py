"""swarm.devices against a fake /proc tree (no real device owners needed)."""

import os
import pathlib

import pytest

from swarm import devices

CHAR_DEVICE = "/dev/null"  # a character device that exists everywhere; stands in for /dev/ttyAMA0


def make_proc(root: pathlib.Path, pid: int, comm: str, cgroup: str, fds: dict[str, str]) -> None:
    proc = root / str(pid)
    (proc / "fd").mkdir(parents=True)
    (proc / "comm").write_text(comm + "\n")
    (proc / "cgroup").write_text(cgroup)
    for fd, target in fds.items():
        os.symlink(target, proc / "fd" / fd)


@pytest.fixture
def proc(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "proc"
    root.mkdir()
    return root


def test_unit_from_cgroup_service():
    assert devices.unit_from_cgroup("0::/system.slice/swarm-comm.service\n") == "swarm-comm.service"


def test_unit_from_cgroup_user_session_scope():
    text = "0::/user.slice/user-1000.slice/session-3.scope\n"
    assert devices.unit_from_cgroup(text) == "session-3.scope"


def test_unit_from_cgroup_innermost_unit_wins():
    text = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-foo.scope\n"
    assert devices.unit_from_cgroup(text) == "app-foo.scope"


def test_unit_from_cgroup_without_unit():
    assert devices.unit_from_cgroup("0::/\n") is None
    assert devices.unit_from_cgroup("") is None


def test_scan_finds_service_owner(proc):
    make_proc(proc, 812, "python", "0::/system.slice/swarm-comm.service\n", {"0": "/dev/zero", "3": CHAR_DEVICE})
    make_proc(proc, 900, "bash", "0::/user.slice/session-1.scope\n", {"0": "/dev/zero"})
    scan = devices.scan_device(CHAR_DEVICE, proc_root=str(proc))
    assert scan.exists
    assert [(o.pid, o.comm, o.unit) for o in scan.owners] == [(812, "python", "swarm-comm.service")]
    assert scan.owners[0].is_swarm_service
    assert scan.owners[0].label == "swarm-comm"


def test_scan_follows_symlink_alias(proc, tmp_path):
    alias = tmp_path / "serial0"
    os.symlink(CHAR_DEVICE, alias)
    make_proc(proc, 50, "sleep", "0::/user.slice/session-2.scope\n", {"3": CHAR_DEVICE})
    scan = devices.scan_device(str(alias), proc_root=str(proc))
    assert [o.pid for o in scan.owners] == [50]
    assert scan.resolved == os.path.realpath(CHAR_DEVICE)


def test_scan_ignores_non_dev_and_other_devices(proc):
    make_proc(proc, 7, "x", "0::/system.slice/a.service\n", {"1": "/dev/zero", "2": "/tmp"})
    assert devices.scan_device(CHAR_DEVICE, proc_root=str(proc)).owners == []


def test_scan_one_entry_per_process(proc):
    make_proc(proc, 7, "x", "0::/system.slice/a.service\n", {"3": CHAR_DEVICE, "4": CHAR_DEVICE})
    assert len(devices.scan_device(CHAR_DEVICE, proc_root=str(proc)).owners) == 1


def test_scan_skips_own_pid(proc):
    make_proc(proc, os.getpid(), "pytest", "0::/user.slice/session-1.scope\n", {"3": CHAR_DEVICE})
    assert devices.scan_device(CHAR_DEVICE, proc_root=str(proc)).owners == []


def test_scan_counts_uninspectable_processes(proc):
    make_proc(proc, 1, "systemd", "0::/init.scope\n", {})
    (proc / "1" / "fd").chmod(0o000)
    try:
        if os.access(proc / "1" / "fd", os.R_OK):
            pytest.skip("running as root: permissions are not enforced")
        scan = devices.scan_device(CHAR_DEVICE, proc_root=str(proc))
        assert scan.uninspectable == 1
        assert "other users' processes not inspected: 1" in devices.describe(scan)
    finally:
        (proc / "1" / "fd").chmod(0o700)


def test_absent_device(proc, tmp_path):
    scan = devices.scan_device(str(tmp_path / "nope"), proc_root=str(proc))
    assert not scan.exists
    assert devices.describe(scan).endswith("absent")
    assert devices.busy_message(scan) is None


def test_regular_file_is_never_owned(proc, tmp_path):
    regular = tmp_path / "file"
    regular.write_text("x")
    make_proc(proc, 7, "x", "0::/a.service\n", {"3": str(regular)})
    assert devices.scan_device(str(regular), proc_root=str(proc)).owners == []


def test_busy_message_names_swarm_service(proc):
    make_proc(proc, 812, "python", "0::/system.slice/swarm-comm.service\n", {"3": CHAR_DEVICE})
    scan = devices.scan_device(CHAR_DEVICE, proc_root=str(proc))
    assert devices.busy_message(scan) == f"swarm-comm owns {CHAR_DEVICE} (PID 812) - run `swarm-stop` first"


def test_busy_message_for_foreign_process(proc):
    make_proc(proc, 50, "minicom", "0::/user.slice/session-2.scope\n", {"3": CHAR_DEVICE})
    message = devices.busy_message(devices.scan_device(CHAR_DEVICE, proc_root=str(proc)))
    assert "PID 50" in message and "minicom" in message and "session-2.scope" in message
    assert "swarm-stop" not in message


def test_require_free_exits_with_message(proc, capsys):
    make_proc(proc, 812, "python", "0::/system.slice/swarm-comm.service\n", {"3": CHAR_DEVICE})
    with pytest.raises(SystemExit) as exc:
        devices.require_free(CHAR_DEVICE, proc_root=str(proc))
    assert exc.value.code == devices.EXIT_DEVICE_BUSY
    assert "swarm-comm owns" in capsys.readouterr().err


def test_require_free_passes_when_free(proc):
    devices.require_free(CHAR_DEVICE, proc_root=str(proc))


def test_detects_a_real_open_descriptor():
    """End to end against the real /proc: a child process holds /dev/null open."""
    import subprocess
    import sys

    child = subprocess.Popen([sys.executable, "-c", "import time; f = open('/dev/null'); time.sleep(30)"])
    try:
        import time

        for _ in range(50):
            scan = devices.scan_device(CHAR_DEVICE)
            if any(o.pid == child.pid for o in scan.owners):
                break
            time.sleep(0.1)
        assert any(o.pid == child.pid for o in scan.owners)
        assert "in use by" in devices.describe(scan)
    finally:
        child.kill()
        child.wait()
