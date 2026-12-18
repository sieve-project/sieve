"""cert-manager adapter for write-denial cases.

cert-manager returns its Secret write errors, so this profile is the negative
control: a denied update of the issued Secret should surface and recover.
"""

import json
from typing import Any

from workload import CertManagerTarget

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.kube import wait_until
from sieve_tool.workloads.write_denial import OperatorRef

NAMESPACE = "default"
TARGET = CertManagerTarget()
EXTRA_NAME = "rotated.example.test"

CASES = [
    DenialCase.model_validate(
        {
            "case_id": "secret-update",
            "kind": "update",
            "description": (
                "The issued Secret cannot be updated after the Certificate "
                "gains a DNS name."
            ),
            "rules": [
                {
                    "version": "v1",
                    "resource": "secrets",
                    "namespace": NAMESPACE,
                    "name": TARGET.name,
                    "operations": ["UPDATE"],
                }
            ],
            "probe": {"operation": "UPDATE", "name": TARGET.name},
            "deny_seconds": 90,
        }
    )
]


def ready(certificate: dict[str, Any] | None) -> bool:
    if certificate is None:
        return False
    generation = certificate["metadata"].get("generation")
    return any(
        condition.get("type") == "Ready"
        and condition.get("status") == "True"
        and condition.get("observedGeneration") == generation
        for condition in certificate.get("status", {}).get("conditions") or []
    )


class CertManagerAdapter:
    operator_username = "system:serviceaccount:default:cert-manager"
    operator = OperatorRef(
        namespace=NAMESPACE,
        deployment="cert-manager",
        container="cert-manager-controller",
    )
    field_managers: tuple[str, ...] = ()
    catalog_case = "secret-update"

    def cases(self) -> list[DenialCase]:
        return CASES

    def prepare(self, case: DenialCase, api: Any) -> None:
        return None

    def create_parent(self, case: DenialCase, api: Any) -> None:
        TARGET.setup(wait_until)

    def parent(self, case: DenialCase, api: Any) -> dict[str, Any] | None:
        result: dict[str, Any] | None = api.get("certificate", TARGET.name, NAMESPACE)
        return result

    def parent_ready(self, case: DenialCase, parent: dict[str, Any] | None) -> bool:
        return ready(parent)

    def baseline_ready(self, case: DenialCase, api: Any) -> bool:
        return self.healthy(case, api)

    def trigger(self, case: DenialCase, api: Any) -> None:
        api.kubectl(
            "patch",
            "certificate",
            TARGET.name,
            "--namespace",
            NAMESPACE,
            "--type=merge",
            "-p",
            json.dumps({"spec": {"dnsNames": [TARGET.hostname, EXTRA_NAME]}}),
        )

    def healthy(self, case: DenialCase, api: Any) -> bool:
        return TARGET.healthy(
            {
                "parent_after": self.parent(case, api),
                "child_after": api.get("secret", TARGET.name, NAMESPACE),
            }
        )

    def describe(self, case: DenialCase, api: Any) -> dict[str, Any]:
        secret = api.get("secret", TARGET.name, NAMESPACE)
        return {
            "secret": None
            if secret is None
            else secret["metadata"]
            .get("annotations", {})
            .get("cert-manager.io/alt-names")
        }


ADAPTER = CertManagerAdapter()
