"""helm-controller adapter for write-denial cases.

The parent is a HelmRelease of a synthetic chart served from an in-cluster
HTTP server. No source-controller runs: the adapter writes the HelmChart
artifact status itself, as the failed-upgrade-remediation workload does.
Remediation retries are unlimited so a denied write does not stall the
release for good.
"""

import hashlib
import json
from typing import Any

from workload import (
    RELEASE,
    REVISION_1,
    REVISION_2,
    SOURCE,
    SOURCE_SERVER,
    VERSION_1,
    VERSION_2,
    chart_archive,
    chart_artifact_status,
    deployment_ready,
    deployment_revision,
    helmchart_manifest,
    helmrelease_manifest,
    observe,
    ready_condition,
    source_server_manifests,
)

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.kube import wait_until
from sieve_tool.workloads.write_denial import OperatorRef

NAMESPACE = "default"
CHARTS = {
    "revision-1.tgz": (
        chart_archive(VERSION_1, REVISION_1, fail_upgrade=False),
        VERSION_1,
    ),
    "revision-2.tgz": (
        chart_archive(VERSION_2, REVISION_2, fail_upgrade=False),
        VERSION_2,
    ),
}
STORAGE = f"sh.helm.release.v1.{RELEASE}"

CASES = [
    DenialCase.model_validate(
        {
            "case_id": "storage-create",
            "kind": "create-at-start",
            "description": "Helm cannot create the release storage Secret on install.",
            "rules": [
                {
                    "version": "v1",
                    "resource": "secrets",
                    "namespace": NAMESPACE,
                    "name": f"{STORAGE}.*",
                    "operations": ["CREATE"],
                }
            ],
            "probe": {
                "operation": "CREATE",
                "name": f"{STORAGE}.probe",
                "manifest": {
                    "apiVersion": "v1",
                    "kind": "Secret",
                    "metadata": {"name": f"{STORAGE}.probe", "namespace": NAMESPACE},
                },
            },
            "required": True,
        }
    ),
    DenialCase.model_validate(
        {
            "case_id": "content-update",
            "kind": "update",
            "description": "The chart's ConfigMap cannot be updated on upgrade.",
            "rules": [
                {
                    "version": "v1",
                    "resource": "configmaps",
                    "namespace": NAMESPACE,
                    "name": f"{RELEASE}-content",
                    "operations": ["UPDATE"],
                }
            ],
            "probe": {"operation": "UPDATE", "name": f"{RELEASE}-content"},
            "required": True,
        }
    ),
]


def release_manifest() -> dict[str, Any]:
    release = helmrelease_manifest()
    release["metadata"]["namespace"] = NAMESPACE
    release["spec"]["install"] = {"remediation": {"retries": -1}}
    release["spec"]["upgrade"]["remediation"]["retries"] = -1
    return release


def converged(sample: dict[str, Any], revision: str, version: str) -> bool:
    parent = sample.get("helmRelease") or {}
    ready = sample.get("ready") or {}
    storage = sample.get("storage") or []
    latest = storage[-1] if storage else {}
    return (
        ready.get("status") == "True"
        and ready.get("observedGeneration")
        == parent.get("metadata", {}).get("generation")
        and latest.get("status") == "deployed"
        and latest.get("chartVersion") == version
        and deployment_revision(sample) == revision
        and deployment_ready(sample)
        and (sample.get("configMap") or {}).get("data", {}).get("index.html")
        == revision
        and sample.get("service") == {"ok": True, "value": revision}
    )


class HelmControllerAdapter:
    operator_username = "system:serviceaccount:default:helm-controller"
    operator = OperatorRef(
        namespace=NAMESPACE, deployment="helm-controller", container="manager"
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "storage-create"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        for manifest in source_server_manifests(
            {name: body for name, (body, _) in CHARTS.items()}
        ):
            manifest["metadata"]["namespace"] = NAMESPACE
            api.apply(manifest)
        api.kubectl(
            "rollout",
            "status",
            f"deployment/{SOURCE_SERVER}",
            "--namespace",
            NAMESPACE,
            "--timeout=180s",
        )
        chart = helmchart_manifest()
        chart["metadata"]["namespace"] = NAMESPACE
        api.apply(chart)
        wait_until(
            lambda: api.get("helmchart", SOURCE, NAMESPACE) is not None,
            "HelmChart created",
        )
        self.publish(api, "revision-1.tgz")

    def publish(self, api: Any, filename: str) -> None:
        source = api.get("helmchart", SOURCE, NAMESPACE)
        body, version = CHARTS[filename]
        status = chart_artifact_status(
            source["metadata"]["generation"],
            filename,
            hashlib.sha256(body).hexdigest(),
            len(body),
            version,
        )
        api.kubectl(
            "patch",
            "helmchart",
            SOURCE,
            "--namespace",
            NAMESPACE,
            "--type=merge",
            "--subresource=status",
            "-p",
            json.dumps(status),
        )

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(release_manifest())

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "helmreleases.helm.toolkit.fluxcd.io", RELEASE, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        ready = ready_condition(parent) or {}
        return bool(
            parent
            and ready.get("status") == "True"
            and ready.get("observedGeneration") == parent["metadata"].get("generation")
        )

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        return converged(observe("write-denial-baseline"), REVISION_1, VERSION_1)

    def trigger(self, case: DenialCase, api: Any) -> None:
        self.publish(api, "revision-2.tgz")

    def healthy(self, case: DenialCase, api: Any) -> bool:
        if case.kind == "create-at-start":
            return self.baseline_ready(case, api)
        return converged(observe("write-denial-healthy"), REVISION_2, VERSION_2)

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        sample = observe("write-denial-describe")
        storage = sample.get("storage") or []
        return {
            "storage": [
                (item.get("version"), item.get("status"), item.get("chartVersion"))
                for item in storage
            ],
            "content": (sample.get("configMap") or {})
            .get("data", {})
            .get("index.html"),
            "service": sample.get("service"),
        }


ADAPTER = HelmControllerAdapter()
