# KEDA

KEDA v2.21.0 at commit `626ded5d783108bedf647e20bbc83f8e458e02e4`. Sieve
instruments `ScaledObjectReconciler.Reconcile`. The release metrics server,
admission webhook, CRDs, RBAC and certificate rotation are unchanged; only the
operator image is replaced. The operator runs ten ScaledObject workers
(`KEDA_SCALEDOBJECT_CTRL_MAX_RECONCILES=10`).

## Workloads

The workloads create two Deployments with different replica counts. A
credential-free `kubernetes-workload` trigger and an HPA fixed at two replicas
make scaling deterministic.

| Workload | What it checks |
| --- | --- |
| `restore-control-a`, `restore-control-b` | Deleting a ScaledObject restores its target Deployment to its original replica count. |
| `target-handoff` | After `spec.scaleTargetRef.name` moves from Deployment A to B, deleting the ScaledObject restores B to B's own original count. |

Each workload writes `target-handoff.json` with every accepted API response,
the generated HPA, ScaledObject status, both replica counts and the operator
Pod identity.

## Write-denial cases

Cases: `hpa-create`, `hpa-update`. See [write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c keda -m all -r REGISTRY
uv run --locked sieve vanilla -c keda -w target-handoff -r REGISTRY
uv run --locked sieve learn -c keda -w target-handoff --build-oracle -r REGISTRY
uv run --locked sieve test -c keda -p PLAN -r REGISTRY
```

## Bugs found

- [kedacore/keda#8372](https://github.com/kedacore/keda/issues/8372): after
  changing `scaleTargetRef.name`, deletion can restore the new target to the old
  target's replica count (`target-handoff`).
