# External Secrets v2.14.0

This profile pins the release at `fc0dd82da6422c6ec840d24425bbda68e5259aab`.
It keeps the operator's client-go v0.37.1 and controller-runtime v0.25.2
dependencies and builds all providers with Go 1.27.3. Kubernetes v1.36.4,
kind v0.33.0 and Helm v4.3.1 are used for VM validation.

The main controller runs with an explicit ten reconciliation workers. Its image,
Sieve configuration environment and API endpoint are supplied by the harness.
The webhook and certificate controller use the unchanged published image. The
chart is fetched by immutable release URL and checked against its SHA256.
`operator.yaml` was rendered from that chart with `deploy/values.yaml`.

## Workloads

- `delete-child`: delete the owned Secret with a UID precondition and require a
  replacement with a new UID.
- `drift-child`: replace the Secret's marker using a UID-tested JSON patch and
  require the original value to return.

Both workloads use a fake SecretStore and an ExternalSecret with five-second
periodic refresh and `creationPolicy: Owner`. No provider credentials are needed.
The parent UID, generation and spec must stay unchanged. Correct ownership,
Ready status and 15 seconds of stable expected data are required. Each
convergence/repair wait defaults to 180 seconds. Raw mutation responses and
repair evidence are retained on failure.

Three additional workloads provide independently produced intermediate states:

- `miss-store-updates` changes the fake Store's value four times.
- `miss-parent-updates` changes the ExternalSecret's selected remote version.
- `miss-child-updates` changes the owned Secret's marker while keeping the
  ExternalSecret unchanged.

After initial convergence, each workload submits UID-tested updates A through D
six seconds apart. It does not wait for reconciliation between updates. Accepted
API responses are saved in `workload-updates.json`; ownership, Ready status,
final data and 15 seconds of stability are checked in `update-observations.json`.
Store and child updates preserve the parent UID, generation and spec. Parent
updates intentionally change the spec and require convergence to the final
declared generation; they do not replace the unchanged-parent repair tests.

For these workloads only, missed-state generation requires a baseline Get of
the intermediate state and receipt of its accepted resourceVersion in every
observed cache representation. A plan arms a reconciler-scoped read pause before
the API server delivers B (or C), then resumes after every cache receives the
independently supplied successor C (or D). This avoids a resume trigger that
depends on a write by the blocked reconciler. `unobserved-state-evidence.json`
records the source hash, accepted windows and rejected candidates.

Replay requires more than schedule completion: `missed-state-proof.json` must
show a held and released Get, an intermediate-to-later overwrite in every
required cache stream during the hold, a returned later value with the same
UID, and no intermediate value returned to the selected reconciler. Missing
evidence makes the injection ineffective. These are new generated schedules;
the seven circular schedules from the original repair campaign remain unchanged
in its retained evidence.

## Instrumentation

Learning hooks bracket the ExternalSecret and SecretStore reconciliations.
Client-go hooks observe individual deltas, atomic batches and initial-list
replacement before and after cache changes. Batch transactions remain atomic.
Metadata-only Secret watches retain their Kubernetes kind, and test hooks keep
cache identity after deletion so a NotFound read can still be paused.
The operator has both full-object and metadata-only Secret caches. Their
receipts use distinct `informer` and `metadata-informer` observers in learning
and replay, so duplicate observations are not mistaken for repeated creates or
deletes within one cache. Neither watch is disabled or deduplicated.

Only observation calls and dependency wiring are added to the operator source.
Reconciliation rules and provider registration are unchanged. Reconciliation concurrency is explicitly ten.
This pin's informer implementation has direct integration tests at the
instrumenter command and public client-go informer boundaries. Other client-go
versions require their own compatibility validation.

## Build and run

```sh
uv run --locked sieve build --kubernetes-version v1.36.4 -m learn -r sieve-lab
uv run --locked sieve build --kubernetes-version v1.36.4 -m test -r sieve-lab
uv run --locked sieve build -c external-secrets -m all -r sieve-lab
uv run --locked sieve learn -c external-secrets -w delete-child --build-oracle -r sieve-lab
uv run --locked sieve learn -c external-secrets -w drift-child --build-oracle -r sieve-lab
```

Node builds require space for the Kubernetes builder. The validation VM used
verified upstream release artifacts for the unchanged node components and
rebuilt only the instrumented API server; exact build scripts, source patches,
binary/image hashes and commands are retained with its evidence.

Run the generated YAML files with `sieve test -c external-secrets -p PATH` and
the same registry/oracle settings. Preserve raw alarms and verify actual read
holds/releases or distinct controller pod UIDs and Ready replacements. A
generated schedule is not evidence that its trigger was reached. Zero plans in
a fault family remain a coverage limitation.

## Bounded sequence workload

`bounded-sequences` uses the shared bounded history generator and semantic monitors.
The default catalog has 14 histories of up to three updates over states a/b/c;
index 8 selects a → b → c → a, including a return to an earlier value.
External Secrets changes the Fake-provider version; cert-manager changes the
Certificate DNS name and checks actual TLS material, hostname, SAN and matching key.
The parent keeps its UID. Each accepted spec/generation, command and observation
is retained, including rejected inputs and transient semantic violations.

The first update is awaited; the remaining updates are submitted 0.25 seconds
apart without convergence waits. Current-generation Ready must agree with the
effective child value and exact controller ownership. The final value must stay
healthy for 15 seconds after a Ready main-controller Pod is observed; a Pod UID
change restarts that interval. This is sampled evidence, not continuous observation.
Every observed main-controller Pod must declare ten workers. Kubernetes topology
`num_workers: 0` is a separate node-count setting.

Generate reviewable artifacts without Kubernetes access:

```sh
uv run python controllers/OPERATOR/workloads/workload.py bounded-sequences /tmp/fresh-sequence/workload.log --plan-only
```

Use this profile's name in place of OPERATOR. Plan-only writes `sequence-plan.json`,
`sequence-no-fault.yaml` and `sequence-restart.yaml` and refuses existing artifacts.
Normal execution writes the catalog, raw command journals, full accepted objects,
`sequence-observations.json` and `semantic-outcome.json`, preserving Sieve’s copied
execution YAML as an input. The fault is one
asynchronous controller restart after informer receipt of the first labeled
update. Its completion requires separate API deletion/replacement verification;
a trigger, semantic success or generated catalog alone is insufficient. Fresh
matched test-image controls must pass before replaying the fault.

The bounded catalog is candidate coverage; running one selected history does not
execute the other candidates. This slice does not infer arbitrary CRD semantics
or claim an operator defect from a raw differential alarm.

## Metadata lifetime histories

The `metadata-{labels,annotations}-{settled,overlap}` workloads exercise managed
Secret template entry add/change/remove, check cleanup, and compare with a fresh
parent declaring the same final state. They preserve ten workers and retain raw
accepted inputs, snapshots and command journals. Overlap requires independent
invocation/delivery trace proof; update timing alone is insufficient.
