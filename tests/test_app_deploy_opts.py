"""roles/app_deploy (track E: E1): directory mtimes are never synced, so a __pycache__/ created on the drone doesn't make
the next deploy `changed` (and restart swarm.target).

The options come from the role's own defaults; the behaviour is proven with the real rsync (the engine behind
ansible.posix.synchronize) on two local trees.
"""

import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
ROLE = ROOT / "roles" / "app_deploy"


def defaults() -> dict:
    return yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())


def sync_task() -> dict:
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    return next(t for t in tasks if "ansible.posix.synchronize" in t)["ansible.posix.synchronize"]


def test_omit_dir_times_is_in_the_rsync_opts():
    opts = defaults()["app_deploy_rsync_opts"]
    assert "--omit-dir-times" in opts
    assert "--chmod=D0755" in opts  # the earlier fix stays


def test_sync_task_still_preserves_file_times_and_uses_the_opts():
    task = sync_task()
    assert task["times"] is True  # files keep their mtimes: that is the change detection
    assert "app_deploy_rsync_opts" in task["rsync_opts"]


@pytest.mark.skipif(shutil.which("rsync") is None, reason="rsync is not installed")
@pytest.mark.parametrize(("omit", "expect_dir_change"), [(False, True), (True, False)])
def test_a_new_pycache_dir_does_not_make_the_next_sync_changed(tmp_path, omit, expect_dir_change):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "swarm" / "comm").mkdir(parents=True)
    (src / "swarm" / "comm" / "service.py").write_text("x = 1\n")
    for path in (src / "swarm" / "comm", src / "swarm", src):  # rsync compares whole seconds: keep the source trees old
        os.utime(path, (1_700_000_000, 1_700_000_000))
    opts = ["--recursive", "--links", "--perms", "--times", "--delete", "--exclude=__pycache__/", "--exclude=*.pyc"]
    opts += [o for o in defaults()["app_deploy_rsync_opts"] if omit or o != "--omit-dir-times"]
    run = lambda *extra: subprocess.run(["rsync", *opts, *extra, f"{src}/", f"{dst}/"], check=True, capture_output=True, text=True).stdout  # noqa: E731
    run()
    run()  # the first sync sets the dir mtimes; from here on a sync with nothing new must be silent
    assert run("--itemize-changes") == ""
    # what the first start of swarm-comm does on the drone
    (dst / "swarm" / "comm" / "__pycache__").mkdir()
    (dst / "swarm" / "comm" / "__pycache__" / "service.cpython-311.pyc").write_bytes(b"\0")
    changes = run("--itemize-changes").splitlines()
    assert bool(changes) is expect_dir_change, changes
    if expect_dir_change:
        assert any(line.startswith(".d..t") and line.endswith("swarm/comm/") for line in changes)
