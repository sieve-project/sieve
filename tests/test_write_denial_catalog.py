"""Write catalog from managedFields, case coverage and the verdict report."""

import json
from pathlib import Path

from sieve_tool.faults.write_denial import DenialCase
from sieve_tool.workloads.write_catalog import (
    catalog_entries,
    covering_cases,
    report_rows,
)


def item(kind, name, namespace, managers):
    return {
        "kind": kind,
        "metadata": {
            "name": name,
            **({"namespace": namespace} if namespace else {}),
            "managedFields": [
                {"manager": manager, "operation": operation, "subresource": sub}
                if sub
                else {"manager": manager, "operation": operation}
                for manager, operation, sub in managers
            ],
        },
    }


def test_catalog_keeps_objects_written_by_the_operator():
    items = [
        item("ConfigMap", "mine", "ns", [("manager", "Update", "")]),
        item(
            "ConfigMap", "theirs", "ns", [("kubectl-client-side-apply", "Update", "")]
        ),
        item(
            "ConfigMap",
            "kube-root-ca.crt",
            "ns",
            [("kube-controller-manager", "Update", "")],
        ),
    ]

    entries = catalog_entries("configmaps", items, ("manager",))

    assert entries == [
        {
            "group": "",
            "resource": "configmaps",
            "kind": "ConfigMap",
            "namespace": "ns",
            "name": "mine",
            "managers": ["manager"],
            "subresources": [""],
            "operations": ["Update"],
        }
    ]


def test_catalog_records_status_writes_and_group_and_unknown_managers():
    items = [
        item(
            "Cluster",
            "db",
            "ns",
            [("cnpg", "Update", "status"), ("kubectl", "Update", "")],
        ),
        item("ClusterRole", "r", None, [("other-operator", "Apply", "")]),
    ]

    entries = catalog_entries("clusters.postgresql.cnpg.io", items[:1], ("cnpg",))
    assert entries[0]["group"] == "postgresql.cnpg.io"
    assert entries[0]["resource"] == "clusters"
    assert entries[0]["subresources"] == ["status"]

    # With no declared managers, every non-system manager is kept for discovery.
    discovered = catalog_entries(
        "clusterroles.rbac.authorization.k8s.io", items[1:], ()
    )
    assert discovered[0]["namespace"] is None
    assert discovered[0]["managers"] == ["other-operator"]


def test_coverage_names_the_cases_that_deny_an_entry():
    case = DenialCase.model_validate(
        {
            "case_id": "status",
            "kind": "status",
            "rules": [
                {
                    "group": "postgresql.cnpg.io",
                    "version": "v1",
                    "resource": "clusters",
                    "subresource": "status",
                    "namespace": "ns",
                    "name": "d*",
                    "operations": ["UPDATE"],
                }
            ],
            "probe": {"operation": "UPDATE", "name": "db"},
        }
    )
    entry = catalog_entries(
        "clusters.postgresql.cnpg.io",
        [item("Cluster", "db", "ns", [("cnpg", "Update", "status")])],
        ("cnpg",),
    )[0]
    other = {**entry, "subresources": [""]}

    assert covering_cases(entry, [case]) == ["status"]
    assert covering_cases(other, [case]) == []


def test_report_rows_summarize_each_result(tmp_path):
    for name, verdict, denials, extra in [
        ("a", "passed", {"afterProof": 1, "beforeLift": 4}, {}),
        ("b", "harness_error", None, {"error": "WorkloadError: boom"}),
    ]:
        directory = tmp_path / name / "result"
        directory.mkdir(parents=True)
        (directory / "write-denial.json").write_text(
            json.dumps(
                {
                    "caseId": "case-" + name,
                    "control": False,
                    "verdict": verdict,
                    "denials": denials,
                    "checks": {"recovered": True} if verdict == "passed" else None,
                    **extra,
                }
            )
        )

    rows = report_rows(tmp_path)

    assert [(r["caseId"], r["verdict"], r["attempts"]) for r in rows] == [
        ("case-a", "passed", 3),
        ("case-b", "harness_error", None),
    ]
    assert rows[1]["error"] == "WorkloadError: boom"
    assert rows[0]["path"].endswith("a/result")
    assert [r["run"] for r in rows] == ["a", "b"]


class CatalogApi:
    """Answers the catalog's kubectl calls from a fixed listing."""

    def __init__(self, listing):
        self.listing = listing
        self.calls = []

    def kubectl(self, *arguments, input=None, check=True):
        from types import SimpleNamespace

        self.calls.append(arguments)
        if arguments[0] == "api-resources":
            return SimpleNamespace(returncode=0, stdout="\n".join(self.listing) + "\n")
        resource = arguments[1]
        items = self.listing[resource]
        if "--show-managed-fields" not in arguments:
            # Real kubectl strips managedFields from get output by default.
            items = [
                {
                    **item,
                    "metadata": {
                        k: v
                        for k, v in item["metadata"].items()
                        if k != "managedFields"
                    },
                }
                for item in items
            ]
        return SimpleNamespace(returncode=0, stdout=json.dumps({"items": items}))


def test_catalog_workload_records_writes_and_coverage(tmp_path):
    from importlib.util import module_from_spec, spec_from_file_location

    from sieve_tool.workloads.write_denial import RunOptions, run_catalog

    spec = spec_from_file_location(
        "write_denial_runner_fakes",
        Path(__file__).with_name("test_write_denial_runner.py"),
    )
    assert spec is not None and spec.loader is not None
    fakes = module_from_spec(spec)
    spec.loader.exec_module(fakes)
    World, WidgetAdapter, case = fakes.World, fakes.WidgetAdapter, fakes.case

    denial_case = case("update")

    class Source(WidgetAdapter):
        field_managers = ("widget-operator",)
        catalog_case = "widget-update"

        def cases(self):
            return [denial_case]

    world = World("good", denial_case)
    api = CatalogApi(
        {
            "configmaps": [
                item(
                    "ConfigMap",
                    "w1-child",
                    "default",
                    [("widget-operator", "Update", "")],
                ),
                item("ConfigMap", "unrelated", "default", [("kubectl", "Update", "")]),
            ],
            "widgets.probe.sieve.dev": [
                item(
                    "Widget", "w1", "default", [("widget-operator", "Update", "status")]
                )
            ],
            "events": [],
        }
    )
    output = tmp_path / "workload.log"

    code = run_catalog(
        Source(world),
        api,
        output,
        options=RunOptions(ready_timeout=30, poll_seconds=1),
        clock=world.clock,
    )

    assert code == 0
    assert output.read_text() == "FINISH-SIEVE-TEST\n"
    catalog = json.loads((tmp_path / "write-catalog.json").read_text())
    assert [(e["name"], e["coveredBy"]) for e in catalog["entries"]] == [
        ("w1-child", ["widget-update"]),
        ("w1", []),
    ]
    assert catalog["uncovered"] == 1
    assert not any(call[:2] == ("get", "events") for call in api.calls)


def test_denial_report_command_prints_a_table(tmp_path, capsys):
    from sieve_tool.cli import main

    directory = tmp_path / "run"
    directory.mkdir()
    (directory / "write-denial.json").write_text(
        json.dumps({"caseId": "x", "control": False, "verdict": "weak_finding"})
    )

    assert main(["report", "--write-denial", "--results", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "weak_finding" in out and "caseId" in out
    assert out.splitlines()[0].startswith("run ")
