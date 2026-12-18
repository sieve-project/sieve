"""An in-memory API and a toy operator for the write-denial runner tests.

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
