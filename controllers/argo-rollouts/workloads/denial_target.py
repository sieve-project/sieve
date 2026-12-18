"""Argo Rollouts adapter for write-denial cases.

The parent is a one-replica blue-green Rollout without post-promotion
analysis. The controller creates the revision ReplicaSets and switches the
active Service selector on promotion.
"""

import json
from typing import Any

from workload import (
    ACTIVE_SERVICE,
    PREVIEW_SERVICE,
    REVISION_2,
    REVISION_2_PATCH,
    ROLLOUT,
    initial_consistent,
    observe,
    observed_current_generation,
    rollout_manifest,
    service_manifest,
)

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.write_denial import OperatorRef

NAMESPACE = "default"

CASES = [
    DenialCase.model_validate(
        {
            "case_id": "replicaset-create",
            "kind": "create-at-start",
            "description": "The first revision's ReplicaSet cannot be created.",
            "rules": [
                {
                    "group": "apps",
                    "version": "v1",
                    "resource": "replicasets",
                    "namespace": NAMESPACE,
                    "name": f"{ROLLOUT}-*",
                    "operations": ["CREATE"],
                }
            ],
            "probe": {
                "operation": "CREATE",
                "name": f"{ROLLOUT}-probe",
                "manifest": {
                    "apiVersion": "apps/v1",
                    "kind": "ReplicaSet",
                    "metadata": {"name": f"{ROLLOUT}-probe", "namespace": NAMESPACE},
                    "spec": {
                        "replicas": 0,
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
    DenialCase.model_validate(
        {
            "case_id": "active-service-update",
            "kind": "update",
            "description": (
                "The active Service selector cannot be switched to revision 2."
            ),
            "rules": [
                {
                    "version": "v1",
                    "resource": "services",
                    "namespace": NAMESPACE,
                    "name": ACTIVE_SERVICE,
                    "operations": ["UPDATE"],
                }
            ],
            "probe": {"operation": "UPDATE", "name": ACTIVE_SERVICE},
            "required": True,
        }
    ),
]


def healthy_phase(rollout: dict[str, Any] | None) -> bool:
    return bool(
        rollout
        and observed_current_generation({"rollout": rollout})
        and rollout.get("status", {}).get("phase") == "Healthy"
    )


def revision_two_promoted(sample: dict[str, Any]) -> bool:
    """Revision 2 is stable and the active Service serves only it.

    The denial cases run without post-promotion analysis, so a finished
    promotion makes the new ReplicaSet stable at once.
    """
    rollout = sample.get("rollout")
    status = (rollout or {}).get("status", {})
    return bool(
        healthy_phase(rollout)
        and status.get("stableRS")
        and status.get("stableRS") == status.get("currentPodHash")
        and sample.get("activeHash") == status.get("currentPodHash")
        and sample.get("activeRevision") == REVISION_2
        and sample.get("endpointRevisions") == [REVISION_2]
        and sample.get("service") == {"ok": True, "value": REVISION_2}
    )


class ArgoRolloutsAdapter:
    operator_username = "system:serviceaccount:default:argo-rollouts"
    operator = OperatorRef(
        namespace=NAMESPACE, deployment="argo-rollouts", container="argo-rollouts"
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "replicaset-create"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        for name in (ACTIVE_SERVICE, PREVIEW_SERVICE):
            api.apply(namespaced(service_manifest(name)))

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(namespaced(rollout_manifest(post_promotion_analysis=False)))

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "rollouts.argoproj.io", ROLLOUT, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return healthy_phase(parent)

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        return initial_consistent(observe("write-denial-baseline"))

    def trigger(self, case: DenialCase, api: Any) -> None:
        api.kubectl(
            "patch",
            "rollout",
            ROLLOUT,
            "--namespace",
            NAMESPACE,
            "--type=json",
            "-p",
            json.dumps(REVISION_2_PATCH),
        )

    def healthy(self, case: DenialCase, api: Any) -> bool:
        if case.kind == "create-at-start":
            return self.baseline_ready(case, api)
        return revision_two_promoted(observe("write-denial-healthy"))

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        sample = observe("write-denial-describe")
        status = (sample.get("rollout") or {}).get("status", {})
        return {
            "stableRS": status.get("stableRS"),
            "currentPodHash": status.get("currentPodHash"),
            "activeHash": sample.get("activeHash"),
            "activeRevision": sample.get("activeRevision"),
            "service": sample.get("service"),
        }


def namespaced(manifest: dict[str, Any]) -> dict[str, Any]:
    return {**manifest, "metadata": {**manifest["metadata"], "namespace": NAMESPACE}}


ADAPTER = ArgoRolloutsAdapter()
