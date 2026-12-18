# Flux helm-controller

Flux helm-controller v1.7.1 at commit
`da037f220ee3e97eb91a70506b5c5f169e46bb68`, with Go 1.27, Helm v4.3.1,
client-go v0.37.1 and the upstream build flags and runtime packages. The test
Deployment watches the default namespace and runs `--concurrent=10`.

`deploy.sh` installs the HelmRelease CRD from the pinned commit and the
HelmChart, OCIRepository and ExternalArtifact CRDs from source-controller
v1.10.0, the API version the controller selects. Every downloaded CRD is checked
by SHA256.

## Workloads

| Workload | What it checks |
| --- | --- |
| `failed-upgrade-remediation` | A failed upgrade is rolled back once, and status, Helm storage, live resources and the Service response all agree on the restored revision. |

An in-cluster HTTP server serves two charts. Revision 1 installs a ConfigMap,
Deployment and Service that return `revision-1`. Revision 2 changes them to
`revision-2` and adds a `post-upgrade` hook Job that fails. The HelmRelease
uses `RemediateOnFailure` with `retries: 0`, `strategy: rollback` and
`remediateLastFailure: true`, so revision 2 must be rolled back once and the
HelmRelease must stay not ready.

The workload reads the HelmRelease status, decodes the release's Helm storage
Secrets, reads the live Deployment and ConfigMap, and calls the Service through
the API server proxy. It fails if any stored revision within the history limit
is missing from `.status.history`, if the current generation reports Ready, if
the rollback does not restore revision 1, or if the Service disagrees with the
stored release. The stability period restarts when the controller Pod changes.

Helm stores a `pending-upgrade` release before it changes live resources. The
first creation of `Secret/default/sh.helm.release.v1.sieve-upgrade.v2` is a
useful restart point: the replacement controller must recover the pending
release and still finish the remediation.

## Write-denial cases

Cases: `storage-create`, `content-update`. See
[write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c helm-controller -m all -r REGISTRY
uv run --locked sieve vanilla -c helm-controller -w failed-upgrade-remediation -r REGISTRY
uv run --locked sieve learn -c helm-controller -w failed-upgrade-remediation --build-oracle -r REGISTRY
uv run --locked sieve test -c helm-controller -p PLAN -r REGISTRY
```

## Bugs found

- [fluxcd/helm-controller#1653](https://github.com/fluxcd/helm-controller/issues/1653):
  a controller restart during an upgrade can lose release history and prevent
  rollback (intermediate-state plans for `failed-upgrade-remediation`).
