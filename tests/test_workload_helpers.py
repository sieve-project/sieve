"""Shared workload routing and polling."""

import pytest

from sieve_tool.workloads import kube
from sieve_tool.workloads.registry import dispatch, select


def test_dispatch_matches_exact_names_then_prefixes_then_default():
    calls = []

    def handler(name):
        return lambda argv: calls.append((name, argv)) or 0

    routes = {"exact": handler("exact"), "pre-*": handler("prefix")}
    assert dispatch(routes, handler("default"), ["exact", "out"]) == 0
    assert dispatch(routes, handler("default"), ["pre-fix"]) == 0
    assert dispatch(routes, handler("default"), ["other"]) == 0
    assert dispatch(routes, handler("default"), []) == 0
    assert calls == [
        ("exact", ["exact", "out"]),
        ("prefix", ["pre-fix"]),
        ("default", ["other"]),
        ("default", []),
    ]
    assert select(routes, "exactly") is None


class Samples:
    def __init__(self, values):
        self.values = list(values)
        self.phases = []

    def observe(self, phase):
        self.phases.append(phase)
        return {"value": self.values.pop(0) if len(self.values) > 1 else self.values[0]}


def test_wait_for_returns_the_first_matching_sample():
    samples = Samples([1, 2, 3])
    sample = kube.wait_for(samples, "p", 5, 0, lambda s: s["value"] == 2)
    assert sample == {"value": 2} and samples.phases == ["p", "p"]


@pytest.fixture
def clock(monkeypatch):
    """Time that moves only when the code under test sleeps."""
    now = [0.0]
    monkeypatch.setattr(kube.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        kube.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)
    )
    return now


def test_wait_for_restarts_settling_when_the_stability_key_changes(clock):
    samples = Samples([1, 2, 2, 2])
    sample = kube.wait_for(
        samples,
        "p",
        50,
        1,
        lambda s: True,
        settle_seconds=2,
        stability_key=lambda s: s["value"],
    )
    # value 1 at t=0, value 2 at t=1 restarts settling, settled at t=3.
    assert sample == {"value": 2} and len(samples.phases) == 4 and clock[0] == 3


def test_wait_for_reports_the_last_sample_on_timeout(clock):
    with pytest.raises(kube.WorkloadError, match='timed out waiting for p.*"value": 7'):
        kube.wait_for(Samples([7]), "p", 5, 1, lambda s: False)


def test_record_outcome_writes_a_failure_marker_only_with_observations(tmp_path):
    output = tmp_path / "workload.log"
    kube.record_outcome(
        output, "e.json", {"checks": {"a": True}}, completed=False, failure="x"
    )
    assert not output.exists()
    assert (tmp_path / "semantic-outcome.json").exists()
    kube.record_outcome(
        output, "e.json", {"observations": [1]}, completed=False, failure="x"
    )
    assert output.read_text() == "FAILED-SIEVE-TEST: x\n"
    kube.record_outcome(output, "e.json", {}, completed=True)
    assert output.read_text() == kube.FINISHED
