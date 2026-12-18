"""KEDA adapter for write-denial cases.

The parent is a ScaledObject with min = max = 2 replicas. The KEDA operator
creates and updates its HorizontalPodAutoscaler.
"""

from typing import Any

from workload import (
    HPA,
    INITIAL_REPLICAS,
    MONITOR,
    NAMESPACE,
    SCALED_OBJECT,
    TARGET_A,
    TARGET_B,
    deployment,
    deployment_ready,
    hpa_target,
    saved_original,
    scaled_object,
    scaled_object_ready,
)

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.kube import wait_until
from sieve_tool.workloads.write_denial import OperatorRef

HPA_RULE = {
    "group": "autoscaling",
    "version": "v2",
    "resource": "horizontalpodautoscalers",
    "namespace": NAMESPACE,
    "name": HPA,
}
HPA_MANIFEST = {
    "apiVersion": "autoscaling/v2",
    "kind": "HorizontalPodAutoscaler",
    "metadata": {"name": HPA, "namespace": NAMESPACE},
    "spec": {
        "scaleTargetRef": {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "name": TARGET_A,
        },
        "minReplicas": 2,
        "maxReplicas": 2,
    },
}

CASES = [
    DenialCase.model_validate(
        {
            "case_id": "hpa-create",
            "kind": "create-at-start",
            "description": "The HPA cannot be created for a new ScaledObject.",
            "rules": [{**HPA_RULE, "operations": ["CREATE"]}],
            "probe": {"operation": "CREATE", "name": HPA, "manifest": HPA_MANIFEST},
            "required": True,
        }
    ),
    DenialCase.model_validate(
        {
            "case_id": "hpa-update",
            "kind": "update",
            "description": "The HPA cannot be updated when the scale target changes.",
            "rules": [{**HPA_RULE, "operations": ["UPDATE"]}],
            "probe": {"operation": "UPDATE", "name": HPA},
            "required": True,
        }
    ),
]


def target(case: DenialCase) -> str:
    return TARGET_B if case.kind == "update" else TARGET_A


class KedaAdapter:
    operator_username = "system:serviceaccount:default:keda-operator"
    operator = OperatorRef(
        namespace=NAMESPACE, deployment="keda-operator", container="keda-operator"
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "hpa-create"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        for name, replicas in INITIAL_REPLICAS.items():
            api.apply(deployment(name, replicas))
        api.apply(deployment(MONITOR, 1, monitored=True))
        wait_until(
            lambda: all(
                deployment_ready(api.get("deployment", name, NAMESPACE), replicas)
                for name, replicas in INITIAL_REPLICAS.items()
            ),
            "target Deployments ready",
        )

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(scaled_object(TARGET_A))

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "scaledobjects.keda.sh", SCALED_OBJECT, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return scaled_object_ready(parent)

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        parent = self.parent(case, api)
        return (
            scaled_object_ready(parent)
            and saved_original(parent) == INITIAL_REPLICAS[TARGET_A]
            and hpa_target(api.get("hpa", HPA, NAMESPACE)) == TARGET_A
            and deployment_ready(api.get("deployment", TARGET_A, NAMESPACE), 2)
        )

    def trigger(self, case: DenialCase, api: Any) -> None:
        api.apply(scaled_object(TARGET_B))

    def healthy(self, case: DenialCase, api: Any) -> bool:
        name = target(case)
        return (
            scaled_object_ready(self.parent(case, api))
            and hpa_target(api.get("hpa", HPA, NAMESPACE)) == name
            and deployment_ready(api.get("deployment", name, NAMESPACE), 2)
        )

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        return {"hpaTarget": hpa_target(api.get("hpa", HPA, NAMESPACE))}


ADAPTER = KedaAdapter()
