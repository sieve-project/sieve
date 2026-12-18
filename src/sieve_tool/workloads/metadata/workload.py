"""Run bounded metadata entry lifetimes and compare with a fresh final state."""

import argparse
import copy
import json
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from sieve_tool.plans import FaultPlan, write_plan
from sieve_tool.process import ProcessTimeout, deadline, execution
from sieve_tool.process import run as run_process
from sieve_tool.workloads.child_repair import Wait
from sieve_tool.workloads.kube import Resource, get, kubectl, write_semantic_outcome
from sieve_tool.workloads.metadata.cases import (
    MetadataCase,
    case_for_workload,
    explore,
)
from sieve_tool.workloads.semantic import (
    HistoryEquivalenceMonitor,
    LatestStateMonitor,
    MetadataCleanupMonitor,
    SemanticVerdict,
    StabilityWindow,
)
from sieve_tool.workloads.sequence_workload import (
    ControllerConfigurationError,
    SemanticViolation,
    SequenceObservation,
    ready_controller_uid,
    workers_configured,
)
from sieve_tool.workloads.sequences import (
    HISTORY_KEY,
    KEEP_KEY,
    PHASE_LABEL,
    MetadataHistory,
    MetadataStep,
    metadata_histories,
)


class MetadataTarget(Protocol):
    operator: str
    parent_kind: str
    metadata_path: str
    worker_argument: str
    effective_value: str

    def setup(
        self, wait: Wait, *, name: str, metadata: dict[str, dict[str, str]]
    ) -> Resource: ...

    def observe(self, name: str) -> SequenceObservation: ...


def _overlap_gate(wait_for: str, directory: Path) -> Resource:
    response = run_process(
        [
            "docker",
            "exec",
            "kind-control-plane",
            "/sieve/coordinator/sieve-coordinator",
            "overlap",
            wait_for,
            "--timeout-seconds",
            "25",
        ],
        cwd=directory,
        capture_output=True,
        category="request",
        operation="wait for delivery overlap " + wait_for,
    )
    value = json.loads(response.stdout)
    if not isinstance(value, dict):
        raise RuntimeError("Invalid delivery overlap response")
    return value


def _patch(
    target: MetadataTarget,
    accepted: Resource,
    channel: str,
    step: MetadataStep,
    index: int,
) -> Resource:
    phase = f"metadata-{index}-{step.operation}"
    labels = {**accepted["metadata"].get("labels", {}), PHASE_LABEL: phase}
    path = target.metadata_path + "/" + channel + "/" + HISTORY_KEY.replace("/", "~1")
    change: Resource = {
        "op": {"add": "add", "change": "replace", "remove": "remove"}[step.operation],
        "path": path,
    }
    if step.value is not None:
        change["value"] = step.value
    response: Resource = json.loads(
        kubectl(
            "patch",
            target.parent_kind,
            accepted["metadata"]["name"],
            "--type=json",
            "-p",
            json.dumps(
                [
                    {
                        "op": "test",
                        "path": "/metadata/uid",
                        "value": accepted["metadata"]["uid"],
                    },
                    {"op": "test", "path": "/spec", "value": accepted["spec"]},
                    {"op": "add", "path": "/metadata/labels", "value": labels},
                    change,
                ]
            ),
            "-o",
            "json",
        )
    )
    expected_spec = copy.deepcopy(accepted["spec"])
    cursor = expected_spec
    for part in target.metadata_path.split("/")[2:]:
        cursor = cursor[part]
    if step.value is None:
        del cursor[channel][HISTORY_KEY]
    else:
        cursor[channel][HISTORY_KEY] = step.value
    if (
        response.get("spec") != expected_spec
        or response.get("kind") != accepted.get("kind")
        or any(
            response["metadata"].get(key) != accepted["metadata"][key]
            for key in ("uid", "name", "namespace")
        )
        or type(response["metadata"].get("generation")) is not int
        or response["metadata"]["generation"] != accepted["metadata"]["generation"] + 1
        or not isinstance(response["metadata"].get("resourceVersion"), str)
        or not response["metadata"]["resourceVersion"]
        or response["metadata"]["resourceVersion"]
        == accepted["metadata"]["resourceVersion"]
        or response["metadata"].get("labels", {}).get(PHASE_LABEL) != phase
    ):
        raise RuntimeError(
            "Update response does not establish the requested metadata input"
        )
    return response


SUBJECT, REFERENCE = "sieve-metadata-subject", "sieve-metadata-fresh"
_HELD_FIELDS = (
    "resourceKey",
    "reconciler",
    "uid",
    "generation",
    "invocationID",
    "instanceID",
    "resourceVersion",
)


@dataclass(frozen=True)
class _Selection:
    """The history to drive and how, as chosen by the workload arguments."""

    args: argparse.Namespace
    case: MetadataCase | None
    channel: str
    schedule: str
    catalog: list[MetadataHistory]
    history: MetadataHistory
    hold_after: int


def _select(arguments: Sequence[str], target: MetadataTarget) -> _Selection:
    parser = argparse.ArgumentParser(description=__doc__)
    legacy = [
        f"metadata-{c}-{s}"
        for c in ("labels", "annotations")
        for s in ("settled", "overlap")
    ]
    parser.add_argument(
        "workload",
        choices=[*legacy, *(c.workload for c in explore(operators=(target.operator,)))],
    )
    parser.add_argument("output", type=Path)
    parser.add_argument("--history-index", type=int)
    parser.add_argument("--repair-timeout", type=float, default=180)
    parser.add_argument("--settle-seconds", type=float, default=15)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--delivery-overlap", action="store_true")
    args = parser.parse_args(arguments)
    if not math.isfinite(args.repair_timeout) or args.repair_timeout <= 0:
        parser.error("repair timeout must be finite and positive")
    if not math.isfinite(args.settle_seconds) or args.settle_seconds < 0:
        parser.error("settle seconds must be finite and nonnegative")
    case = (
        None
        if args.workload in legacy
        else case_for_workload(target.operator, args.workload)
    )
    if case is not None and args.history_index is not None:
        parser.error("named case already selects its history")
    if case is None:
        _, channel, schedule = args.workload.split("-")
    else:
        channel, schedule = case.channel, "overlap"
    if args.delivery_overlap and (schedule != "overlap" or args.plan_only):
        parser.error("delivery overlap requires an executing overlap test plan")
    catalog = metadata_histories()
    index = (
        args.history_index
        if args.history_index is not None
        else (3 if channel == "labels" else 7)
    )
    if not 0 <= index < len(catalog) or catalog[index].channel != channel:
        parser.error("history index must select the workload's metadata channel")
    artifacts = [
        args.output,
        *(
            args.output.with_name(name)
            for name in (
                "metadata-plan.json",
                "metadata-observations.json",
                "semantic-outcome.json",
                "metadata-commands",
            )
        ),
    ]
    if args.plan_only:
        artifacts.append(args.output.with_name("metadata-no-fault.yaml"))
    if any(p.exists() or p.is_symlink() for p in artifacts):
        parser.error("metadata output artifacts already exist; choose a fresh output")
    return _Selection(
        args=args,
        case=case,
        channel=channel,
        schedule=schedule,
        catalog=catalog,
        history=catalog[index] if case is None else case.history,
        hold_after=case.hold_after_step if case is not None else 2,
    )


def _write_plans(selection: _Selection, target: MetadataTarget) -> None:
    args, case = selection.args, selection.case
    plan = (
        {
            "schema_version": 1,
            "operator": target.operator,
            "generated": [asdict(h) for h in selection.catalog],
            "selected": asdict(selection.history),
            "schedule": selection.schedule,
            "workers": 10,
            "monitors": ["latest_state", "metadata_cleanup", "history_equivalence"],
        }
        if case is None
        else case.metadata_plan()
    )
    plan.update(repair_timeout=args.repair_timeout, settle_seconds=args.settle_seconds)
    args.output.with_name("metadata-plan.json").write_text(
        json.dumps(plan, indent=2) + "\n"
    )
    if not args.plan_only:
        return
    write_plan(
        case.plan("observe")
        if case is not None
        else FaultPlan(
            workload=args.workload,
            actions=[],
            coverage_resources=[target.parent_kind + "/default/" + SUBJECT],
        ),
        args.output.with_name("metadata-no-fault.yaml"),
    )


def run(arguments: Sequence[str], target: MetadataTarget) -> int:
    selection = _select(arguments, target)
    args = selection.args
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _write_plans(selection, target)
    if args.plan_only:
        return 0
    history = _MetadataRun(target, selection)
    with execution(log_dir=args.output.with_name("metadata-commands")):
        try:
            history.drive()
        except Exception as error:  # noqa: BLE001  # recorded as the run outcome
            history.fail(error)
            return 1
        finally:
            history.save()
            write_semantic_outcome(
                args.output,
                {"metadata_history_and_fresh_state_stable": history.stable_complete},
            )
    args.output.write_text("FINISH-SIEVE-TEST\n")
    return 0


class _MetadataRun:
    """Drive one metadata history, then compare it with a fresh parent."""

    def __init__(self, target: MetadataTarget, selection: _Selection) -> None:
        self.target = target
        self.selection = selection
        self.args = selection.args
        self.channel = selection.channel
        self.evidence: Resource = {
            "schema_version": 1,
            "operator": target.operator,
            "status": "running",
            "accepted": [],
            "samples": [],
            "overlap_status": "not_reviewed"
            if selection.schedule == "overlap"
            else "not_requested",
        }
        self.base = {c: {KEEP_KEY: "retained"} for c in ("labels", "annotations")}
        self.expected = copy.deepcopy(self.base)
        self.accepted: Resource = {}
        self.reference: Resource | None = None
        self.gate: Resource | None = None
        self.stage = "setup_failed"
        self.stable_complete = False

    def save(self) -> None:
        self.args.output.with_name("metadata-observations.json").write_text(
            json.dumps(self.evidence, indent=2) + "\n"
        )

    def wait_for(self, predicate: Callable[[], bool], description: str) -> None:
        timeout = self.args.repair_timeout
        with deadline(timeout):
            until = time.monotonic() + timeout
            while time.monotonic() < until:
                if predicate():
                    return
                time.sleep(min(0.2, max(0, until - time.monotonic())))
        raise TimeoutError("Timed out: " + description)

    def satisfied(self, description: str) -> None:
        self.wait_for(lambda: self.sample().status == "satisfied", description)

    def record(self, operation: str, response: Resource, role: str) -> None:
        self.evidence["accepted"].append(
            {
                "role": role,
                "operation": operation,
                "response": response,
                "wall_ns": time.time_ns(),
                "monotonic_ns": time.monotonic_ns(),
            }
        )
        self.save()

    def fail(self, error: Exception) -> None:
        if (
            isinstance(error, (TimeoutError, ProcessTimeout))
            and self.stage == "convergence_failed"
            and self.evidence["samples"]
        ):
            # One last sample after the deadline: a violation it finds is the
            # better explanation than the timeout itself.
            try:
                self.sample(expired=True)
            except SemanticViolation as violation:
                error = violation
            except Exception:  # noqa: BLE001  # the timeout stays the cause
                pass
        self.evidence.update(
            status="configuration_failed"
            if isinstance(error, ControllerConfigurationError)
            else "semantic_violation"
            if isinstance(error, SemanticViolation)
            else self.stage,
            error=str(error),
        )
        self.args.output.write_text(str(error) + "\n")

    def drive(self) -> None:
        target, selection = self.target, self.selection
        if self.args.delivery_overlap:
            self.arm_gate()
        for name in (SUBJECT, REFERENCE):
            if (
                get(target.parent_kind, name) is not None
                or get("secret", name) is not None
            ):
                raise RuntimeError(
                    "metadata history requires fresh parent and child names"
                )
        self.accepted = target.setup(self.wait_for, name=SUBJECT, metadata=self.base)
        self.record("initial", self.accepted, "subject")
        self.satisfied("initial metadata state")
        for index, step in enumerate(selection.history.steps, 1):
            self.stage = "input_failed"
            self.accepted = _patch(target, self.accepted, self.channel, step, index)
            self.record(step.operation, self.accepted, "subject")
            if self.gate is not None and self.gate["mode"] == "hold":
                if index == selection.hold_after:
                    self.held()
                elif index == selection.hold_after + 1:
                    self.released()
            if step.value is None:
                del self.expected[self.channel][HISTORY_KEY]
            else:
                self.expected[self.channel][HISTORY_KEY] = step.value
            self.stage = "convergence_failed"
            # Establish that the entry was really managed before removal.
            if (
                selection.schedule == "settled"
                or index == 1
                and selection.hold_after != 1
            ):
                self.satisfied("metadata " + step.operation)
        self.satisfied("final metadata cleanup")
        self.stage = "reference_failed"
        self.reference = target.setup(
            self.wait_for, name=REFERENCE, metadata=self.expected
        )
        self.record("fresh", self.reference, "fresh")
        self.stage = "convergence_failed"
        window = StabilityWindow(seconds=self.args.settle_seconds)

        def converged() -> bool:
            verdict = self.sample()
            row = self.evidence["samples"][-1]
            return window.observe(
                verdict, now_ns=row["monotonic_ns"], epoch=row["controller_uid"]
            )

        self.wait_for(converged, "stable history equivalence")
        self.stable_complete = True
        self.evidence["status"] = "passed"

    def arm_gate(self) -> None:
        gate = _overlap_gate("status", self.args.output.parent.resolve())
        if (
            gate.get("mode") not in ("hold", "observe")
            or gate.get("state") not in ("armed", "observing")
            or gate.get("resourceKey")
            != self.target.parent_kind + "/default/" + SUBJECT
        ):
            raise RuntimeError("Delivery overlap plan does not match workload")
        self.gate = gate
        self.evidence["delivery_overlap"] = {"initial": gate}
        self.save()

    def held(self) -> None:
        """Check that the coordinator holds the invocation for the held input."""
        assert self.gate is not None
        self.stage = "overlap_failed"
        held = _overlap_gate("held", self.args.output.parent.resolve())
        metadata = self.accepted["metadata"]
        if (
            held.get("state") != "held"
            or held.get("resourceKey") != self.gate["resourceKey"]
            or held.get("reconciler") != self.gate.get("reconciler")
            or held.get("uid") != metadata["uid"]
            or type(held.get("generation")) is not int
            or held["generation"] != metadata["generation"]
            or not held.get("invocationID")
            or not held.get("instanceID")
            or not held.get("resourceVersion")
        ):
            raise RuntimeError("Held invocation does not match accepted held input")
        self.evidence["delivery_overlap"]["held"] = held
        self.save()

    def released(self) -> None:
        """Check that the held invocation completed after the next input."""
        self.stage = "overlap_failed"
        completed = _overlap_gate("completed", self.args.output.parent.resolve())
        held = self.evidence["delivery_overlap"]["held"]
        metadata = self.accepted["metadata"]
        if (
            completed.get("state") != "completed"
            or any(completed.get(k) != held[k] for k in _HELD_FIELDS)
            or type(completed.get("releasedGeneration")) is not int
            or completed["releasedGeneration"] != metadata["generation"]
            or completed.get("releasedResourceVersion") != metadata["resourceVersion"]
        ):
            raise RuntimeError(
                "Completed overlap does not match accepted release input"
            )
        self.evidence["delivery_overlap"]["completed"] = completed
        self.save()

    def sample(self, *, expired: bool = False) -> SemanticVerdict:
        target, channel = self.target, self.channel
        observations = {"subject": target.observe(SUBJECT)}
        inputs = {"subject": self.accepted}
        if self.reference is not None:
            observations["fresh"] = target.observe(REFERENCE)
            inputs["fresh"] = self.reference
        verdicts: list[SemanticVerdict] = []
        row: Resource = {
            "wall_ns": time.time_ns(),
            "monotonic_ns": time.monotonic_ns(),
            "accepted_count": len(self.evidence["accepted"]),
        }
        for role, observation in observations.items():
            latest = LatestStateMonitor(
                accepted=inputs[role], expected_value=target.effective_value
            ).observe(**asdict(observation))
            cleanup = MetadataCleanupMonitor(
                expected=self.expected,
                removed={channel: (HISTORY_KEY,)}
                if HISTORY_KEY not in self.expected[channel]
                else {},
            ).observe(child=observation.child, expired=expired)
            verdicts.extend((latest, cleanup))
            row[role] = {
                **asdict(observation),
                "latest_state": asdict(latest),
                "metadata_cleanup": asdict(cleanup),
            }
        pods = json.loads(
            kubectl("get", "pods", "-l", "sievetag=" + target.operator, "-o", "json")
        )["items"]
        configured = bool(pods) and workers_configured(pods, target.worker_argument)
        epoch = ready_controller_uid(pods)
        if epoch is None:
            verdicts.append(SemanticVerdict("pending", ("controller_recovery",)))
        if self.reference is not None and all(
            v.status == "satisfied" for v in verdicts
        ):
            equivalence = self.equivalence(observations)
            verdicts.append(equivalence)
            row["history_equivalence"] = asdict(equivalence)
        violation = [v for v in verdicts if v.status == "violation"]
        pending = [v for v in verdicts if v.status == "pending"]
        verdict = SemanticVerdict(
            "violation" if violation else "pending" if pending else "satisfied",
            tuple(reason for v in (violation or pending) for reason in v.reasons),
        )
        row.update(
            verdict=asdict(verdict),
            controller_pods=pods,
            controller_configured=configured,
            controller_uid=epoch,
        )
        self.evidence["samples"].append(row)
        self.save()
        if not configured:
            raise ControllerConfigurationError(
                "controller must run exactly ten reconciliation workers"
            )
        if violation:
            raise SemanticViolation(", ".join(verdict.reasons))
        return verdict

    def equivalence(
        self, observations: dict[str, SequenceObservation]
    ) -> SemanticVerdict:
        """Compare the subject with the fresh parent created at its end state."""
        assert self.reference is not None
        fresh, subject = observations["fresh"], observations["subject"]
        assert fresh.child is not None and fresh.effective_value is not None
        return HistoryEquivalenceMonitor(
            reference_parent=self.reference,
            reference_child=fresh.child,
            reference_value=fresh.effective_value,
            metadata_keys={c: (KEEP_KEY, HISTORY_KEY) for c in self.base},
        ).observe(
            parent=self.accepted,
            child=subject.child,
            effective_value=subject.effective_value,
        )
