"""Run one write-denial case against an operator and judge how it copes.

A case blocks some of the operator's API writes for a while, then lifts the
block. The runner proves the block and the lift with server-side dry runs made
as the operator, counts the operator's own denied requests from the API
server's admission metric, and records:

* failure_surfaced: the denial message reached an operator log, an event on
  the parent, or the parent's status while the block held (weak if false)
* no_false_ready: for required writes, the parent did not report ready once
  stable_seconds had passed since the operator first hit the block (strong if
  false); the grace lets the operator write the failed status
* recovered: after the lift the adapter's healthy predicate held for a stable
  window (strong if false)

A case the operator never exercised is recorded but not judged. A harness
problem (an unproven denial or lift, a failed command, failed cleanup) is an
error, not a result.
"""

import argparse
import json
import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from sieve_tool.faults.write_denial import (
    MARKER,
    PROBE_ANNOTATION,
    DenialCase,
    denial_count,
    denied,
    policy_manifests,
)
from sieve_tool.process import Result, execution
from sieve_tool.process import run as run_process
from sieve_tool.workloads.kube import WorkloadError

type Resource = dict[str, Any]
type Verdict = Literal[
    "passed",
    "weak_finding",
    "strong_finding",
    "not_exercised",
    "control_failed",
    "harness_error",
]

FINISH = "FINISH-SIEVE-TEST\n"


@dataclass(frozen=True)
class ProbeResult:
    returncode: int
    output: str


@dataclass(frozen=True)
class OperatorRef:
    namespace: str
    deployment: str
    container: str


@dataclass(frozen=True)
class RunOptions:
    ready_timeout: float = 600
    recovery_timeout: float = 300
    stable_seconds: float = 10
    poll_seconds: float = 2
    proof_timeout: float = 60

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{name} must be finite and positive")


class Clock(Protocol):
    def monotonic(self) -> float: ...

    def wall(self) -> datetime: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def wall(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class Api(Protocol):
    def apply(self, manifest: Resource) -> None: ...

    def delete(self, kind: str, name: str, namespace: str | None = None) -> None: ...

    def probe(self, case: DenialCase, *, as_user: str | None) -> ProbeResult: ...

    def metrics(self) -> str: ...

    def events(self, uid: str, namespace: str | None) -> list[Resource]: ...

    def operator_log(self, operator: OperatorRef, since: datetime) -> list[str]: ...


class DenialAdapter(Protocol):
    """Operator-specific rules. The runner owns timing, proofs and verdicts."""

    operator_username: str
    operator: OperatorRef

    def prepare(self, case: DenialCase, api: Any) -> None:
        """Create prerequisites, but not the parent."""

    def create_parent(self, case: DenialCase, api: Any) -> None: ...

    def parent(self, case: DenialCase, api: Any) -> Resource | None: ...

    def parent_ready(self, case: DenialCase, parent: Resource | None) -> bool: ...

    def baseline_ready(self, case: DenialCase, api: Any) -> bool: ...

    def trigger(self, case: DenialCase, api: Any) -> None:
        """Change the parent so the operator must make the denied write."""

    def healthy(self, case: DenialCase, api: Any) -> bool:
        """The converged state the operator must reach once writes succeed."""


class CaseSource(DenialAdapter, Protocol):
    # Field managers the operator writes with; empty to discover them.
    field_managers: tuple[str, ...]
    # The case whose setup the catalog run uses.
    catalog_case: str

    def cases(self) -> Sequence[DenialCase]: ...


class Kubectl(Protocol):
    def kubectl(
        self, *arguments: str, input: str | None = None, check: bool = True
    ) -> Any: ...


def _final_view(case: DenialCase, adapter: DenialAdapter, api: Any) -> Resource:
    """The parent's status and the adapter's view of its children, for triage.

    Best effort: a failure here is recorded in the view, never raised.
    """
    view: Resource = {}
    try:
        parent = adapter.parent(case, api)
        view["parentStatus"] = None if parent is None else parent.get("status")
    except Exception as error:  # noqa: BLE001  # best-effort triage view
        view["parentStatus"] = {"error": f"{type(error).__name__}: {error}"}
    describe = getattr(adapter, "describe", None)
    if describe is not None:
        try:
            view["adapter"] = describe(case, api)
        except Exception as error:  # noqa: BLE001  # best-effort triage view
            view["adapter"] = {"error": f"{type(error).__name__}: {error}"}
    return view


class KubectlApi:
    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd

    def kubectl(
        self, *arguments: str, input: str | None = None, check: bool = True
    ) -> Result:
        result = run_process(
            ["kubectl", *arguments],
            operation="write-denial kubectl",
            input=input,
            cwd=self.cwd,
            capture_output=True,
            check=False,
            timeout=60,
        )
        if check and result.returncode:
            raise WorkloadError(
                f"kubectl {' '.join(arguments)} failed ({result.returncode}): "
                f"{(result.stderr or result.stdout).strip()}"
            )
        return result

    def apply(self, manifest: Resource) -> None:
        self.kubectl(
            "apply",
            "--server-side",
            "--force-conflicts",
            "--field-manager=sieve-write-denial",
            "-f",
            "-",
            input=json.dumps(manifest),
        )

    def delete(self, kind: str, name: str, namespace: str | None = None) -> None:
        scope = ["--namespace", namespace] if namespace else []
        self.kubectl("delete", kind, name, *scope, "--ignore-not-found", "--wait=false")

    def get(
        self, kind: str, name: str, namespace: str | None = None
    ) -> Resource | None:
        scope = ["--namespace", namespace] if namespace else []
        raw = self.kubectl(
            "get", kind, name, *scope, "--ignore-not-found", "-o", "json"
        ).stdout
        return json.loads(raw) if raw.strip() else None

    def probe(self, case: DenialCase, *, as_user: str | None) -> ProbeResult:
        rule = case.rules[case.probe.rule]
        scope = ["--namespace", rule.namespace] if rule.namespace else []
        identity = [f"--as={as_user}"] if as_user else []
        payload = None
        if case.probe.operation == "CREATE":
            command = ["create", "-f", "-", "--dry-run=server", "-o", "name"]
            payload = json.dumps(case.probe.manifest)
        elif case.probe.operation == "UPDATE":
            patch = {"metadata": {"annotations": {PROBE_ANNOTATION: "probe"}}}
            command = [
                "patch",
                rule.kubectl_resource(),
                case.probe.name,
                "--type=merge",
                "-p",
                json.dumps(patch),
                "--dry-run=server",
            ]
            if rule.subresource:
                command.append("--subresource=" + rule.subresource)
        else:
            command = [
                "delete",
                rule.kubectl_resource(),
                case.probe.name,
                "--dry-run=server",
                "--wait=false",
            ]
        result = self.kubectl(*command, *scope, *identity, input=payload, check=False)
        return ProbeResult(result.returncode, result.stdout + result.stderr)

    def metrics(self) -> str:
        return self.kubectl("get", "--raw", "/metrics").stdout

    def events(self, uid: str, namespace: str | None) -> list[Resource]:
        scope = ["--namespace", namespace] if namespace else ["--all-namespaces"]
        raw = self.kubectl(
            "get",
            "events",
            *scope,
            "--field-selector",
            "involvedObject.uid=" + uid,
            "-o",
            "json",
        ).stdout
        items: list[Resource] = json.loads(raw).get("items") or []
        return items

    def operator_log(self, operator: OperatorRef, since: datetime) -> list[str]:
        raw = self.kubectl(
            "logs",
            "deployment/" + operator.deployment,
            "--namespace",
            operator.namespace,
            "--container",
            operator.container,
            "--timestamps",
            "--since-time=" + since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ).stdout
        return raw.splitlines()


def _lifted(result: ProbeResult) -> bool:
    """The operator's probe is no longer denied by any admission policy.

    After the lift the operator may already have made the write, so a dry-run
    create can say AlreadyExists and a delete NotFound. Any other failure is
    not accepted as proof.
    """
    text = result.output
    if "ValidatingAdmissionPolicy" in text:
        return False
    return result.returncode == 0 or bool(
        re.search(r"already exists|AlreadyExists|NotFound|not found", text)
    )


def _uid(resource: Resource | None) -> str | None:
    if resource is None:
        return None
    value = resource.get("metadata", {}).get("uid")
    return value if isinstance(value, str) else None


def condition_summary(resource: Resource | None) -> list[dict[str, Any]] | None:
    """The parent's conditions, short enough to record on every sample."""
    if resource is None:
        return None
    conditions = resource.get("status", {}).get("conditions")
    if not isinstance(conditions, list):
        return None
    summary = []
    for condition in conditions:
        if not isinstance(condition, dict):
            continue
        message = condition.get("message")
        summary.append(
            {
                "type": condition.get("type"),
                "status": condition.get("status"),
                "reason": condition.get("reason"),
                "message": message[:200] if isinstance(message, str) else None,
            }
        )
    return summary


@dataclass
class _Observed:
    """What the poll loop saw while the operator's writes were denied."""

    false_ready: bool = False
    status_marker: bool = False
    parent_uids: dict[str, str | None] = field(default_factory=dict)


class _CaseRun:
    """One write-denial case: its clock, its samples file and its evidence."""

    def __init__(
        self,
        case: DenialCase,
        adapter: DenialAdapter,
        api: Api,
        directory: Path,
        options: RunOptions,
        clock: Clock,
        evidence: dict[str, Any],
    ) -> None:
        self.case, self.adapter, self.api = case, adapter, api
        self.options, self.clock, self.evidence = options, clock, evidence
        self.samples_path = directory / "write-denial-samples.jsonl"
        self.samples_path.write_text("")
        self.started = clock.monotonic()
        self.proofs: dict[str, Any] = {}

    def elapsed(self) -> float:
        return round(self.clock.monotonic() - self.started, 3)

    def sample(self, phase: str, **values: Any) -> None:
        with self.samples_path.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {"phase": phase, "t": self.elapsed(), **values}, sort_keys=True
                )
                + "\n"
            )

    def wait(self, predicate: Callable[[], bool], timeout: float, phase: str) -> bool:
        clock = self.clock
        end = clock.monotonic() + timeout
        while True:
            ok = predicate()
            self.sample(phase, ok=ok)
            if ok:
                return True
            if clock.monotonic() >= end:
                return False
            clock.sleep(min(self.options.poll_seconds, max(0, end - clock.monotonic())))

    def stable(self, predicate: Callable[[], bool], timeout: float, phase: str) -> bool:
        clock = self.clock
        end = clock.monotonic() + timeout
        since: float | None = None
        while True:
            ok = predicate()
            now = clock.monotonic()
            self.sample(phase, ok=ok)
            if not ok:
                since = None
            elif since is None:
                since = now
            if since is not None and now - since >= self.options.stable_seconds:
                self.evidence.setdefault("timings", {})[phase + "Seconds"] = round(
                    since - (end - timeout), 3
                )
                return True
            if now >= end:
                return False
            clock.sleep(self.options.poll_seconds)

    def count(self) -> int:
        return denial_count(self.api.metrics(), self.case.policy_name)

    def healthy(self) -> bool:
        return self.adapter.healthy(self.case, self.api)

    def start(self) -> None:
        """Create the parent, or change it, so the operator has work to do."""
        if self.case.kind == "create-at-start":
            self.adapter.create_parent(self.case, self.api)
        else:
            self.adapter.trigger(self.case, self.api)

    def baseline(self) -> None:
        case, adapter, api = self.case, self.adapter, self.api
        adapter.prepare(case, api)
        if case.kind == "create-at-start":
            return
        adapter.create_parent(case, api)
        if not self.wait(
            lambda: adapter.baseline_ready(case, api),
            self.options.ready_timeout,
            "baseline",
        ):
            raise WorkloadError("baseline did not become ready")

    def control(self) -> tuple[dict[str, bool], Verdict]:
        self.start()
        recovered = self.stable(self.healthy, self.options.ready_timeout, "recovery")
        return {"recovered": recovered}, "passed" if recovered else "control_failed"

    def prove(
        self,
        name: str,
        check: Callable[[ProbeResult], bool],
        phase: str,
        failure: str,
    ) -> None:
        """Probe as the operator until check passes, and keep the last probe."""
        proof: list[ProbeResult] = []

        def proven() -> bool:
            result = self.api.probe(self.case, as_user=self.adapter.operator_username)
            proof[:] = [result]
            return check(result)

        passed = self.wait(proven, self.options.proof_timeout, phase)
        self.proofs[name] = vars(proof[0])
        if not passed:
            raise WorkloadError(failure)

    def denied(self) -> tuple[dict[str, bool] | None, Verdict]:
        """Deny the operator's writes, watch it, lift the denial, and judge."""
        case, adapter, api = self.case, self.adapter, self.api
        self.evidence["proofs"] = self.proofs
        self.prove(
            "denied",
            lambda result: denied(result.output, case),
            "proof",
            "denial not effective within proof timeout",
        )
        allowed = api.probe(case, as_user=None)
        self.proofs["harnessAllowed"] = vars(allowed)
        if allowed.returncode != 0:
            raise WorkloadError("denial also blocks the harness user")
        after_proof = self.count()
        since = self.clock.wall()
        self.evidence["deniedAt"] = since.isoformat()
        self.start()
        observed = self.observe(after_proof)
        before_lift = self.count()
        self.evidence["denials"] = {
            "afterProof": after_proof,
            "beforeLift": before_lift,
        }
        surfaced = self.surfaced(observed, since)

        _, lift = policy_manifests(case, adapter.operator_username, "Audit")
        api.apply(lift)
        self.prove(
            "lifted", _lifted, "lift", "denial lift not confirmed within proof timeout"
        )
        recovered = self.stable(self.healthy, self.options.recovery_timeout, "recovery")
        self.evidence["recovery"] = {
            "recovered": recovered,
            "final": _final_view(case, adapter, api),
        }
        if before_lift <= after_proof:
            return None, "not_exercised"
        checks = {"write_attempted": True, "failure_surfaced": surfaced}
        if case.required:
            checks["no_false_ready"] = not observed.false_ready
        checks["recovered"] = recovered
        if not recovered or observed.false_ready:
            return checks, "strong_finding"
        if not surfaced:
            return checks, "weak_finding"
        return checks, "passed"

    def observe(self, after_proof: int) -> _Observed:
        """Poll the parent for the whole denial window."""
        case, clock, options = self.case, self.clock, self.options
        observed = _Observed()
        end = clock.monotonic() + case.deny_seconds
        first_attempt_seen: float | None = None
        while True:
            parent = self.adapter.parent(case, self.api)
            ready = self.adapter.parent_ready(case, parent)
            attempts = self.count() - after_proof
            if parent is not None and (uid := _uid(parent)) is not None:
                observed.parent_uids[uid] = parent["metadata"].get("namespace")
            if parent is not None and MARKER in json.dumps(parent.get("status")):
                observed.status_marker = True
            if attempts > 0 and first_attempt_seen is None:
                first_attempt_seen = clock.monotonic()
            # Allow the operator stable_seconds to write the failed status;
            # until then the parent may still show the status it had.
            if (
                case.required
                and ready
                and first_attempt_seen is not None
                and clock.monotonic() - first_attempt_seen >= options.stable_seconds
            ):
                observed.false_ready = True
            conditions = condition_summary(parent)
            if conditions is None:
                self.sample("denied", ready=ready, attempts=attempts)
            else:
                self.sample(
                    "denied", ready=ready, attempts=attempts, conditions=conditions
                )
            if clock.monotonic() >= end:
                return observed
            clock.sleep(min(options.poll_seconds, end - clock.monotonic()))

    def surfaced(self, observed: _Observed, since: datetime) -> bool:
        """Record where the denial showed up: events, operator log or status."""
        events = [
            event
            for uid, namespace in observed.parent_uids.items()
            for event in self.api.events(uid, namespace)
            if MARKER in str(event.get("message", ""))
        ]
        log_lines = [
            line
            for line in self.api.operator_log(self.adapter.operator, since)
            if MARKER in line
        ]
        self.evidence["surfaced"] = {
            "events": events,
            "logLines": log_lines[:50],
            "logLineCount": len(log_lines),
            "status": observed.status_marker,
        }
        return bool(events or log_lines or observed.status_marker)


def run_case(
    case: DenialCase,
    adapter: DenialAdapter,
    api: Api,
    output: Path,
    *,
    options: RunOptions | None = None,
    control: bool = False,
    clock: Clock | None = None,
) -> int:
    options = options or RunOptions()
    directory = output.parent
    evidence: dict[str, Any] = {
        "schema_version": 1,
        "caseId": case.case_id,
        "case": case.model_dump(mode="json"),
        "control": control,
        "operatorUser": adapter.operator_username,
        "options": vars(options),
        "status": "error",
        "verdict": "harness_error",
    }
    run = _CaseRun(
        case, adapter, api, directory, options, clock or SystemClock(), evidence
    )
    policy_created = False
    checks: dict[str, bool] | None = None
    verdict: Verdict = "harness_error"
    try:
        run.baseline()
        if control:
            checks, verdict = run.control()
        else:
            policy, binding = policy_manifests(case, adapter.operator_username, "Deny")
            api.apply(policy)
            policy_created = True
            api.apply(binding)
            checks, verdict = run.denied()
        evidence["status"] = "completed"
    # Any failure is a harness error for this case and is recorded as such.
    except Exception as error:  # noqa: BLE001
        evidence["error"] = f"{type(error).__name__}: {error}"
        checks = None
        verdict = "harness_error"
    finally:
        if policy_created:
            try:
                api.delete("validatingadmissionpolicybinding", case.policy_name)
                api.delete("validatingadmissionpolicy", case.policy_name)
            except Exception as error:  # noqa: BLE001  # recorded as a harness error
                evidence["status"] = "error"
                evidence["error"] = (
                    evidence.get("error", "") + f" cleanup failed: {error}"
                ).strip()
                checks = None
                verdict = "harness_error"

    evidence["verdict"] = verdict
    evidence["checks"] = checks
    evidence["elapsedSeconds"] = run.elapsed()
    _write_outcome(directory, evidence, checks)
    if evidence["status"] == "completed":
        output.write_text(FINISH)
        return 0
    output.write_text(evidence.get("error", "harness error") + "\n")
    return 1


def _write_outcome(
    directory: Path, evidence: dict[str, Any], checks: dict[str, bool] | None
) -> None:
    (directory / "write-denial.json").write_text(
        json.dumps(evidence, indent=2, sort_keys=True, default=str) + "\n"
    )
    if checks is None:
        return
    (directory / "semantic-outcome.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "checks": [
                    {"name": name, "passed": passed} for name, passed in checks.items()
                ],
            },
            indent=2,
        )
        + "\n"
    )


# Objects the catalog never lists: they are records, not operator state.
CATALOG_SKIP = ("events", "events.events.k8s.io")


def run_catalog(
    adapter: CaseSource,
    api: Kubectl,
    output: Path,
    *,
    options: RunOptions | None = None,
    clock: Clock | None = None,
) -> int:
    """Set up the catalog case without any denial and list what was written."""
    from sieve_tool.workloads.write_catalog import catalog_entries, covering_cases

    options = options or RunOptions()
    clock = clock or SystemClock()
    cases = list(adapter.cases())
    case = next(c for c in cases if c.case_id == adapter.catalog_case)
    evidence: dict[str, Any] = {"schema_version": 1, "catalogCase": case.case_id}
    try:
        adapter.prepare(case, api)
        adapter.create_parent(case, api)
        end = clock.monotonic() + options.ready_timeout
        while not adapter.baseline_ready(case, api):
            if clock.monotonic() >= end:
                raise WorkloadError("catalog baseline did not become ready")
            clock.sleep(options.poll_seconds)
        names = api.kubectl("api-resources", "--verbs=list,get", "-o", "name").stdout
        entries: list[Resource] = []
        for name in names.split():
            if name in CATALOG_SKIP:
                continue
            listing = api.kubectl(
                "get", name, "--all-namespaces", "--show-managed-fields", "-o", "json"
            )
            items = json.loads(listing.stdout).get("items") or []
            entries.extend(catalog_entries(name, items, adapter.field_managers))
        for entry in entries:
            entry["coveredBy"] = covering_cases(entry, cases)
        entries.sort(
            key=lambda e: (e["group"], e["resource"], e["namespace"] or "", e["name"])
        )
        evidence.update(
            entries=entries,
            uncovered=sum(1 for entry in entries if not entry["coveredBy"]),
            status="completed",
        )
    except Exception as error:  # noqa: BLE001  # recorded as the catalog outcome
        evidence.update(status="error", error=f"{type(error).__name__}: {error}")
    (output.parent / "write-catalog.json").write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    )
    if evidence["status"] == "completed":
        output.write_text(FINISH)
        return 0
    output.write_text(str(evidence["error"]) + "\n")
    return 1


def main(argv: Sequence[str], adapter: CaseSource) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload")
    parser.add_argument("output", type=Path)
    parser.add_argument("--deny-seconds", type=float)
    parser.add_argument("--ready-timeout", type=float, default=600)
    parser.add_argument("--recovery-timeout", type=float, default=300)
    parser.add_argument("--stable-seconds", type=float, default=10)
    parser.add_argument("--poll-seconds", type=float, default=2)
    parser.add_argument("--proof-timeout", type=float, default=60)
    args = parser.parse_args(argv)
    if args.workload == "write-denial-catalog":
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with execution(log_dir=args.output.parent / "write-denial-commands"):
            return run_catalog(
                adapter,
                KubectlApi(args.output.parent),
                args.output,
                options=RunOptions(
                    ready_timeout=args.ready_timeout, poll_seconds=args.poll_seconds
                ),
            )
    selected = re.fullmatch(r"write-denial-(control-)?([a-z0-9-]+)", args.workload)
    cases = {case.case_id: case for case in adapter.cases()}
    if selected is None or selected[2] not in cases:
        parser.error(
            f"unknown write-denial workload {args.workload!r}; cases: "
            + ", ".join(sorted(cases))
        )
    try:
        options = RunOptions(
            ready_timeout=args.ready_timeout,
            recovery_timeout=args.recovery_timeout,
            stable_seconds=args.stable_seconds,
            poll_seconds=args.poll_seconds,
            proof_timeout=args.proof_timeout,
        )
    except ValueError as error:
        parser.error(str(error))
    case = cases[selected[2]]
    if args.deny_seconds is not None:
        case = DenialCase.model_validate(
            {**case.model_dump(), "deny_seconds": args.deny_seconds}
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with execution(log_dir=args.output.parent / "write-denial-commands"):
        return run_case(
            case,
            adapter,
            KubectlApi(args.output.parent),
            args.output,
            options=options,
            control=selected[1] is not None,
        )
