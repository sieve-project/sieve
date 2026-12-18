"""Write-denial runner verdicts for each way the toy operator in
``write_denial_fakes`` can handle a denied write."""

import json
from datetime import UTC, datetime

import pytest

from sieve_tool.workloads.write_denial import (
    OperatorRef,
    RunOptions,
    run_case,
)

from support import write_command
from write_denial_fakes import (
    CHILD,
    NS,
    OPERATOR,
    FakeApi,
    WidgetAdapter,
    World,
    case,
    execute,
    outcome,
)


@pytest.mark.parametrize("kind", ["create-at-start", "update", "delete", "status"])
def test_well_behaved_operator_passes_every_case_kind(tmp_path, kind):
    code, output, evidence, world = execute(tmp_path, "good", case(kind))

    assert code == 0, evidence.get("error")
    assert output.read_text() == "FINISH-SIEVE-TEST\n"
    assert evidence["verdict"] == "passed"
    assert outcome(output) == {
        "write_attempted": True,
        "failure_surfaced": True,
        "recovered": True,
    }
    assert evidence["proofs"]["denied"]["returncode"] != 0
    assert evidence["proofs"]["harnessAllowed"]["returncode"] == 0
    assert evidence["proofs"]["lifted"]["returncode"] == 0
    assert evidence["denials"]["beforeLift"] > evidence["denials"]["afterProof"]
    assert evidence["surfaced"]["logLines"] and evidence["surfaced"]["events"]
    assert world.policy is None and world.binding is None
    samples = (output.parent / "write-denial-samples.jsonl").read_text().splitlines()
    assert {json.loads(line)["phase"] for line in samples} >= {"denied", "recovery"}


def test_silent_operator_is_a_weak_finding(tmp_path):
    code, output, evidence, _ = execute(tmp_path, "silent", case("update"))

    assert code == 0
    assert evidence["verdict"] == "weak_finding"
    assert outcome(output) == {
        "write_attempted": True,
        "failure_surfaced": False,
        "recovered": True,
    }


def test_operator_that_gives_up_is_a_strong_finding(tmp_path):
    code, output, evidence, _ = execute(tmp_path, "no-retry", case("create-at-start"))

    assert code == 0
    assert evidence["verdict"] == "strong_finding"
    assert outcome(output)["recovered"] is False
    assert evidence["recovery"]["recovered"] is False


def test_ready_while_required_write_is_denied_is_a_strong_finding(tmp_path):
    code, output, evidence, _ = execute(
        tmp_path, "false-ready", case("update", required=True)
    )

    assert code == 0
    assert evidence["verdict"] == "strong_finding"
    assert outcome(output) == {
        "write_attempted": True,
        "failure_surfaced": True,
        "no_false_ready": False,
        "recovered": True,
    }


def test_required_case_passes_when_parent_waits(tmp_path):
    code, output, evidence, _ = execute(tmp_path, "good", case("update", required=True))

    assert code == 0
    assert evidence["verdict"] == "passed"
    assert outcome(output)["no_false_ready"] is True


def test_unexercised_denial_is_not_judged(tmp_path):
    code, output, evidence, _ = execute(tmp_path, "idle", case("create-at-start"))

    assert code == 0
    assert output.read_text() == "FINISH-SIEVE-TEST\n"
    assert evidence["verdict"] == "not_exercised"
    assert outcome(output) is None


def test_ineffective_denial_is_a_harness_error(tmp_path):
    code, output, evidence, world = execute(
        tmp_path, "good", case("update"), honor_policy=False
    )

    assert code == 1
    assert evidence["verdict"] == "harness_error"
    assert "not effective" in evidence["error"]
    assert outcome(output) is None
    assert output.read_text() != "FINISH-SIEVE-TEST\n"
    assert world.deleted_policy


def test_failed_lift_is_a_harness_error(tmp_path):
    code, output, evidence, world = execute(
        tmp_path, "good", case("update"), honor_lift=False
    )

    assert code == 1
    assert evidence["verdict"] == "harness_error"
    assert "lift" in evidence["error"]
    assert outcome(output) is None
    assert world.deleted_policy


def test_cleanup_failure_is_a_harness_error(tmp_path):
    world_case = case("update")
    world = World("good", world_case)
    world.fail_cleanup = True
    output = tmp_path / "results/workload.log"
    output.parent.mkdir(parents=True)
    code = run_case(
        world_case,
        WidgetAdapter(world),
        FakeApi(world),
        output,
        options=RunOptions(recovery_timeout=60, stable_seconds=3, poll_seconds=1),
        clock=world.clock,
    )
    evidence = json.loads((output.parent / "write-denial.json").read_text())

    assert code == 1
    assert evidence["verdict"] == "harness_error"
    assert "cleanup" in evidence["error"]
    assert outcome(output) is None


@pytest.mark.parametrize("mode", ["good", "silent"])
def test_control_run_needs_only_recovery(tmp_path, mode):
    code, output, evidence, world = execute(
        tmp_path, mode, case("update"), control=True
    )

    assert code == 0
    assert evidence["verdict"] == "passed"
    assert outcome(output) == {"recovered": True}
    assert world.policy is None and world.denials == 0


def test_control_run_fails_when_operator_cannot_converge(tmp_path):
    code, output, evidence, _ = execute(
        tmp_path, "broken", case("create-at-start"), control=True
    )

    assert code == 0
    assert evidence["verdict"] == "control_failed"
    assert outcome(output) == {"recovered": False}


@pytest.mark.parametrize("field", ["poll_seconds", "stable_seconds", "ready_timeout"])
@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_rejects_invalid_options(field, value):
    with pytest.raises(ValueError):
        RunOptions(**{field: value})


RECORDING_KUBECTL = r"""
import json, os, sys
from pathlib import Path
log = Path(os.environ["KUBECTL_LOG"])
calls = json.loads(log.read_text()) if log.exists() else []
calls.append({"argv": sys.argv[1:], "stdin": sys.stdin.read()})
log.write_text(json.dumps(calls))
argv = sys.argv[1:]
if argv[:2] == ["get", "--raw"]:
    print('apiserver_validating_admission_policy_check_total{enforcement_action="deny",policy="p"} 2')
elif argv[:2] == ["get", "events"]:
    print(json.dumps({"items": [{"message": "x"}]}))
elif argv[0] == "logs":
    print("2026-12-16T00:00:01Z line one\n2026-12-16T00:00:02Z line two")
elif "--dry-run=server" in argv and any(a.startswith("--as=") for a in argv):
    print("denied request: sieve write denial widget-update", file=sys.stderr)
    raise SystemExit(1)
"""


@pytest.fixture
def kubectl_api(tmp_path, monkeypatch):
    import os

    from sieve_tool.process import execution
    from sieve_tool.workloads.write_denial import KubectlApi

    tool = tmp_path / "bin/kubectl"
    tool.parent.mkdir()
    write_command(tool, RECORDING_KUBECTL)
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("KUBECTL_LOG", str(tmp_path / "calls.json"))
    with execution(log_dir=tmp_path / "commands"):
        yield (
            KubectlApi(tmp_path),
            lambda: json.loads((tmp_path / "calls.json").read_text()),
        )


def test_kubectl_probes_run_as_the_operator_with_server_dry_runs(kubectl_api):
    api, calls = kubectl_api

    denied_update = api.probe(case("update"), as_user=OPERATOR)
    allowed_update = api.probe(case("update"), as_user=None)
    api.probe(case("status"), as_user=OPERATOR)
    api.probe(case("delete"), as_user=OPERATOR)
    api.probe(case("create-at-start"), as_user=OPERATOR)

    assert denied_update.returncode == 1 and "denied request" in denied_update.output
    assert allowed_update.returncode == 0
    update, admin, status, delete, create = calls()
    assert update["argv"][:3] == ["patch", "configmaps", CHILD]
    assert "--dry-run=server" in update["argv"]
    assert f"--as={OPERATOR}" in update["argv"]
    assert update["argv"][-3:-1] == ["--namespace", NS]
    assert not any(a.startswith("--as=") for a in admin["argv"])
    assert status["argv"][1] == "widgets.v1.probe.sieve.dev"
    assert "--subresource=status" in status["argv"]
    assert delete["argv"][:3] == ["delete", "configmaps", CHILD]
    assert create["argv"][:3] == ["create", "-f", "-"]
    assert json.loads(create["stdin"])["metadata"]["name"] == CHILD


def test_kubectl_reads_metrics_events_and_timestamped_logs(kubectl_api):

    api, calls = kubectl_api

    assert "check_total" in api.metrics()
    assert api.events("uid-1", "default") == [{"message": "x"}]
    lines = api.operator_log(
        OperatorRef("default", "op", "manager"),
        datetime(2026, 12, 16, 0, 0, 1, tzinfo=UTC),
    )
    assert len(lines) == 2
    _, events, logs = calls()
    assert events["argv"][-4:] == [
        "--field-selector",
        "involvedObject.uid=uid-1",
        "-o",
        "json",
    ]
    assert logs["argv"][:2] == ["logs", "deployment/op"]
    assert "--timestamps" in logs["argv"]
    assert "--since-time=2026-12-16T00:00:01Z" in logs["argv"]


def test_main_rejects_unknown_cases_and_bad_limits(tmp_path, capsys):
    from sieve_tool.workloads.write_denial import main

    class Source(WidgetAdapter):
        def cases(self):
            return [case("update")]

    adapter = Source(World("good", case("update")))
    output = str(tmp_path / "workload.log")
    with pytest.raises(SystemExit):
        main(["write-denial-nope", output], adapter)
    assert "widget-update" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["write-denial-widget-update", output, "--poll-seconds", "0"], adapter)
    with pytest.raises(SystemExit):
        main(["something-else", output], adapter)


def test_wait_until_returns_once_true_and_raises_on_timeout():
    from sieve_tool.workloads.kube import WorkloadError, wait_until

    calls = iter([False, True])
    wait_until(lambda: next(calls), "second call", timeout=5, poll_seconds=0.01)
    with pytest.raises(WorkloadError, match="timed out waiting for never"):
        wait_until(lambda: False, "never", timeout=0.05, poll_seconds=0.01)


def test_status_written_shortly_after_the_denial_is_not_false_ready(tmp_path):
    """A parent whose readiness ignores generation keeps its old status until
    the operator writes the failure; that short lag is not a false ready."""
    code, output, evidence, _ = execute(
        tmp_path,
        "slow-status",
        case("update", required=True),
        bump_generation=False,
    )

    assert code == 0
    assert evidence["verdict"] == "passed"
    assert outcome(output)["no_false_ready"] is True


def test_ready_that_outlasts_the_grace_is_false_ready(tmp_path):
    code, output, evidence, _ = execute(
        tmp_path,
        "false-ready",
        case("update", required=True),
        bump_generation=False,
    )

    assert evidence["verdict"] == "strong_finding"
    assert outcome(output)["no_false_ready"] is False


def test_recovery_records_the_final_parent_status_and_adapter_view(tmp_path):
    _, _, evidence, _ = execute(tmp_path, "no-retry", case("create-at-start"))

    final = evidence["recovery"]["final"]
    assert final["parentStatus"] == {"ready": True, "observedGeneration": 1}
    assert final["adapter"] == {"child": None}


def test_describe_is_optional_and_its_errors_are_recorded(tmp_path):
    class Plain(WidgetAdapter):
        def describe(self, denial_case, api):
            raise RuntimeError("boom")

    world = World("good", case("update"))
    output = tmp_path / "results/workload.log"
    output.parent.mkdir(parents=True)
    run_case(
        case("update"),
        Plain(world),
        FakeApi(world),
        output,
        options=RunOptions(
            ready_timeout=60, recovery_timeout=60, stable_seconds=3, poll_seconds=1
        ),
        clock=world.clock,
    )
    evidence = json.loads((output.parent / "write-denial.json").read_text())
    assert evidence["verdict"] == "passed"
    assert evidence["recovery"]["final"]["adapter"] == {"error": "RuntimeError: boom"}


def test_condition_summary_keeps_type_status_reason_and_short_message():
    from sieve_tool.workloads.write_denial import condition_summary

    parent = {
        "status": {
            "conditions": [
                {
                    "type": "Ready",
                    "status": "False",
                    "reason": "CheckFailed",
                    "message": "x" * 300,
                    "lastTransitionTime": "2026-12-17T00:00:00Z",
                },
                {"type": "Active", "status": "True"},
            ]
        }
    }

    assert condition_summary(parent) == [
        {
            "type": "Ready",
            "status": "False",
            "reason": "CheckFailed",
            "message": "x" * 200,
        },
        {"type": "Active", "status": "True", "reason": None, "message": None},
    ]
    assert condition_summary(None) is None
    assert condition_summary({"status": {"ready": True}}) is None
    assert condition_summary({"status": {"conditions": "bad"}}) is None
