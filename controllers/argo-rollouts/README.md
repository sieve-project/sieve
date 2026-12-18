# Argo Rollouts

Argo Rollouts v1.10.2 at commit `be8a6221c6c9751cd14497f31a2cb3c33690375a`,
with Go 1.26.10, client-go v0.34.5, and the upstream RBAC, CRDs and base image.
The Rollout, Service, Experiment and Ingress controllers use ten workers each;
the Analysis controller keeps its default of thirty.

`deploy.sh` downloads `install.yaml` from the pinned commit and checks its
SHA256. It removes the upstream Deployment, binds its ClusterRole to the test
ServiceAccount in `default`, and applies the test Deployment. The workload uses
a pinned BusyBox image loaded into the kind node.

## Workloads

| Workload | What it checks |
| --- | --- |
| `bluegreen-post-analysis` | A failed post-promotion analysis aborts the update and returns the active Service to the stable revision. |

The workload creates a Rollout with an active and a preview Service, serving
`revision-1` over HTTP. It waits until the Rollout status, both Service
selectors, the active EndpointSlice and an HTTP request agree on revision 1.
It then changes the Pod template to revision 2. Argo Rollouts moves the active
Service to revision 2 and starts the post-promotion analysis, a Job that fails
after eight seconds.

The final state must hold for five seconds: the Rollout is degraded and
aborted, `stableRS` is still revision 1, and the active Service selector,
EndpointSlice, ReplicaSet labels and an HTTP request all agree on revision 1.
The stability period restarts when the controller Pod changes.

The v1.10.2 controller updates the active Service before it reconciles the
post-promotion AnalysisRun, and the abort status written after the failure is
what moves the Service back. A restart between those two writes is the
interesting fault point.

The workload saves every accepted API response, each observation, controller
Pod identities, Service and EndpointSlice state, HTTP responses and the
semantic checks.

## Write-denial cases

Cases: `replicaset-create`, `active-service-update`. See
[write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c argo-rollouts -m all -r REGISTRY
uv run --locked sieve vanilla -c argo-rollouts -w bluegreen-post-analysis -r REGISTRY
uv run --locked sieve learn -c argo-rollouts -w bluegreen-post-analysis --build-oracle -r REGISTRY
uv run --locked sieve test -c argo-rollouts -p PLAN -r REGISTRY
```
