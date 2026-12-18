"""Find the objects an operator writes, and summarize write-denial results.

The catalog reads managedFields, so it needs no instrumentation: every object
whose field manager is the operator was created or updated by it. Comparing
the catalog with an adapter's cases shows which writes have no denial case.
"""

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from sieve_tool.faults.write_denial import DenialCase

type Resource = dict[str, Any]

# Managers that belong to Kubernetes itself or to the harness.
SYSTEM_MANAGERS = (
    "kube-controller-manager",
    "kube-apiserver",
    "kube-scheduler",
    "kubelet",
    "kubectl",
    "kubectl-client-side-apply",
    "kubectl-create",
    "kubectl-edit",
    "kubectl-label",
    "kubectl-annotate",
    "kubectl-patch",
    "kubectl-rollout",
    "kubeadm",
    "sieve-write-denial",
    "before-first-apply",
)


def _split(resource_name: str) -> tuple[str, str]:
    resource, _, group = resource_name.partition(".")
    return resource, group


def catalog_entries(
    resource_name: str, items: Iterable[Resource], managers: Sequence[str]
) -> list[Resource]:
    """Entries for objects that one of the managers wrote.

    With no managers, keep every manager that is not part of Kubernetes or the
    harness, so a new adapter can discover its operator's manager names.
    """
    resource, group = _split(resource_name)
    entries = []
    for item in items:
        metadata = item.get("metadata", {})
        fields = [
            field
            for field in metadata.get("managedFields") or []
            if (
                field.get("manager") in managers
                if managers
                else field.get("manager") not in SYSTEM_MANAGERS
            )
        ]
        if not fields:
            continue
        entries.append(
            {
                "group": group,
                "resource": resource,
                "kind": item.get("kind"),
                "namespace": metadata.get("namespace"),
                "name": metadata.get("name"),
                "managers": sorted({str(f.get("manager")) for f in fields}),
                "subresources": sorted({str(f.get("subresource", "")) for f in fields}),
                "operations": sorted({str(f.get("operation")) for f in fields}),
            }
        )
    return sorted(entries, key=lambda e: (e["namespace"] or "", e["name"] or ""))


def covering_cases(entry: Resource, cases: Iterable[DenialCase]) -> list[str]:
    return sorted(
        case.case_id
        for case in cases
        if any(
            rule.group == entry["group"]
            and rule.resource == entry["resource"]
            and rule.subresource in entry["subresources"]
            and rule.namespace == entry["namespace"]
            and rule.matches_name(str(entry["name"]))
            for rule in case.rules
        )
    )


def report_rows(root: Path) -> list[Resource]:
    rows = []
    for path in sorted(root.rglob("write-denial.json")):
        evidence = json.loads(path.read_text())
        denials = evidence.get("denials") or {}
        attempts = (
            denials["beforeLift"] - denials["afterProof"]
            if {"beforeLift", "afterProof"} <= denials.keys()
            else None
        )
        checks = evidence.get("checks") or {}
        rows.append(
            {
                "run": path.relative_to(root).parts[0],
                "path": str(path.parent),
                "caseId": evidence.get("caseId"),
                "control": evidence.get("control"),
                "verdict": evidence.get("verdict"),
                "attempts": attempts,
                "surfaced": checks.get("failure_surfaced"),
                "noFalseReady": checks.get("no_false_ready"),
                "recovered": checks.get("recovered"),
                "error": evidence.get("error"),
            }
        )
    return rows


def print_report(root: Path, as_json: bool) -> int:
    rows = report_rows(root)
    if as_json:
        print(json.dumps(rows, indent=2))
        return 0
    columns = (
        "run",
        "caseId",
        "control",
        "verdict",
        "attempts",
        "surfaced",
        "recovered",
    )
    table = [columns] + [
        tuple("-" if row[c] is None else str(row[c]) for c in columns) for row in rows
    ]
    widths = [max(len(line[i]) for line in table) for i in range(len(columns))]
    for line in table:
        print(
            "  ".join(
                value.ljust(width) for value, width in zip(line, widths, strict=True)
            )
        )
    for row in rows:
        if row["error"]:
            print(f"{row['caseId']}: {row['error']} ({row['path']})")
    return 0
