"""kubectl access, polling and evidence files shared by controller workloads.

Workloads call kubectl as a subprocess so that the same commands run against a
kind cluster and against the fake kubectl scripts used by the tests.
"""

import json
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from sieve_tool.paths import repository_root
from sieve_tool.process import Result
from sieve_tool.process import run as run_process

type Resource = dict[str, Any]

FINISHED = "FINISH-SIEVE-TEST\n"


class WorkloadError(RuntimeError):
    """The workload could not establish its required evidence."""


def kubectl(*arguments: str, payload: Resource | None = None) -> str:
    """Run kubectl in the default namespace and return its standard output."""
    return run_process(
        ["kubectl", "--namespace", "default", *arguments],
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        category="request",
        operation="managed-child repair kubectl",
        cwd=repository_root(),
    ).stdout


def get(kind: str, name: str) -> Resource | None:
    raw = kubectl("get", kind, name, "--ignore-not-found", "-o", "json")
    return json.loads(raw) if raw.strip() else None


def apply(manifest: Resource) -> Resource:
    response: Resource = json.loads(
        kubectl("apply", "-f", "-", "-o", "json", payload=manifest)
    )
    return response


def patch(kind: str, name: str, value: Resource, *, status: bool = False) -> Resource:
    """Merge-patch an object, or its status subresource."""
    response: Resource = json.loads(
        kubectl(
            "patch",
            kind,
            name,
            "--type=merge",
            "-p",
            json.dumps(value),
            *(["--subresource=status"] if status else []),
            "-o",
            "json",
        )
    )
    return response


def run_kubectl(
    command: Sequence[str],
    *,
    cwd: Path,
    operation: str,
    payload: Resource | None = None,
    check: bool = True,
) -> Result:
    """Run a full kubectl command line; raise WorkloadError on failure if checked."""
    result = run_process(
        list(command),
        operation=operation,
        input=None if payload is None else json.dumps(payload),
        cwd=cwd,
        capture_output=True,
        check=False,
        timeout=60,
    )
    if check and result.returncode:
        raise WorkloadError(
            f"{' '.join(command)} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result


def parse_object(result: Result) -> Resource | None:
    """Decode `kubectl get --ignore-not-found -o json` output."""
    return json.loads(result.stdout) if result.stdout.strip() else None


def ready(resource: Resource | None) -> bool:
    """The object has a current Ready=True condition."""
    return resource is not None and any(
        c.get("type") == "Ready"
        and c.get("status") == "True"
        and c.get("observedGeneration", resource["metadata"].get("generation"))
        == resource["metadata"].get("generation")
        for c in resource.get("status", {}).get("conditions", [])
    )


def owned_by(child: Resource, parent: Resource) -> bool:
    """The parent is the child's controller owner, matched by UID."""
    return any(
        ref.get("uid") == parent["metadata"]["uid"]
        and ref.get("kind") == parent["kind"]
        and ref.get("name") == parent["metadata"]["name"]
        and ref.get("controller") is True
        for ref in child["metadata"].get("ownerReferences", [])
    )


def controller_owner_uid(
    resource: Resource | None, *, kind: str, name: str
) -> str | None:
    """The UID of the controller owner with this kind and name, if any."""
    if resource is None:
        return None
    for owner in resource.get("metadata", {}).get("ownerReferences") or []:
        if (
            owner.get("kind") == kind
            and owner.get("name") == name
            and owner.get("controller") is True
        ):
            uid = owner.get("uid")
            return uid if isinstance(uid, str) else None
    return None


def wait_until(
    predicate: Callable[[], bool],
    description: str,
    *,
    timeout: float = 300,
    poll_seconds: float = 2,
) -> None:
    """Poll until the predicate holds."""
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= end:
            raise WorkloadError(f"timed out waiting for {description}")
        time.sleep(poll_seconds)


class Observer(Protocol):
    def observe(self, phase: str) -> Resource: ...


def wait_for(
    observer: Observer,
    phase: str,
    timeout: float,
    poll_seconds: float,
    predicate: Callable[[Resource], bool],
    *,
    settle_seconds: float = 0,
    stability_key: Callable[[Resource], object] | None = None,
) -> Resource:
    """Record samples until the predicate holds for the whole settle period.

    With a stability key, the settle period restarts whenever the key changes.
    At least one sample is always taken.
    """
    end = time.monotonic() + timeout
    stable_since: float | None = None
    stable_value: object | None = None
    while True:
        sample = observer.observe(phase)
        now = time.monotonic()
        value = stability_key(sample) if stability_key else None
        if predicate(sample):
            if stable_since is None or value != stable_value:
                stable_since, stable_value = now, value
            if now - stable_since >= settle_seconds:
                return sample
        else:
            stable_since = stable_value = None
        if now >= end:
            raise WorkloadError(
                f"timed out waiting for {phase}; last sample: "
                + json.dumps(sample, sort_keys=True)
            )
        time.sleep(min(poll_seconds, max(0, end - time.monotonic())))


def write_semantic_outcome(output: Path, checks: dict[str, bool]) -> None:
    """Write the application checks next to the workload log."""
    output.with_name("semantic-outcome.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "checks": [
                    {"name": name, "passed": passed} for name, passed in checks.items()
                ],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def record_outcome(
    output: Path,
    evidence_name: str,
    evidence: Resource,
    *,
    completed: bool,
    failure: str | None = None,
) -> None:
    """Save evidence, its checks and the workload marker.

    A failure is written to the workload log only when observations exist, so
    that a run that never reached the cluster is not mistaken for a result.
    """
    output.with_name(evidence_name).write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    )
    if checks := evidence.get("checks"):
        write_semantic_outcome(output, checks)
    if completed:
        output.write_text(FINISHED)
    elif failure is not None and evidence.get("observations"):
        output.write_text("FAILED-SIEVE-TEST: " + failure + "\n")


def admission_policy(
    name: str,
    rules: list[Resource],
    expression: str,
    message: str,
    *,
    action: str = "Deny",
) -> tuple[Resource, Resource]:
    """A ValidatingAdmissionPolicy and its binding for a synthetic denial."""
    policy = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": name},
        "spec": {
            "failurePolicy": "Fail",
            "matchConstraints": {"resourceRules": rules},
            "validations": [{"expression": expression, "message": message}],
        },
    }
    binding = {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": name},
        "spec": {"policyName": name, "validationActions": [action]},
    }
    return policy, binding
