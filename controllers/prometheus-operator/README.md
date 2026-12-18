# Prometheus Operator

Prometheus Operator v0.94.2 at commit
`0db90444c4e6fa5672be5bf7d2b15ca9dd1c5ace`, with its upstream Go 1.26
toolchain, client-go v0.37.0, RBAC, CRDs and base image. Each resource
controller keeps its single native queue worker.

`deploy.sh` downloads the upstream `bundle.yaml` from the pinned commit, checks
its SHA256, and replaces only the operator Deployment. The test Deployment
watches only the default namespace, disables kubelet endpoint management and
cross-namespace references, uses debug logging, pins the config reloader by
digest, and raises the memory limit for the instrumented process. Prometheus
v3.14.0 and the config reloader images are pinned by digest.

## Workloads

All workloads create a Prometheus resource named `sieve-handoff`, wait for an
available Pod, then delete the resource and create a new one with the same name
and spec.

| Workload | What it checks |
| --- | --- |
| `owner-handoff-control` | Garbage collection removes the old StatefulSet, and the new one is owned by the new Prometheus UID. |
| `owner-handoff-rejected` | A ValidatingAdmissionPolicy rejects deletion of `StatefulSet/default/prometheus-sieve-handoff`. The replacement must not report `Reconciled` and `Available` while the StatefulSet still belongs to the old UID. |
| `owner-handoff-finalizer` | A finalizer keeps the old StatefulSet terminating. The replacement must not report `Available` while it owns no StatefulSet and has zero replicas. |

The rejected case proves the policy is active with a server-side dry run before
it deletes anything. After sampling, it removes the policy or finalizer and
requires a new StatefulSet and Pod owned by the replacement.

The StatefulSet input hash covers labels, annotations, generation and spec, but
not the owner UID (`pkg/prometheus/server/operator.go`), so a matching hash
skips the update. Status lookups match the StatefulSet by name and the owner by
kind and name, not UID.

The workload writes every kubectl receipt, every API sample and the semantic
checks. A completed run can still have `semantic_status: failed`.

## Write-denial cases

Cases: `statefulset-create`, `statefulset-update`,
`statefulset-update-forbidden`, `statefulset-update-and-create`. See
[write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c prometheus-operator -m all -r REGISTRY
uv run --locked sieve vanilla -c prometheus-operator -w owner-handoff-rejected -r REGISTRY
uv run --locked sieve learn -c prometheus-operator -w owner-handoff-rejected --build-oracle -r REGISTRY
uv run --locked sieve test -c prometheus-operator -p PLAN -r REGISTRY
```

## Bugs found

- [prometheus-operator#8960](https://github.com/prometheus-operator/prometheus-operator/issues/8960):
  a replacement Prometheus reports ready while its StatefulSet still belongs to
  the deleted resource (`owner-handoff-rejected`, `owner-handoff-finalizer`).
- [prometheus-operator#8982](https://github.com/prometheus-operator/prometheus-operator/issues/8982):
  a replacement Prometheus can report Available with zero replicas while the old
  StatefulSet is terminating (`owner-handoff-finalizer`).
- [prometheus-operator#9117](https://github.com/prometheus-operator/prometheus-operator/issues/9117):
  a StatefulSet update rejected by an admission policy can lead to the
  Prometheus resource being deleted (write-denial cases).
