"""kustomize-controller adapter for write-denial cases.

The parent is a Kustomization of a synthetic GitRepository artifact served
from an in-cluster HTTP server. No source-controller runs: the adapter writes
the GitRepository artifact status itself, as the prune-retry workload does.
"""

import base64
import hashlib
import json
from typing import Any

from partial_apply import archive
from workload import OWNER

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.child_repair import ready
from sieve_tool.workloads.write_denial import OperatorRef, wait_until

NAMESPACE = "default"
PARENT = "sieve-denial"
SERVER = "sieve-denial-source"
VICTIM = "zz-sieve-denial-victim"
ANCHOR = "sieve-denial-anchor"


def configmap(name: str, value: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": NAMESPACE},
        "data": {"value": value},
    }


# filename: (archive, revision)
ARTIFACTS = {
    "initial.tgz": (
        archive([configmap(VICTIM, "v1"), configmap(ANCHOR, "v1")]),
        "main@sha1:" + "1" * 40,
    ),
    "pruned.tgz": (archive([configmap(ANCHOR, "v1")]), "main@sha1:" + "2" * 40),
    "anchor-v2.tgz": (
        archive([configmap(VICTIM, "v1"), configmap(ANCHOR, "v2")]),
        "main@sha1:" + "3" * 40,
    ),
}
TARGET = {
    "create-at-start": "initial.tgz",
    "delete": "pruned.tgz",
    "update": "anchor-v2.tgz",
}

CASES = [
    DenialCase.model_validate(
        {
            "case_id": "anchor-create",
            "kind": "create-at-start",
            "description": "One of the Kustomization's objects cannot be created.",
            "rules": [
                {
                    "version": "v1",
                    "resource": "configmaps",
                    "namespace": NAMESPACE,
                    "name": ANCHOR,
                    "operations": ["CREATE"],
                }
            ],
            "probe": {
                "operation": "CREATE",
                "name": ANCHOR,
                "manifest": configmap(ANCHOR, "probe"),
            },
            "required": True,
        }
    ),
    DenialCase.model_validate(
        {
            "case_id": "prune-delete",
            "kind": "delete",
            "description": "An object removed from the source cannot be pruned.",
            "rules": [
                {
                    "version": "v1",
                    "resource": "configmaps",
                    "namespace": NAMESPACE,
                    "name": VICTIM,
                    "operations": ["DELETE"],
                }
            ],
            "probe": {"operation": "DELETE", "name": VICTIM},
            "required": True,
        }
    ),
    DenialCase.model_validate(
        {
            "case_id": "anchor-update",
            "kind": "update",
            "description": "A changed object cannot be applied.",
            "rules": [
                {
                    "version": "v1",
                    "resource": "configmaps",
                    "namespace": NAMESPACE,
                    "name": ANCHOR,
                    "operations": ["UPDATE"],
                }
            ],
            "probe": {"operation": "UPDATE", "name": ANCHOR},
            "required": True,
        }
    ),
]


def server_manifests() -> list[dict[str, Any]]:
    labels = {"app": SERVER}
    metadata = {"name": SERVER, "namespace": NAMESPACE}
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": metadata,
            "binaryData": {
                name: base64.b64encode(body).decode()
                for name, (body, _) in ARTIFACTS.items()
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": metadata,
            "spec": {"selector": labels, "ports": [{"port": 8080, "targetPort": 8080}]},
        },
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": metadata,
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": labels},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": "http",
                                "image": "busybox:1.37.0",
                                "command": ["httpd", "-f", "-p", "8080", "-h", "/www"],
                                "volumeMounts": [{"name": "data", "mountPath": "/www"}],
                            }
                        ],
                        "volumes": [{"name": "data", "configMap": {"name": SERVER}}],
                    },
                },
            },
        },
    ]


def applied(parent: dict[str, Any] | None, revision: str) -> bool:
    return (
        ready(parent)
        and parent is not None
        and parent.get("status", {}).get("lastAppliedRevision") == revision
    )


class KustomizeControllerAdapter:
    operator_username = "system:serviceaccount:default:kustomize-controller"
    operator = OperatorRef(
        namespace=NAMESPACE, deployment="kustomize-controller", container="manager"
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "anchor-create"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        for manifest in server_manifests():
            api.apply(manifest)
        api.kubectl(
            "rollout",
            "status",
            f"deployment/{SERVER}",
            "--namespace",
            NAMESPACE,
            "--timeout=180s",
        )
        api.apply(
            {
                "apiVersion": "source.toolkit.fluxcd.io/v1",
                "kind": "GitRepository",
                "metadata": {"name": PARENT, "namespace": NAMESPACE},
                "spec": {"interval": "1h", "url": "https://example.invalid/synthetic"},
            }
        )
        wait_until(
            lambda: api.get("gitrepository", PARENT, NAMESPACE) is not None,
            "GitRepository created",
        )
        self.publish(api, "initial.tgz")

    def publish(self, api: Any, filename: str) -> None:
        source = api.get("gitrepository", PARENT, NAMESPACE)
        generation = source["metadata"]["generation"]
        body, revision = ARTIFACTS[filename]
        status = {
            "status": {
                "observedGeneration": generation,
                "conditions": [
                    {
                        "type": "Ready",
                        "status": "True",
                        "reason": "Succeeded",
                        "message": "synthetic source fixture",
                        "lastTransitionTime": "2026-12-16T00:00:00Z",
                        "observedGeneration": generation,
                    }
                ],
                "artifact": {
                    "path": "synthetic/" + filename,
                    "url": f"http://{SERVER}.{NAMESPACE}.svc.cluster.local:8080/{filename}",
                    "revision": revision,
                    "digest": "sha256:" + hashlib.sha256(body).hexdigest(),
                    "lastUpdateTime": "2026-12-16T00:00:00Z",
                    "size": len(body),
                },
            }
        }
        api.kubectl(
            "patch",
            "gitrepository",
            PARENT,
            "--namespace",
            NAMESPACE,
            "--type=merge",
            "--subresource=status",
            "-p",
            json.dumps(status),
        )

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(
            {
                "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
                "kind": "Kustomization",
                "metadata": {"name": PARENT, "namespace": NAMESPACE},
                "spec": {
                    "interval": "1h",
                    "retryInterval": "2s",
                    "timeout": "30s",
                    "path": "./",
                    "prune": True,
                    "sourceRef": {"kind": "GitRepository", "name": PARENT},
                },
            }
        )

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "kustomizations.kustomize.toolkit.fluxcd.io", PARENT, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return applied(parent, ARTIFACTS[TARGET[case.kind]][1])

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        return self._state(api, "initial.tgz")

    def trigger(self, case: DenialCase, api: Any) -> None:
        self.publish(api, TARGET[case.kind])

    def healthy(self, case: DenialCase, api: Any) -> bool:
        return self._state(api, TARGET[case.kind])

    def _state(self, api: Any, filename: str) -> bool:
        parent = api.get("kustomization", PARENT, NAMESPACE)
        victim = api.get("configmap", VICTIM, NAMESPACE)
        anchor = api.get("configmap", ANCHOR, NAMESPACE)
        anchor_value = "v2" if filename == "anchor-v2.tgz" else "v1"
        owned = (anchor or {}).get("metadata", {}).get("labels", {}).get(
            OWNER + "name"
        ) == PARENT
        victim_ok = victim is None if filename == "pruned.tgz" else victim is not None
        return (
            applied(parent, ARTIFACTS[filename][1])
            and owned
            and (anchor or {}).get("data", {}).get("value") == anchor_value
            and victim_ok
        )

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        anchor = api.get("configmap", ANCHOR, NAMESPACE)
        return {
            "victim": api.get("configmap", VICTIM, NAMESPACE) is not None,
            "anchor": None if anchor is None else anchor.get("data"),
        }


ADAPTER = KustomizeControllerAdapter()
