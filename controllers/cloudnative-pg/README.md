# CloudNativePG

CloudNativePG at commit `96cb6b05aea5f76ddac43d21e0f178e0a8b1b331` (the
v1.30 development line, with the CA Secret fix from
[#10989](https://github.com/cloudnative-pg/cloudnative-pg/pull/10989)), with Go
1.26.4, client-go v0.36.2, controller-runtime v0.24.1 and the upstream
Dockerfile. The build fetches the commit explicitly if a normal clone lacks it.
The operator keeps its ten reconcile workers. Sieve traces the Cluster and
Pooler reconcilers.

`deploy.sh` downloads `releases/cnpg-1.30.0-rc1.yaml` from the same commit,
checks its SHA256, and moves the operator, its ServiceAccount, bindings and
webhook routing to `default`. Instance managers run the `vanilla` image of the
same commit in every mode, so learn and test runs use identical operands. Build
it before learning or testing.

PostgreSQL and PgBouncer images are pinned by digest through
`SIEVE_CNPG_POSTGRES_IMAGE` and `SIEVE_CNPG_PGBOUNCER_IMAGE`, read by both
`deploy.sh` (to load them into the node) and the workloads. PostgreSQL
references must keep their version tag before the digest, for example
`postgresql:18.6-system-trixie@sha256:...`, because the operator uses it to
detect upgrades.

The `cloudnative-pg-v1.30.2` profile builds release v1.30.2 and runs
`default-metrics-lease` from this directory.

## Workloads

| Workload | What it checks |
| --- | --- |
| `default-metrics-lease` | A new Cluster becomes Ready with its primary Lease and the copied `cnpg-default-monitoring` ConfigMap. |
| `default-metrics-lease-blocked` | The same, while a ResourceQuota blocks the ConfigMap copy: the Cluster should still get a Lease, become Ready and report the failed copy. |
| `ca-secret-bootstrap` | A three-instance Cluster bootstraps with the shared CA without errors and keeps all acknowledged rows. |
| `failover-quorum-update` | Lowering the failover quorum while workers are disconnected never lets a replica without the latest commit be promoted. |
| `pooler-finalizer-updates` | A Pooler being deleted never gets its children recreated. |
| `pooler-replacement` | Replacing a Pooler under the same name leaves only correctly owned children for the new UID. |
| `pooler-replacement-clients` | The same, with clients querying through the Pooler and directly. |
| `pooler-replacement-fast-probe` | The same, with a one-second readiness probe to reduce timing noise. |
| `rolling-config-update` | Two quick `max_connections` changes roll out to every instance without losing acknowledged writes. |

Database workloads also check that every acknowledged SQL row is on every
instance and that there is exactly one writable primary.

**Default metrics and Lease.** In `createPostgresClusterObjects`, an error from
`createOrPatchDefaultMetrics` returns `nil` early, which skips
`reconcilePrimaryLease` and hides the error. The blocked workload creates the
Cluster in namespace `sieve-metrics` with a quota of one ConfigMap, proves with
a server-side dry run that the copy is rejected, and checks
`primary_lease_created`, `cluster_ready` and `metrics_failure_reported`. It then
removes the quota and records whether the Cluster recovers.

**CA Secret bootstrap.** A recovered bootstrap error is a failure. The plan
`plans/ca-secret-bootstrap/delay-ca-receipt.yaml` holds the first CA Secret
delivery to the leading API server until a duplicate CA request is seen.

**Failover quorum.** Three dedicated kind workers each run one instance. The
workload sets required `ANY 2` replication, disconnects worker A, lowers it to
`ANY 1`, commits a `remote_apply` witness on B, then disconnects the primary and
B and reconnects A, which lacks the witness. For 120 seconds failover must be
denied. `plans/failover-quorum-update/delay-quorum-reset.yaml` delays the
FailoverQuorum delivery after the change. All workers are reconnected before
the final checks, even on failure.

**Pooler replacement.** The workload creates a Pooler, deletes it with
Background propagation, and creates a new one with the same name and two
instances. The plans hold a Pooler read that returned the old object until the
new UID is delivered (`after-old-read.yaml`), or restart the controller at the
replacement. The client variant runs two query loops every 0.2 seconds, one
through the Pooler Service and one direct, and records every attempt; compare
connection errors with the matching `no-fault.yaml` run.

**Pooler finalizer.** The workload deletes a Deployment under a Pooler and
requires a Ready replacement. It then sends four metadata updates eight seconds
apart; the second adds a finalizer, after which it deletes the Pooler and its
Deployment and Service. Watches on Deployments and Services catch any child
recreated while the Pooler is terminating, even briefly.

**Rolling update.** Three instances with quorum synchronous replication. Read
and write clients connect every 200 ms; a write counts only after a successful
COMMIT with `remote_apply`. After ten seconds `max_connections` goes from 100 to
120, then to 140 four seconds later. Final SQL checks the value, restarted
postmasters, roles, replication and every acknowledged row.

The plans in `plans/` are written by hand and use standard Sieve actions.

## Write-denial cases

Cases: `monitoring-at-start`, `lease-at-start`. See
[write denial](../../docs/faults/write-denial.md).

## Running

```sh
uv run --locked sieve build -c cloudnative-pg -m all -r REGISTRY
uv run --locked sieve vanilla -c cloudnative-pg -w default-metrics-lease-blocked -r REGISTRY
uv run --locked sieve learn -c cloudnative-pg -w pooler-replacement --build-oracle -r REGISTRY
uv run --locked sieve test -c cloudnative-pg -p controllers/cloudnative-pg/plans/pooler-replacement/after-old-read.yaml -r REGISTRY
```

## Bugs found

- [cloudnative-pg#12094](https://github.com/cloudnative-pg/cloudnative-pg/issues/12094):
  a failed copy of the default monitoring ConfigMap skips the primary Lease. On
  this commit the Cluster becomes healthy without a Lease; from v1.30.1 it never
  starts (`default-metrics-lease-blocked`).
