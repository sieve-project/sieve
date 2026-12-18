# cert-manager

cert-manager v1.21.3 at commit `925c22283de556172d48d96a165dc2fa27f7a6ff`,
with client-go v0.36.2, controller-runtime v0.24.1 and Go 1.26.10. The main
controller is built with every issuer and provider registered, from the
upstream Containerfile and distroless base image. The binary submodule gets the
same client-go and Sieve module replacements as the root module. See
[UPSTREAM-LICENSE](UPSTREAM-LICENSE).

`deploy.sh` downloads the release manifest by version URL and checks its
SHA256. The main controller runs in `default` with ten workers per controller
and `--enable-certificate-owner-ref=true`; its ServiceAccount and bindings are
adapted to match. The webhook and cainjector stay in `cert-manager` with the
official images.

Sieve traces the six Certificate controllers (trigger, keymanager,
requestmanager, issuing, readiness and revisionmanager) and the Issuer
controller. The CertificateRequest issuer and approver controllers share one
implementation across issuer types, so they are not annotated; their API writes
are still visible.

## Workloads

Every workload uses one SelfSigned Issuer and one ECDSA Certificate; no cloud
credentials are needed.

| Workload | What it checks |
| --- | --- |
| `delete-child` | Deleting the Certificate's Secret (with a UID precondition) produces a new Secret. |
| `drift-child` | Corrupting `tls.crt` with a UID-tested patch is repaired. |
| `delete-child-miss-{issuer,parent,child}-updates`, `drift-child-miss-{issuer,parent,child}-updates` | Repair still works after four quick updates the controller may only partly see. |
| `bounded-sequences` | A short history of DNS name changes converges to the last value. |
| `metadata-*` | Labels and annotations from `secretTemplate` are added, changed and removed on the Secret. |

Repair checks require an unchanged parent UID, generation and spec, Ready for
the current generation, correct Secret ownership, a valid certificate for the
hostname with server usage and a matching key, all stable for 15 seconds.

The `-miss-` workloads wait for Ready, then send four UID-tested patches eight
seconds apart without waiting for reconciliation. Issuer updates change the CRL
distribution URLs, parent updates change the DNS names, and child updates
corrupt and restore `tls.crt`. Then the deletion or drift runs under the final
parent. These workloads use `independent_updates`, so generated plans pause a
reader until the cache has moved past an update.

`bounded-sequences` and the `metadata-*` workloads are the shared sequence and
metadata history workloads; see [porting](../../docs/port.md#metadata-history-workloads-optional).
To write the sequence catalog and plans without a cluster:

```sh
uv run python controllers/cert-manager/workloads/workload.py bounded-sequences OUTPUT/workload.log --plan-only
```

The profile sets `write_trigger: occurrence` and a generated-name prefix for
`secret/default/sieve-certificate-*`, so restart plans target the Nth write to
the temporary Secrets instead of their random names.

## Write-denial cases

Cases: `secret-update`. See [write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c cert-manager -m all -r REGISTRY
uv run --locked sieve vanilla -c cert-manager -w delete-child -r REGISTRY
uv run --locked sieve learn -c cert-manager -w delete-child --build-oracle -r REGISTRY
uv run --locked sieve test -c cert-manager -p PLAN -r REGISTRY
```
