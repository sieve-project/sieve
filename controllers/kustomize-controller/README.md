# Flux kustomize-controller

Flux kustomize-controller v1.10.1 at commit
`746d9d2d360bbc7a5ee75ab79dadcf05e48ab927`, with Go 1.27, client-go v0.37.1,
controller-runtime v0.25.2 and SSA v0.83.0. Reconciliation uses the native
`--concurrent=10`. `num_workers: 0` in `config.json` means no extra kind worker
nodes.

The Kustomization CRD is copied from the pinned commit. The GitRepository,
OCIRepository, Bucket and ExternalArtifact CRDs are copied from
source-controller v1.10.0, the version the controller selects; the controller
watches all of them. Source-controller itself does not run: workloads serve
archives from an in-cluster HTTP server and set the GitRepository artifact
status directly. See [UPSTREAM-LICENSE](UPSTREAM-LICENSE).

Sieve also traces the SSA `ResourceManager.Delete` method (`apis_to_instrument`),
so plans can target the moment after a prune request returns.

## Workloads

| Workload | What it checks |
| --- | --- |
| `prune-retry` | A rejected prune keeps the object in the inventory, and Flux retries and finishes the prune once the rejection is lifted. |
| `partial-apply-control` | Removing objects from the source deletes them, including a Namespace and a ConfigMap applied in separate stages. |
| `partial-apply-rejected` | The same, when admission rejected the ConfigMap stage of the earlier apply. |

`prune-retry` serves two archives. The first creates four ConfigMaps; the
second keeps only the anchor. A ValidatingAdmissionPolicy rejects deletion of
the victim, confirmed by a server-side dry run. The Kustomization must report
`Ready=False` with `PruneFailed` and keep the victim and its inventory entry.
After the policy is removed, Flux must delete the victim, drop it from the
inventory and become Ready at the second revision. A ConfigMap with pruning
disabled and one with a foreign owner label must survive. Each phase must hold
for three seconds; the window restarts when the controller Pod changes.

The partial-apply workloads use three archives: an anchor, then an added
Namespace and ConfigMap, then the anchor alone. The policy is `Audit` for the
control and `Deny` for the rejected case, where Flux creates the Namespace but
admission rejects the ConfigMap. The workload records the inventory, three
reconciliations of the removal revision, and deletion of the Kustomization with
`deletionPolicy: Delete`. `partial-application.json` keeps process status and
semantic status separate.

## Write-denial cases

Cases: `anchor-create`, `prune-delete`, `anchor-update`. See
[write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c kustomize-controller -m all -r REGISTRY
uv run --locked sieve vanilla -c kustomize-controller -w prune-retry -r REGISTRY
uv run --locked sieve learn -c kustomize-controller -w prune-retry --build-oracle -r REGISTRY
uv run --locked sieve test -c kustomize-controller -p PLAN -r REGISTRY
```

## Bugs found

- [fluxcd/kustomize-controller#1803](https://github.com/fluxcd/kustomize-controller/issues/1803):
  a failed apply stage can leave objects created by an earlier stage out of the
  inventory, so they are never pruned (`partial-apply-rejected`).
