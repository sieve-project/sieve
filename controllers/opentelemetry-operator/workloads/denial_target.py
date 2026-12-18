"""OpenTelemetry operator adapter for write-denial cases.

The parent is a ClusterObservability object. Its two OpenTelemetryCollectors
are removed by the garbage collector when the parent is deleted, so the delete
case denies the garbage collector as well as the operator. This is the
generic form of the cluster-ownership-handoff fault.
"""

import time
from typing import Any

from workload import (
    AGENT,
    CLUSTER,
    NAMESPACE,
    PARENT,
    current_condition,
    daemonset_ready,
    parent_manifest,
    statefulset_ready,
    target_allocator_manifest,
    uid,
)

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.kube import WorkloadError
from sieve_tool.workloads.write_denial import OperatorRef

GARBAGE_COLLECTOR = "system:serviceaccount:kube-system:generic-garbage-collector"
PARENT_RESOURCE = "clusterobservabilities.opentelemetry.io"
COLLECTOR_RESOURCE = "opentelemetrycollectors.opentelemetry.io"

CASES = [
    DenialCase.model_validate(
        {
            "case_id": "collectors-delete",
            "kind": "delete",
            "description": (
                "The old parent's Collectors cannot be deleted while the parent "
                "is deleted and recreated under the same name."
            ),
            "rules": [
                {
                    "group": "opentelemetry.io",
                    "version": "v1beta1",
                    "resource": "opentelemetrycollectors",
                    "namespace": NAMESPACE,
                    "name": f"{PARENT}-*",
                    "operations": ["DELETE"],
                }
            ],
            "probe": {"operation": "DELETE", "name": AGENT},
            "extra_users": [GARBAGE_COLLECTOR],
            "required": True,
            "deny_seconds": 120,
        }
    )
]


def namespaced(manifest: dict[str, Any]) -> dict[str, Any]:
    return {**manifest, "metadata": {**manifest["metadata"], "namespace": NAMESPACE}}


def ready(parent: dict[str, Any] | None) -> bool:
    return bool(
        parent
        and parent.get("status", {}).get("phase") == "Ready"
        and current_condition(parent, "Ready")
    )


def controller_owner(value: dict[str, Any] | None) -> str | None:
    for reference in (value or {}).get("metadata", {}).get("ownerReferences") or []:
        if reference.get("controller") is True:
            return reference.get("uid")
    return None


class OpenTelemetryAdapter:
    operator_username = (
        "system:serviceaccount:default:opentelemetry-operator-controller-manager"
    )
    operator = OperatorRef(
        namespace=NAMESPACE, deployment="opentelemetry-operator", container="manager"
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "collectors-delete"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        deployment = api.get("deployment", "opentelemetry-operator", NAMESPACE)
        containers = (deployment or {}).get("spec", {}).get("template", {})
        manager = next(
            (
                item
                for item in containers.get("spec", {}).get("containers") or []
                if item.get("name") == "manager"
            ),
            {},
        )
        if not any(
            "operator.clusterobservability" in argument
            for argument in manager.get("args") or []
        ):
            raise WorkloadError("ClusterObservability feature gate is not enabled")
        api.apply(namespaced(target_allocator_manifest()))

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(namespaced(parent_manifest()))

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(PARENT_RESOURCE, PARENT, NAMESPACE)
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return ready(parent)

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        return self.healthy(case, api)

    def trigger(self, case: DenialCase, api: Any) -> None:
        old = uid(self.parent(case, api))
        api.delete(PARENT_RESOURCE, PARENT, NAMESPACE)
        end = time.monotonic() + 120
        while (current := self.parent(case, api)) is not None and uid(current) == old:
            if time.monotonic() >= end:
                raise WorkloadError("old ClusterObservability was not deleted")
            time.sleep(2)
        self.create_parent(case, api)

    def healthy(self, case: DenialCase, api: Any) -> bool:
        parent = self.parent(case, api)
        parent_uid = uid(parent)
        children = [
            api.get(COLLECTOR_RESOURCE, AGENT, NAMESPACE),
            api.get(COLLECTOR_RESOURCE, CLUSTER, NAMESPACE),
            api.get("instrumentations.opentelemetry.io", PARENT, NAMESPACE),
        ]
        daemonset = api.get("daemonset", f"{AGENT}-collector", NAMESPACE)
        statefulset = api.get("statefulset", f"{CLUSTER}-collector", NAMESPACE)
        return (
            ready(parent)
            and parent_uid is not None
            and all(controller_owner(child) == parent_uid for child in children)
            and daemonset_ready(daemonset)
            and statefulset_ready(statefulset)
            and controller_owner(daemonset) == uid(children[0])
            and controller_owner(statefulset) == uid(children[1])
        )

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        return {
            "parentUID": uid(self.parent(case, api)),
            "collectorOwners": {
                name: controller_owner(api.get(COLLECTOR_RESOURCE, name, NAMESPACE))
                for name in (AGENT, CLUSTER)
            },
        }


ADAPTER = OpenTelemetryAdapter()
