"""app/scripts/fc_bus_rates.py: the rate table of the fc.* topics (read-only subscriber)."""

import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest

from swarm import bus

SCRIPT = Path(__file__).resolve().parent.parent / "app" / "scripts" / "fc_bus_rates.py"


@pytest.fixture(autouse=True)
def run_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(bus.RUN_DIR_ENV, str(tmp_path))


@pytest.fixture
def rates():
    spec = importlib.util.spec_from_file_location("fc_bus_rates", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_summary_counts_rates_and_the_longest_gap(rates):
    stats = rates.RateStats()
    for i in range(11):
        stats.add("fc.attitude", i * 0.1, {"yaw": i})
    for t in (0.0, 1.0, 4.0):
        stats.add("fc.battery", t)
    rows = {r["topic"]: r for r in stats.summary(10.0)}
    assert rows["fc.attitude"] == {"topic": "fc.attitude", "count": 11, "hz": 1.1, "max_gap_s": 0.1}
    assert rows["fc.battery"] == {"topic": "fc.battery", "count": 3, "hz": 0.3, "max_gap_s": 3.0}
    assert rows["fc.flow"] == {"topic": "fc.flow", "count": 0, "hz": 0.0, "max_gap_s": None}
    assert stats.samples["fc.attitude"] == {"yaw": 0}                                  # the first payload is kept
    assert [r["topic"] for r in stats.summary(10.0)][:3] == ["fc.status", "fc.attitude", "fc.local_position"]


def test_unknown_topics_are_listed_after_the_known_ones(rates):
    stats = rates.RateStats()
    stats.add("fc.zzz", 0.0)
    stats.add("fc.aaa", 0.0)
    assert [r["topic"] for r in stats.summary(1.0)][-2:] == ["fc.aaa", "fc.zzz"]


def test_the_table_marks_a_topic_that_was_never_published_as_absent(rates):
    stats = rates.RateStats()
    stats.add("fc.status", 0.0)
    stats.add("fc.status", 0.5)
    text = rates.format_table(stats.summary(1.0), 1.0)
    assert "fc.status" in text and "absent" in text.split("fc.flow")[1].splitlines()[0]
    assert "2" in text.split("fc.status")[1].splitlines()[0] and "0.500" in text


def test_bad_arguments_are_refused(rates):
    with pytest.raises(SystemExit):
        rates.parse_args(["--seconds", "0"])
    assert rates.parse_args([]).seconds == 60.0


def test_main_measures_a_live_publisher_and_prints_samples(rates, capsys):
    stop = threading.Event()

    def publish():
        with bus.Publisher("fc") as pub:
            time.sleep(0.4)                                                              # the subscriber connects first
            while not stop.is_set():
                pub.publish("fc.attitude", {"v": 1, "ts_ms": bus.now_ms(), "yaw": 12.5})
                pub.publish("fc.service", {"v": 1, "ts_ms": bus.now_ms(), "state": "ok", "seq": 1})
                time.sleep(0.05)

    thread = threading.Thread(target=publish, daemon=True)
    thread.start()
    try:
        assert rates.main(["--seconds", "1.5", "--sample"]) == 0
    finally:
        stop.set()
        thread.join(5)
    out = capsys.readouterr().out
    assert "fc.attitude" in out and "fc.service" in out and "absent" in out
    assert 'fc.attitude: {"ts_ms"' in out and '"yaw": 12.5' in out


def test_json_output_and_exit_1_when_nothing_arrives(rates, capsys):
    assert rates.main(["--seconds", "0.3", "--json"]) == 1                                # no publisher: no socket, nothing arrives
    doc = json.loads(capsys.readouterr().out)
    assert doc["samples"] is None and all(r["count"] == 0 for r in doc["topics"])


def test_the_script_sends_nothing():
    text = SCRIPT.read_text()
    assert "CommandClient" not in text and "Publisher" not in text and "mavlink" not in text.lower().replace("mavlink-router", "")
