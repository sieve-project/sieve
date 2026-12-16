"""Check that a failed default-metrics copy does not block the primary Lease."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sieve_tool.process import Result, execution
from sieve_tool.process import run as run_process

OPERATOR_NAMESPACE = "default"
NAMESPACE = "sieve-metrics"
CLUSTER = "sieve-db"
PRIMARY_POD = f"{CLUSTER}-1"
METRICS_CONFIGMAP = "cnpg-default-monitoring"
QUOTA = "sieve-configmaps"
PROBE = "sieve-quota-probe"
BLOCK_ENV = "SIEVE_CNPG_BLOCK_DEFAULT_MONITORING"
LEASE_WAIT_LOG = "Primary lease not yet acquired"
DEFAULT_POSTGRES_IMAGE = "ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie"


class WorkloadError(RuntimeError):
    """The workload could not establish the required evidence."""


class Recorder:
    def __init__(self, output: Path) -> None:
        self.output = output
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.observations = output.with_name("metrics-lease-observations.jsonl")

    def kubectl(
        self,
        *arguments: str,
        payload: dict[str, Any] | None = None,
        check: bool = True,
        namespace: str | None = None,
    ) -> Result:
        command = ["kubectl"]
        if namespace:
            command.extend(["--namespace", namespace])
        command.extend(arguments)
        result = run_process(
            command,
            operation="cloudnative-pg kubectl",
            input=None if payload is None else json.dumps(payload),
            cwd=self.output.parent,
            capture_output=True,
            check=False,
            timeout=60,
        )
        if check and result.returncode:
            raise WorkloadError(
                f"kubectl {' '.join(arguments)} failed ({result.returncode}): "
                f"{result.stderr.strip()}"
            )
        return result

    def object(
        self, kind: str, name: str, *, namespace: str | None = None
    ) -> dict[str, Any] | None:
        result = self.kubectl(
            "get", kind, name, "--ignore-not-found", "-o", "json", namespace=namespace
        )
        if not result.stdout.strip():
            return None
        return json.loads(result.stdout)

    def operator_pod(self) -> str:
        result = self.kubectl(
            "get",
            "pods",
            "-l",
            "app.kubernetes.io/name=cloudnative-pg",
            "-o",
            "json",
            namespace=OPERATOR_NAMESPACE,
        )
        pods = json.loads(result.stdout).get("items") or []
        if not pods:
            raise WorkloadError("CloudNativePG operator Pod is missing")
        return sorted(pods, key=lambda pod: pod["metadata"]["name"])[0]["metadata"][
            "name"
        ]

    def operator_log(self) -> str:
        return self.kubectl(
            "logs",
            self.operator_pod(),
            "--container",
            "manager",
            namespace=OPERATOR_NAMESPACE,
        ).stdout

    def primary_log(self) -> str:
        result = self.kubectl(
            "logs",
            PRIMARY_POD,
            "--container",
            "postgres",
            namespace=NAMESPACE,
            check=False,
        )
        return result.stdout if result.returncode == 0 else ""

    def observe(self, phase: str) -> dict[str, Any]:
        sample = {
            "phase": phase,
            "monotonicNS": time.monotonic_ns(),
            "cluster": self.object(
                "clusters.postgresql.cnpg.io", CLUSTER, namespace=NAMESPACE
            ),
            "lease": self.object("lease", CLUSTER, namespace=NAMESPACE),
            "metricsConfigMap": self.object(
                "configmap", METRICS_CONFIGMAP, namespace=NAMESPACE
            ),
        }
        with self.observations.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(sample, sort_keys=True) + "\n")
        return sample


def ready(cluster: dict[str, Any] | None) -> bool:
    if cluster is None:
        return False
    return any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in cluster.get("status", {}).get("conditions") or []
    )


def poll(
    recorder: Recorder,
    phase: str,
    timeout: float,
    poll_seconds: float,
    predicate: Callable[[dict[str, Any]], bool],
) -> tuple[dict[str, Any], bool]:
    """Sample until the predicate holds or the timeout ends; never raise on timeout."""
    end = time.monotonic() + timeout
    while True:
        sample = recorder.observe(phase)
        if predicate(sample):
            return sample, True
        if time.monotonic() >= end:
            return sample, False
        time.sleep(min(poll_seconds, max(0, end - time.monotonic())))


def apply(recorder: Recorder, manifest: dict[str, Any]) -> dict[str, Any]:
    result = recorder.kubectl("apply", "-f", "-", "-o", "json", payload=manifest)
    return json.loads(result.stdout)


def apply_cluster(
    recorder: Recorder,
    manifest: dict[str, Any],
    timeout: float,
    poll_seconds: float,
    evidence: dict[str, Any],
) -> dict[str, Any]:
    """Retry only while the operator's admission webhook is not yet serving."""
    end = time.monotonic() + timeout
    while True:
        result = recorder.kubectl(
            "apply", "-f", "-", "-o", "json", payload=manifest, check=False
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        message = (result.stderr or result.stdout).strip()
        if "failed calling webhook" not in message or time.monotonic() >= end:
            raise WorkloadError(f"Cluster apply failed: {message}")
        evidence.setdefault("clusterApplyRetries", []).append(message)
        time.sleep(min(poll_seconds, max(0, end - time.monotonic())))


def namespace_manifest() -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}}


def quota_manifest() -> dict[str, Any]:
    # kube-root-ca.crt already uses the single ConfigMap slot.
    return {
        "apiVersion": "v1",
        "kind": "ResourceQuota",
        "metadata": {"name": QUOTA, "namespace": NAMESPACE},
        "spec": {"hard": {"count/configmaps": "1"}},
    }


def cluster_manifest(image: str) -> dict[str, Any]:
    return {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Cluster",
        "metadata": {"name": CLUSTER, "namespace": NAMESPACE},
        "spec": {"instances": 1, "imageName": image, "storage": {"size": "1Gi"}},
    }


def validate_operator(recorder: Recorder) -> dict[str, Any]:
    deployment = recorder.object(
        "deployment", "cnpg-controller-manager", namespace=OPERATOR_NAMESPACE
    )
    if deployment is None:
        raise WorkloadError("CloudNativePG operator Deployment is missing")
    if deployment.get("spec", {}).get("replicas") != 1:
        raise WorkloadError("experiment requires one operator replica")
    containers = deployment["spec"]["template"]["spec"]["containers"]
    manager = next((c for c in containers if c.get("name") == "manager"), None)
    env = {
        item.get("name"): item.get("value") for item in (manager or {}).get("env") or []
    }
    if env.get("MONITORING_QUERIES_CONFIGMAP") != METRICS_CONFIGMAP:
        raise WorkloadError(
            "operator must copy the default monitoring ConfigMap "
            f"(MONITORING_QUERIES_CONFIGMAP={METRICS_CONFIGMAP})"
        )
    return deployment


def quota_probe(
    recorder: Recorder, timeout: float, poll_seconds: float
) -> dict[str, Any]:
    """Poll a server-side dry-run ConfigMap create until the quota rejects it."""
    end = time.monotonic() + timeout
    attempts = 0
    while True:
        attempts += 1
        result = recorder.kubectl(
            "create",
            "configmap",
            PROBE,
            "--dry-run=server",
            namespace=NAMESPACE,
            check=False,
        )
        text = result.stdout + result.stderr
        if result.returncode != 0 and "exceeded quota" in text and QUOTA in text:
            return {
                "denied": True,
                "attempts": attempts,
                "returncode": result.returncode,
                "stderr": result.stderr,
            }
        if result.returncode != 0:
            raise WorkloadError(
                "quota probe failed for an unrelated reason: " + text.strip()
            )
        if time.monotonic() >= end:
            raise WorkloadError("timed out waiting for the ConfigMap quota to apply")
        time.sleep(min(poll_seconds, max(0, end - time.monotonic())))


def failure_reports(recorder: Recorder) -> dict[str, Any]:
    """Collect every place the operator could report the failed copy."""
    log_lines = [
        line
        for line in recorder.operator_log().splitlines()
        if METRICS_CONFIGMAP in line and '"level":"error"' in line.replace(" ", "")
    ]
    events = (
        json.loads(
            recorder.kubectl("get", "events", "-o", "json", namespace=NAMESPACE).stdout
        ).get("items")
        or []
    )
    warnings = [
        event
        for event in events
        if event.get("type") == "Warning"
        and event.get("involvedObject", {}).get("kind") == "Cluster"
        and "monitoring" in (event.get("message") or "")
    ]
    return {"logLines": log_lines, "warningEvents": warnings}


def record_outcome(output: Path, evidence: dict[str, Any], *, completed: bool) -> None:
    output.with_name("cnpg-metrics-lease.json").write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n"
    )
    if checks := evidence.get("checks"):
        output.with_name("semantic-outcome.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "checks": [
                        {"name": name, "passed": passed}
                        for name, passed in checks.items()
                    ],
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
    if completed:
        output.write_text("FINISH-SIEVE-TEST\n")


def run(args: argparse.Namespace, evidence: dict[str, Any]) -> None:
    recorder = Recorder(args.output)
    validate_operator(recorder)
    block = os.environ.get(BLOCK_ENV) == "1"
    evidence["faultMode"] = "configmap-quota" if block else "none"
    evidence["postgresImage"] = args.postgres_image

    apply(recorder, namespace_manifest())
    evidence["quotaProbe"] = None
    if block:
        apply(recorder, quota_manifest())
        evidence["quotaProbe"] = quota_probe(
            recorder, args.recovery_timeout, args.poll_seconds
        )

    apply_cluster(
        recorder,
        cluster_manifest(args.postgres_image),
        args.ready_timeout,
        args.poll_seconds,
        evidence,
    )
    started = time.monotonic()
    sample, became_ready = poll(
        recorder,
        "bootstrap",
        args.ready_timeout,
        args.poll_seconds,
        lambda s: ready(s["cluster"]) and s["lease"] is not None,
    )
    evidence["readySeconds"] = (
        round(time.monotonic() - started, 1) if became_ready else None
    )
    evidence["afterBootstrap"] = sample
    reports = failure_reports(recorder)
    evidence["operatorFailureLog"] = "\n".join(reports["logLines"])
    evidence["warningEvents"] = reports["warningEvents"]
    evidence["primaryWaitingOnLease"] = LEASE_WAIT_LOG in recorder.primary_log()

    checks = {
        "primary_lease_created": sample["lease"] is not None,
        "cluster_ready": ready(sample["cluster"]),
    }
    if block:
        # The quota must still block the copy, or the run did not test the fault.
        evidence["faultEffective"] = (
            sample["metricsConfigMap"] is None
            and quota_probe(recorder, args.recovery_timeout, args.poll_seconds)[
                "denied"
            ]
        )
        if not evidence["faultEffective"]:
            raise WorkloadError("default monitoring ConfigMap was not blocked")
        checks["metrics_failure_reported"] = bool(
            reports["logLines"] or reports["warningEvents"]
        )
    else:
        checks["default_monitoring_copied"] = sample["metricsConfigMap"] is not None
    evidence["checks"] = checks
    evidence["semantic_status"] = "passed" if all(checks.values()) else "failed"

    evidence["recovery"] = None
    if block:
        recorder.kubectl(
            "delete", "resourcequota", QUOTA, "--ignore-not-found", namespace=NAMESPACE
        )
        lifted = time.monotonic()
        after, recovered = poll(
            recorder,
            "recovery",
            args.recovery_timeout,
            args.poll_seconds,
            lambda s: (
                ready(s["cluster"])
                and s["lease"] is not None
                and s["metricsConfigMap"] is not None
            ),
        )
        evidence["recovery"] = {
            "recovered": recovered,
            "seconds": round(time.monotonic() - lifted, 1),
            "ready": ready(after["cluster"]),
            "lease": after["lease"] is not None,
            "default_monitoring_copied": after["metricsConfigMap"] is not None,
        }
    evidence["status"] = "completed"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workload", choices=["default-metrics-lease"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--ready-timeout", type=float, default=600.0)
    parser.add_argument("--recovery-timeout", type=float, default=300.0)
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument(
        "--postgres-image",
        default=os.environ.get("SIEVE_CNPG_POSTGRES_IMAGE", DEFAULT_POSTGRES_IMAGE),
    )
    args = parser.parse_args(argv)
    if any(
        not math.isfinite(value) or value <= 0
        for value in (args.ready_timeout, args.recovery_timeout, args.poll_seconds)
    ):
        parser.error("all time limits must be finite and positive")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    evidence: dict[str, Any] = {
        "workload": args.workload,
        "status": "configuration-failed",
        "semantic_status": "not-evaluated",
    }
    error_message: str | None = None
    try:
        with execution(
            {"request": 60, "workload": 1800},
            args.output.parent / "kubectl-commands",
        ):
            run(args, evidence)
    except Exception as error:
        error_message = str(error)
        evidence["error"] = error_message
        evidence["traceback"] = traceback.format_exc()
        evidence.pop("checks", None)
        evidence["semantic_status"] = "not-evaluated"
    finally:
        if os.environ.get(BLOCK_ENV) == "1":
            result = Recorder(args.output).kubectl(
                "delete",
                "resourcequota",
                QUOTA,
                "--ignore-not-found",
                namespace=NAMESPACE,
                check=False,
            )
            if result.returncode and error_message is None:
                error_message = "failed to remove the ConfigMap quota"
                evidence["error"] = error_message
                evidence["status"] = "cleanup-failed"

    if error_message is not None:
        record_outcome(args.output, evidence, completed=False)
        print(error_message, file=sys.stderr)
        return 1

    record_outcome(args.output, evidence, completed=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
