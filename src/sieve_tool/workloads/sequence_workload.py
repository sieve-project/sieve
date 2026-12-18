"""Execute one generated operation history and retain semantic observations."""

import argparse
import json
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from sieve_tool.plans import write_plan
from sieve_tool.process import deadline, execution
from sieve_tool.workloads.child_repair import Wait
from sieve_tool.workloads.kube import Resource, get, kubectl, write_semantic_outcome
from sieve_tool.workloads.semantic import (
    LatestStateMonitor,
    SemanticVerdict,
    StabilityWindow,
)
from sieve_tool.workloads.sequences import (
    PHASE_LABEL,
    bounded_sequences,
    sequence_plans,
)


class SemanticViolation(RuntimeError):
    """An observed safety property failed, even if later reconciliation heals."""


class ControllerConfigurationError(RuntimeError):
    """The run does not have the requested native concurrency configuration."""


@dataclass(frozen=True)
class SequenceState:
    input_value: Any
    effective_value: str


@dataclass(frozen=True)
class SequenceObservation:
    parent: Resource | None
    child: Resource | None
    effective_value: str | None
    ready_generation: int | None


class SequenceTarget(Protocol):
    operator: str
    parent_kind: str
    name: str
    field_path: str
    worker_argument: str
    states: dict[str, SequenceState]

    def setup(self, wait: Wait) -> Resource: ...

    def observe(self) -> SequenceObservation: ...


def patch_input(
    target: SequenceTarget, accepted: Resource, phase: str, state: str
) -> Resource:
    current = get(target.parent_kind, target.name)
    assert current is not None
    labels = {**current["metadata"].get("labels", {}), PHASE_LABEL: phase}
    response: Resource = json.loads(
        kubectl(
            "patch",
            target.parent_kind,
            target.name,
            "--type=json",
            "-p",
            json.dumps(
                [
                    {
                        "op": "test",
                        "path": "/metadata/uid",
                        "value": accepted["metadata"]["uid"],
                    },
                    {"op": "add", "path": "/metadata/labels", "value": labels},
                    {
                        "op": "replace",
                        "path": target.field_path,
                        "value": target.states[state].input_value,
                    },
                ]
            ),
            "-o",
            "json",
        )
    )
    value: Any = response
    for component in target.field_path.strip("/").split("/"):
        component = component.replace("~1", "/").replace("~0", "~")
        value = value[int(component)] if isinstance(value, list) else value[component]
    metadata = response["metadata"]
    if (
        metadata.get("uid") != accepted["metadata"]["uid"]
        or not metadata.get("resourceVersion")
        or metadata.get("labels", {}).get(PHASE_LABEL) != phase
        or type(metadata.get("generation")) is not int
        or metadata["generation"] <= accepted["metadata"]["generation"]
        or value != target.states[state].input_value
    ):
        raise RuntimeError("Update response does not establish the requested input")
    return response


def _arguments(
    arguments: Sequence[str], target: SequenceTarget
) -> tuple[argparse.Namespace, list[tuple[str, ...]]]:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=["bounded-sequences"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--max-steps", type=int, default=3)
    parser.add_argument("--max-sequences", type=int, default=16)
    parser.add_argument("--sequence-index", type=int, default=8)
    parser.add_argument("--update-interval", type=float, default=0.25)
    parser.add_argument("--repair-timeout", type=float, default=180)
    parser.add_argument("--settle-seconds", type=float, default=15)
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="Write the bounded catalog and matched plans without contacting Kubernetes",
    )
    args = parser.parse_args(arguments)
    try:
        catalog = bounded_sequences(
            initial="a",
            states=tuple(target.states),
            max_steps=args.max_steps,
            max_sequences=args.max_sequences,
        )
    except ValueError as error:
        parser.error(str(error))
    if not 0 <= args.sequence_index < len(catalog):
        parser.error("sequence index is outside the bounded catalog")
    for name in ("repair_timeout", "update_interval", "settle_seconds"):
        value = getattr(args, name)
        if (
            not math.isfinite(value)
            or value < 0
            or name == "repair_timeout"
            and value == 0
        ):
            parser.error(
                name
                + " must be finite and nonnegative (repair timeout must be positive)"
            )
    artifacts = [
        args.output,
        *(
            args.output.with_name(n)
            for n in (
                "sequence-plan.json",
                "sequence-observations.json",
                "semantic-outcome.json",
                "sequence-commands",
            )
        ),
    ]
    if args.plan_only:
        artifacts.extend(
            args.output.with_name(name)
            for name in ("sequence-no-fault.yaml", "sequence-restart.yaml")
        )
    if any(p.exists() or p.is_symlink() for p in artifacts):
        parser.error("sequence output artifacts already exist; choose a fresh output")
    return args, catalog


def run(arguments: Sequence[str], target: SequenceTarget) -> int:
    args, catalog = _arguments(arguments, target)
    selected = catalog[args.sequence_index]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    plan = {
        "schema_version": 1,
        "operator": target.operator,
        "initial": "a",
        "generated": catalog,
        "selected": selected,
        "max_steps": args.max_steps,
        "max_sequences": args.max_sequences,
        "state_values": {k: asdict(v) for k, v in target.states.items()},
        "repair_timeout": args.repair_timeout,
        "update_interval": args.update_interval,
        "settle_seconds": args.settle_seconds,
    }
    args.output.with_name("sequence-plan.json").write_text(
        json.dumps(plan, indent=2) + "\n"
    )
    if args.plan_only:
        for name, fault_plan in sequence_plans(
            controller_label=target.operator,
            parent_key=f"{target.parent_kind}/default/{target.name}",
            selected=selected,
        ).items():
            write_plan(fault_plan, args.output.with_name(name))
        return 0
    sequence = _SequenceRun(target, args)
    with execution(log_dir=args.output.parent / "sequence-commands"):
        try:
            sequence.drive(selected)
        except Exception as error:  # noqa: BLE001  # recorded as the run outcome
            status = (
                "configuration_failed"
                if isinstance(error, ControllerConfigurationError)
                else "semantic_violation"
                if isinstance(error, SemanticViolation)
                else sequence.failure
            )
            sequence.evidence.update(status=status, error=str(error))
            args.output.write_text(str(error) + "\n")
            return 1
        finally:
            sequence.save()
            write_semantic_outcome(args.output, sequence.checks(selected))
    args.output.write_text("FINISH-SIEVE-TEST\n")
    return 0


class _SequenceRun:
    """Drive one declared sequence and keep the evidence of what was seen."""

    def __init__(self, target: SequenceTarget, args: argparse.Namespace) -> None:
        self.target = target
        self.args = args
        self.evidence: Resource = {
            "schema_version": 1,
            "operator": target.operator,
            "status": "running",
            "accepted": [],
            "samples": [],
        }
        self.failure = "setup_failed"
        self.stable_complete = False
        self.accepted: Resource = {}

    def save(self) -> None:
        self.args.output.with_name("sequence-observations.json").write_text(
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
        raise RuntimeError("Timed out: " + description)

    def accept(self, state: str, response: Resource) -> None:
        self.accepted = response
        self.evidence["accepted"].append(
            {
                "state": state,
                "response": response,
                "wall_ns": time.time_ns(),
                "monotonic_ns": time.monotonic_ns(),
            }
        )

    def drive(self, selected: tuple[str, ...]) -> None:
        target, args = self.target, self.args
        self.accept("a", target.setup(self.wait_for))
        self.wait_for(lambda: self.sample("a"), "initial state")
        for index, state in enumerate(selected, 1):
            self.failure = "input_failed"
            self.accept(
                state,
                patch_input(target, self.accepted, f"sequence-{index}-{state}", state),
            )
            self.save()
            self.failure = "convergence_failed"
            if index == 1:
                self.wait_for(partial(self.sample, state), "first sequence update")
            else:
                self.sample(state)
            if index != len(selected):
                time.sleep(args.update_interval)
        stable = StabilityWindow(seconds=args.settle_seconds)

        def converged() -> bool:
            self.sample(selected[-1])
            latest = self.evidence["samples"][-1]
            return stable.observe(
                SemanticVerdict(**latest["verdict"]),
                now_ns=latest["monotonic_ns"],
                epoch=latest["controller_uid"],
            )

        self.wait_for(converged, "stable latest state")
        self.stable_complete = True
        self.evidence["status"] = "passed"

    def sample(self, state: str) -> bool:
        target = self.target
        observation = target.observe()
        verdict = LatestStateMonitor(
            accepted=self.accepted,
            expected_value=target.states[state].effective_value,
        ).observe(**asdict(observation))
        pods = json.loads(
            kubectl("get", "pods", "-l", "sievetag=" + target.operator, "-o", "json")
        )["items"]
        configured = workers_configured(pods, target.worker_argument)
        controller_uid = ready_controller_uid(pods)
        if controller_uid is None and verdict.status != "violation":
            verdict = SemanticVerdict("pending", ("controller_recovery",))
        self.evidence["samples"].append(
            {
                "expected_state": state,
                "accepted_generation": self.accepted["metadata"]["generation"],
                "wall_ns": time.time_ns(),
                "monotonic_ns": time.monotonic_ns(),
                **asdict(observation),
                "verdict": asdict(verdict),
                "controller_pods": pods,
                "controller_configured": configured if pods else None,
                "controller_uid": controller_uid,
            }
        )
        self.save()
        if not configured:
            raise ControllerConfigurationError(
                "controller must run exactly ten reconciliation workers"
            )
        if verdict.status == "violation":
            raise SemanticViolation(", ".join(verdict.reasons))
        return verdict.status == "satisfied"

    def checks(self, selected: tuple[str, ...]) -> dict[str, bool]:
        observed = self.evidence["samples"]

        def never(reason: str) -> bool:
            return bool(observed) and all(
                reason not in s["verdict"]["reasons"] for s in observed
            )

        return {
            "declared_sequence_accepted": len(self.evidence["accepted"])
            == len(selected) + 1,
            "parent_identity": never("parent_identity"),
            "accepted_input": never("accepted_input"),
            "child_ownership": never("child_ownership"),
            "ready_means_latest": never("ready_value"),
            "latest_state_stable": self.stable_complete,
            "ten_workers_in_observed_pods": bool(observed)
            and all(s["controller_configured"] is not False for s in observed),
        }


def workers_configured(pods: list[Resource], worker_argument: str) -> bool:
    """Whether every pod runs one container with exactly the worker argument."""
    flag = worker_argument.split("=", 1)[0]
    return all(
        len(pod["spec"]["containers"]) == 1
        and [
            a
            for a in pod["spec"]["containers"][0].get("args", [])
            if a == flag or a.startswith(flag + "=")
        ]
        == [worker_argument]
        for pod in pods
    )


def ready_controller_uid(pods: list[Resource]) -> str | None:
    """The uid of the only live controller pod, once it is Ready."""
    live = [p for p in pods if not p["metadata"].get("deletionTimestamp")]
    if len(live) == 1 and any(
        c.get("type") == "Ready" and c.get("status") == "True"
        for c in live[0].get("status", {}).get("conditions", [])
    ):
        uid = live[0]["metadata"].get("uid")
        return uid if isinstance(uid, str) else None
    return None
