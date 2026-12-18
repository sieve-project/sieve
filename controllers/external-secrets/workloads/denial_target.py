"""External Secrets Operator adapter for write-denial cases.

The parent is an ExternalSecret that reads a fake SecretStore with four
versions of one value. The operator creates and updates the owned Secret.
"""

import base64
from typing import Any

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.child_repair import owned_by, ready
from sieve_tool.workloads.write_denial import OperatorRef, wait_until

NAMESPACE = "default"
NAME = "sieve-external-secret"
STORE = "sieve-local-store"
VALUES = ("expected-value", "intermediate-one", "intermediate-two", "final-value")
RULE = {"version": "v1", "resource": "secrets", "namespace": NAMESPACE, "name": NAME}

CASES = [
    DenialCase.model_validate(
        {
            "case_id": "secret-create",
            "kind": "create-at-start",
            "description": "The target Secret cannot be created.",
            "rules": [{**RULE, "operations": ["CREATE"]}],
            "probe": {
                "operation": "CREATE",
                "name": NAME,
                "manifest": {
                    "apiVersion": "v1",
                    "kind": "Secret",
                    "metadata": {"name": NAME, "namespace": NAMESPACE},
                },
            },
            "required": True,
        }
    ),
    DenialCase.model_validate(
        {
            "case_id": "secret-update",
            "kind": "update",
            "description": "The target Secret cannot be updated to a new version.",
            "rules": [{**RULE, "operations": ["UPDATE"]}],
            "probe": {"operation": "UPDATE", "name": NAME},
            "required": True,
        }
    ),
]


def external_secret(version: int) -> dict[str, Any]:
    return {
        "apiVersion": "external-secrets.io/v1",
        "kind": "ExternalSecret",
        "metadata": {"name": NAME, "namespace": NAMESPACE},
        "spec": {
            "refreshPolicy": "Periodic",
            "refreshInterval": "5s",
            "secretStoreRef": {"kind": "SecretStore", "name": STORE},
            "target": {"name": NAME, "creationPolicy": "Owner"},
            "data": [
                {
                    "secretKey": "marker",
                    "remoteRef": {"key": "/sieve/value", "version": f"v{version}"},
                }
            ],
        },
    }


def current(parent: dict[str, Any] | None) -> bool:
    """Ready, and the sync status refers to the parent's current generation."""
    if not ready(parent) or parent is None:
        return False
    synced = str(parent.get("status", {}).get("syncedResourceVersion", ""))
    return synced.startswith(f"{parent['metadata'].get('generation')}-")


class ExternalSecretsAdapter:
    operator_username = "system:serviceaccount:default:external-secrets"
    operator = OperatorRef(
        namespace=NAMESPACE, deployment="external-secrets", container="external-secrets"
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "secret-create"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        api.apply(
            {
                "apiVersion": "external-secrets.io/v1",
                "kind": "SecretStore",
                "metadata": {"name": STORE, "namespace": NAMESPACE},
                "spec": {
                    "provider": {
                        "fake": {
                            "data": [
                                {
                                    "key": "/sieve/value",
                                    "value": value,
                                    "version": f"v{index + 1}",
                                }
                                for index, value in enumerate(VALUES)
                            ]
                        }
                    }
                },
            }
        )
        wait_until(
            lambda: ready(api.get("secretstore", STORE, NAMESPACE)),
            "fake SecretStore ready",
        )

    def create_parent(self, case: DenialCase, api: Any) -> None:
        api.apply(external_secret(1))

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get(
            "externalsecrets.external-secrets.io", NAME, NAMESPACE
        )
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return current(parent)

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        return self._synced(case, api, VALUES[0])

    def trigger(self, case: DenialCase, api: Any) -> None:
        api.apply(external_secret(2))

    def healthy(self, case: DenialCase, api: Any) -> bool:
        return self._synced(case, api, VALUES[1 if case.kind == "update" else 0])

    def _synced(self, case: DenialCase, api: Any, value: str) -> bool:
        parent = self.parent(case, api)
        child = api.get("secret", NAME, NAMESPACE)
        return (
            current(parent)
            and parent is not None
            and child is not None
            and owned_by(child, parent)
            and child.get("data", {}).get("marker")
            == base64.b64encode(value.encode()).decode()
        )

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        child = api.get("secret", NAME, NAMESPACE)
        marker = (child or {}).get("data", {}).get("marker")
        return {
            "secret": child is not None,
            "marker": None if marker is None else base64.b64decode(marker).decode(),
        }


ADAPTER = ExternalSecretsAdapter()
