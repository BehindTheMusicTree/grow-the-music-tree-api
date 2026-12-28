import pytest

from benchmarks.reference_memory.verdict import REQUIRED_METRICS, failures


def measure(**changes) -> dict:
    events = {"oom": 0, "oom_kill": 0}
    return {
        "peak": 200,
        "sampled_max": 200,
        "events_before": events,
        "events_after": events,
        "pids_before": ["1", "8"],
        "pids_after": ["1", "8"],
        "running": True,
        "requests": [{"status": 200}],
        **changes,
    }


def test_a_complete_measure_without_incident_passes():
    assert failures(measure()) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"events_after": {"oom": 1, "oom_kill": 1}}, ["oom +1", "oom_kill +1"]),
        ({"pids_after": ["1", "9"]}, ["processes replaced: ['1', '8'] -> ['1', '9']"]),
        ({"running": False}, ["the container stopped"]),
        ({"requests": []}, ["no request"]),
        ({"requests": [{"error": "503"}]}, ["503"]),
    ],
)
def test_an_incident_fails_despite_the_response(changes, expected):
    assert failures(measure(**changes)) == expected


@pytest.mark.parametrize("name", REQUIRED_METRICS)
def test_a_missing_metric_fails(name):
    assert failures(measure(**{name: None})) == [f"missing metrics: {name}"]
