"""The write-denial runner against an in-memory API and a toy operator.

The toy operator owns Widget w1 and its ConfigMap w1-child. Its MODE decides
how it handles a denied write:
  good         logs the API error, emits a Warning event, retries
  silent       retries but says nothing
  no-retry     gives up on the first denial and reports ready anyway
  false-ready  logs and retries, but reports ready while the write fails
  slow-status  like good, but writes the failed status 2 s after the first denial
  idle         never writes the child, so the denial is never exercised
  broken       never creates the child at all (control runs must fail)
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from sieve_tool.faults.write_denial import DenialCase, matches
from sieve_tool.workloads.write_denial import (
    OperatorRef,
    ProbeResult,
    RunOptions,
    run_case,
)

OPERATOR = "system:serviceaccount:default:widget-operator"
NS = "default"
CHILD = "w1-child"


def case(kind, *, required=False, deny_seconds=20):
    if kind == "status":
        rule = {
            "group": "probe.sieve.dev",
            "version": "v1",
            "resource": "widgets",
            "subresource": "status",
            "namespace": NS,
            "name": "w1",
            "operations": ["UPDATE"],
        }
        probe = {"operation": "UPDATE", "name": "w1"}
    else:
        operation = {"create-at-start": "CREATE", "update": "UPDATE"}.get(
            kind, "DELETE"
        )
        rule = {
            "version": "v1",
            "resource": "configmaps",
            "namespace": NS,
            "name": CHILD,
            "operations": [operation],
        }
        probe = {"operation": operation, "name": CHILD}
        if operation == "CREATE":
            probe["manifest"] = {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": CHILD, "namespace": NS},
            }
    return DenialCase.model_validate(
        {
            "case_id": "widget-" + kind,
            "kind": kind,
            "rules": [rule],
            "probe": probe,
            "required": required,
            "deny_seconds": deny_seconds,
        }
    )


class FakeClock:
    def __init__(self, world):
        self.t = 0.0
        self.world = world

    def monotonic(self):
        return self.t

    def wall(self):
        return datetime(2026, 12, 16, tzinfo=UTC) + timedelta(seconds=self.t)

    def sleep(self, seconds):
        end = self.t + seconds
        while self.t < end:
            self.t = min(end, self.t + 0.5)
            self.world.tick()


class World:
    """API objects, one admission policy, and the toy operator."""

    def __init__(
        self,
        mode,
        denial_case,
        *,
        honor_policy=True,
        honor_lift=True,
        bump_generation=True,
    ):
        self.mode = mode
        self.case = denial_case
        self.honor_policy = honor_policy
        self.honor_lift = honor_lift
        self.clock = FakeClock(self)
        self.objects = {}
        self.policy = None
        self.binding = None
        self.effective_action = None
        self.pending = None
        self.denials = 0
        self.log = []
        self.events = []
        self.gave_up = False
        self.uid = 0
        self.deleted_policy = False
        self.fail_cleanup = False
        self.bump_generation = bump_generation
        self.first_error_at = None

    # Admission ---------------------------------------------------------
    def admit(self, user, operation, group, resource, subresource, name):
        if self.effective_action != "Deny" or not matches(
            self.case,
            username=user,
            operator_username=OPERATOR,
            operation=operation,
            group=group,
            resource=resource,
            subresource=subresource,
            namespace=NS,
            name=name,
        ):
            return None
        self.denials += 1
        return (
            f'{resource} "{name}" is forbidden: ValidatingAdmissionPolicy '
            f"'{self.case.policy_name}' with binding '{self.case.policy_name}' "
            f"denied request: {self.case.message}"
        )

    def tick(self):
        if self.pending and self.clock.t >= self.pending[1]:
            self.effective_action, self.pending = self.pending[0], None
        self.reconcile()

    # Operator ------------------------------------------------------------
    def fail(self, error, parent):
        if self.mode in ("good", "false-ready", "slow-status"):
            self.log.append((self.clock.wall(), "ERROR reconcile failed: " + error))
            self.events.append(
                {
                    "type": "Warning",
                    "involvedObject": {"uid": parent["metadata"]["uid"]},
                    "message": error,
                    "lastTimestamp": self.clock.wall().isoformat(),
                }
            )
        if self.mode == "no-retry":
            self.gave_up = True

    def reconcile(self):
        parent = self.objects.get(("widget", "w1"))
        if parent is None or self.gave_up:
            return
        spec = parent["spec"]
        child = self.objects.get(("configmap", CHILD))
        error = None
        if self.mode not in ("idle", "broken"):
            if spec.get("deleteChild"):
                if child is not None:
                    error = self.admit(OPERATOR, "DELETE", "", "configmaps", "", CHILD)
                    if error is None:
                        del self.objects[("configmap", CHILD)]
            elif child is None:
                error = self.admit(OPERATOR, "CREATE", "", "configmaps", "", CHILD)
                if error is None:
                    self.objects[("configmap", CHILD)] = {
                        "metadata": {"name": CHILD},
                        "data": {"size": str(spec["size"])},
                    }
            elif child["data"]["size"] != str(spec["size"]):
                error = self.admit(OPERATOR, "UPDATE", "", "configmaps", "", CHILD)
                if error is None:
                    child["data"]["size"] = str(spec["size"])
        if error is not None:
            self.fail(error, parent)
            if self.first_error_at is None:
                self.first_error_at = self.clock.t
            if self.mode == "slow-status" and self.clock.t < self.first_error_at + 2:
                return
            if self.gave_up:
                parent["status"] = {
                    "ready": True,
                    "observedGeneration": parent["metadata"]["generation"],
                }
                return
        ok = error is None and self.mode not in ("idle", "broken")
        status = {
            "ready": ok or self.mode == "false-ready",
            "observedGeneration": parent["metadata"]["generation"],
        }
        if status != parent.get("status"):
            status_error = self.admit(
                OPERATOR, "UPDATE", "probe.sieve.dev", "widgets", "status", "w1"
            )
            if status_error is None:
                parent["status"] = status
            else:
                self.fail(status_error, parent)


class FakeApi:
    def __init__(self, world):
        self.world = world

    def apply(self, manifest):
        kind = manifest["kind"]
        if kind == "ValidatingAdmissionPolicy":
            self.world.policy = manifest
        elif kind == "ValidatingAdmissionPolicyBinding":
            action = manifest["spec"]["validationActions"][0]
            self.world.binding = manifest
            if (action == "Deny" and self.world.honor_policy) or (
                action == "Audit" and self.world.honor_lift
            ):
                self.world.pending = (action, self.world.clock.t + 1.5)
        else:
            raise AssertionError("unexpected apply " + kind)

    def delete(self, kind, name, namespace=None):
        if self.world.fail_cleanup:
            raise RuntimeError("delete failed")
        if kind == "validatingadmissionpolicy":
            self.world.deleted_policy = True
            self.world.policy = None
        elif kind == "validatingadmissionpolicybinding":
            self.world.binding = None
            self.world.effective_action = None

    def probe(self, denial_case, *, as_user):
        rule = denial_case.rules[denial_case.probe.rule]
        error = self.world.admit(
            as_user or "kubernetes-admin",
            denial_case.probe.operation,
            rule.group,
            rule.resource,
            rule.subresource,
            denial_case.probe.name,
        )
        if error is not None:
            return ProbeResult(1, error)
        return ProbeResult(0, "(server dry run)")

    def metrics(self):
        name = self.world.case.policy_name
        return (
            "apiserver_validating_admission_policy_check_total"
            f'{{enforcement_action="deny",policy="{name}",policy_binding="{name}"}} '
            f"{self.world.denials}\n"
        )

    def events(self, uid, namespace):
        return [e for e in self.world.events if e["involvedObject"]["uid"] == uid]

    def operator_log(self, operator, since):
        return [line for t, line in self.world.log if t >= since]


class WidgetAdapter:
    operator_username = OPERATOR
    operator = OperatorRef(namespace=NS, deployment="widget-operator", container="m")

    def __init__(self, world):
        self.world = world

    def prepare(self, denial_case, api):
        pass

    def create_parent(self, denial_case, api):
        self.world.uid += 1
        self.world.objects[("widget", "w1")] = {
            "metadata": {"name": "w1", "uid": f"uid-{self.world.uid}", "generation": 1},
            "spec": {"size": 1},
        }

    def parent(self, denial_case, api):
        return self.world.objects.get(("widget", "w1"))

    def parent_ready(self, denial_case, parent):
        return bool(
            parent
            and parent.get("status", {}).get("ready")
            and parent["status"].get("observedGeneration")
            == parent["metadata"]["generation"]
        )

    def baseline_ready(self, denial_case, api):
        return self.parent_ready(denial_case, self.parent(denial_case, api)) and (
            ("configmap", CHILD) in self.world.objects
        )

    def trigger(self, denial_case, api):
        parent = self.world.objects[("widget", "w1")]
        if self.world.bump_generation:
            parent["metadata"]["generation"] += 1
        if denial_case.kind == "delete":
            parent["spec"]["deleteChild"] = True
        else:
            parent["spec"]["size"] += 1

    def describe(self, denial_case, api):
        child = self.world.objects.get(("configmap", CHILD))
        return {"child": None if child is None else child["data"]}

    def healthy(self, denial_case, api):
        parent = self.parent(denial_case, api)
        if not self.parent_ready(denial_case, parent):
            return False
        child = self.world.objects.get(("configmap", CHILD))
        if parent["spec"].get("deleteChild"):
            return child is None
        return child is not None and child["data"]["size"] == str(
            parent["spec"]["size"]
        )


def execute(tmp_path, mode, denial_case, *, control=False, **world_options):
    world = World(mode, denial_case, **world_options)
    output = tmp_path / "results/workload.log"
    output.parent.mkdir(parents=True)
    code = run_case(
        denial_case,
        WidgetAdapter(world),
        FakeApi(world),
        output,
        options=RunOptions(
            ready_timeout=60,
            recovery_timeout=60,
            stable_seconds=3,
            poll_seconds=1,
            proof_timeout=10,
        ),
        control=control,
        clock=world.clock,
    )
    evidence = json.loads((output.parent / "write-denial.json").read_text())
    return code, output, evidence, world


def outcome(output):
    path = output.parent / "semantic-outcome.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    assert data["schema_version"] == 1
    return {item["name"]: item["passed"] for item in data["checks"]}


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
    import sys

    from sieve_tool.process import execution
    from sieve_tool.workloads.write_denial import KubectlApi

    tool = tmp_path / "bin/kubectl"
    tool.parent.mkdir()
    tool.write_text(f"#!{sys.executable}\n" + RECORDING_KUBECTL)
    tool.chmod(0o700)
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
    assert ["--namespace", NS] == update["argv"][-3:-1]
    assert not any(a.startswith("--as=") for a in admin["argv"])
    assert status["argv"][1] == "widgets.v1.probe.sieve.dev"
    assert "--subresource=status" in status["argv"]
    assert delete["argv"][:3] == ["delete", "configmaps", CHILD]
    assert create["argv"][:3] == ["create", "-f", "-"]
    assert json.loads(create["stdin"])["metadata"]["name"] == CHILD


def test_kubectl_reads_metrics_events_and_timestamped_logs(kubectl_api):
    from sieve_tool.workloads.write_denial import OperatorRef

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
    from sieve_tool.workloads.write_denial import WorkloadError, wait_until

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
