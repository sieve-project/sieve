# OpenTelemetry Operator

OpenTelemetry Operator v0.162.0 at commit
`989089bf5c75d78fdc6004147f97d972fc436bd4`, with client-go v0.37.1,
controller-runtime v0.25.2 and Go 1.26.3. The operator has no worker-count
setting, so the profile adds none.

`deploy.sh` downloads the release resources and the alpha ClusterObservability
CRD from the pinned release, checks them by SHA256, and enables the
`operator.clusterobservability` feature gate. cert-manager v1.21.3 provides the
webhook certificate. Only the manager Deployment is replaced with the Sieve
image and moved to `default`.

## Workloads

Both workloads create a ClusterObservability object and wait for its agent
Collector, cluster Collector, Instrumentation, DaemonSet and StatefulSet to be
ready and correctly owned. They also create the standalone TargetAllocator the
upstream end-to-end fixture needs. Then they delete and recreate the parent
under the same name.

| Workload | What it checks |
| --- | --- |
| `cluster-ownership-handoff` | Kubernetes deletes the old children before the replacement is created, and the replacement owns new ones. |
| `cluster-ownership-handoff-blocked` | A ValidatingAdmissionPolicy denies deletion of the two generated Collectors. The replacement may report Ready only if all three direct children name it as controller owner. |

The blocked workload polls a server-side dry run until the API server enforces
the policy, and again after switching the binding to Audit, before it checks
recovery. It records the parent deletion, the denied dry run, old and new UIDs,
owner references, status, workload readiness and the controller Pod identity.

## Write-denial cases

Cases: `collectors-delete`. See [write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c opentelemetry-operator -m all -r REGISTRY
uv run --locked sieve vanilla -c opentelemetry-operator -w cluster-ownership-handoff -r REGISTRY
uv run --locked sieve vanilla -c opentelemetry-operator -w cluster-ownership-handoff-blocked -r REGISTRY
uv run --locked sieve learn -c opentelemetry-operator -w cluster-ownership-handoff --build-oracle -r REGISTRY
uv run --locked sieve test -c opentelemetry-operator -p PLAN -r REGISTRY
```

## Bugs found

- [open-telemetry/opentelemetry-operator#5964](https://github.com/open-telemetry/opentelemetry-operator/issues/5964):
  a recreated ClusterObservability reports Ready while Collectors still name the
  deleted instance as owner (`cluster-ownership-handoff-blocked`).
