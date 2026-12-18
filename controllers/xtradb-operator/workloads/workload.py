import sys

from sieve_tool.constants import RUNNING, TERMINATED
from sieve_tool.workloads.driver import new_built_in_workload

test_cases = {
    "recreate": new_built_in_workload(70)
    .cmd(["kubectl", "apply", "-f", "controllers/xtradb-operator/workloads/cr.yaml"])
    .wait_for_pod_status("xtradb-cluster-pxc-2", RUNNING, 300)
    .cmd(["kubectl", "delete", "perconaxtradbcluster", "xtradb-cluster"])
    .wait_for_pod_status("xtradb-cluster-pxc-*", TERMINATED)
    .wait_for_pvc_status("datadir-xtradb-cluster-pxc-*", TERMINATED)
    .cmd(["kubectl", "apply", "-f", "controllers/xtradb-operator/workloads/cr.yaml"])
    .wait_for_pod_status("xtradb-cluster-pxc-2", RUNNING, 300),
    "disable-enable-haproxy": new_built_in_workload(70)
    .cmd(
        [
            "kubectl",
            "apply",
            "-f",
            "controllers/xtradb-operator/workloads/cr-haproxy-enabled.yaml",
        ]
    )
    .wait_for_pod_status("xtradb-cluster-pxc-2", RUNNING, 300)
    .wait_for_pod_status("xtradb-cluster-haproxy-0", RUNNING)
    .cmd(
        [
            "kubectl",
            "patch",
            "PerconaXtraDBCluster",
            "xtradb-cluster",
            "--type",
            "merge",
            '-p={"spec":{"haproxy":{"enabled":false}}}',
        ]
    )
    .wait_for_pod_status("xtradb-cluster-haproxy-0", TERMINATED)
    .cmd(
        [
            "kubectl",
            "patch",
            "PerconaXtraDBCluster",
            "xtradb-cluster",
            "--type",
            "merge",
            '-p={"spec":{"haproxy":{"enabled":true}}}',
        ]
    )
    .wait_for_pod_status("xtradb-cluster-haproxy-0", RUNNING),
    "disable-enable-proxysql": new_built_in_workload(70)
    .cmd(
        [
            "kubectl",
            "apply",
            "-f",
            "controllers/xtradb-operator/workloads/cr-proxysql-enabled.yaml",
        ]
    )
    .wait_for_pod_status("xtradb-cluster-pxc-2", RUNNING, 300)
    .wait_for_pod_status("xtradb-cluster-proxysql-0", RUNNING)
    .cmd(
        [
            "kubectl",
            "patch",
            "PerconaXtraDBCluster",
            "xtradb-cluster",
            "--type",
            "merge",
            '-p={"spec":{"proxysql":{"enabled":false}}}',
        ]
    )
    .wait_for_pod_status("xtradb-cluster-proxysql-0", TERMINATED)
    .cmd(
        [
            "kubectl",
            "patch",
            "PerconaXtraDBCluster",
            "xtradb-cluster",
            "--type",
            "merge",
            '-p={"spec":{"proxysql":{"enabled":true}}}',
        ]
    )
    .wait_for_pod_status("xtradb-cluster-proxysql-0", RUNNING),
    "run-cert-manager": new_built_in_workload(70)
    .cmd(
        [
            "kubectl",
            "apply",
            "-f",
            "https://github.com/jetstack/cert-manager/releases/download/v0.15.1/cert-manager.yaml",
            "--validate=false",
        ]
    )
    .wait_for_pod_status("cert-manager-webhook-*", RUNNING, namespace="cert-manager")
    .cmd(["kubectl", "apply", "-f", "controllers/xtradb-operator/workloads/cr.yaml"])
    .wait_for_pod_status("xtradb-cluster-pxc-2", RUNNING, 250),
    "scaleup-scaledown": new_built_in_workload(70)
    .cmd(["kubectl", "apply", "-f", "controllers/xtradb-operator/workloads/cr.yaml"])
    .wait_for_pod_status("xtradb-cluster-pxc-2", RUNNING, 300)
    .cmd(
        [
            "kubectl",
            "patch",
            "PerconaXtraDBCluster",
            "xtradb-cluster",
            "--type",
            "merge",
            '-p={"spec":{"pxc":{"size":5}}}',
        ]
    )
    .wait_for_pod_status("xtradb-cluster-pxc-3", RUNNING)
    .wait_for_pod_status("xtradb-cluster-pxc-4", RUNNING)
    .cmd(
        [
            "kubectl",
            "patch",
            "PerconaXtraDBCluster",
            "xtradb-cluster",
            "--type",
            "merge",
            '-p={"spec":{"pxc":{"size":3}}}',
        ]
    )
    .wait_for_pod_status("xtradb-cluster-pxc-3", TERMINATED, 300)
    .wait_for_pod_status("xtradb-cluster-pxc-4", TERMINATED, 300),
}
test_cases[sys.argv[1]].run(sys.argv[2])
