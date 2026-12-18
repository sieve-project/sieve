"""Each profile adapter builds valid policies for its real operator identity."""

import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
import yaml

from sieve_tool.faults.write_denial import policy_manifests

ROOT = Path(__file__).resolve().parents[1]
PROFILES = [
    "cloudnative-pg",
    "opentelemetry-operator",
    "cert-manager",
    "keda",
    "prometheus-operator",
    "external-secrets",
    "argo-rollouts",
    "helm-controller",
    "kustomize-controller",
]


def load_adapter(profile):
    return load_module(profile).ADAPTER


def load_module(profile):
    directory = ROOT / "controllers" / profile / "workloads"
    sys.path.insert(0, str(directory))
    saved = {
        name: sys.modules.pop(name) for name in ("workload",) if name in sys.modules
    }
    try:
        spec = spec_from_file_location(
            f"{profile}_denial_target", directory / "denial_target.py"
        )
        assert spec is not None and spec.loader is not None
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(directory))
        sys.modules.pop("workload", None)
        sys.modules.update(saved)


def deployments(profile):
    path = ROOT / "controllers" / profile / "deploy" / "operator.yaml"
    return [
        document
        for document in yaml.safe_load_all(path.read_text())
        if document and document.get("kind") == "Deployment"
    ]


@pytest.mark.parametrize("profile", PROFILES)
def test_adapter_matches_the_deployed_operator(profile):
    adapter = load_adapter(profile)
    deployment = next(
        d
        for d in deployments(profile)
        if d["metadata"]["name"] == adapter.operator.deployment
    )
    pod = deployment["spec"]["template"]["spec"]
    namespace = deployment["metadata"].get("namespace", "default")
    assert adapter.operator.namespace == namespace
    assert adapter.operator_username == (
        f"system:serviceaccount:{namespace}:{pod['serviceAccountName']}"
    )
    assert adapter.operator.container in [c["name"] for c in pod["containers"]]


@pytest.mark.parametrize("profile", PROFILES)
def test_adapter_cases_build_policies(profile):
    adapter = load_adapter(profile)
    cases = adapter.cases()
    assert cases
    assert len({case.case_id for case in cases}) == len(cases)
    assert adapter.catalog_case in {case.case_id for case in cases}
    for case in cases:
        policy, binding = policy_manifests(case, adapter.operator_username, "Deny")
        assert binding["spec"]["validationActions"] == ["Deny"]
        assert policy["metadata"]["name"] == case.policy_name


class EmptyApi:
    """Every object is missing."""

    def get(self, kind, name, namespace=None):
        return None


# argo-rollouts and helm-controller describe through their workloads' observe(),
# which calls kubectl directly.
@pytest.mark.parametrize(
    "profile", [p for p in PROFILES if p not in ("argo-rollouts", "helm-controller")]
)
def test_describe_handles_missing_children(profile):
    adapter = load_adapter(profile)
    for case in adapter.cases():
        view = adapter.describe(case, EmptyApi())
        assert isinstance(view, dict) and view


def argo_sample(*, stable, current, active, revision="revision-2", served="revision-2"):
    return {
        "rollout": {
            "metadata": {"generation": 3},
            "status": {
                "observedGeneration": "3",
                "phase": "Healthy",
                "stableRS": stable,
                "currentPodHash": current,
            },
        },
        "activeHash": active,
        "activeRevision": revision,
        "endpointRevisions": [served],
        "service": {"ok": True, "value": served},
    }


def test_argo_recovery_is_a_completed_promotion_to_revision_two():
    module = load_module("argo-rollouts")
    promoted = module.revision_two_promoted

    # Without post-promotion analysis, revision 2 becomes stable once promoted.
    assert promoted(argo_sample(stable="b", current="b", active="b"))
    # Revision 2 is still being analysed, so it is not stable yet.
    assert not promoted(argo_sample(stable="a", current="b", active="b"))
    # The active Service still selects revision 1.
    assert not promoted(
        argo_sample(
            stable="b",
            current="b",
            active="a",
            revision="revision-1",
            served="revision-1",
        )
    )


class StatefulSetApi:
    def __init__(self, annotations):
        self.annotations = annotations

    def get(self, kind, name, namespace):
        if kind != "statefulset":
            return None
        return {"spec": {"template": {"metadata": {"annotations": self.annotations}}}}


def test_prometheus_update_recovery_reads_the_pod_template_annotation():
    module = load_module("prometheus-operator")
    adapter = module.ADAPTER
    update = next(c for c in adapter.cases() if c.case_id == "statefulset-update")
    create = next(c for c in adapter.cases() if c.case_id == "statefulset-create")
    adapter.baseline_ready = lambda case, api: True

    marked = StatefulSetApi({module.TRIGGER_ANNOTATION: module.TRIGGER_VALUE})
    unmarked = StatefulSetApi({"kubectl.kubernetes.io/default-container": "x"})

    assert adapter.healthy(update, marked)
    assert not adapter.healthy(update, unmarked)
    assert adapter.healthy(create, unmarked)
    assert adapter.describe(update, marked)["triggerAnnotation"] == module.TRIGGER_VALUE

    manifests = []
    adapter.trigger(
        update, type("Api", (), {"apply": lambda self, m: manifests.append(m)})()
    )
    assert manifests[0]["spec"]["podMetadata"]["annotations"] == {
        module.TRIGGER_ANNOTATION: module.TRIGGER_VALUE
    }


def test_prometheus_has_a_case_that_also_denies_the_recreate():
    adapter = load_adapter("prometheus-operator")
    case = next(
        c for c in adapter.cases() if c.case_id == "statefulset-update-and-create"
    )

    assert case.kind == "update" and case.reason == "Invalid" and case.required
    assert sorted(case.rules[0].operations) == ["CREATE", "UPDATE"]
    assert case.probe.operation == "UPDATE"
