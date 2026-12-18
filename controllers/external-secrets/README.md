# External Secrets

External Secrets v2.14.0 at commit `fc0dd82da6422c6ec840d24425bbda68e5259aab`,
with client-go v0.37.1, controller-runtime v0.25.2 and Go 1.27.3. All providers
are built. See [UPSTREAM-LICENSE](UPSTREAM-LICENSE).

`deploy.sh` downloads the Helm chart by release URL and checks its SHA256.
`deploy/operator.yaml` was rendered from that chart with `deploy/values.yaml`.
The main controller runs ten workers with the Sieve image; the webhook and
certificate controller use the published image.

Sieve traces the ExternalSecret and SecretStore reconcilers. The operator has a
full-object Secret cache and a metadata-only one. Their deliveries are recorded
as separate `informer` and `metadata-informer` observers, so one cache's events
are not mistaken for repeats in the other.

## Workloads

Every workload uses a fake SecretStore and an ExternalSecret with a five-second
refresh and `creationPolicy: Owner`; no provider credentials are needed.

| Workload | What it checks |
| --- | --- |
| `delete-child` | Deleting the owned Secret (with a UID precondition) produces a new Secret. |
| `drift-child` | A UID-tested change to the Secret's marker is reverted. |
| `miss-store-updates` | Four quick changes to the fake store's value end with the final value in the Secret. |
| `miss-parent-updates` | Four quick changes to the selected remote version end at the final generation. |
| `miss-child-updates` | Four quick changes to the Secret's marker are repaired. |
| `bounded-sequences` | A short history of version changes converges to the last value. |
| `metadata-*` | Labels and annotations from `target.template.metadata` are added, changed and removed on the Secret. |

Repair checks require an unchanged parent UID, generation and spec, correct
ownership, Ready, and the expected data stable for 15 seconds.

The `miss-*` workloads send four UID-tested updates six seconds apart without
waiting for reconciliation and save them in `workload-updates.json`. They use
`independent_updates`: generated plans pause a reconciler's read before the API
server delivers an update and resume once every cache has the next one.
`missed-state-proof.json` must show the held read, the overwrite in every cache
during the hold, and a later value returned to the reader.

`bounded-sequences` and the `metadata-*` workloads are the shared sequence and
metadata history workloads; see [porting](../../docs/port.md#metadata-history-workloads-optional).

## Write-denial cases

Cases: `secret-create`, `secret-update`. See
[write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c external-secrets -m all -r REGISTRY
uv run --locked sieve vanilla -c external-secrets -w delete-child -r REGISTRY
uv run --locked sieve learn -c external-secrets -w delete-child --build-oracle -r REGISTRY
uv run --locked sieve test -c external-secrets -p PLAN -r REGISTRY
```
