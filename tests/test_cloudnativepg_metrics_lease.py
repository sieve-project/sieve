"""CloudNativePG default-metrics/primary-Lease checks use the public workload CLI."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKLOAD = ROOT / "controllers/cloudnative-pg/workloads/workload.py"
BLOCK_ENV = "SIEVE_CNPG_BLOCK_DEFAULT_MONITORING"

# A small model of the Kubernetes API and of the operator's
# createPostgresClusterObjects step. FAKE_CNPG_MODE selects the operator:
# "affected" returns early when the metrics copy fails (no Lease, nothing
# reported); "fixed" logs the failure and still creates the Lease.
FAKE_KUBECTL = r"""
import json
import os
import sys
from pathlib import Path

path = Path(os.environ["CNPG_STATE"])
mode = os.environ.get("FAKE_CNPG_MODE", "affected")
state = json.loads(path.read_text()) if path.exists() else {
    "namespaces": [],
    "quota": None,
    "cluster": None,
    "configmaps": {},
    "lease": False,
    "operator_log": [],
    "primary_log": [],
}
argv = sys.argv[1:]
namespace = None
rest = []
skip = False
for index, item in enumerate(argv):
    if skip:
        skip = False
        continue
    if item in {"--namespace", "-n"}:
        namespace = argv[index + 1]
        skip = True
    elif item in {"-o", "--output", "-l", "--container", "-c", "--timeout"}:
        skip = True
    elif item.startswith("--"):
        continue
    else:
        rest.append(item)
args = rest
dry = "--dry-run=server" in argv


def save():
    path.write_text(json.dumps(state))


def emit(value):
    save()
    print(json.dumps(value))
    raise SystemExit(0)


def quota_full(ns):
    quota = state["quota"]
    if quota is None or quota["namespace"] != ns:
        return False
    used = 1 + len(state["configmaps"].get(ns, []))  # kube-root-ca.crt
    return used >= quota["limit"]


def reconcile():
    cluster = state["cluster"]
    if cluster is None:
        return
    ns = cluster["metadata"]["namespace"]
    copied = "cnpg-default-monitoring" in state["configmaps"].get(ns, [])
    if not copied:
        if quota_full(ns):
            if mode == "fixed":
                state["operator_log"].append(json.dumps({
                    "level": "error",
                    "msg": "while creating or patching the default monitoring queries",
                    "namespace": ns,
                    "error": 'configmaps "cnpg-default-monitoring" is forbidden: '
                    "exceeded quota: sieve-configmaps",
                }))
            else:
                state["primary_log"].append(
                    '{"level":"info","msg":"Primary lease not yet acquired, retrying"}'
                )
                cluster["status"] = {
                    "phase": "Waiting for the instances to become active",
                    "conditions": [{"type": "Ready", "status": "False"}],
                }
                return
        else:
            state["configmaps"].setdefault(ns, []).append("cnpg-default-monitoring")
    state["lease"] = True
    cluster["status"] = {
        "phase": "Cluster in healthy state",
        "conditions": [{"type": "Ready", "status": "True"}],
    }


if args[:2] == ["get", "deployment"]:
    emit({"spec": {"replicas": 1, "template": {"spec": {"containers": [
        {"name": "manager", "env": [
            {"name": "MONITORING_QUERIES_CONFIGMAP",
             "value": "cnpg-default-monitoring"}
        ]}
    ]}}}})
if args[:2] == ["get", "pods"]:
    # The operator Pod label shared by every CloudNativePG profile.
    selector = argv[argv.index("-l") + 1] if "-l" in argv else None
    if selector != "app.kubernetes.io/name=cloudnative-pg":
        emit({"items": []})
    emit({"items": [{"metadata": {"name": "cnpg-0", "uid": "pod-1"},
        "status": {"containerStatuses": [{"name": "manager", "restartCount": 0}]}}]})
if args[:1] == ["logs"]:
    if args[1] == "cnpg-0":
        print("\n".join(state["operator_log"]))
    elif state["cluster"] is not None:
        print("\n".join(state["primary_log"]))
    else:
        print("pod not found", file=sys.stderr)
        raise SystemExit(1)
    raise SystemExit(0)
if args[:1] == ["apply"]:
    manifest = json.loads(sys.stdin.read())
    kind = manifest["kind"]
    if kind == "Namespace":
        state["namespaces"].append(manifest["metadata"]["name"])
    elif kind == "ResourceQuota":
        state["quota"] = {
            "namespace": manifest["metadata"]["namespace"],
            "limit": int(manifest["spec"]["hard"]["count/configmaps"]),
        }
    elif kind == "Cluster":
        manifest["metadata"]["uid"] = "cluster-1"
        manifest["metadata"]["generation"] = 1
        state["cluster"] = manifest
        reconcile()
    emit(manifest)
if args[:2] == ["create", "configmap"]:
    if quota_full(namespace):
        print('configmaps "sieve-quota-probe" is forbidden: exceeded quota: '
              "sieve-configmaps", file=sys.stderr)
        raise SystemExit(1)
    emit({})
if args[:2] == ["get", "clusters.postgresql.cnpg.io"]:
    reconcile()
    if state["cluster"]:
        emit(state["cluster"])
    save()
    raise SystemExit(0)
if args[:2] == ["get", "lease"]:
    if state["lease"]:
        emit({"metadata": {"name": "sieve-db", "namespace": namespace}})
    save()
    raise SystemExit(0)
if args[:2] == ["get", "configmap"]:
    if args[2] in state["configmaps"].get(namespace, []):
        emit({"metadata": {"name": args[2], "namespace": namespace}})
    save()
    raise SystemExit(0)
if args[:2] == ["get", "events"]:
    emit({"items": []})
if args[:2] == ["delete", "resourcequota"]:
    state["quota"] = None
    reconcile()
    save()
    raise SystemExit(0)
if args[:2] == ["delete", "namespace"]:
    save()
    raise SystemExit(0)
raise SystemExit("unexpected kubectl command: " + repr(argv))
"""


def run_workload(tmp_path, *, block, mode="affected", kubectl=None):
    tool = tmp_path / "kubectl"
    tool.write_text(f"#!{sys.executable}\n" + (kubectl or FAKE_KUBECTL))
    tool.chmod(0o700)
    output = tmp_path / "results/workload.log"
    env = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "CNPG_STATE": str(tmp_path / "state.json"),
        "FAKE_CNPG_MODE": mode,
    }
    if block:
        env[BLOCK_ENV] = "1"
    else:
        env.pop(BLOCK_ENV, None)
    result = subprocess.run(
        [
            sys.executable,
            str(WORKLOAD),
            "default-metrics-lease",
            str(output),
            "--ready-timeout",
            "1",
            "--recovery-timeout",
            "2",
            "--poll-seconds",
            "0.01",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, output


def load(output):
    evidence = json.loads(output.with_name("cnpg-metrics-lease.json").read_text())
    outcome = json.loads(output.with_name("semantic-outcome.json").read_text())
    assert {item["name"]: item["passed"] for item in outcome["checks"]} == (
        evidence["checks"]
    )
    return evidence


def test_control_run_copies_metrics_creates_lease_and_passes(tmp_path):
    result, output = run_workload(tmp_path, block=False)

    assert result.returncode == 0, result.stderr
    assert output.read_text() == "FINISH-SIEVE-TEST\n"
    evidence = load(output)
    assert evidence["faultMode"] == "none"
    assert evidence["quotaProbe"] is None
    assert evidence["semantic_status"] == "passed"
    assert evidence["checks"] == {
        "primary_lease_created": True,
        "cluster_ready": True,
        "default_monitoring_copied": True,
    }
    assert evidence["recovery"] is None


def test_blocked_copy_on_affected_operator_fails_and_recovers(tmp_path):
    result, output = run_workload(tmp_path, block=True, mode="affected")

    assert result.returncode == 0, result.stderr
    assert output.read_text() == "FINISH-SIEVE-TEST\n"
    evidence = load(output)
    assert evidence["faultMode"] == "configmap-quota"
    assert evidence["quotaProbe"]["denied"] is True
    assert evidence["faultEffective"] is True
    assert evidence["primaryWaitingOnLease"] is True
    assert evidence["semantic_status"] == "failed"
    assert evidence["checks"] == {
        "primary_lease_created": False,
        "cluster_ready": False,
        "metrics_failure_reported": False,
    }
    assert evidence["recovery"]["ready"] is True
    assert evidence["recovery"]["lease"] is True
    assert evidence["recovery"]["default_monitoring_copied"] is True


def test_blocked_copy_on_fixed_operator_passes(tmp_path):
    result, output = run_workload(tmp_path, block=True, mode="fixed")

    assert result.returncode == 0, result.stderr
    evidence = load(output)
    assert evidence["faultEffective"] is True
    assert evidence["semantic_status"] == "passed"
    assert evidence["checks"] == {
        "primary_lease_created": True,
        "cluster_ready": True,
        "metrics_failure_reported": True,
    }
    assert "cnpg-default-monitoring" in evidence["operatorFailureLog"]
    assert evidence["recovery"]["default_monitoring_copied"] is True


def test_kubectl_failures_are_reported_not_judged(tmp_path):
    result, output = run_workload(
        tmp_path,
        block=True,
        kubectl=(
            "import sys\n"
            "print('synthetic API outage', file=sys.stderr)\n"
            "raise SystemExit(1)\n"
        ),
    )

    assert result.returncode == 1
    assert not output.exists()
    evidence = json.loads(output.with_name("cnpg-metrics-lease.json").read_text())
    assert "synthetic API outage" in evidence["error"]
    assert evidence["semantic_status"] == "not-evaluated"
    assert not output.with_name("semantic-outcome.json").exists()


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_rejects_non_positive_or_non_finite_limits(tmp_path, value):
    result = subprocess.run(
        [
            sys.executable,
            str(WORKLOAD),
            "default-metrics-lease",
            str(tmp_path / "workload.log"),
            "--ready-timeout",
            value,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 2
    assert "finite and positive" in result.stderr


def test_profile_registers_the_workload_on_an_affected_subject():
    from sieve_tool.common.config import load_controller_config

    config = load_controller_config(ROOT / "controllers/cloudnative-pg")

    # The pinned subject includes the primary Lease (#10627) and still returns
    # nil after a failed createOrPatchDefaultMetrics.
    assert config.commit == "96cb6b05aea5f76ddac43d21e0f178e0a8b1b331"
    assert config.test_setting["default-metrics-lease"]["num_workers"] == 0
    operator = (ROOT / config.controller_deployment_file_path).read_text()
    assert "MONITORING_QUERIES_CONFIGMAP" in operator
    assert "cnpg-default-monitoring" in operator


def test_release_profile_builds_v1_30_2_with_the_shared_workload():
    import yaml

    from sieve_tool.common.config import load_controller_config

    profile = ROOT / "controllers/cloudnative-pg-v1.30.2"
    config = load_controller_config(profile)
    base = load_controller_config(ROOT / "controllers/cloudnative-pg")

    # v1.30.2 adds the start-up Lease gate (#11356), so the same fault stalls
    # the Cluster instead of leaving it healthy without a Lease.
    assert config.controller_name == "cloudnative-pg-v1.30.2"
    assert config.commit == "30cca36d32328a78dc96c51db966ce629d5b72db"
    assert config.client_go_version == "v0.37.2"
    assert config.kubernetes_version == base.kubernetes_version
    assert config.annotated_reconcile_functions == base.annotated_reconcile_functions
    assert config.test_command == base.test_command
    assert set(config.test_setting) == {"default-metrics-lease"}
    assert config.controller_pod_label == config.controller_name

    build = (profile / "build/build.sh").read_text()
    assert "GOTOOLCHAIN=go1.27.4" in build
    assert "buildVersion=1.30.2" in build
    assert "SIEVE_SUBJECT_COMMIT" in build
    assert f"-t {config.controller_image_name} " in build
    assert (profile / "build/Dockerfile").read_bytes() == (
        ROOT / "controllers/cloudnative-pg/build/Dockerfile"
    ).read_bytes()

    deploy = (profile / "deploy/deploy.sh").read_text()
    assert f"cloudnative-pg/{config.commit}/releases/cnpg-1.30.2.yaml" in deploy
    assert "ea4cc355b394e10661d30c6b409cefb19029dd973bccb76b1ed8c789985bc68c" in deploy

    operator = yaml.safe_load(
        (ROOT / config.controller_deployment_file_path).read_text()
    )
    template = operator["spec"]["template"]
    assert template["metadata"]["labels"]["sievetag"] == config.controller_name
    container = template["spec"]["containers"][0]
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert container["image"] == f"${{SIEVE-DR}}/{config.controller_name}:${{SIEVE-DT}}"
    assert (
        env["OPERATOR_IMAGE_NAME"] == f"${{SIEVE-DR}}/{config.controller_name}:vanilla"
    )
    assert env["MONITORING_QUERIES_CONFIGMAP"] == "cnpg-default-monitoring"
    assert container["imagePullPolicy"] == "IfNotPresent"
