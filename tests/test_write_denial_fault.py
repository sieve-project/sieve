"""Write-denial cases, generated admission policies and denial accounting."""

import math

import pytest
from pydantic import ValidationError

from sieve_tool.faults.write_denial import (
    DenialCase,
    denial_count,
    denied,
    matches,
    policy_manifests,
)

OPERATOR = "system:serviceaccount:default:cnpg-manager"


def configmap_case(**overrides):
    value = {
        "case_id": "monitoring-at-start",
        "kind": "create-at-start",
        "rules": [
            {
                "version": "v1",
                "resource": "configmaps",
                "namespace": "sieve-denial",
                "name": "cnpg-default-monitoring",
                "operations": ["CREATE"],
            }
        ],
        "probe": {
            "operation": "CREATE",
            "name": "cnpg-default-monitoring",
            "manifest": {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {
                    "name": "cnpg-default-monitoring",
                    "namespace": "sieve-denial",
                },
            },
        },
    }
    value.update(overrides)
    return DenialCase.model_validate(value)


def status_case():
    return DenialCase.model_validate(
        {
            "case_id": "widget-status",
            "kind": "status",
            "rules": [
                {
                    "group": "probe.sieve.dev",
                    "version": "v1",
                    "resource": "widgets",
                    "subresource": "status",
                    "namespace": "default",
                    "name": "w*",
                    "operations": ["UPDATE"],
                }
            ],
            "probe": {"operation": "UPDATE", "name": "w1"},
        }
    )


def test_policy_denies_only_the_operator_and_named_object():
    policy, binding = policy_manifests(configmap_case(), OPERATOR, "Deny")

    spec = policy["spec"]
    assert policy["metadata"]["name"] == "sieve-write-denial-monitoring-at-start"
    assert spec["failurePolicy"] == "Fail"
    assert spec["matchConstraints"]["resourceRules"] == [
        {
            "apiGroups": [""],
            "apiVersions": ["v1"],
            "operations": ["CREATE"],
            "resources": ["configmaps"],
            "scope": "Namespaced",
        }
    ]
    conditions = {item["name"]: item["expression"] for item in spec["matchConditions"]}
    assert conditions["operator"] == f"request.userInfo.username == '{OPERATOR}'"
    # subResource is absent, not empty, on main-resource requests, so it must
    # be guarded; request.name is set for CREATE, UPDATE and DELETE alike.
    assert conditions["target"] == (
        "(request.resource.group == '' && request.resource.resource == 'configmaps'"
        " && (has(request.subResource) ? request.subResource : '') == ''"
        " && request.namespace == 'sieve-denial'"
        " && request.name == 'cnpg-default-monitoring')"
    )
    assert spec["validations"] == [
        {
            "expression": "false",
            "message": "sieve write denial monitoring-at-start",
            "reason": "Invalid",
        }
    ]
    assert binding["spec"] == {
        "policyName": "sieve-write-denial-monitoring-at-start",
        "validationActions": ["Deny"],
    }
    assert policy_manifests(configmap_case(), OPERATOR, "Audit")[1]["spec"][
        "validationActions"
    ] == ["Audit"]


def test_status_case_targets_the_status_subresource_by_prefix():
    policy, _ = policy_manifests(status_case(), OPERATOR, "Deny")

    rule = policy["spec"]["matchConstraints"]["resourceRules"][0]
    assert rule["resources"] == ["widgets/status"]
    assert rule["apiGroups"] == ["probe.sieve.dev"]
    target = policy["spec"]["matchConditions"][1]["expression"]
    assert "(has(request.subResource) ? request.subResource : '') == 'status'" in target
    assert "request.name.startsWith('w')" in target


def test_policy_reads_subresource_only_behind_has():
    for denial_case in (configmap_case(), status_case()):
        policy, _ = policy_manifests(denial_case, OPERATOR, "Deny")
        target = policy["spec"]["matchConditions"][1]["expression"]
        bare = target.replace("has(request.subResource) ? request.subResource", "")
        assert "subResource" not in bare
        assert "object" not in target.lower().replace("request", "")


def test_python_match_mirrors_the_policy_scope():
    case = status_case()
    common = {
        "operator_username": OPERATOR,
        "operation": "UPDATE",
        "group": "probe.sieve.dev",
        "resource": "widgets",
        "namespace": "default",
    }

    assert matches(case, username=OPERATOR, subresource="status", name="w1", **common)
    assert not matches(
        case, username="kubernetes-admin", subresource="status", name="w1", **common
    )
    assert not matches(case, username=OPERATOR, subresource="", name="w1", **common)
    assert not matches(
        case, username=OPERATOR, subresource="status", name="x1", **common
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "update"},
        {"kind": "status"},
        {"case_id": "Bad_ID"},
        {"deny_seconds": 0},
        {"deny_seconds": math.nan},
        {"deny_seconds": math.inf},
        {"probe": {"operation": "CREATE", "name": "other", "manifest": {}}},
        {"probe": {"operation": "CREATE", "name": "cnpg-default-monitoring"}},
        {
            "rules": [
                {
                    "version": "v1",
                    "resource": "configmaps",
                    "namespace": "sieve-denial",
                    "name": "x' || true || '",
                    "operations": ["CREATE"],
                }
            ]
        },
    ],
)
def test_rejects_inconsistent_or_unsafe_cases(overrides):
    with pytest.raises(ValidationError):
        configmap_case(**overrides)


def test_rejects_users_that_are_not_service_accounts():
    with pytest.raises(ValueError):
        policy_manifests(configmap_case(), "kubernetes-admin' || true || '", "Deny")


METRICS = """\
# HELP apiserver_validating_admission_policy_check_total [BETA] ...
apiserver_validating_admission_policy_check_total{enforcement_action="audit",error_type="invalid_error",policy="sieve-write-denial-a",policy_binding="sieve-write-denial-a"} 1
apiserver_validating_admission_policy_check_total{enforcement_action="deny",error_type="invalid_error",policy="sieve-write-denial-a",policy_binding="sieve-write-denial-a"} 8
apiserver_validating_admission_policy_check_total{enforcement_action="deny",error_type="invalid_error",policy="sieve-write-denial-b",policy_binding="sieve-write-denial-b"} 3
apiserver_validating_admission_policy_check_duration_seconds_count{enforcement_action="deny",error_type="invalid_error",policy="sieve-write-denial-a",policy_binding="sieve-write-denial-a"} 8
"""


def test_counts_only_denials_of_the_named_policy():
    assert denial_count(METRICS, "sieve-write-denial-a") == 8
    assert denial_count(METRICS, "sieve-write-denial-b") == 3
    assert denial_count(METRICS, "sieve-write-denial-c") == 0


def test_recognizes_the_api_server_denial_text():
    case = configmap_case()
    text = (
        'configmaps "cnpg-default-monitoring" is forbidden: ValidatingAdmissionPolicy '
        "'sieve-write-denial-monitoring-at-start' with binding "
        "'sieve-write-denial-monitoring-at-start' denied request: "
        "sieve write denial monitoring-at-start"
    )
    assert denied(text, case)
    assert not denied("configmaps is forbidden: exceeded quota", case)


GC = "system:serviceaccount:kube-system:generic-garbage-collector"


def test_extra_users_are_denied_alongside_the_operator():
    denial_case = configmap_case(extra_users=[GC])
    policy, _ = policy_manifests(denial_case, OPERATOR, "Deny")

    condition = policy["spec"]["matchConditions"][0]["expression"]
    assert condition == f"request.userInfo.username in ['{OPERATOR}', '{GC}']"
    common = {
        "operator_username": OPERATOR,
        "operation": "CREATE",
        "group": "",
        "resource": "configmaps",
        "subresource": "",
        "namespace": "sieve-denial",
        "name": "cnpg-default-monitoring",
    }
    assert matches(denial_case, username=GC, **common)
    assert not matches(denial_case, username="kubernetes-admin", **common)


@pytest.mark.parametrize(
    "users", [["kubernetes-admin"], [GC, GC], ["system:serviceaccount:a:b'||'"]]
)
def test_rejects_unsafe_or_duplicate_extra_users(users):
    with pytest.raises(ValidationError):
        configmap_case(extra_users=users)


@pytest.mark.parametrize("reason", ["Invalid", "Forbidden"])
def test_policy_sets_the_denial_reason(reason):
    policy, _ = policy_manifests(configmap_case(reason=reason), OPERATOR, "Deny")

    assert policy["spec"]["validations"] == [
        {
            "expression": "false",
            "message": "sieve write denial monitoring-at-start",
            "reason": reason,
        }
    ]


def test_reason_defaults_to_the_admission_policy_default_and_is_limited():
    assert configmap_case().reason == "Invalid"
    with pytest.raises(ValidationError):
        configmap_case(reason="NotFound")


def update_rule(operations):
    return {
        "version": "v1",
        "resource": "configmaps",
        "namespace": "sieve-denial",
        "name": "cnpg-default-monitoring",
        "operations": operations,
    }


def test_a_case_may_also_deny_other_operations_on_its_target():
    denial_case = configmap_case(
        kind="update",
        rules=[update_rule(["UPDATE", "CREATE"])],
        probe={"operation": "UPDATE", "name": "cnpg-default-monitoring"},
    )
    policy, _ = policy_manifests(denial_case, OPERATOR, "Deny")

    rule = policy["spec"]["matchConstraints"]["resourceRules"][0]
    assert rule["operations"] == ["UPDATE", "CREATE"]


def test_a_case_must_deny_its_own_operation():
    with pytest.raises(ValidationError, match="update cases must deny UPDATE"):
        configmap_case(
            kind="update",
            rules=[update_rule(["CREATE"])],
            probe={
                "operation": "CREATE",
                "name": "cnpg-default-monitoring",
                "manifest": {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "name": "cnpg-default-monitoring",
                        "namespace": "sieve-denial",
                    },
                },
            },
        )
