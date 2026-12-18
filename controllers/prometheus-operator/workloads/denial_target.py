"""prometheus-operator adapter for write-denial cases.

The parent is a one-replica Prometheus. The operator creates and updates its
StatefulSet. Reconciled is the parent condition that claims the operator's
writes succeeded; Available can stay true while the old pod runs.
"""

from typing import Any

from workload import (
    NAMESPACE,
    PARENT,
    POD,
    STATEFULSET,
    condition_true,
    pod_ready,
    prometheus_manifest,
    statefulset_ready,
)

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.write_denial import OperatorRef

# Prometheus 3.11+ reads retention from the config file, so a retention change
# no longer shows in the StatefulSet. A podMetadata annotation is copied to the
# pod template, so the change is visible there.
TRIGGER_ANNOTATION = "sieve.dev/write-denial"
TRIGGER_VALUE = "revision-2"
RULE = {
    "group": "apps",
    "version": "v1",
    "resource": "statefulsets",
    "namespace": NAMESPACE,
    "name": STATEFULSET,
}


def update_case(
    case_id: str, reason: str, operations: tuple[str, ...] = ("UPDATE",)
) -> DenialCase:
    return DenialCase.model_validate(
        {
            "case_id": case_id,
            "kind": "update",
            "description": (
                f"StatefulSet {' and '.join(operations)} after a podMetadata "
                f"change is denied with reason {reason}."
            ),
            "rules": [{**RULE, "operations": list(operations)}],
            "probe": {"operation": "UPDATE", "name": STATEFULSET},
            "required": True,
            "reason": reason,
        }
    )


CASES = [
    DenialCase.model_validate(
        {
            "case_id": "statefulset-create",
            "kind": "create-at-start",
            "description": "The StatefulSet cannot be created for a new Prometheus.",
            "rules": [{**RULE, "operations": ["CREATE"]}],
            "probe": {
                "operation": "CREATE",
                "name": STATEFULSET,
                "manifest": {
                    "apiVersion": "apps/v1",
                    "kind": "StatefulSet",
                    "metadata": {"name": STATEFULSET, "namespace": NAMESPACE},
                    "spec": {
                        "serviceName": "prometheus-operated",
                        "selector": {"matchLabels": {"sieve": "probe"}},
                        "template": {
                            "metadata": {"labels": {"sieve": "probe"}},
                            "spec": {
                                "containers": [
                                    {
                                        "name": "probe",
                                        "image": "registry.k8s.io/pause:3.10.1",
                                    }
                                ]
                            },
                        },
                    },
                },
            },
            "required": True,
        }
    ),
    update_case("statefulset-update", "Invalid"),
    update_case("statefulset-update-forbidden", "Forbidden"),
    # A policy that rejects the new StatefulSet rejects its re-creation too.
    update_case("statefulset-update-and-create", "Invalid", ("UPDATE", "CREATE")),
]


def trigger_annotation(statefulset: dict[str, Any] | None) -> str | None:
    template = (statefulset or {}).get("spec", {}).get("template", {})
    value = (template.get("metadata", {}).get("annotations") or {}).get(
        TRIGGER_ANNOTATION
    )
    return value if isinstance(value, str) else None


class PrometheusAdapter:
    operator_username = "system:serviceaccount:default:prometheus-operator"
    operator = OperatorRef(
        namespace=NAMESPACE,
        deployment="prometheus-operator",
        container="prometheus-operator",
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "statefulset-create"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        return None

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(prometheus_manifest())

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "prometheuses.monitoring.coreos.com", PARENT, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return condition_true(parent, "Reconciled")

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        parent = self.parent(case, api)
        return (
            condition_true(parent, "Reconciled")
            and condition_true(parent, "Available")
            and statefulset_ready(api.get("statefulset", STATEFULSET, NAMESPACE))
            and pod_ready(api.get("pod", POD, NAMESPACE))
        )

    def trigger(self, case: DenialCase, api: Any) -> None:
        manifest = prometheus_manifest()
        manifest["spec"]["podMetadata"] = {
            "annotations": {TRIGGER_ANNOTATION: TRIGGER_VALUE}
        }
        api.apply(manifest)

    def healthy(self, case: DenialCase, api: Any) -> bool:
        if not self.baseline_ready(case, api):
            return False
        if case.kind != "update":
            return True
        statefulset = api.get("statefulset", STATEFULSET, NAMESPACE)
        return trigger_annotation(statefulset) == TRIGGER_VALUE

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        statefulset = api.get("statefulset", STATEFULSET, NAMESPACE)
        return {
            "statefulset": statefulset is not None,
            "statefulsetUID": (statefulset or {}).get("metadata", {}).get("uid"),
            "triggerAnnotation": trigger_annotation(statefulset),
            "podReady": pod_ready(api.get("pod", POD, NAMESPACE)),
        }


ADAPTER = PrometheusAdapter()
