"""CloudNativePG adapter for write-denial cases.

The parent is a one-instance Cluster in its own namespace. The operator copies
the default monitoring ConfigMap into that namespace and creates the primary
Lease, both as the cnpg-manager ServiceAccount.
"""

import os
import time
from typing import Any

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.kube import WorkloadError
from sieve_tool.workloads.write_denial import OperatorRef

NAMESPACE = "sieve-denial"
CLUSTER = "sieve-db"
MONITORING = "cnpg-default-monitoring"
DEFAULT_POSTGRES_IMAGE = "ghcr.io/cloudnative-pg/postgresql:18.6-system-trixie"


def ready(cluster: dict[str, Any] | None) -> bool:
    return cluster is not None and any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in cluster.get("status", {}).get("conditions") or []
    )


CASES = [
    DenialCase.model_validate(
        {
            "case_id": "monitoring-at-start",
            "kind": "create-at-start",
            "description": (
                "The default monitoring ConfigMap copy fails while a new Cluster "
                "is created (cloudnative-pg/cloudnative-pg#12094)."
            ),
            "rules": [
                {
                    "version": "v1",
                    "resource": "configmaps",
                    "namespace": NAMESPACE,
                    "name": MONITORING,
                    "operations": ["CREATE"],
                }
            ],
            "probe": {
                "operation": "CREATE",
                "name": MONITORING,
                "manifest": {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {"name": MONITORING, "namespace": NAMESPACE},
                    "data": {"queries": ""},
                },
            },
            "deny_seconds": 180,
        }
    ),
    DenialCase.model_validate(
        {
            "case_id": "lease-at-start",
            "kind": "create-at-start",
            "description": "The primary Lease cannot be created for a new Cluster.",
            "rules": [
                {
                    "group": "coordination.k8s.io",
                    "version": "v1",
                    "resource": "leases",
                    "namespace": NAMESPACE,
                    "name": CLUSTER,
                    "operations": ["CREATE"],
                }
            ],
            "probe": {
                "operation": "CREATE",
                "name": CLUSTER,
                "manifest": {
                    "apiVersion": "coordination.k8s.io/v1",
                    "kind": "Lease",
                    "metadata": {"name": CLUSTER, "namespace": NAMESPACE},
                    "spec": {},
                },
            },
            "required": True,
            "deny_seconds": 180,
        }
    ),
]


class CloudNativePGAdapter:
    operator_username = "system:serviceaccount:default:cnpg-manager"
    operator = OperatorRef(
        namespace="default", deployment="cnpg-controller-manager", container="manager"
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "monitoring-at-start"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        api.apply(
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": NAMESPACE}}
        )

    def create_parent(self, case: DenialCase, api: Any) -> None:
        manifest = {
            "apiVersion": "postgresql.cnpg.io/v1",
            "kind": "Cluster",
            "metadata": {"name": CLUSTER, "namespace": NAMESPACE},
            "spec": {
                "instances": 1,
                "imageName": os.environ.get(
                    "SIEVE_CNPG_POSTGRES_IMAGE", DEFAULT_POSTGRES_IMAGE
                ),
                "storage": {"size": "1Gi"},
            },
        }
        # The operator's admission webhook may not be serving yet.
        end = time.monotonic() + 120
        while True:
            try:
                api.apply(manifest)
                return
            except WorkloadError as error:
                if "failed calling webhook" not in str(error) or (
                    time.monotonic() >= end
                ):
                    raise
                time.sleep(2)

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "clusters.postgresql.cnpg.io", CLUSTER, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return ready(parent)

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        return ready(self.parent(case, api)) and (
            api.get("lease", CLUSTER, NAMESPACE) is not None
        )

    def trigger(self, case: DenialCase, api: Any) -> None:
        raise WorkloadError(f"{case.case_id} has no trigger")

    def healthy(self, case: DenialCase, api: Any) -> bool:
        return (
            self.baseline_ready(case, api)
            and api.get("configmap", MONITORING, NAMESPACE) is not None
        )

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        return {
            "lease": api.get("lease", CLUSTER, NAMESPACE) is not None,
            "monitoringConfigMap": api.get("configmap", MONITORING, NAMESPACE)
            is not None,
        }


ADAPTER = CloudNativePGAdapter()
