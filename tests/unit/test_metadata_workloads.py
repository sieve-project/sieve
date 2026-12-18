"""Metadata workloads execute through their CLI and external Kubernetes seam."""

import json
import os
from pathlib import Path

import pytest

from support import ROOT, run_metadata_workload


@pytest.mark.parametrize("operator", ["external-secrets", "cert-manager"])
@pytest.mark.parametrize("channel", ["labels", "annotations"])
@pytest.mark.parametrize("schedule", ["settled", "overlap"])
def test_metadata_plan_freezes_operations_monitors_and_schedule_without_cluster_access(
    tmp_path, operator, channel, schedule
):
    from sieve_tool.plans import load_plan

    output = tmp_path / "plans/workload.log"
    result = run_metadata_workload(
        operator,
        output,
        {"PATH": os.defpath, "PYTHONPATH": str(ROOT / "src")},
        "--plan-only",
        channel=channel,
        schedule=schedule,
    )
    assert result.returncode == 0, result.stderr
    plan = json.loads(output.with_name("metadata-plan.json").read_text())
    assert len(plan["generated"]) == 8
    assert plan["selected"]["channel"] == channel
    assert [s["operation"] for s in plan["selected"]["steps"]] == [
        "add",
        "change",
        "remove",
    ]
    assert plan["schedule"] == schedule
    assert plan["workers"] == 10
    assert plan["monitors"] == [
        "latest_state",
        "metadata_cleanup",
        "history_equivalence",
    ]
    control = load_plan(output.with_name("metadata-no-fault.yaml"))
    assert control.actions == []
    assert control.to_dict()["coverageResources"] == [
        ("externalsecret" if operator == "external-secrets" else "certificate")
        + "/default/sieve-metadata-subject"
    ]
    assert not output.exists()


@pytest.mark.parametrize("operator", ["external-secrets", "cert-manager"])
@pytest.mark.parametrize("channel", ["labels", "annotations"])
def test_metadata_history_removes_only_managed_entry_and_matches_fresh_final_state(
    tmp_path, metadata_cluster, operator, channel
):
    output = tmp_path / "case/workload.log"
    result = run_metadata_workload(operator, output, metadata_cluster, channel=channel)
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads(output.with_name("metadata-observations.json").read_text())
    assert evidence["status"] == "passed"
    assert [a["operation"] for a in evidence["accepted"]] == [
        "initial",
        "add",
        "change",
        "remove",
        "fresh",
    ]
    assert (
        evidence["accepted"][0]["response"]["metadata"]["uid"]
        != evidence["accepted"][-1]["response"]["metadata"]["uid"]
    )
    resources = json.loads(Path(metadata_cluster["METADATA_TEST_CLUSTER"]).read_text())[
        "resources"
    ]
    for accepted in (evidence["accepted"][0], evidence["accepted"][-1]):
        response = accepted["response"]
        stored = resources[
            response["kind"].lower() + "/" + response["metadata"]["name"]
        ]
        assert response["metadata"]["uid"] == stored["metadata"]["uid"]
    final = evidence["samples"][-1]
    assert final["history_equivalence"]["status"] == "satisfied"
    assert (
        final["subject"]["child"]["metadata"][channel]["sieve.testing/keep"]
        == "retained"
    )
    assert "sieve.testing/history" not in final["subject"]["child"]["metadata"][channel]
    assert (
        final["subject"]["child"]["metadata"]["labels"]["unmanaged.example/keep"]
        == "external"
    )
    assert output.read_text() == "FINISH-SIEVE-TEST\n"


@pytest.mark.parametrize(
    "arguments",
    [
        ("--repair-timeout", "nan"),
        ("--repair-timeout", "0"),
        ("--repair-timeout", "inf"),
        ("--settle-seconds", "-1"),
        ("--settle-seconds", "nan"),
    ],
)
def test_metadata_limits_are_validated_before_writing_plans_or_contacting_kubernetes(
    tmp_path, arguments
):
    output = tmp_path / "invalid/workload.log"
    result = run_metadata_workload(
        "external-secrets",
        output,
        {"PATH": os.defpath, "PYTHONPATH": str(ROOT / "src")},
        "--plan-only",
        *arguments,
    )
    assert result.returncode == 2
    assert not output.parent.exists()


@pytest.mark.parametrize("operator", ["external-secrets", "cert-manager"])
@pytest.mark.parametrize(
    "mode,status",
    [
        ("sticky_cleanup", "semantic_violation"),
        ("drop_keep", "semantic_violation"),
        ("ignore_updates", "input_failed"),
        ("workers", "configuration_failed"),
        ("wrong_owner", "semantic_violation"),
    ],
)
def test_failed_metadata_contract_retains_raw_progress_without_a_success_marker(
    tmp_path, metadata_cluster, operator, mode, status
):
    path = Path(metadata_cluster["METADATA_TEST_CLUSTER"])
    state = json.loads(path.read_text())
    state[mode] = 5 if mode == "workers" else True
    path.write_text(json.dumps(state))
    output = tmp_path / "failed/workload.log"
    result = run_metadata_workload(
        operator, output, metadata_cluster, "--repair-timeout", "1.5"
    )
    assert result.returncode == 1, result.stdout + result.stderr
    evidence = json.loads(output.with_name("metadata-observations.json").read_text())
    assert evidence["status"] == status, evidence.get("error")
    assert "FINISH-SIEVE-TEST" not in output.read_text()
    assert not json.loads(output.with_name("semantic-outcome.json").read_text())[
        "checks"
    ][0]["passed"]
    if mode == "sticky_cleanup":
        assert [a["operation"] for a in evidence["accepted"]] == [
            "initial",
            "add",
            "change",
            "remove",
        ]
        assert evidence["samples"][-1]["subject"]["metadata_cleanup"]["reasons"] == [
            "metadata_cleanup"
        ]


@pytest.mark.parametrize("operator", ["external-secrets", "cert-manager"])
def test_current_ready_does_not_make_asynchronous_metadata_updates_an_immediate_violation(
    tmp_path, metadata_cluster, operator
):
    path = Path(metadata_cluster["METADATA_TEST_CLUSTER"])
    state = json.loads(path.read_text())
    state["metadata_lag_reads"] = 1
    path.write_text(json.dumps(state))
    output = tmp_path / "lag/workload.log"
    result = run_metadata_workload(operator, output, metadata_cluster)
    assert result.returncode == 0, result.stdout + result.stderr
    evidence = json.loads(output.with_name("metadata-observations.json").read_text())
    assert any(
        s["subject"]["latest_state"]["status"] == "satisfied"
        and s["subject"]["metadata_cleanup"]["status"] == "pending"
        for s in evidence["samples"]
    )


@pytest.mark.parametrize(
    "operator,kind,name",
    [
        ("external-secrets", "SecretStore", "sieve-metadata-store"),
        ("cert-manager", "Issuer", "sieve-metadata-issuer"),
    ],
)
def test_metadata_workload_refuses_a_preexisting_dependency_before_creating_parents(
    tmp_path, metadata_cluster, operator, kind, name
):
    path = Path(metadata_cluster["METADATA_TEST_CLUSTER"])
    state = json.loads(path.read_text())
    state["resources"][kind.lower() + "/" + name] = {
        "kind": kind,
        "metadata": {"name": name, "uid": "old", "generation": 1},
        "status": {
            "conditions": [{"type": "Ready", "status": "True", "observedGeneration": 1}]
        },
    }
    path.write_text(json.dumps(state))
    output = tmp_path / "old-dependency/workload.log"
    result = run_metadata_workload(operator, output, metadata_cluster)
    assert result.returncode == 1
    assert "dependency already exists" in output.read_text()
    assert set(json.loads(path.read_text())["resources"]) == {kind.lower() + "/" + name}


@pytest.mark.parametrize("operator", ["external-secrets", "cert-manager"])
@pytest.mark.parametrize("channel", ["labels", "annotations"])
def test_overlap_schedule_can_submit_removal_before_change_converges_and_requires_separate_trace_proof(
    tmp_path, metadata_cluster, operator, channel
):
    from sieve_tool.cli import main

    path = Path(metadata_cluster["METADATA_TEST_CLUSTER"])
    state = json.loads(path.read_text())
    state.update(block_change_until_remove=True, emit_overlap_trace=True)
    path.write_text(json.dumps(state))
    output = tmp_path / "overlap/workload.log"
    result = run_metadata_workload(
        operator, output, metadata_cluster, channel=channel, schedule="overlap"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    observations = output.with_name("metadata-observations.json")
    evidence = json.loads(observations.read_text())
    assert evidence["overlap_status"] == "not_reviewed"
    coverage_path = output.with_name("metadata-coverage.json")
    assert (
        main(
            [
                "metadata",
                "coverage",
                metadata_cluster["METADATA_TEST_TRACE"],
                "--observations",
                str(observations),
                "--output",
                str(coverage_path),
            ]
        )
        == 0
    )
    coverage = json.loads(coverage_path.read_text())
    assert coverage["witnesses"][0]["older_input"] == 1
    assert coverage["witnesses"][0]["delivered_input"] == 2


def test_metadata_workload_preserves_copied_plan_and_refuses_to_reuse_result_artifacts(
    tmp_path, metadata_cluster
):
    output = tmp_path / "preserved/workload.log"
    output.parent.mkdir()
    plan = output.with_name("metadata-no-fault.yaml")
    plan.write_text(
        "workload: metadata-labels-settled\nactions: []\n# frozen execution input\n"
    )
    result = run_metadata_workload("external-secrets", output, metadata_cluster)
    assert result.returncode == 0, result.stderr
    before = {
        str(p.relative_to(output.parent)): p.read_bytes()
        for p in output.parent.rglob("*")
        if p.is_file()
    }
    cluster_before = Path(metadata_cluster["METADATA_TEST_CLUSTER"]).read_bytes()
    again = run_metadata_workload("external-secrets", output, metadata_cluster)
    assert again.returncode == 2
    assert before == {
        str(p.relative_to(output.parent)): p.read_bytes()
        for p in output.parent.rglob("*")
        if p.is_file()
    }
    assert (
        Path(metadata_cluster["METADATA_TEST_CLUSTER"]).read_bytes() == cluster_before
    )


@pytest.mark.parametrize(
    "field", ["generation", "resourceVersion", "name", "namespace"]
)
def test_malformed_update_acknowledgement_is_an_input_failure_with_raw_response_retained(
    tmp_path, metadata_cluster, field
):
    path = Path(metadata_cluster["METADATA_TEST_CLUSTER"])
    state = json.loads(path.read_text())
    state["bad_update_response"] = field
    path.write_text(json.dumps(state))
    output = tmp_path / "bad-response/workload.log"
    result = run_metadata_workload("external-secrets", output, metadata_cluster)
    assert result.returncode == 1
    evidence = json.loads(output.with_name("metadata-observations.json").read_text())
    assert evidence["status"] == "input_failed"
    assert len(evidence["accepted"]) == 1
    assert any(
        '"sieve.testing/state": "metadata-1-add"' in p.read_text()
        for p in output.with_name("metadata-commands").glob("*.stdout.log")
    )


def test_one_ready_controller_cannot_hide_a_second_live_unready_controller(
    tmp_path, metadata_cluster
):
    path = Path(metadata_cluster["METADATA_TEST_CLUSTER"])
    state = json.loads(path.read_text())
    state["extra_unready"] = True
    path.write_text(json.dumps(state))
    output = tmp_path / "ambiguous-controller/workload.log"
    result = run_metadata_workload(
        "external-secrets", output, metadata_cluster, "--repair-timeout", "0.5"
    )
    assert result.returncode == 1
    evidence = json.loads(output.with_name("metadata-observations.json").read_text())
    assert evidence["status"] == "setup_failed"
    assert evidence["samples"][-1]["verdict"]["reasons"] == ["controller_recovery"]


def test_cleanup_is_confirmed_after_a_deadline_expires_inside_an_external_request(
    tmp_path, metadata_cluster
):
    path = Path(metadata_cluster["METADATA_TEST_CLUSTER"])
    state = json.loads(path.read_text())
    state.update(sticky_cleanup=True, delay_removal_pod_get=True)
    path.write_text(json.dumps(state))
    output = tmp_path / "request-deadline/workload.log"
    result = run_metadata_workload(
        "external-secrets", output, metadata_cluster, "--repair-timeout", "0.5"
    )
    assert result.returncode == 1
    evidence = json.loads(output.with_name("metadata-observations.json").read_text())
    assert evidence["status"] == "semantic_violation"
    assert evidence["samples"][-1]["subject"]["metadata_cleanup"]["reasons"] == [
        "metadata_cleanup"
    ]
