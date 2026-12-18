"""Run workloads and own their log followers through success and failure."""

import json
import logging
import math
import os
import sys
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path

import kubernetes

from sieve_tool.constants import RunMode
from sieve_tool.context import TestContext
from sieve_tool.kubernetes import api as kubernetes_api
from sieve_tool.kubernetes import load_config
from sieve_tool.paths import repository_root
from sieve_tool.process import (
    ManagedProcess,
    ProcessError,
    ProcessTimeout,
    cleanup_budget,
    deadline,
    limit,
    remaining,
    request_timeout,
    run,
)

from .cluster import start_controller, stop_coordinator

log = logging.getLogger(__name__)


def wait_for_schedule(directory: Path, *, wait: bool = True) -> None:
    # The workload can finish while the last triggered restart is still deleting
    # its pod. Keep the coordinator and log followers alive until it completes.
    script = """
cd /sieve/coordinator || exit 1
read -r pid < coordinator.pid || exit 1
end=$((SECONDS + $1))
while ! grep -q 'Sieve test coordinator finishes all actions' sieve-server.log; do
    state=$(ps -p "$pid" -o stat=) || exit 1
    case "$state" in *Z*|'') exit 1;; esac
    if (( SECONDS >= end )); then exit 124; fi
    sleep 0.1
done
"""
    try:
        result = run(
            [
                "docker",
                "exec",
                "kind-control-plane",
                "bash",
                "-c",
                script,
                "--",
                str(math.ceil(remaining(limit("cluster")))) if wait else "0",
            ],
            operation="wait for fault schedule",
            category="cluster",
            check=False,
        )
        outcome: dict[str, object] = {
            "status": "completed"
            if result.returncode == 0
            else ("timed_out" if wait else "incomplete")
            if result.returncode == 124
            else "failed",
            "returncode": result.returncode,
            "duration_seconds": result.duration,
            "log": os.path.relpath(result.log, directory),
        }
    except ProcessTimeout as error:
        outcome = {"status": "timed_out", "returncode": None, "error": str(error)}
    (directory / "injection-process-outcome.json").write_text(
        json.dumps(outcome, indent=2) + "\n"
    )


def collect_diagnostics(context: TestContext) -> None:
    if not hasattr(context, "result_dir"):
        return
    directory = Path(context.result_dir)
    if not directory.exists():
        return
    failures: list[str] = []
    with cleanup_budget(), deadline(min(60, remaining(limit("cleanup")) / 2)):
        commands: list[tuple[list[str], Path | None, str]] = []
        for i in range(context.num_apiservers):
            output = directory / f"apiserver{i + 1}.log"
            if output.exists():
                continue
            name = "kube-apiserver-kind-control-plane" + (str(i + 1) if i else "")
            commands.append(
                (
                    ["kubectl", "logs", name, "-n", "kube-system"],
                    output,
                    "collect API-server log",
                )
            )
        if context.mode != RunMode.VANILLA:
            commands.append(
                (
                    [
                        "docker",
                        "cp",
                        "kind-control-plane:/sieve/coordinator/sieve-server.log",
                        str(directory / "sieve-server.log"),
                    ],
                    None,
                    "collect coordinator log",
                )
            )
        namespace = context.common_config.namespace
        commands.extend(
            [
                (
                    [
                        "kubectl",
                        "get",
                        "pods,persistentvolumeclaims,statefulsets,deployments",
                        "-n",
                        namespace,
                        "-o",
                        "json",
                    ],
                    directory / "resources-snapshot.json",
                    "collect resource status",
                ),
                (
                    ["kubectl", "get", "events", "-n", namespace, "-o", "json"],
                    directory / "events-snapshot.json",
                    "collect namespace events",
                ),
            ]
        )
        commands.append(
            (
                [
                    "kubectl",
                    "logs",
                    "-l",
                    "sievetag=" + context.controller,
                    "--tail=-1",
                ],
                directory / "controller.log",
                "collect controller log",
            )
        )
        for argv, destination, operation in commands:
            try:
                result = run(
                    argv,
                    operation=operation,
                    category="request",
                    output=destination,
                    check=False,
                )
                if result.returncode:
                    failures.append(
                        f"{operation}: exit {result.returncode}; logs: {result.log}"
                    )
            except (ProcessError, OSError) as error:
                failures.append(str(error))
    (directory / "diagnostics.json").write_text(
        json.dumps({"failures": failures}, indent=2) + "\n"
    )


def run_workload(context: TestContext) -> None:
    start_controller(context)
    directory = Path(context.result_dir)
    load_config()
    pods = (
        kubernetes_api(kubernetes.client.CoreV1Api)
        .list_namespaced_pod(
            context.common_config.namespace,
            watch=False,
            label_selector="sievetag=" + context.controller,
            _request_timeout=request_timeout(),
        )
        .items
    )
    if not pods:
        raise RuntimeError("Controller disappeared before workload startup")
    container = (
        ["-c", context.controller_config.container_name]
        if context.controller_config.container_name
        else []
    )
    outcome: dict[str, object] = {"status": "starting", "returncode": None}
    try:
        followers = ExitStack()
        try:
            followers.enter_context(
                ManagedProcess(
                    ["kubectl", "logs", pods[0].metadata.name, *container, "-f"],
                    operation="follow controller log",
                    category="workload",
                    output=directory / "streamed-controller.log",
                )
            )
            followers.enter_context(
                ManagedProcess(
                    [
                        "kubectl",
                        "logs",
                        "kube-apiserver-kind-control-plane",
                        "-n",
                        "kube-system",
                        "-f",
                    ],
                    operation="follow API-server log",
                    category="workload",
                    output=directory / "apiserver1.log",
                )
            )
            settings = directory / "harness-config.json"
            settings.write_text(
                json.dumps(asdict(context.common_config), indent=2) + "\n"
            )
            command = list(context.controller_config.test_command)
            if command[0] in ("python", "python3"):
                command[0] = sys.executable
            workload_arguments = [
                context.test_workload,
                str(directory / "workload.log"),
            ]
            if (
                context.mode == RunMode.TEST
                and context.test_plan_content is not None
                and context.test_plan_content.get("deliveryOverlap") is not None
            ):
                workload_arguments.append("--delivery-overlap")
            try:
                result = run(
                    [*command, *workload_arguments],
                    operation="execute workload",
                    category="workload",
                    cwd=repository_root(),
                    env={"SIEVE_HARNESS_CONFIG": str(settings)},
                    output=directory / "workload-process.log",
                    check=False,
                )
                outcome = {
                    "status": "completed" if result.returncode == 0 else "failed",
                    "returncode": result.returncode,
                    "duration_seconds": result.duration,
                    "log": os.path.relpath(result.log, directory),
                }
                # Failed applications still retain an already completed fault,
                # but proceed directly to diagnostics if it remains incomplete.
                if context.mode == RunMode.TEST:
                    marker = directory / "workload.log"
                    wait_for_schedule(
                        directory,
                        wait=result.returncode == 0
                        and marker.exists()
                        and "FINISH-SIEVE-TEST" in marker.read_text(),
                    )
            except ProcessTimeout as error:
                outcome = {
                    "status": "timed_out",
                    "returncode": None,
                    "error": str(error),
                }
            except BaseException as error:
                outcome = {
                    "status": "cancelled"
                    if isinstance(error, KeyboardInterrupt)
                    else "failed",
                    "returncode": None,
                    "error": str(error),
                }
                raise
            finally:
                (directory / "process-outcome.json").write_text(
                    json.dumps(outcome, indent=2) + "\n"
                )
        finally:
            with cleanup_budget():
                collect_diagnostics(context)
                followers.close()
    finally:
        if context.mode != RunMode.VANILLA:
            with cleanup_budget():
                # Never let cleanup hide the run's own failure.
                try:
                    stop_coordinator()
                except Exception as error:  # noqa: BLE001  # cleanup must not hide the run's failure
                    log.warning(f"Coordinator cleanup failed: {error}")
