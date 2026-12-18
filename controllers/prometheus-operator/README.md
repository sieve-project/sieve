# Prometheus Operator reliability profile

The profile pins Prometheus Operator v0.94.2 at commit
`0db90444c4e6fa5672be5bf7d2b15ca9dd1c5ace`. It keeps the upstream Go 1.26
toolchain, client-go v0.37.0, controller logic, RBAC, CRDs, and runtime base
image. The profile does not add worker processes. Prometheus Operator uses one
queue worker for each native resource controller.

The isolated test deployment watches only the default namespace, disables
kubelet endpoint management and cross namespace references, uses debug logging,
and pins the config reloader by digest. It also gives the instrumented process a
larger memory limit. These are test scope, evidence, and resource changes. They
do not replace the native reconciliation logic or dependency graph.

The deployment downloads the upstream `bundle.yaml` from the pinned commit and
checks its SHA256 value before applying it. It removes only the upstream
operator Deployment from that bundle, then applies the isolated test Deployment
described above. Prometheus v3.14.0 and the v0.94.2 config reloader use pinned
multi-platform image digests. The deployment records the platform images loaded
into the Kind node.

## Ownership handoff experiment

The `owner-handoff-control` and `owner-handoff-rejected` workloads create a
synthetic Prometheus resource named `sieve-handoff`. Both workloads wait for an
available Prometheus Pod and record the UIDs of the Prometheus resource, its
StatefulSet, and its Pod.

The control deletes the Prometheus resource and waits for Kubernetes garbage
collection to remove the old StatefulSet. It then creates the same Prometheus
resource again and requires the new StatefulSet to refer to the new Prometheus
UID.

The rejected case applies a `ValidatingAdmissionPolicy` that rejects deletion
of only `StatefulSet/default/prometheus-sieve-handoff`. A server side dry run
must prove that the policy is active before the workload deletes the first
Prometheus resource. The workload then creates a Prometheus resource with the
same name and spec. It records whether the operator reports the replacement as
reconciled and available while the StatefulSet still refers to the old
Prometheus UID.

The workload removes the policy after taking the handoff sample. It then waits
for garbage collection and reconciliation to produce an available StatefulSet
and Pod with current owner UIDs. The policy does not reject any create or update
request, and it does not match other StatefulSets.

## Source basis

`pkg/prometheus/server/operator.go` calculates the StatefulSet input hash from
the Prometheus labels, annotations, generation, selected configuration, and
the existing StatefulSet spec. The Prometheus UID and desired owner reference
are not part of that hash. When the hash matches, the controller skips the
StatefulSet update. The desired StatefulSet built by
`pkg/prometheus/server/statefulset.go` does contain the current Prometheus UID.

The status path retrieves the StatefulSet by its fixed name. It retrieves Pods
with the StatefulSet selector and checks the owner kind and name. It does not
require either owner UID to match the current objects. The experiment checks
the combined behavior on a real Kubernetes API server. Source inspection alone
does not establish an operator failure.

## Commands

Run builds and workloads through the public Sieve CLI:

```sh
sieve build -c prometheus-operator -m all -r LOCAL_REGISTRY
sieve vanilla -c prometheus-operator -w owner-handoff-control -r LOCAL_REGISTRY --output FRESH_PATH
sieve vanilla -c prometheus-operator -w owner-handoff-rejected -r LOCAL_REGISTRY --output FRESH_PATH
sieve learn -c prometheus-operator -w owner-handoff-rejected -r LOCAL_REGISTRY --output FRESH_PATH --oracle-root FRESH_ORACLES
```

The workload writes every `kubectl` receipt, every independent API sample, and
the final semantic checks next to the completion marker. A completed workload
can have `semantic_status: failed`. That result means the process completed and
the ownership rule failed. It is separate from a harness failure.

## Validated result

The experiment was validated on Prometheus Operator v0.94.2. The normal control
passed. Kubernetes removed the old StatefulSet before the replacement
Prometheus resource was created, and the new StatefulSet referred to the new
Prometheus UID.

The rejected case exposed an ownership handoff defect. When deletion of the old
StatefulSet was rejected, a replacement Prometheus resource with the same name
and spec received `Reconciled=True` and `Available=True`. The StatefulSet and
Pod still belonged to the deleted Prometheus UID. The operator logged that the
StatefulSet input hash matched and skipped all actions. Removing the policy let
garbage collection and reconciliation recover.

Two Learn executions reproduced the result. A Test image run with no fault
matched them. A scheduled controller restart also reproduced the result after
the replacement controller process had started and synced its caches. This
shows that the stale state is held in Kubernetes objects and is not only in the
controller process.

A follow-up campaign reproduced the same behavior on upstream main commit
`854d33a40caad1dd773f73deb55726732803bcb8`, which reports Prometheus Operator
0.95.1. The matched control passed, and the rejected deletion case again left
the StatefulSet with the deleted Prometheus UID while the replacement reported
`Reconciled=True` and `Available=True`. The follow-up used two workload
executions, no scheduling faults, and no automatic retries. The defect is
reported in upstream issue
[`#8960`](https://github.com/prometheus-operator/prometheus-operator/issues/8960).

## Terminating StatefulSet status experiment

The `owner-handoff-finalizer` workload tests a different part of the same name
replacement sequence. It adds a synthetic finalizer to the first StatefulSet,
deletes the first Prometheus resource, and waits for Kubernetes to accept the
StatefulSet deletion. The finalizer keeps the StatefulSet in the terminating
state. The workload then creates a Prometheus resource with the same name and
spec.

The workload records whether the replacement owns a StatefulSet and whether
its status reports any replicas. A replacement with no owned StatefulSet and
zero replicas must not report `Available=True`. The workload removes the
finalizer after taking repeated samples, then checks that Kubernetes and the
operator create a new StatefulSet with the replacement Prometheus UID.

The experiment was validated on upstream main commit
`854d33a40caad1dd773f73deb55726732803bcb8`, which reports Prometheus Operator
0.95.1. The normal control passed. Two fresh finalizer cases both reported
`Reconciled=True` and `Available=True` while the replacement owned no
StatefulSet and its status reported zero replicas. Each result recovered after
the finalizer was removed.

The controller log showed the `object deletion in progress` path. The status
reporter skips a terminating StatefulSet, and an empty list of shard statuses
is combined into `Available=True`.
